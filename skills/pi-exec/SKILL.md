---
name: pi-exec
description: >-
  用户调用 `/pi-exec`（支持 `/pi-exec`、`/pi-exec <model> [effort]`、`/pi-exec <计划内容>`
  及 `/pi-exec <model> [effort] <计划内容>` 等组合用法）或明确要求按 Antigravity 决策监督 + Pi CLI
  全权执行工作流落盘派发与验收任务时使用。普通咨询或仅制定计划时不触发。
---

# Pi Exec 工作流（Antigravity 管理决策 + Pi CLI 全权执行）

本技能内置于 `agy-pi-flow`（**Agy Pi Flow**）插件，定义 Antigravity 与本机 Pi CLI（`pi`）协同完成开发、排错与测试任务的严格闭环工作流，并联动侧边栏 **Agy Pi Flow 任务看板** 实现零 LLM Token 实时追踪。

- 执行脚本：[scripts/pi_exec.py](scripts/pi_exec.py)（安装后全局命令为 `pi-exec`，或通过 `python3 "$HOME/.gemini/config/plugins/agy-pi-flow/skills/pi-exec/scripts/pi_exec.py"` 调用）
- 简报模板：[references/brief-template.md](references/brief-template.md)

## 一、核心原则

### 1. 严格职责边界
- **Antigravity 只负责**：关键决策、解析任务与参数、编写落盘简报、异步派发任务、拉起侧边栏监控、审查结果证据、决策返工与最终验收汇报。
- **Pi CLI 负责全部具体工作**：代码库分析、方案落地、文件修改、命令执行、测试运行、问题排查与返工修复。
- **严禁 Antigravity 亲自改代码或接手排错**：即使 Pi 执行失败、测试报错或未达验收标准，也必须基于失败证据（`.last.md`、紧凑 JSON 摘要中的 `diff_stat` / `files_changed` / `head_changed`）调整下一轮简报，继续通过 `resume` 指导 Pi 返工，直至验收通过或遇到真实阻塞。

### 2. 严格锁定模型与目录
- **默认锁定**：模型优先级为单次显式参数 → `PI_EXEC_DEFAULT_MODEL` → 当前仓库覆盖 → 插件全局默认 → Pi `settings.json` 的 `defaultProvider/defaultModel` → 目录首个 thinking 模型（否则首项）。强度优先级为显式参数 → `PI_EXEC_DEFAULT_EFFORT` → 生效配置层 effort → `low`；非 thinking 模型默认 `off`。保存的仓库/全局模型失效时返回退出码 `2`、`stale_config: true`，须通过看板设置或 `config set/reset` 修正，不得静默换模型。插件配置独立保存于 `${XDG_CONFIG_HOME:-~/.config}/agy-pi-flow/config.json`（`AGY_PI_FLOW_CONFIG` 可覆盖），不得修改 Pi 原生配置或读取/输出凭据。
- **支持 4 种调用形式**：
  1. `/pi-exec`：使用默认模型 + 默认强度，执行当前对话中最新已确认且尚未完成的计划。
  2. `/pi-exec <model> [effort]`（或仅 `/pi-exec <effort>`）：覆盖本次模型/思考强度，执行当前对话中最新已确认且尚未完成的计划。
  3. `/pi-exec <计划内容>`：使用默认模型 + 默认强度，直接执行本次内联计划/任务。
  4. `/pi-exec <model> [effort] <计划内容>`（或 `/pi-exec <effort> <计划内容>`）：使用指定模型/思考强度直接执行本次内联计划/任务。
- **参数语法支持**：
  - `provider/model`（如 `openai/gpt-5`、`anthropic/claude-sonnet-4`）
  - Pi 原生冒号简写 `model:effort` / `provider/model:effort`（如 `claude-sonnet-4:high`、`gpt-5:极高`）
  - 模糊模型名（忽略大小写、连字符与空格）
  - Pi 全部 7 档思考强度与中文别名：`off`（`关闭`）、`minimal`（`极低`）、`low`（`轻度`）、`medium`（`中度`）、`high`（`高度`）、`xhigh`（`极高`）、`max`（`最大`）。
- **执行前校验 & 执行后核验**：
  - 派发前必须通过 `pi_exec.py parse`（内置 5 分钟模型缓存，随 `~/.pi/agent/` 下 `models.json` / `auth.json` / `settings.json` 任一变更自动失效；`models --refresh` 强制刷新）确认模型与思考强度有效；未知模型或非法强度直接返回退出码 `2`，须向用户展示可用模型列表，不得擅自替换。
  - 执行后必须确认返回摘要中 `model_confirmed: true`。
  - **配额/限流拦截（退出码 `4` / `status: "fallback"`）**：立即停止，向用户汇报限流/配额阻塞与报错详情，**严禁擅自更换模型或降级**。
  - **模型/强度漂移拦截（退出码 `5` / `status: "model_mismatch"`）**：立即停止，向用户汇报期望值与实际生效值（或无 assistant 回合异常），**严禁继续盲目派发或擅自换模型**。
