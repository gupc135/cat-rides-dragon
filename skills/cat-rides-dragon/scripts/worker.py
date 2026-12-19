"""Staged execution and verified publication for Antigravity's codex-worker."""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from uuid import UUID

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # the PowerShell launcher uses Python isolated mode
from guard import (child, confirm_vault, delta, differences, digest, exclusive,
                   fingerprint, inventory, publish, require, stage_inputs)
from events import Events, invoke, read_reply

TASKS = Path.home() / ".cat-rides-dragon" / "tasks"
SCHEMA = HERE.parent / "assets" / "reply.schema.json"
VERSION = 2


def protected_root(root):
    """Look for a protection marker on the project or any ancestor."""
    return any((p / ".obsidian").is_dir() or (p / ".cat-rides-dragon-protected").is_file()
               for p in (root, *root.parents))


def write_json(path, value):
    with path.open("x", encoding="utf8") as f:
        json.dump(value, f, indent=2, ensure_ascii=False)


def field(text, name, required):
    rows = re.findall(rf"^{name}:[ \t]*([^\n]*)$", text, re.M)
    if not required and not rows:
        return []
    require(len(rows) == 1, f"Expected one {name}: line")
    names = json.loads(rows[0])
    require(isinstance(names, list) and all(isinstance(n, str) for n in names),
            f"{name} must be a JSON array of relative file names")
    return names


def history(task, rework, identity):
    existing = sorted(p.name for p in task.glob("run-*"))
    if not rework:
        require(not existing, "Task already started. Preserve its evidence and choose a new ID.")
        return 1, None, None, None
    require(existing in (["run-1"], ["run-1", "run-2"]), "Missing run or two retries exhausted")
    thread = None
    previous = None
    for n, folder in enumerate(existing, 1):
        result = child(task, folder + "/result.json", internal=True)
        previous = json.loads(result.read_bytes())
        require(previous["attempt"] == n and previous["can_rework"] and
                all(previous[k] == v for k, v in identity.items()),
                "Task, scope or permissions changed, or previous run is not resumable")
        current = str(UUID(previous["thread_id"]))
        require(thread is None or current == thread, "Thread drift across runs")
        if n > 1:
            feedback = child(task, f"rework-{n-1}.md", internal=True)
            require(digest(feedback) == previous["feedback_sha256"], "Earlier feedback changed")
        thread = current
    feedback = child(task, f"rework-{len(existing)}.md", internal=True)
    require(feedback.read_text("utf-8-sig").strip(), "Empty rework instructions")
    return len(existing)+1, thread, feedback, previous["original_after"]


def command(cli, cwd, run, mode, thread):
    argv = [cli, "exec", "--cd", str(cwd), "--sandbox", mode,
            "--json", "--output-schema", str(SCHEMA), "--output-last-message", str(run / "reply.json")]
    if not thread:
        argv += ["--no-subagents"]  # fresh sessions only, retained by resume
    if mode == "workspace-write":
        argv += ["-c", "sandbox_workspace_write.writable_roots=[]"]
    if not any((p / ".git").exists() for p in [cwd, *cwd.parents]):
        argv += ["--skip-git-repo-check"]
    if thread:
        argv += ["resume", thread]
    return argv + ["-"]


def task_prompt(root, cwd, spec, feedback):
    return f"""你是本次任务的 Codex 执行者。原项目 {root} 只读。请读取原项目适用的 AGENTS.md 和全局规则。
当前执行目录 {cwd}。Files 非空时这里只是本轮的独立工作副本，已有文件按 Files 和 Context 复制。
所有修改只在本轮副本内按相对路径写入 Files 中的文件，绝不编辑原项目、其他轮次、交接记录、Context 或配置。
Files 为空则完全只读。外部参考材料只读。不得删除文件、改权限、提交、推送或调用其他代理。
保留原有修改，遵守适用的项目规则。缺少必要依赖或范围有误就报告 blocked。
运行任务约定的检查，验证的是本轮候选内容。Python 使用 -B，避免留下缓存、构建产物或其他清单外文件。
最终按给定 JSON 格式使用任务单的语言报告。status 仅在完成时填 completed，有阻塞填 blocked，失败填 failed。
summary 写实际成果，checks 逐条写实际命令或核对过程和结果，issues 列阻塞或未通过事项，成功时为空。
若工作副本干净且通过校验，外层才会回写。不要自行发布或声称已通过独立验收。

{spec}""" + ("\n本轮返工意见\n" + feedback if feedback else "")


def parse_report(run, result):
    reply = read_reply(child(run, "reply.json", internal=True))
    result.update(report_received=True, model_status=reply["status"])
    body = reply["summary"] + "\n\n## 执行者检查\n"
    body += "".join("- " + line + "\n" for line in reply["checks"])
    body += "\n## 未决项\n" + "".join("- " + line + "\n" for line in reply["issues"])
    with (run / "report.md").open("x", encoding="utf8") as report:
        report.write(body)
    return reply


