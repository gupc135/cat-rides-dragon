"""Regression checks for the Windows worker. Only synthetic files and CLI data."""
import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

BASE = Path(__file__).resolve().parents[1]
LIB = BASE / "skills/cat-rides-dragon/scripts"
sys.path.insert(0, str(LIB))
import worker
import guard
from events import Events, invoke

SESSION = Path(tempfile.mkdtemp(prefix="cat-rides-dragon-tests-"))


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.root = SESSION / self._testMethodName
        self.task = self.root / ".codex-tasks/demo"
        self.task.mkdir(parents=True)
        self.args = SimpleNamespace(root=str(self.root), task="demo", write=True, rework=False,
                                    timeout=5, cli="mock", check_review=False)
        self.original = self.root / "中文.txt"
        self.original.write_bytes(b"original")
        self.spec = self.task / "spec.md"
        self.spec.write_text('Files: ["中文.txt"]\n修复\n', encoding="utf8")
        self.thread = str(uuid4())
        self.changed = {"中文.txt": b"candidate"}
        self.status = "completed"
        self.checks = ["checked"]
        self.hook = None
        self.rows = None
        self.code = 0

    def fake(self, argv, cwd, run, events, timeout):
        self.assertIn("--sandbox", argv)
        if self.args.rework:
            self.assertEqual(argv[-3:], ["resume", self.thread, "-"])
            self.assertNotIn("--no-subagents", argv)
        else:
            self.assertIn("--no-subagents", argv)
        if self.args.write:
            self.assertNotEqual(cwd, self.root)
            for name, data in self.changed.items():
                (cwd / name).write_bytes(data)
        else:
            self.assertEqual(cwd, self.root)
            self.assertIn("read-only", argv)
        if self.hook:
            self.hook(cwd)
        rows = self.rows if self.rows is not None else [
            {"type":"thread.started", "thread_id":self.thread},
            {"type":"turn.started"}, {"type":"turn.completed"}]
        for row in rows:
            events.accept(json.dumps(row))
        if self.status:
            worker.write_json(run/"reply.json", dict(status=self.status, summary="report",
                                                     checks=self.checks, issues=[]))
        return self.code

    def dispatch(self, code, attempt=1):
        with patch.object(worker, "invoke", self.fake), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(worker.dispatch(self.args), code)
        return json.loads((self.task / f"run-{attempt}/result.json").read_bytes())

    def failure(self):
        result = self.dispatch(1)
        self.assertTrue(result["errors"])
        self.assertFalse(result["published"])
        self.assertEqual(self.original.read_bytes(), b"original")
        self.assertNotEqual(result["state"], "awaiting_review")
        return result

    def test_basic(self):
        result = self.dispatch(0)
        self.assertEqual(result["state"], "awaiting_review")
        self.assertEqual(result["published"], ["中文.txt"])
        self.assertTrue(result["patch_available"])
        self.assertEqual(self.original.read_bytes(), b"candidate")
        with self.assertRaises(ValueError):
            self.dispatch(0)

    def test_readonly(self):
        self.spec.write_text("Files: []")
        self.args.write = False
        self.assertEqual(self.dispatch(0)["published"], [])

    def test_failed_event(self):
        self.rows = [{"type":"thread.started","thread_id":self.thread},{"type":"turn.started"},
                     {"type":"turn.failed","error":"stopped"},{"type":"turn.completed"}]
        self.failure()

    def test_unknown_stream(self):
        self.rows = []
        self.failure()

    def test_command_error(self):
        self.rows = [{"type":"thread.started","thread_id":self.thread},{"type":"turn.started"},
                     {"type":"item.completed","item":{"type":"command_execution","exit_code":1}},
                     {"type":"turn.completed"}]
        self.assertTrue(self.failure()["can_rework"])

    def test_failed_check_can_resume(self):
        self.status = "failed"
        self.assertEqual(self.failure()["state"], "needs_rework")
        self.status = "completed"
        self.args.rework = True
        (self.task/"rework-1.md").write_text("fix")
        self.assertEqual(self.dispatch(0, 2)["published"], ["中文.txt"])

    def test_missing_end(self):
        self.rows = [{"type":"thread.started","thread_id":self.thread},{"type":"turn.started"}]
        self.failure()

    def test_missing_reply(self):
        self.status = None
        self.failure()

    def test_incomplete_checks(self):
        self.checks = []
        self.failure()

    def test_blocked(self):
        self.status = "blocked"
        self.failure()

    def test_bad_exit(self):
        self.code = 3
        self.failure()

    def test_no_change(self):
        self.changed = {}
        self.failure()

    def test_off_list(self):
        self.changed["extra.txt"] = b"unreported"
        self.assertIn("extra.txt", self.failure()["extra_reported_paths"])
        self.assertFalse((self.root/"extra.txt").exists())

    def test_context(self):
        self.spec.write_text('Files: ["中文.txt"]\nContext: ["test.py"]', encoding="utf8")
        (self.root/"test.py").write_bytes(b"keep")
        self.changed["test.py"] = b"edited"
        self.failure()
        self.assertEqual((self.root/"test.py").read_bytes(),b"keep")

    def test_original_changed(self):
        self.hook = lambda cwd: self.original.write_bytes(b"user")
        self.assertIn("中文.txt", self.dispatch(1)["original_drift"])
        self.assertEqual(self.original.read_bytes(), b"user")

    def test_other_changed(self):
        self.hook = lambda cwd: (self.root/"other.py").write_bytes(b"user")
        self.assertIn("other.py", self.failure()["original_drift"])

    def test_spec_changed(self):
        self.hook = lambda cwd: self.spec.write_text("Files: []")
        self.failure()

    def test_large_and_binary(self):
        self.spec.write_text('Files: ["中文.txt","large.txt"]', encoding="utf8")
        self.changed = {"中文.txt":b"\x00\xff", "large.txt":b"x"*2_000_001}
        res = self.dispatch(0)
        self.assertFalse(res["patch_available"])
        self.assertEqual(set(res["manual_review"]), set(self.changed))
        for name in self.changed:
            self.assertEqual(res["changes"][name]["after"], guard.fingerprint(self.root/name))

    def prepare_retry(self):
        self.dispatch(0)
        self.args.rework = True
        self.changed = {"中文.txt":b"next"}
        (self.task/"rework-1.md").write_text("retry")

    def test_thread_drift(self):
        self.prepare_retry()
        self.rows = [{"type":"thread.started","thread_id":str(uuid4())},
                     {"type":"turn.started"},{"type":"turn.completed"}]
        self.assertFalse(self.dispatch(1,2)["can_rework"])
        self.assertEqual(self.original.read_bytes(), b"candidate")

    def test_spec_drift(self):
        self.prepare_retry()
        with self.spec.open("a",encoding="utf8") as f:
            f.write("different")
        with self.assertRaises(ValueError):
            self.dispatch(0)

    def test_two_retries(self):
        self.prepare_retry()
        self.assertTrue(self.dispatch(0,2)["can_rework"])
        (self.task/"rework-2.md").write_text("more")
        self.changed = {"中文.txt":b"third"}
        self.assertFalse(self.dispatch(0,3)["can_rework"])
        with self.assertRaises(ValueError):
            self.dispatch(0)

    def test_rework_original_drift(self):
        self.prepare_retry()
        self.original.write_bytes(b"user")
        self.assertEqual(self.dispatch(1,2)["published"], [])
        self.assertEqual(self.original.read_bytes(), b"user")

    def test_path_rules(self):
        for name in ("..", "Z:" + "/outside", ".git/x", ".obsidian/x", "dir/nul.txt",
                     "dir/.codex-tasks/spec.md", "sub/../file", "x:y", "dir/X."):
            with self.subTest(path=name), self.assertRaises(ValueError):
                guard.child(self.root,name)

    def test_vault_detection(self):
        (self.root/".obsidian").mkdir()
        self.assertTrue(worker.protected_root(self.root))
        self.assertTrue(worker.protected_root(self.root/"notes"))

    def test_protected_descendant(self):
        (self.root/"docs").mkdir()
        (self.root/"docs/.cat-rides-dragon-protected").touch()
        self.spec.write_text('Files: ["docs/page.md"]', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "protected project"):
            self.dispatch(0)

    def test_marker_is_protected(self):
        with self.assertRaises(ValueError):
            guard.child(self.root, ".cat-rides-dragon-protected")

    def use_protected_project(self):
        (self.root/".obsidian").mkdir()
        self.task = SESSION / "protected-tasks" / self.root.name / "demo"
        self.task.mkdir(parents=True)
        (self.task / "spec.md").write_bytes(self.spec.read_bytes())
        self.spec = self.task / "spec.md"

    def test_confirmation_decline(self):
        self.use_protected_project()
        with patch.object(worker,"TASKS",self.task.parent), \
                patch.object(worker,"confirm_vault",return_value=False) as confirm:
            self.assertFalse(self.failure()["vault_approved"])
            confirm.assert_called_once()

    def test_confirmation_each_time(self):
        self.use_protected_project()
        with patch.object(worker,"TASKS",self.task.parent), \
                patch.object(worker,"confirm_vault",side_effect=[True,False]) as confirm:
            self.prepare_retry()
            self.assertFalse(self.dispatch(1,2)["vault_approved"])
            self.assertEqual(self.original.read_bytes(), b"candidate")
            self.assertEqual(confirm.call_count,2)

    def test_changed_after_confirmation(self):
        def approve(root, task, attempt, changes, run):
            (run/"work/中文.txt").write_bytes(b"unexpected")
            return True
        self.use_protected_project()
        with patch.object(worker,"TASKS",self.task.parent), \
                patch.object(worker,"confirm_vault",side_effect=approve):
            self.failure()

    def test_job_timeout(self):
        (self.task/"input.md").write_bytes(b"")
        with self.assertRaises(subprocess.TimeoutExpired):
            invoke([sys.executable,"-I","-c","import time; time.sleep(8)"],
                   self.root,self.task,Events(),1)

    def test_real_concurrency(self):
        script = "import sys;sys.path.insert(0,sys.argv[1]);import guard\nwith guard.exclusive([sys.argv[2]]): print('busy check failed')"
        with guard.exclusive([self.original]):
            proc = subprocess.run([sys.executable,"-B","-I","-c",script,str(LIB),str(self.original)],
                                  capture_output=True,timeout=10)
            self.assertNotEqual(proc.returncode,0)
            self.assertIn(b"already active",proc.stderr)

    def test_event_reader(self):
        events = Events()
        events.consume(io.BytesIO(b"invalid\n"),io.StringIO())
        self.assertTrue(events.errors)

    def test_manual_review(self):
        result = self.dispatch(0)
        self.args.check_review = True
        self.args.write = False
        review = self.task/"run-1/review.md"
        review.write_text("Verdict: pass", encoding="utf8")
        with self.assertRaises(ValueError):
            worker.dispatch(self.args)
        text = ("Verdict: pass\nThread: " + result["thread_id"] +
                "\nCheck: reran tests, OK\nEdge: empty input OK\nScope: one file checked\n")
        review.write_text(text,encoding="utf8")
        with redirect_stdout(io.StringIO()):
            self.assertEqual(worker.dispatch(self.args),0)
        self.original.write_bytes(b"user")
        with self.assertRaises(ValueError):
            worker.dispatch(self.args)


if __name__ == "__main__":
    unittest.main()