- **目录与按任务隔离的会话锁定**：
  - 所有任务简报与编排产物落盘在 `<repo>/.ai/` 下；脚本首次创建 `.ai/` 时自动写入 `<repo>/.ai/.gitignore`（`*`），在不触碰仓库根 `.gitignore` 的前提下杜绝日志污染 `git status`。
  - 会话按 `slug` 隔离保存在 `<repo>/.ai/sessions/<slug>.json`，实时状态与日志分别保存在 `<repo>/.ai/live/<slug>.json` / `<slug>.log`；同时更新旧会话指针、实时文件兼容镜像和 `~/.cache/pi-exec/last_run.json`。多会话活跃任务统一登记在带文件锁的 `~/.cache/pi-exec/runs.json`。

### 3. 实时进度可见性、侧边栏任务看板、双超时与熔断
- **实时可见进度流与侧边栏任务看板**：
  - `start`/`resume` 默认将单行精简进度实时 `flush` 到 `stderr`、`<brief_stem>.progress.log`、`<repo>/.ai/live/<slug>.log`，并原子更新 `<repo>/.ai/live/<slug>.json`；旧 `pi_exec_live.log` / `pi_exec_live_state.json` 继续作为兼容镜像，同时保持 `stdout` 为纯净紧凑 JSON。
  - 派发 `start`/`resume` 后调用一次本插件提供的 `open_pi_board(repo="<repo>", slug="<slug>")`（server 名 `agy-pi-flow_board`），自动在右侧边栏打开或刷新 **Agy Pi Flow** 任务看板（前端通过 App-Only 工具零 LLM Token 增量轮询进度）；用户也可随时从侧边栏 `+` 菜单或左侧导航栏打开。
  - 终端场景也可直接运行 `pi-exec tail -f`（免传 `--repo`，跨仓库自动跟进）实时查看。
- **双超时 + 预算熔断**：
  - `--timeout`（总硬超时，默认 `900` 秒）+ `--idle-timeout`（无活动卡死超时，默认 `180` 秒，`0` 关闭）。
  - `--max-turns`（默认 `40` 轮，`0` 关闭）+ `--max-cost`（美元成本上限，默认 `0` 不限）：在 Pi 试图继续工具循环超限时触发熔断（退出码 `6` / `status: "budget_exceeded"`），保留会话交由 Antigravity 复盘调整简报。
- **异步派发与中途心跳播报**：
  - 派发 `start`/`resume` 时使用异步执行：`WaitMsBeforeAsync: 1000`，`NotificationTimeoutSeconds: 120`~`180`。
  - 发出（并调用 `open_pi_board`）后立即停止调用工具等待通知，**严禁高频轮询**。
  - 若任务在 `NotificationTimeoutSeconds` 到达时仍在运行并触发系统提醒，Antigravity 可调用一次轻量的 `pi-exec tail --repo "<repo>" -n 8` 向用户简短播报进度后继续等待完成通知。
- **会话复用**：同一计划的后续阶段、追问补充与返工修复，必须调用 `resume`（底层 `pi --session <session_id>`）复用同一 Pi 会话并强制锁定原 `provider`/`model`/`effort`（尝试修改即返回退出码 `2`）。

### 4. 最小化自身 Token 消耗与防盲区验收
- **不提前通读项目代码**：将代码调研、文件定位与依赖分析全部交给 Pi，在简报中说明目标、目录与约束即可。
- **轻量且无盲区验收**：收到完成通知后，优先读取脚本 stdout 的紧凑 JSON 摘要和 `<brief_stem>.last.md`：
  - 核对 `files_changed`、`diff_stat`（含各文件 `+N/-M` 统计）、非 Git 场景下的 `tool_touched_paths`/`tool_calls`。
  - 核对 `head_changed` 与 `commits_created`（若未经要求却出现 `head_changed: true`，立即审查是否违反禁止提交约束）。
  - **避免直接通读冗长的原始 `.jsonl` 事件流日志**。

---

## 二、5 步闭环流程

定义脚本命令（优先使用已安装的 `pi-exec`，否则使用插件目录路径）：
```bash
PI_EXEC="$(command -v pi-exec || echo "python3 $HOME/.gemini/config/plugins/agy-pi-flow/skills/pi-exec/scripts/pi_exec.py")"
```

