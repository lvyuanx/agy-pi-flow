---
name: pi-exec
description: >-
  用户调用 `/pi-exec [model] [effort] [计划]`（按意图与难度自动路由）或
  `/pi-exec @<agent> [model] [effort] <计划>`（显式指定智能体），或要求 Antigravity
  决策监督、Pi CLI 分阶段规划、执行与审核时使用。普通咨询不触发。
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
- **默认锁定**：模型优先级为单次显式参数 → 智能体 pinned 绑定 → `PI_EXEC_DEFAULT_MODEL` → 当前仓库覆盖 → 插件全局默认 → Pi `settings.json` 的 `defaultProvider/defaultModel` → 目录首个 thinking 模型（否则首项）。强度优先级为显式参数 → 智能体非 inherit 强度 → `PI_EXEC_DEFAULT_EFFORT` → 生效配置层 effort → `low`；非 thinking 模型默认 `off`。保存的仓库/全局模型失效时返回退出码 `2`、`stale_config: true`，须通过看板设置或 `config set/reset` 修正，不得静默换模型。插件配置独立保存于 `${XDG_CONFIG_HOME:-~/.config}/agy-pi-flow/config.json`（`AGY_PI_FLOW_CONFIG` 可覆盖），不得修改 Pi 原生配置或读取/输出凭据。
- **调用形式**（未指定角色时先解析意图，再应用所选角色默认值）：
  1. `/pi-exec`：使用默认模型 + 默认强度，执行当前对话中最新已确认且尚未完成的计划。
  2. `/pi-exec <model> [effort]`（或仅 `/pi-exec <effort>`）：覆盖本次模型/思考强度，执行当前对话中最新已确认且尚未完成的计划。
  3. `/pi-exec <计划内容>`：使用默认模型 + 默认强度，直接执行本次内联计划/任务。
  4. `/pi-exec <model> [effort] <计划内容>`（或 `/pi-exec <effort> <计划内容>`）：使用指定模型/思考强度直接执行本次内联计划/任务。
  5. `/pi-exec @<agent> [model] [effort] <计划>`：仅派发指定角色。首词含 `/`、`.` 或对应仓库内已有路径时保留为 `@file`，不作角色解析。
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
  - 侧边栏 **Agy Pi Flow** 任务看板按 `conversation_id` 严格会话隔离：新会话手动打开侧边栏时默认处于空白等待态，绝不展示同项目其他会话或其他项目的任务；在 Step 1 确定目标后即可调用一次 `open_pi_board(repo="<repo>", slug="<slug>", conversation_id="<conversation_id>")` 提前绑定本会话，派发 `start`/`resume` 后再调用一次刷新实时进度（前端通过 App-Only 工具零 LLM Token 增量轮询）。用户也可从左侧导航栏的全局入口跨项目浏览全部任务。
  - 终端场景也可直接运行 `pi-exec tail -f`（免传 `--repo`，跨仓库自动跟进）实时查看。
- **双超时 + 预算熔断**：
  - `--timeout`（总硬超时，默认 `900` 秒）+ `--idle-timeout`（无活动卡死超时，默认 `180` 秒，`0` 关闭）。
  - `--max-turns`（默认 `40` 轮，`0` 关闭）+ `--max-cost`（美元成本上限，默认 `0` 不限）：在 Pi 试图继续工具循环超限时触发熔断（退出码 `6` / `status: "budget_exceeded"`），保留会话交由 Antigravity 复盘调整简报。
- **异步派发与中途心跳播报**：
  - 派发 `start`/`resume` 时使用异步执行：`WaitMsBeforeAsync: 1000`，`NotificationTimeoutSeconds: 120`~`180`。
  - 发出（并调用 `open_pi_board`）后立即停止调用工具等待通知，**严禁高频轮询**。
  - 若任务在 `NotificationTimeoutSeconds` 到达时仍在运行并触发系统提醒，Antigravity 可调用一次轻量的 `pi-exec tail --repo "<repo>" -n 8` 向用户简短播报进度后继续等待完成通知。
- **会话复用**：同一阶段的追问与返工必须调用 `resume`，复用原 `slug`、角色、指令快照、沙盒与模型锁；不同流水线阶段必须分别 `start`。