def inspect_candidate(root, cwd, names, targets, baseline, files_before, events, run, result):
    unexpected = set()
    for raw in events.paths:
        path = (cwd / raw).resolve()
        if path not in targets:
            unexpected.add(raw)
    changes = {}
    if names:
        require(cwd.resolve() == cwd and cwd.is_dir(), "Candidate directory replaced or missing")
        files_after = inventory(cwd, staged=True)
        for rel in delta(files_before, files_after):
            if rel not in names or rel not in files_after:
                unexpected.add(rel)
            else:
                changes[rel] = dict(before=baseline[rel], after=files_after[rel])
        missing = [n for n in names if n not in files_after]
        if missing:
            result["errors"].append("Missing output: " + ", ".join(missing))
    result["extra_reported_paths"] = sorted(unexpected)
    result["changes"] = changes
    if unexpected:
        result["errors"].append("Unexpected path or deletion in candidate/events")
    patch, manual = differences(root, cwd, changes)
    with (run / "changes.patch").open("xb") as f:
        f.write(patch.encode("utf8"))
    result.update(patch_available=bool(patch), manual_review=manual)
    return changes


def run_attempt(args, root, task, identity, attempt, thread, feedback, last_hashes, vault):
    names, context = identity["files"], identity["context"]
    run = child(task, f"run-{attempt}", internal=True)
    run.mkdir(exist_ok=False)
    events = Events()
    result = dict(identity, attempt=attempt, state="failed", review="pending", can_rework=False,
                  thread_id=None, exit_code=None, report_received=False, errors=[],
                  extra_reported_paths=[], patch_available=False, published=[], vault_approved=False)
    spec_path = child(task, "spec.md", internal=True)
    result["feedback_sha256"] = digest(feedback) if feedback else None
    original = user_files = None

    def assert_inputs():
        require(digest(spec_path) == identity["spec_sha256"], "Task specification changed")
        if feedback:
            require(digest(feedback) == result["feedback_sha256"], "Rework instructions changed")

    def original_state():
        return {n: fingerprint(child(root, n)) for n in names + context}

    def assert_unchanged():
        assert_inputs()
        other = delta(original, inventory(root, ignore=run))
        result["original_drift"] = other
        require(not other and original_state() == user_files,
                "Original files changed during execution. Inspect original_drift.")

    try:
        cwd = run / "work" if names else root
        if names:
            cwd.mkdir()
        user_files = stage_inputs(root, cwd, names, context) if names else original_state()
        result["original_before"] = user_files
        require(last_hashes is None or user_files == last_hashes, "Files changed since the previous run")
        files_before = inventory(cwd, staged=True) if names else {}
        original = inventory(root, ignore=run)
        prompt = task_prompt(root, cwd, spec_path.read_text("utf-8-sig"),
                             feedback.read_text("utf-8-sig") if feedback else "")
        assert_inputs()
        (run / "input.md").write_bytes(prompt.encode("utf8"))
        argv = command(args.cli, cwd, run, identity["mode"], thread)
        result["exit_code"] = invoke(argv, cwd, run, events, args.timeout)
        result["thread_id"] = events.validate(thread)
        result["errors"].extend(events.errors)
        if result["exit_code"] != 0:
            result["errors"].append(f"CLI exit {result['exit_code']}")
        changes = inspect_candidate(root, cwd, names, {cwd / n for n in names},
                                    user_files, files_before, events, run, result)
        assert_unchanged()
        reply = parse_report(run, result)
        # A cleanly completed turn can be retried after a failed test. Never publish it.
        if (attempt < 3 and result["exit_code"] == 0 and reply["status"] != "blocked"
                and (reply["status"] == "failed" or any(code != 0 for code in events.commands))
                and all(e.startswith("Command exit code:") for e in result["errors"])):
            result.update(can_rework=True, original_after=user_files, state="needs_rework")
            raise ValueError("Verification failed. Rework starts from the unchanged originals.")
        require(not result["errors"], "Execution or scope checks failed")
        require(reply["status"] != "blocked", "Codex reported a blocker")
        require(reply["status"] == "completed" and not reply["issues"] and reply["checks"],
                "Incomplete verification or unresolved issues")
        require(not names or changes, "Write requested but no file changed")
        if changes:
            require(vault == protected_root(root) and (vault or not any(
                protected_root((root / n).parent) for n in changes)), "Protection changed. Start a new task.")
        if vault and changes:
            write_json(run / "proposal.json", changes)
            result["vault_approved"] = confirm_vault(root, args.task, attempt, changes, run)
            require(result["vault_approved"], "One-time approval declined. No publication.")
        if changes:
            assert_unchanged()
            publish(root, cwd, changes, result["published"])
        result["original_after"] = original_state()
        expected = dict(user_files)
        expected.update({name: pair["after"] for name, pair in changes.items()})
        require(result["original_after"] == expected, "Unexpected content after publication")
        result["state"] = "awaiting_review"
        result["can_rework"] = attempt < 3
    except subprocess.TimeoutExpired:
        result["state"] = "timed_out"
        result["errors"].append(f"CLI exceeded {args.timeout}s; inspect logs before retrying")
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        result["errors"].append(str(exc))
    finally:
        if result["state"] != "awaiting_review":
            result["review"] = "not_ready"
            if result["published"]:
                result["state"] = "publication_incomplete"
            if original is not None and "original_drift" not in result:
                try:
                    result["original_drift"] = delta(original, inventory(root, ignore=run))
                except OSError as exc:
                    result["errors"].append(f"Audit incomplete: {exc}")
        result.update(events=events.items, command_exits=events.commands)
        write_json(run / "result.json", result)
        print(f"Evidence: {run}\nState: {result['state']}")
    if result["errors"]:
        print("\n".join(result["errors"]), file=sys.stderr)
        return 1
    print("Independent review required. See report.md, actual files and result.json.")
    return 0


