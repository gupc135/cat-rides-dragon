"""Filesystem checks for the Windows codex-worker. No model or shell calls here."""
import ctypes
import difflib
import hashlib
import os
import shutil
import stat
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from uuid import uuid4


def require(test, message):
    if not test:
        raise ValueError(message)


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def fingerprint(path):
    if not path.exists():
        return None
    info = path.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, f"Expected ordinary file: {path}")
    return {"size": info.st_size, "sha256": digest(path)}


def child(root, name, *, internal=False):
    """Accept canonical relative file names only. Check existing parent directories too."""
    require(isinstance(name, str) and name and "\\" not in name, "Use relative names with /")
    parts = name.split("/")
    for part in parts:
        require(part and part.rstrip(" .") == part and not os.path.isreserved(part),
                f"Invalid Windows component: {part!r}")
        if not internal:
            require(part.casefold() not in {".git", ".obsidian", ".codex-tasks", ".cat-rides-dragon-protected"},
                    f"Protected path: {name}")
    require(not PureWindowsPath(name).anchor, "Expected relative path")
    path = root.joinpath(*parts)
    require(path.resolve() == path and path.is_relative_to(root), f"Linked or external path: {name}")
    if path.exists() and path.is_file():
        require(path.stat().st_nlink == 1, f"Hard linked file: {name}")
    return path


def inventory(root, *, ignore=None, staged=False):
    """Hash every staged file. For the original tree use metadata plus protected hashes."""
    result = {}
    stack = [root]
    while stack:
        folder = stack.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                path = Path(entry.path)
                if path == ignore:
                    continue
                rel = path.relative_to(root).as_posix()
                info = entry.stat(follow_symlinks=False)
                linked = bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
                if linked or stat.S_ISLNK(info.st_mode):
                    require(not staged, f"Link in candidate: {rel}")
                    result[rel] = ("link", info.st_mtime_ns, info.st_size)
                elif stat.S_ISDIR(info.st_mode):
                    if staged:
                        result[rel + "/"] = "directory"
                    stack.append(path)
                elif staged:
                    result[rel] = fingerprint(path)
                else:
                    protected = entry.name.casefold() in {
                        "agents.md", "gemini.md", "codex.md", ".cat-rides-dragon-protected"
                    }
                    result[rel] = (info.st_size, info.st_mtime_ns, info.st_mode,
                                   digest(path) if protected else None)
    return result


def delta(left, right):
    return sorted(k for k in left.keys() | right.keys() if left.get(k) != right.get(k))


def stage_inputs(root, work, names, context):
    baseline = {}
    for name in names + context:
        source = child(root, name)
        target = child(work, name)
        baseline[name] = fingerprint(source)
        require(source.is_file() or name not in context, f"Missing Context file: {name}")
        target.parent.mkdir(parents=True, exist_ok=True)
        if baseline[name] is not None:
            shutil.copyfile(source, target)
            require(fingerprint(target) == baseline[name], f"Changed during copy: {name}")
    return baseline


def differences(root, work, changes):
    """Only generate a unified text diff when it is useful and bounded in size."""
    lines, manual = [], []
    for name in changes:
        src, dst = child(root, name), child(work, name)
        if max(dst.stat().st_size, src.stat().st_size if src.exists() else 0) > 2_000_000:
            manual.append(name)
            continue
        try:
            old = src.read_bytes().decode("utf8") if src.exists() else ""
            new = dst.read_bytes().decode("utf8")
        except UnicodeDecodeError:
            manual.append(name)
            continue
        if "\0" in old or "\0" in new or (not old and not new):
            manual.append(name)
            continue
        patch = difflib.unified_diff(old.splitlines(True), new.splitlines(True),
                                     "a/"+name if src.exists() else "/dev/null", "b/"+name)
        for line in patch:
            lines.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(lines), manual


@contextmanager
def exclusive(keys):
    """Nonblocking, process-owned Windows mutexes. Windows releases abandoned handles."""
    from ctypes import wintypes
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    create = api.CreateMutexW
    create.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    create.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.ReleaseMutex.argtypes = api.CloseHandle.argtypes = [wintypes.HANDLE]
    held = []
    try:
        for key in sorted({str(p).casefold() for p in keys}):
            handle = create(None, False, "Local\\CatRidesDragon-" + hashlib.sha256(key.encode()).hexdigest())
            if not handle:
                raise ctypes.WinError(ctypes.get_last_error())
            if api.WaitForSingleObject(handle, 0) not in (0, 128):
                api.CloseHandle(handle)
                raise ValueError(f"Worker already active: {key}")
            held.append(handle)
        yield
    finally:
        for handle in reversed(held):
            api.ReleaseMutex(handle)
            api.CloseHandle(handle)


def confirm_vault(root, task, attempt, changes, run):
    """No command-line consent flag, reusable token, stdin or environment override."""
    from ctypes import wintypes
    ui = ctypes.WinDLL("user32", use_last_error=True)
    ui.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    ui.OpenInputDesktop.restype = wintypes.HANDLE
    ui.CloseDesktop.argtypes = [wintypes.HANDLE]
    desktop = ui.OpenInputDesktop(0, False, 1)
    require(desktop, "Interactive desktop required. Vault files were not published.")
    ui.CloseDesktop(desktop)
    lines = [("修改 " if row["before"] else "新建 ") + name + "  " + row["after"]["sha256"][:12]
             for name, row in changes.items()]
    require(len(lines) <= 20 and sum(map(len, lines)) <= 1600,
            "Split vault edits into smaller batches so the complete list fits the consent dialog.")
    message = (f"仅本轮写入受保护项目？\n{root}\n任务 {task}  第 {attempt} 轮\n\n"
               + "\n".join(lines) + f"\n\n请核对上述文件与摘要，差异见\n{run}\\changes.patch"
               + "\n拒绝或关闭不会回写，返工须重新确认。")
    ui.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    # Yes/No, default No, warning icon, foreground.
    return ui.MessageBoxW(None, message, "猫骑龙 · 受保护项目一次性确认", 0x10134) == 6


def publish(root, work, changes, published):
    """Preflight the whole batch before touching originals. Replace one file at a time."""
    def check(name, pair):
        dst = child(root, name)
        require(fingerprint(dst) == pair["before"], f"Original changed: {name}")
        require(fingerprint(child(work, name)) == pair["after"], f"Candidate changed: {name}")
        return dst

    for name, pair in changes.items():
        check(name, pair)
    for name, pair in changes.items():
        dst = check(name, pair)
        dst.parent.mkdir(exist_ok=True, parents=True)
        tmp = dst.with_name(".codex-worker-" + uuid4().hex + ".tmp")
        with child(work, name).open("rb") as source, tmp.open("xb") as target:
            shutil.copyfileobj(source, target)
        require(fingerprint(tmp) == pair["after"], f"Copy verification failed: {tmp}")
        check(name, pair)
        if pair["before"] is None:
            tmp.rename(dst)  # Windows refuses to replace an existing file.
        else:
            tmp.replace(dst)
        published.append(name)
        require(fingerprint(dst) == pair["after"], f"Read-back failed: {name}")