### 4. 最小化自身 Token 消耗与防盲区验收
- **不提前通读项目代码**：将代码调研、文件定位与依赖分析全部交给 Pi，在简报中说明目标、目录与约束即可。
- **轻量且无盲区验收**：收到完成通知后，优先读取脚本 stdout 的紧凑 JSON 摘要和 `<brief_stem>.last.md`：
  - 核对 `files_changed`、`diff_stat`（含各文件 `+N/-M` 统计）、非 Git 场景下的 `tool_touched_paths`/`tool_calls`。
  - 核对 `head_changed` 与 `commits_created`（若未经要求却出现 `head_changed: true`，立即审查是否违反禁止提交约束）。
  - **避免直接通读冗长的原始 `.jsonl` 事件流日志**。

### 5. 智能体路由与多阶段编排协议

Antigravity 负责编排；`parse` 仅解析和提供候选，不会自动启动任务。`explicit_agent` 非空时尊重显式选择，禁用、未知或失效均停止，不改派。否则只读 `routing_candidates` 中的 `id/name/description/sandbox`、`resolved_model`、`resolved_effort`、`effort_adjusted`、`available/stale_config/warning`；不读取 `developer_instructions`。选择自定义专家时先硬过滤：权限匹配阶段和任务、解析模型可用、`available: true`，且不命中排除条件；再对剩余候选按 `description` 作语义匹配。同等匹配按清单顺序，不能放宽只读边界或合并独立审核。

| 意图 / 难度 | 派发策略 |
|---|---|
| 仅调研、规划 / 仅审查（任意等级） | 仅 `planner` / 仅 `reviewer`，不自动转入开发 |
| L1 单点、低风险 | `worker` 直接改动并定向验证 |
| L2 目标清晰、局部多文件 | `worker` 实现并回归测试 |
| L3 跨模块、复杂缺陷或接口改造 | Plan → Work → Review |
| L4 架构迁移、关键安全或高不确定性 | 同上，规划后先确认关键取舍、风险与回滚再实施 |

- 每次角色派发带 `--agent <id> --routing-mode <auto|explicit|pipeline> --routing-reason "<简短理由>"`。仅把 `explicit_model` / `explicit_effort` 对应的用户覆盖传给角色，不把未选角色前的默认值强加给所有阶段。若 `routing_fallback: direct`，可在满足权限与验收要求时省略角色、用 `--routing-mode direct`；缺少必要的独立审核或只读角色则暂停确认，绝不静默换模。
- 流水线共享唯一 `--pipeline-id <base>` 和会话绑定，依次 `start`：`planner / --stage plan / <base>__plan` → `worker / --stage work / <base>__work` → `reviewer / --stage review / <base>__review`。每阶段独立 `slug`、模型锁与简报；传递已确认计划、验收条件、变更范围和实测证据，不让执行者自审。阶段失败先按退出码处置，禁止跳关。
- 审核首行必须精确匹配 `VERDICT: APPROVE`、`VERDICT: REQUEST_CHANGES` 或 `VERDICT: BLOCKED`。通过且证据一致才交付；阻塞、缺失或矛盾裁决均停下汇报。仅 `REQUEST_CHANGES` 且有 `[BLOCKER]` / `[MAJOR]` 时 `resume` 原 work 会话逐条修复，再 `resume` 原 review 会话复审；`[MINOR]` 仅记录。每条流水线最多 **2 轮**审改循环，超限汇报未决项，禁止换 slug 重置次数。

---

## 二、5 步闭环流程

定义脚本命令（优先使用已安装的 `pi-exec`，否则使用插件目录路径）：
```bash
PI_EXEC="$(command -v pi-exec || echo "python3 $HOME/.gemini/config/plugins/agy-pi-flow/skills/pi-exec/scripts/pi_exec.py")"
```

### Step 1：解析参数、锁定模型与目标仓库
1. 先确定目标仓库绝对路径 `<repo>`，同步运行解析校验（无参数 `/pi-exec` 也运行 `parse --repo "<repo>" --raw ""`；此时不要把全局或仓库默认写成角色的最终模型）：
   ```bash
   $PI_EXEC parse --repo "<repo>" --raw "<用户原始参数>"
   ```
   - 若返回退出码 `2`（`ok: false`），向用户展示错误原因和返回的可用模型/合法强度列表并停止等待确认。
   - 查询本机可用模型可运行 `$PI_EXEC models`（加 `--refresh` 强制跳过缓存实时刷新）。
2. 确定目标仓库绝对路径 `<repo>` 与计划来源（`inline` 用本次内联计划；`plan` 用当前对话最新已确认且未完成的计划；无可执行计划时询问用户）。
3. 按路由协议选择角色和阶段，选择后才将该角色最终解析的模型与思考强度写入简报；自动路由用对应候选的 `resolved_model` / `resolved_effort`，显式角色选择用显式解析结果。随后确定简短任务 `<slug>`（首轮简报路径为 `<repo>/.ai/pi_task_<slug>_r1.md`）与当前对话 ID `<conversation_id>`（从 `<user_information>` 中的 `Conversation ID` 获取）。
4. 若 `agy-pi-flow_board` MCP 工具可用，在编写简报**之前**先调用一次 `open_pi_board(repo="<repo>", slug="<slug>", conversation_id="<conversation_id>")`，立即把右侧看板绑定到当前会话与目标仓库（进入“已绑定本会话 · 准备中”，避免编写简报期间残留或未绑定画面）。

