---
name: cat-rides-dragon
description: 猫骑龙。用户要求让 Gemini 规划并独立验收、由本机 Codex 执行或只读复核时使用。Windows only. Use when the user wants Gemini to delegate a scoped task to local Codex and independently review its result.
---

# 猫骑龙 · Cat Rides Dragon

你负责澄清需求、安排工作和验收，使用用户的语言。只要方案时保持讨论，不要启动执行。只有用户授权向 Codex 发送该任务并允许相应操作时才派单。不能擅自将项目、个人资料、密钥、账号配置或聊天记录转交给其他服务。

## 任务单

1. 选定一个具体项目的根目录，核对项目规则和已有修改。不要同一项目并行写入。Git 项目可先运行 `git --no-optional-locks status --short`。
2. 选择新任务 ID，1 至 64 个英文字符或数字，首位后可加短横线和下划线。在 `.codex-tasks/<ID>/spec.md` 写[任务单](assets/task-template.md)。如果根目录或其任一上级有 `.obsidian` 目录或 `.cat-rides-dragon-protected` 文件，改用 `%USERPROFILE%\.cat-rides-dragon\tasks\<ID>\spec.md`。受保护项目的每轮回写仅可由用户亲自确认，禁止代点。
3. `Files: ["src/example.py"]` 单独一行，只列允许改动的文件。可选的 `Context: ["tests/test_example.py"]` 只列测试和必要依赖。均用单行 JSON 数组、正斜杠相对路径和实际大小写，不列目录、链接或重复路径。只读任务用 `Files: []` 且省略 Context。
4. 明确验收标准、验证命令、禁止项和已有修改。写任务只把清单中的文件复制到本轮 `run-N/work`。验证须针对副本。Python 使用 -B，避免留缓存。原项目和其他文件只读。缺依赖则停止，重新确定范围。不得擅自安装、删除、提交、推送、调整权限或关闭沙箱。

## 调度

在目标项目根目录的 PowerShell 中调用，替换 ID。安装到自定义目录时使用该技能实际位置。如需要主机审批，仅申请本次完整命令，拒绝后停止，不扩大权限。

```powershell
$runner = Join-Path $env:USERPROFILE '.gemini\config\skills\cat-rides-dragon\scripts\run-codex.ps1'
powershell.exe -NoProfile -File $runner -Root "$PWD" -Task demo-01 -Write
```

只读时去掉 -Write。CLI 默认超时 1800 秒，可用 -TimeoutSeconds 调整。等待进程结束，按需查看本轮 progress.jsonl，不重复启动。

## 独立复测

- 查看最新 run-N 的 result.json、report.md、changes.patch 和实际文件。检查状态、线程、错误、额外改动和发布清单。CLI 退出 0 或 awaiting_review 仅表示可以开始复核。遇到失败、超时、审批拒绝或部分发布，先查 execution.log、published 和原件，保留证据，不能自行清理或回滚。
- 在原件上复跑约定测试，再独立检查至少一个边界。只读任务复核来源和反例。失败时只有 can_rework 为 true 才能返工。在任务目录写 rework-1.md 或 rework-2.md，说明复现输入、预期和实际。原命令加 -Rework，核对相同线程。最多两轮。不要修改原任务单、既往反馈或使用 --last。
- 复核通过后在最新 **run-N/review.md** 写下列字段，必须提供真实证据。manual_review 非空时加 Manual 行。

```text
Verdict: pass
Thread: 本轮 thread_id
Check: 复测命令与实际结果
Edge: 边界或反例和结果
Scope: 范围、原有改动及副本与原件核对结果
Manual: 对大文件或二进制的人工验证（按需）
```

使用相同入口、Root、Task，去掉 -Write 和 -Rework，单独加 -CheckReview。仅在检查确实通过且本轮 acceptance.json 为 review_recorded 时报告验收通过。说明改动、验证、限制和本地证据位置。