### Step 1：解析参数、锁定模型与目标仓库
1. 先确定目标仓库绝对路径 `<repo>`，同步运行解析校验（无参数 `/pi-exec` 也运行 `parse --repo "<repo>" --raw ""`，取得最终生效的本仓/全局默认配置并写入简报）：
   ```bash
   $PI_EXEC parse --repo "<repo>" --raw "<用户原始参数>"
   ```
   - 若返回退出码 `2`（`ok: false`），向用户展示错误原因和返回的可用模型/合法强度列表并停止等待确认。
   - 查询本机可用模型可运行 `$PI_EXEC models`（加 `--refresh` 强制跳过缓存实时刷新）。
2. 确定目标仓库绝对路径 `<repo>` 与计划来源（`inline` 用本次内联计划；`plan` 用当前对话最新已确认且未完成的计划；无可执行计划时询问用户）。
3. 确定简短任务 `<slug>`，首轮简报路径为 `<repo>/.ai/pi_task_<slug>_r1.md`。

### Step 2：编写落盘任务简报（Round 1）
参照 [references/brief-template.md](references/brief-template.md) 写入 `<repo>/.ai/pi_task_<slug>_r1.md`。写清目标、范围、禁止事项（不手动建 `.last.md`、不留敏感临时备份、未经要求不 `git commit`）、验证命令与精简 4 节回复格式。

### Step 3：异步派发首轮任务（`start`）并打开侧边栏任务看板
使用 `run_command` 异步派发（`WaitMsBeforeAsync: 1000`，`NotificationTimeoutSeconds: 120`~`180`）：
```bash
$PI_EXEC start \
  --repo "<repo>" \
  --brief-file "<repo>/.ai/pi_task_<slug>_r1.md" \
  --slug "<slug>" \
  --provider "<provider>" \
  --model "<model>" \
  --effort "<effort>" \
  --sandbox workspace-write \
  --timeout 900 \
  --idle-timeout 180 \
  --max-turns 40
```
- 只读调研/代码审查任务使用 `--sandbox read-only`（自动映射为 `--tools read,grep,find,ls`）；纯本地编码/审查且无需 MCP 工具时可附加 `--no-mcp` 降低启动耗时与系统提示词 Token 开销。
- 多会话并发时，为每个独立任务指定不同 `--slug "<slug>"`；优先从当前上下文 `<user_information>` 中的 `Conversation ID` 获取会话 ID，并传入 `--conversation-id "<conversation_id>"` 和 `open_pi_board(repo="<repo>", slug="<slug>", conversation_id="<conversation_id>")`。未传时依次读取 `ANTIGRAVITY_CONVERSATION_ID`、`PI_EXEC_CONVERSATION_ID`；`resume` 最后回退到保存的绑定。
- 若 `agy-pi-flow_board` MCP 工具可用，派发后台命令后立即调用一次 `open_pi_board(repo="<repo>", slug="<slug>", conversation_id="<conversation_id>")` 精确绑定并弹出/刷新当前任务看板；未知会话 ID 时省略 `conversation_id`，仍传入 `repo` 和 `slug`，避免其他会话抢走路由（调用完毕后立刻停止调用其他工具等待后台任务完成通知）。

### Step 4：中途进度播报、证据审查与循环返工（`resume`）
1. **若收到“仍在运行”提醒**：执行一次 `$PI_EXEC tail --repo "<repo>" --slug "<slug>" -n 8`，优先读取该任务隔离日志，向用户简短播报当前阶段后继续等待完成通知。
2. **收到完成通知后**：
   - 退出码 `4`（`fallback`）：**立即停止**，汇报限流/配额阻塞，严禁换模型。
   - 退出码 `5`（`model_mismatch`）或 `model_confirmed != true`：**立即停止**，汇报漂移详情。
   - 退出码 `6`（`budget_exceeded`）或 `124`（`timeout`）：结合 `.progress.log` 末尾与 `.last.md` 评估进度，缩小范围或调整策略后决定是否 `resume` 续跑，或向用户汇报。
   - 退出码 `1`（`error`）：查看 `error_message` 与 `.last.md`，决定返工简报或汇报真实阻塞。
