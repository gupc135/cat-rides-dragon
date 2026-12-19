"""Check Codex JSONL events while saving only compact execution metadata."""
import ctypes
import json
import subprocess
from threading import Thread
from uuid import UUID

from guard import require


class Events:
    def __init__(self):
        self.items = []
        self.errors = []
        self.paths = set()
        self.threads = []
        self.commands = []

    def accept(self, raw):
        event = json.loads(raw)
        kind = event["type"]
        item = event.get("item") or {}
        name = item.get("type")
        self.items.append([kind, name])
        row = {"event": kind, "item": name}
        if kind == "thread.started":
            self.threads.append(str(UUID(event["thread_id"])))
            row["thread_id"] = self.threads[-1]
        if kind in ("error", "turn.failed", "item.failed", "turn.aborted"):
            self.errors.append(f"{kind}: {str(event.get('error') or event.get('message'))[:300]}")
        if name == "file_change":
            self.paths.update(change["path"] for change in item["changes"])
        if kind == "item.completed":
            status = item.get("status")
            if status in ("failed", "denied", "declined", "cancelled", "canceled", "aborted", "error") and not (
                    name == "command_execution" and status == "failed" and item.get("exit_code") != 0):
                self.errors.append(f"{name}: {status}")
            if name == "command_execution":
                code = item.get("exit_code")
                row["exit_code"] = code
                self.commands.append(code)
                if code != 0:
                    self.errors.append(f"Command exit code: {code}")
        return row

    def consume(self, stream, progress):
        try:
            for line in stream:
                try:
                    row = self.accept(line)
                except (ValueError, TypeError, AttributeError, KeyError) as exc:
                    self.errors.append(f"Invalid event: {type(exc).__name__}")
                    row = {"event": "invalid"}
                progress.write(json.dumps(row) + "\n")
                progress.flush()
        except OSError as exc:
            self.errors.append(f"Event stream interrupted: {exc}")

    def validate(self, expected):
        kinds = [kind for kind, _ in self.items]
        if (len(self.threads) != 1 or kinds[:2] != ["thread.started", "turn.started"]
                or kinds.count("turn.started") != 1 or kinds.count("turn.completed") != 1
                or kinds[-1:] != ["turn.completed"]):
            self.errors.append("Incomplete or inconsistent thread/turn events")
        if expected and self.threads != [expected]:
            self.errors.append("Resume returned a different thread")
        return self.threads[0] if len(self.threads) == 1 else None


def invoke(argv, cwd, run, events, timeout):
    """Bound the CLI lifetime, including its child processes on Windows."""
    from ctypes import wintypes
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    api.CreateJobObjectW.restype = wintypes.HANDLE
    api.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    api.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    job = api.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        with (run / "input.md").open("rb") as prompt, (run / "execution.log").open("xb") as log, \
                (run / "progress.jsonl").open("x", encoding="utf8") as progress, \
                subprocess.Popen(argv, cwd=cwd, stdin=prompt, stdout=subprocess.PIPE, stderr=log) as proc:
            if not api.AssignProcessToJobObject(job, int(proc._handle)):
                error = ctypes.get_last_error()
                proc.kill()
                raise ctypes.WinError(error)
            reader = Thread(target=events.consume, args=(proc.stdout, progress), daemon=True)
            reader.start()
            try:
                code = proc.wait(timeout=timeout)
            except BaseException:
                api.TerminateJobObject(job, 124)
                proc.wait(timeout=10)
                raise
            reader.join(10)
            if reader.is_alive():
                api.TerminateJobObject(job, 124)
                reader.join(5)
                raise ValueError("CLI output stream did not close")
            return code
    finally:
        api.CloseHandle(job)


def read_reply(path):
    require(path.is_file() and path.stat().st_size > 0, "Missing structured report")
    reply = json.loads(path.read_bytes())
    require(isinstance(reply, dict) and reply.get("status") in ("completed", "blocked", "failed")
            and isinstance(reply.get("summary"), str) and reply["summary"].strip()
            and isinstance(reply.get("checks"), list) and isinstance(reply.get("issues"), list)
            and all(isinstance(v, str) and v.strip() for v in reply["checks"] + reply["issues"]),
            "Invalid structured report")
    return reply