### Step 2：编写落盘任务简报（Round 1）
参照 [references/brief-template.md](references/brief-template.md) 写入 `<repo>/.ai/pi_task_<slug>_r1.md`。写清目标、范围、禁止事项（不手动建 `.last.md`、不留敏感临时备份、未经要求不 `git commit`）、验证命令与角色对应的输出契约（执行者四节、规划师六节、审核者首行裁决）。

### Step 3：异步派发首轮任务（`start`）并打开侧边栏任务看板
使用 `run_command` 异步派发（`WaitMsBeforeAsync: 1000`，`NotificationTimeoutSeconds: 120`~`180`）：
```bash
$PI_EXEC start \
  --repo "<repo>" \
  --brief-file "<repo>/.ai/pi_task_<slug>_r1.md" \
  --slug "<slug>" \
  --agent "<id>" --routing-mode "<模式>" --routing-reason "<理由>"
```
- `--model` 和 `--effort` 仅分别在 `explicit_model: true` 和 `explicit_effort: true` 时传递：
  - `/pi-exec @reviewer <任务>`：追加 `--agent reviewer`，不传 `--model` 或 `--effort`，沿用所选角色配置。
  - `/pi-exec @reviewer openai/gpt-5:high <任务>`：追加 `--agent reviewer --model openai/gpt-5 --effort high`。如果只显式覆盖其中一项，只追加对应参数；不把候选解析出的默认值当成显式覆盖。
- 流水线追加 `--pipeline-id "<base>" --stage "<plan|work|review>"`。默认沿用角色沙盒、预算和 MCP 配置。`--sandbox` 只能保持或收紧角色权限，`plan` 上限为 `read-only`，`review` 上限为 `audit`。`read-only` 仅提供 `read,grep,find,ls`，`audit` 另允许 `bash` 运行非写入检查；后置 Git 核验不是系统级写隔离。
- 多会话并发时，为每个独立任务指定不同 `--slug "<slug>"`；优先从当前上下文 `<user_information>` 中的 `Conversation ID` 获取会话 ID，并传入 `--conversation-id "<conversation_id>"` 和 `open_pi_board(repo="<repo>", slug="<slug>", conversation_id="<conversation_id>")`。未传时依次读取 `ANTIGRAVITY_CONVERSATION_ID`、`PI_EXEC_CONVERSATION_ID`；`resume` 总是优先保留既有会话绑定，环境变量只能补填空值。
- 若 `agy-pi-flow_board` MCP 工具可用，派发后台命令后立即调用一次 `open_pi_board(repo="<repo>", slug="<slug>", conversation_id="<conversation_id>")` 精确绑定并弹出/刷新当前任务看板；未知会话 ID 时省略 `conversation_id`，仍传入 `repo` 和 `slug`，避免其他会话抢走路由（调用完毕后立刻停止调用其他工具等待后台任务完成通知）。

### Step 4：中途进度播报、证据审查与循环返工（`resume`）
1. **若收到“仍在运行”提醒**：执行一次 `$PI_EXEC tail --repo "<repo>" --slug "<slug>" -n 8`，优先读取该任务隔离日志，向用户简短播报当前阶段后继续等待完成通知。
2. **收到完成通知后**：无论主状态为何，先检查 `mutation_violation`。若为 `true`，立即阻断、汇报 `files_changed` / `head_changed`，禁止自动续跑或回滚。`mutation_check_skipped: true` 表示未获取 Git 核验证据，不得视为审计通过。
   - 退出码 `4`（`fallback`）：**立即停止**，汇报限流/配额阻塞，严禁换模型。
   - 退出码 `5`（`model_mismatch`）或 `model_confirmed != true`：**立即停止**，汇报漂移详情。
   - 退出码 `6`（`budget_exceeded`）或 `124`（`timeout`）：结合 `.progress.log` 末尾与 `.last.md` 评估进度，缩小范围或调整策略后决定是否 `resume` 续跑，或向用户汇报。
   - 退出码 `7`（`mutation_violation`）：原本成功的轮次因越权改动被阻断；按上述规则处理。
   - 退出码 `1`（`error`）：查看 `error_message` 与 `.last.md`，决定返工简报或汇报真实阻塞。