3. **验收核查**：读取 `<brief_stem>.last.md`，核对 `files_changed`、`diff_stat`、`head_changed`、`tool_touched_paths` 与实测证据；未达标或有下一阶段则编写 `<repo>/.ai/pi_task_<slug>_r<N+1>.md` 并异步调用 `resume`：
   ```bash
   $PI_EXEC resume \
     --repo "<repo>" \
     --brief-file "<repo>/.ai/pi_task_<slug>_r<N+1>.md" \
     --slug "<slug>" \
     --timeout 900 \
     --idle-timeout 180 \
     --max-turns 40
   ```
   多会话返工继续使用同一 `slug`；已知当前宿主会话 ID 时附加 `--conversation-id "<conversation_id>"`。派发后再次调用 `open_pi_board(repo="<repo>", slug="<slug>", conversation_id="<conversation_id>")`（未知 ID 时省略该参数），保持看板与此会话绑定。

### Step 5：最终 4 项简洁汇报
验收通过后，向用户输出简洁清晰的 4 项汇报：
1. **完成情况**：任务状态、锁定模型与思考强度、总执行轮次与复用会话 ID。
2. **修改内容**：改动文件清单（含 `diff_stat` 行数或 `tool_touched_paths`）与核心变更点摘要。
3. **测试结果**：实际执行的测试/检查命令及结果摘要。
4. **遗留问题**：未覆盖项、风险提示或需用户确认的后续动作（无则写“无”）。

---

## 三、脚本子命令与退出码速查

- `models [--repo "<repo>"] [--refresh]`：列出可用模型与指定仓库的默认配置（5 分钟本地缓存，`models.json` / `auth.json` / `settings.json` 任一变更自动失效）。
- `parse --repo "<repo>" --raw "<参数>" [--refresh-models]`：解析并校验调用参数，应用本仓覆盖。
- `config show [--repo "<repo>"] [--json] [--refresh-models]`：查看完整配置、来源、模型能力与失效告警。
- `config set [--repo "<repo>"] [--provider <账号>] [--model <模型>] [--effort <强度>] [--refresh-models]`：保存全局或本仓默认；支持 `--model provider/model:medium` 与 `--effort 高度`，缺失字段自动补全。
- `config reset [--repo "<repo>"] [--all]`：恢复全局跟随 Pi、清除本仓覆盖，或清除全部覆盖。`--repo` 与 `--all` 不可同时使用。
- 看板顶栏设置按钮和底栏配置胶囊提供相同的全局/仓库配置操作；配置工具仅 App 可见，轮询不运行 `pi --list-models`。
- `start --repo <dir> --brief-file <md> [--slug <slug>] [--conversation-id <id>] [--provider <p>] [--model <m>] [--effort <e>] [--sandbox workspace-write|read-only] [--tools <list>] [--approve|--no-approve] [--no-mcp] [--session-id <id>] [--session-dir <dir>] [--timeout <sec>] [--idle-timeout <sec>] [--max-turns <N>] [--max-cost <USD>] [--quiet]`
- `resume --repo <dir> --brief-file <md> [--slug <slug>] [--conversation-id <id>] [--session-id <id>|--last] [--no-mcp|--with-mcp] ...`
- `tail [--repo <dir>] [--slug <slug>] [-f|--follow] [-n <lines>]`：查看或实时跟踪进度（不传 `--repo` 自动跟踪最近一次运行并在切换仓库时自动跟进）。
- `status [--repo <dir>] [--json]`：一屏汇总该仓库全部 `slug` 的轮次、状态、耗时、token 与总费用。
- `clean [--repo <dir>] [--keep-days 7] [--dry-run]`：清理过期 `.jsonl` 原始日志，保留 `.last.md`、`.result.json` 与会话索引。

| 退出码 | `status` | 含义与处置 |
|---|---|---|
| `0` | `ok` | 执行成功且 `model_confirmed: true`，进入证据审查 |
| `1` | `error` | 执行报错，查看摘要与 `.last.md` 决定返工或汇报 |
| `2` | `error` / `lock_conflict` | 参数校验失败、未知模型/非法强度、文件不存在或 `resume` 模型锁冲突 |
| `4` | `fallback` | 检测到 429 / 限流 / 配额耗尽（生成 `.fallback`），**立即停止并向用户汇报，严禁换模型** |
| `5` | `model_mismatch` | 实际生效 `provider`/`model`/`thinkingLevel` 与锁定值漂移，或退出 0 但无 assistant 回合，**立即停止并汇报** |
| `6` | `budget_exceeded` | 触发 `--max-turns` 或 `--max-cost` 熔断（已清理进程组并保留会话），复盘后决定 `resume` 或汇报 |
| `124` | `timeout` | 触发总硬超时或无活动卡死超时（已清理进程组），查看进度日志后决定缩小范围 `resume` 或汇报 |
| `127` | `pi_unavailable` | 本机未找到可用 `pi` CLI |