def check_review(task, root, identity):
    """Record the independent review separately. Never infer approval from CLI exit 0."""
    folders = sorted(p.name for p in task.glob("run-*"))
    require(folders and folders == [f"run-{i+1}" for i in range(len(folders))],
            "No run or incomplete history")
    run = child(task, folders[-1], internal=True)
    result_path = child(run, "result.json", internal=True)
    result = json.loads(result_path.read_bytes())
    require(result["state"] == "awaiting_review" and result["attempt"] == len(folders)
            and not result["errors"] and all(result[k] == v for k, v in identity.items()),
            "Latest run is not reviewable")
    require(set(result["original_after"]) == set(identity["files"] + identity["context"]),
            "Incomplete hash record")
    if len(folders) > 1:
        feedback = child(task, f"rework-{len(folders)-1}.md", internal=True)
        require(digest(feedback) == result["feedback_sha256"], "Rework instructions changed")
    for name, expected in result["original_after"].items():
        require(fingerprint(child(root, name)) == expected, f"Changed since publication: {name}")
    review = child(run, "review.md", internal=True)
    text = review.read_text("utf-8-sig")
    def value(key):
        rows = re.findall(rf"^{key}:[ \t]*([^\n]+)$", text, re.M)
        require(len(rows) == 1 and rows[0].strip(), f"Expected review line: {key}")
        return rows[0].strip()
    require(value("Verdict") == "pass" and value("Thread") == result["thread_id"],
            "Independent review not passed or wrong thread")
    for key in ("Check", "Edge", "Scope"):
        value(key)
    if result["manual_review"]:
        value("Manual")
    receipt = dict(state="review_recorded", attempt=len(folders), thread_id=result["thread_id"],
                   result_sha256=digest(result_path), review_sha256=digest(review))
    dest = child(run, "acceptance.json", internal=True)
    if dest.exists():
        require(json.loads(dest.read_bytes()) == receipt, "Review changed after acceptance")
    else:
        write_json(dest, receipt)
    print(f"Independent review recorded: {dest}")
    return 0


def dispatch(args):
    require(sys.platform == "win32" and sys.version_info >= (3, 13), "Windows and Python 3.13+ required")
    root = Path(args.root).resolve(strict=True)
    require(root.is_dir() and root.parent != root, "Select a project directory")
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", args.task), "Invalid task ID")
    require(1 <= args.timeout <= 86400, "Timeout must be between 1 and 86400 seconds")
    vault = protected_root(root)
    require(not root.is_relative_to(TASKS) and not TASKS.is_relative_to(root),
            "Choose a project separate from the protected task store")
    require(not {".git", ".obsidian", ".codex-tasks"}.intersection(p.casefold() for p in root.parts),
            "Protected directory")
    parent = TASKS if vault else root / ".codex-tasks"
    require(parent.resolve() == parent, "Linked task directory")
    task = child(parent, args.task, internal=True)
    spec = child(task, "spec.md", internal=True)
    spec_hash = digest(spec)
    text = spec.read_text("utf-8-sig")
    names, context = field(text, "Files", True), field(text, "Context", False)
    if args.check_review:
        require(not args.write and not args.rework, "CheckReview is a separate action")
    else:
        require(bool(names) == args.write, "Read-only requires Files: [] and edits require -Write")
    require(names or not context, "Context is only used for staged edits")
    inputs = [child(root, n) for n in names + context]
    require(vault or not any(protected_root(path.parent) for path in inputs),
            "Select the protected project as Root instead of a parent directory")
    require(len(set(inputs)) == len(inputs), "Duplicate Files/Context entry")
    require(all(not p.is_dir() for p in inputs), "List individual files, not directories")
    identity = dict(version=VERSION, root=str(root), mode="workspace-write" if names else "read-only",
                    task=args.task, files=names, context=context, spec_sha256=spec_hash, protected=vault)
    with exclusive([root, task, *inputs]):
        require(digest(spec) == spec_hash, "Specification changed during preparation")
        if args.check_review:
            return check_review(task, root, identity)
        prior = history(task, args.rework, identity)
        return run_attempt(args, root, task, identity, *prior, vault)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    for flag in ["cli", "root", "task"]:
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--rework", action="store_true")
    parser.add_argument("--check-review", action="store_true")
    try:
        sys.exit(dispatch(parser.parse_args()))
    except (ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
        sys.exit(f"Worker stopped: {exc}")