3. **验收核查**：读取 `<brief_stem>.last.md`，核对 `files_changed`、`diff_stat`、`head_changed`、`tool_touched_paths` 与实测证据；仅同阶段续跑或返工才编写 `<repo>/.ai/pi_task_<slug>_r<N+1>.md` 并异步调用 `resume`：
   ```bash
   $PI_EXEC resume \
     --repo "<repo>" \
     --brief-file "<repo>/.ai/pi_task_<slug>_r<N+1>.md" \
     --slug "<slug>" --agent "<原角色>" \
     --routing-mode "<原模式>" --routing-reason "<原理由>"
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
- `config reset [--repo "<repo>"] [--all]`：恢复全局跟随 Pi、清除本仓覆盖，或清除全部覆盖。`--repo` 与 `--all` 不可同时使用。若返回 `config_corrupted: true`，先备份并修复原文件；只有显式 `reset --all` 才允许重建损坏文件。
- 看板顶栏设置按钮和底栏配置胶囊提供相同的全局/仓库配置操作；配置工具仅 App 可见，轮询不运行 `pi --list-models`。
- `agents list [--enabled] [--compact]` / `agents show <id>`：查看角色、解析结果与告警；支持 `--repo` 和 `--json`。
- `agents add --id <id> --name <名称>` / `agents edit <id>`：可选 `--model provider/model` 或 `--inherit-model`、`--effort`、`--sandbox`、`--instructions-file` 等。编辑可传 `--expected-updated-at <旧版本时间戳>`（从未编辑的内置角色用 `null`）；冲突时刷新角色再编辑。
- `agents enable|disable|delete <id>` / `agents duplicate <source_id> --id <new_id>` / `agents reset <id>|--all|--restore-builtins`：`--all` 清除内置覆写，`--restore-builtins` 恢复软删角色。
- `start --repo <dir> --brief-file <md> [--slug <slug>] [--conversation-id <id>] [--agent <id>] [--routing-mode <mode>] [--routing-reason <text>] [--pipeline-id <id>] [--stage <stage>] [--provider <p>] [--model <m>] [--effort <e>] [--sandbox workspace-write|read-only|audit] [--tools <list>] [--approve|--no-approve] [--no-mcp] [--session-id <id>] [--session-dir <dir>] [--timeout <sec>] [--idle-timeout <sec>] [--max-turns <N>] [--max-cost <USD>] [--quiet]`
- `resume --repo <dir> --brief-file <md> [--slug <slug>] [--conversation-id <id>] [--session-id <id>|--last] [--no-mcp|--with-mcp] ...`
- `tail [--repo <dir>] [--slug <slug>] [-f|--follow] [-n <lines>]`：查看或实时跟踪进度（不传 `--repo` 自动跟踪最近一次运行并在切换仓库时自动跟进）。
- `status [--repo <dir>] [--json]`：一屏汇总该仓库全部 `slug` 的轮次、状态、耗时、token 与总费用。
- `clean [--repo <dir>] [--keep-days 7] [--dry-run]`：清理过期 `.jsonl` 原始日志，保留 `.last.md`、`.result.json` 与会话索引。

| 退出码 | `status` | 含义与处置 |
|---|---|---|
| `0` | `ok` | 执行成功且 `model_confirmed: true`，进入证据审查 |
| `1` | `error` | 执行报错，查看摘要与 `.last.md` 决定返工或汇报 |
| `2` | `error` / `lock_conflict` / `permission_conflict` / `slug_busy` | 参数错误、续跑绑定冲突、沙盒权限超限，或同仓库同 slug 已有进程运行 |
| `4` | `fallback` | 检测到 429 / 限流 / 配额耗尽（生成 `.fallback`），**立即停止并向用户汇报，严禁换模型** |
| `5` | `model_mismatch` | 实际生效 `provider`/`model`/`thinkingLevel` 与锁定值漂移，或退出 0 但无 assistant 回合，**立即停止并汇报** |
| `6` | `budget_exceeded` | 触发 `--max-turns` 或 `--max-cost` 熔断（已清理进程组并保留会话），复盘后决定 `resume` 或汇报 |
| `7` | `mutation_violation` | 只读或审验阶段越权写入文件或改变 HEAD，立即阻断并汇报 |
| `124` | `timeout` | 触发总硬超时或无活动卡死超时（已清理进程组），查看进度日志后决定缩小范围 `resume` 或汇报 |
| `127` | `pi_unavailable` | 本机未找到可用 `pi` CLI |
