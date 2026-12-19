# 猫骑龙 · Cat Rides Dragon

让 Gemini 在 Antigravity 中澄清需求、写任务单、独立验收，让本机 Codex CLI 执行一项范围明确的工作。

A Windows skill for Antigravity. Gemini plans and independently checks the result. Codex CLI edits a staged copy of selected files. A local Python worker checks the changes before copying them back.

```mermaid
flowchart LR
  A[Gemini 写任务单] --> B[Codex 修改副本]
  B --> C{本地检查}
  C -->|通过| D[回写指定文件]
  C -->|失败| E[保留证据并停止]
  D --> F{独立复测}
  F -->|通过| G[记录验收]
  F -->|可返工| B
```

写入任务的**回写发生在独立验收之前**。普通项目通过本地检查后自动回写。想先看建议时，用只读任务。想逐轮批准回写时，先设置[项目保护](#项目保护)。

## 安装

需要 Windows、Windows PowerShell 5.1、PATH 中的 Python 3.13+ 和已登录的 Codex CLI。使用 Antigravity 的技能功能时还需要启用 Gemini。Python 端只用标准库，运行项目无需 Git。

1. 从 GitHub 的 **Code → Download ZIP** 下载并解压，或克隆仓库。检查来源和脚本后，在包含 `install.ps1` 的目录打开 PowerShell。
2. 检查环境并安装。启动器优先使用 PATH 中的 `codex.exe`，也会尝试从 Windows 的 Codex 应用包定位它。只有 `codex.cmd` 时请先配置原生可执行文件。

```powershell
python.exe --version
Get-Command codex.exe -ErrorAction SilentlyContinue
powershell.exe -NoProfile -File .\install.ps1 -Check
powershell.exe -NoProfile -File .\install.ps1
```

3. 默认安装到 `%USERPROFILE%\.gemini\config\skills\cat-rides-dragon`。技能目录不同的环境用 `-SkillsDir` 指定父目录。打开新对话，确认能找到 `cat-rides-dragon`。已有安装时脚本会停止，核对修改后可加 `-Update` 更新。校验清单能发现文件混用或损坏，不能证明来源可信。

如 PowerShell 阻止运行下载的脚本，先核对文件并遵守本机执行策略。无需把账号信息、令牌或密钥写进仓库。

## 第一个任务

建议在一个不含敏感信息的空项目里试用。可直接发给 Gemini 以下指令。

> 使用猫骑龙，把下面的任务交给本机 Codex。仅允许新建 clamp.py，定义 clamp(x, low, high)，将数字限制在闭区间，low > high 时抛 ValueError。请在回写后独立验证区间内、区间外和非法上下界，给出验收记录。不要提交或推送。

### 手动运行同一个例子

在普通项目根目录新建 UTF-8 文件 `.codex-tasks/demo-01/spec.md`，内容如下。重复试验请换新 ID。

```markdown
# 区间截断
Files: ["clamp.py"]

创建纯 Python 函数 clamp(x, low, high)，将数字限制在闭区间。
low > high 时抛 ValueError。只允许修改副本中的 clamp.py。
用 python -B 验证 clamp(8, 0, 5) 等于 5，报告实际结果。
```

在该项目根目录运行以下命令。默认超时为 1800 秒，使用 `-TimeoutSeconds` 调整。

```powershell
$runner = Join-Path $env:USERPROFILE '.gemini\config\skills\cat-rides-dragon\scripts\run-codex.ps1'
powershell.exe -NoProfile -File $runner -Root "$PWD" -Task demo-01 -Write
```

- `Files` 和可选的 `Context` 各占一行，使用 JSON 数组、正斜杠和项目相对路径。`Context` 只放测试或必要依赖，参见[任务单模板](skills/cat-rides-dragon/assets/task-template.md)。
- **只读检查**使用 `Files: []`，省略 `Context` 和 `-Write`。Codex 在原项目以只读模式运行，调度器仍会保存本轮证据。
- **写入任务**仅复制清单中的文件到 `run-N/work`。执行者报告、命令退出状态、副本变化和原件变化都要检查。请勿在运行期间并行编辑项目。

### 独立验收与返工

在任务目录的最新 `run-N` 中核对 `result.json`、`report.md`、`changes.patch` 和实际文件。只有 `awaiting_review` 可以进入验收。在原项目复测，例如运行下列命令。

```powershell
python -B -c "from clamp import clamp; assert [clamp(x, 0, 5) for x in (-2, 3, 8)] == [0, 3, 5]; assert clamp(8, 2, 2) == 2"
python -B -c "import unittest; from clamp import clamp; unittest.TestCase().assertRaises(ValueError, clamp, 1, 5, 0)"
```

由验收者根据真实结果在最新 `run-N/review.md` 填写[验收字段](skills/cat-rides-dragon/SKILL.md#独立复测)，包括线程 ID、复测、边界、范围，以及需要时的大文件或二进制人工检查。然后运行下列命令。

```powershell
powershell.exe -NoProfile -File $runner -Root "$PWD" -Task demo-01 -CheckReview
```

检查通过会生成 `acceptance.json`，状态为 `review_recorded`。脚本核对记录格式、线程和文件指纹，复测结论仍由验收者负责。

复测失败时，仅在 `can_rework` 为真时将复现步骤写进任务目录的 `rework-1.md` 或 `rework-2.md`。原执行命令加 `-Rework`，沿用同一线程，最多两轮。不要改动原任务单或已用反馈。超时、审批拒绝或 `publication_incomplete` 时先核对日志、`published` 和实际文件。多文件回写逐个进行，无法保证整批回滚。

## 项目保护

根目录或任一上级含 `.obsidian` 目录或 `.cat-rides-dragon-protected` 标记文件时，任务目录改为 `%USERPROFILE%\.cat-rides-dragon\tasks\<ID>`，每轮回写前需要用户在 Windows 上确认。请选择受保护的项目本身作为根目录，使用独立的任务 ID。

## 隐私与使用限制

- 调度器在本机运行。Gemini 和 Codex 可能向各自服务发送提示、项目路径、规则、文件内容和命令输出，并消耗对应账户的配额。仅处理有权分享的项目和材料。
- 文件清单限制副本和回写范围，无法限制模型的全部读取范围。请在可信、已备份的项目中使用。原项目规则、命令及 CLI 的沙箱配置都会影响执行。
- 任务目录可能保留原文、副本、补丁、线程标识和日志。请在目标项目中单独忽略 `.codex-tasks/`，分享问题时仅提供脱敏的最小复现。
- 建议先在小项目验证。目录扫描成本随项目规模增长，后台构建、同步工具或编辑器也可能触发原件变动检查。

## 离线测试

在本仓库根目录运行。测试使用模拟 CLI，不需要模型账号。覆盖正常回写、越界变更拦截、返工、审批、并发、超时和验收记录。实际调用还取决于本机 CLI 对 `codex exec`、`--no-subagents`、结构化输出与 `resume` 的支持。

```powershell
python.exe -B -I -X utf8 .\tests\test_worker.py
```

## License

[MIT](LICENSE)
