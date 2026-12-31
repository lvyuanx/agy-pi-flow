<p align="center">
  <img src="assets/logo.svg" alt="Agy Pi Flow Logo" width="84" height="84" />
</p>

<h1 align="center">Agy Pi Flow</h1>

<p align="center">
  <strong>Antigravity × Pi CLI 编排工作流与实时任务看板</strong><br/>
  一站式 Antigravity 插件，内置 <code>/pi-exec</code> 闭环工作流与原生侧边栏实时任务看板（MCP App），克隆安装一次，开箱即用。
</p>

---

## 效果预览

<table>
  <tr>
    <td align="center" width="50%">
      <img src="assets/screenshots/board-live-dark.png" alt="深色 Slate 实时执行视图" width="100%" /><br/>
      <sub><strong>深色 Slate · 实时流式执行</strong>：柔和工作台卡片、运行态流光顶边、工具步骤实时追踪、双微环遥测与实时 <code>tok/s</code></sub>
    </td>
    <td align="center" width="50%">
      <img src="assets/screenshots/board-diff-light.png" alt="浅色 Light 展开工具 Diff 与右下角更新弹窗" width="100%" /><br/>
      <sub><strong>浅色 Light · 展开 Diff 与右下角更新弹窗</strong>：语义工具图标、内联代码 Diff 与自动发现新版本悬浮卡片</sub>
    </td>
  </tr>
</table>

<p align="center">
  <img src="assets/screenshots/board-files-dark.png" alt="改动文件与工具统计视图" width="520" /><br/>
  <sub><strong>改动视图</strong>：Git 改动文件 <code>+N/-M</code> 统计（点击直接在侧边栏打开源码）、直接编辑文件与工具调用计数</sub>
</p>

---

## 核心能力

### 1. 内置 `/pi-exec` 编排工作流（`skills/pi-exec/`）
- **严格职责分离**：Antigravity 只负责拆解决策、编写落盘简报、进度监督与最终验收；Pi CLI 负责全部代码分析、修改、测试与返工。
- **灵活模型与思考强度控制**：支持 `/pi-exec`、`/pi-exec <model> [effort]`、`/pi-exec <计划内容>` 及组合用法；兼容 `provider/model`、`model:effort`、模糊模型名和 7 档中英文思考强度（`off`..`max` / `关闭`..`最大`）。
- **多智能体协作**：按意图与难度自动选择角色，复杂开发任务分为 Plan → Work → Review，独立会话分别锁定模型、权限和开发指南。也可用 `/pi-exec @<agent> [model] [effort] <计划>` 直接指定角色。
- **强护栏与高效率**：
  - 执行前校验模型/强度，执行后严格核验 `model_confirmed: true`（429 限流退出码 `4`，模型/强度漂移退出码 `5`）；
  - `@<brief_file>` 原生直传简报省去首轮读简报往返，可选 `--no-mcp` 降低底座 Token 开销；
  - 双超时保护（`--timeout 900` 硬超时 + `--idle-timeout 180` 无活动卡死超时）与 `--max-turns` / `--max-cost` 预算熔断（退出码 `6`）；
  - 按任务 `slug` 隔离持久会话（`.ai/sessions/<slug>.json`），自动创建 `.ai/.gitignore` 杜绝污染 `git status`，自动检测 `HEAD` 提交变更与精确 `diff_stat`。

### 2. 原生侧边栏任务看板（MCP App）
- **智能体工作台**：设置中的「默认模型」与「智能体」分别管理继承配置和角色。助手卡片显示角色、路由理由与权限；点击流水线阶段可切换到该阶段的会话。
- **柔和工作台卡片式对话流**：右对齐琉璃渐变简报气泡（支持展开全文与复制）、微抬升 Pi 回复卡片（运行态带青紫流光顶边）、内嵌带语义图标（思考 / 读 / 改 / 终端）与内联 `+N -M` Diff 统计的执行抽屉、带不可选行号与一键复制的折叠代码块，以及深色 Slate / 浅色 Light 双主题自适应。
- **高密度遥测底栏与零 LLM Token 实时轮询**：底栏内置 13px 上下文占比 & 缓存命中率双微环、顶部上下文进度流光条、实时 `tok/s` 输出速率与语义着色 Token 统计；后端为纯 Python 标准库 stdio MCP Server，轮询工具全部声明 `visibility: ["app"]`，**看板刷新本身不消耗任何 LLM Token**。
- **派发即自动弹出与多会话并发隔离**：`/pi-exec` 派发任务后自动调用 `open_pi_board` 精准绑定当前 `repo` / `slug` / `conversation_id`；支持同仓库与跨仓库多会话并发运行不串台，顶栏任务选择器可直接跨仓库切换正在运行或近期任务；回复下方附带改动文件胶囊，点击直接通过 `toggle-aux-pane` 在侧边栏打开源码。
- **GitHub Release 自动检测与免重启热升级**：启动时静默检查最新 GitHub Release 并每 30 分钟后台自动复查（30 分钟缓存 + API 限流自动回退 `releases.atom`），**默认开启自动升级**（可在更新卡片或右键底部版本号随时开关；严格域名白名单 + SHA256 校验 + 防 Zip Slip + 跨进程锁 + 失败自动回滚，零 LLM Token 消耗）。升级完成后服务端热重载立即生效，**无需重启 Antigravity 客户端**（仅当界面变动时重开侧边栏面板即可加载新 UI）。

---

## 环境要求

- 支持插件与 MCP Apps 侧边栏入口的 Antigravity 宿主
- 已安装并认证可用的本机 [Pi CLI](https://pi.dev)（`pi --version` 与 `pi --list-models` 正常）
- Python 3.10+（运行 `pi_exec.py` 与 MCP Server，零第三方 Python 依赖）
- Node.js 18+ 与 npm（仅在修改并重建前端 UI 时需要；仓库已预构建 `ui/dist/board.html`，日常安装无需 Node.js）

---

## 一键安装

```bash
git clone https://github.com/lvyuanx/agy-pi-flow.git
cd agy-pi-flow
./install.sh
```

`./install.sh` 默认会完成两件事：
1. 将插件按白名单安装/更新至 `~/.gemini/config/plugins/agy-pi-flow/`（包含 `/pi-exec` 工作流技能与 `Agy Pi Flow` 侧边栏任务看板，不复制 `.git`、`.ai`、`node_modules`）。
2. 在 `~/.local/bin/pi-exec` 创建全局命令软链（如不需要可加 `--no-bin`）。

常用安装选项：
```bash
./install.sh --rebuild   # 强制重新构建 ui/dist/board.html 后安装
./install.sh --no-bin    # 仅安装插件，不创建 ~/.local/bin/pi-exec 软链
```

安装完成后重新加载 Antigravity 插件（首次安装若侧边栏 `+` 菜单未立即出现，重启一次 Antigravity 即可）。

---

## 快速上手

### 在 Antigravity 中使用 `/pi-exec`

```text
/pi-exec 修复登录接口返回 500 的问题并补充单元测试
/pi-exec high 优化订单列表查询性能
/pi-exec openai/gpt-5:medium 重构缓存模块
/pi-exec @planner 先调研订单模块的并发风险，只输出方案
/pi-exec @worker high 按确认方案修复并发缺陷并补充测试
/pi-exec @reviewer 审核当前 diff，独立验证并给出裁决
/pi-exec                         # 自动路由当前对话已确认的计划
```

派发后，右侧 **Agy Pi Flow** 任务看板会自动弹出实时跟踪进度；你也可以随时点击侧边栏 **`+` 菜单 → Agy Pi Flow** 或从左侧栏全屏打开。

### 选择与管理智能体

| 角色 | 适用任务 | 默认沙盒 |
|---|---|---|
| `@planner` 规划师 | 只读调研、架构设计、风险与实施计划 | `read-only`，仅阅读和搜索 |
| `@worker` 执行者 | 开发、修复、测试与返工 | `workspace-write`，允许编辑与终端 |
| `@reviewer` 审核者 | 独立审核差异并给出裁决 | `audit`，允许 Bash 无写入验证，禁止修改 |

不写 `@agent` 时，Antigravity 按任务意图匹配已启用且允许自动路由的角色。简单开发（L1–L2）通常直接执行；复杂开发（L3–L4）依次规划、实现、独立审核。审核要求修改且存在阻断或重大问题时，回到原执行会话返工再复审，最多两轮。只要求规划或审查时不自动改代码。`@文件名.md`、`@目录/路径` 和仓库中已有的同名路径仍按文件处理。

在看板 **设置 → 智能体** 中可新建、编辑、复制、启禁用、删除或恢复内置角色。说明用于自动匹配，开发指南在新任务启动时保存快照，续跑沿用原快照。可为审核者绑定与执行者不同的模型；失效绑定不会静默换模。只读与审验阶段若检测到文件或 HEAD 越权改动，会以退出码 `7`（`mutation_violation`）阻断。该守卫依赖 Git 前后快照，不是操作系统级写隔离。

```bash
pi-exec agents list --enabled --compact --repo "$PWD"
pi-exec agents show reviewer
pi-exec agents duplicate worker --id quick-fix --name 快速修复
pi-exec agents edit quick-fix --effort low --no-auto-select
pi-exec agents disable quick-fix  # enable 可重新启用
pi-exec agents delete quick-fix
pi-exec agents reset --restore-builtins  # 仅恢复已删除的内置角色
```

### 自定义默认模型与思考强度（可选）

点击看板顶栏设置按钮或底栏默认配置胶囊，可选择 **账号（Pi Provider）→ 模型 → 推理深度**，保存为全局默认或当前仓库独立覆盖。弹窗支持刷新模型、查看能力标签和重置配置；不支持 thinking 的模型自动锁定 `off`。胶囊展示当前配置及来源，已发现的失效配置会显示警告。

执行时按以下优先级确定模型：

1. 单次 `/pi-exec` 显式模型参数（仅影响本次执行）
2. 智能体专属模型（继承默认时跳过）
3. 环境变量 `PI_EXEC_DEFAULT_MODEL`
4. 当前仓库的插件配置覆盖
5. 插件全局默认
6. Pi `~/.pi/agent/settings.json` 中的 `defaultProvider` / `defaultModel`
7. 可用目录中首个支持 thinking 的模型，否则目录首项

思考强度按「显式参数 → 智能体非继承强度 → `PI_EXEC_DEFAULT_EFFORT` → 生效配置层的 effort → `low`」选择；无推理能力的模型默认使用 `off`。保存的账号/模型已失效时，执行返回退出码 `2` 和 `stale_config: true`，请在设置或 CLI 更新，系统不会悄悄换模型。

```bash
pi-exec config show --repo "$PWD" --json
pi-exec config set --provider anthropic --model claude-sonnet-4 --effort low
pi-exec config set --repo "$PWD" --model anthropic/claude-sonnet-4:medium
pi-exec config set --repo "$PWD" --effort 高度
pi-exec config reset --repo "$PWD"  # 清除本仓覆盖
pi-exec config reset                # 恢复全局跟随 Pi 默认
pi-exec config reset --all          # 清除全部插件默认与仓库覆盖
```

配置仅写入 `${XDG_CONFIG_HOME:-~/.config}/agy-pi-flow/config.json`，可用 `AGY_PI_FLOW_CONFIG` 指定独立路径。Pi 原生 `models.json`、`auth.json`、`settings.json` 保持只读，凭据不会返回给界面；`auth.json` 仅检查文件元数据用于缓存失效。模型发现使用短时缓存，三个 Pi 文件任一变动都会使缓存失效，也可使用 `config show/set --refresh-models` 强制刷新。看板轮询只读取快速摘要，不启动模型发现子进程；打开设置才校验模型有效性。

如需环境变量覆盖，可设置：

```bash
export PI_EXEC_DEFAULT_MODEL="anthropic/claude-sonnet-4"
export PI_EXEC_DEFAULT_EFFORT="low"
```

### 终端快捷命令（安装后可用）

```bash
pi-exec models            # 查看本机可用模型（5 分钟缓存，--refresh 强制刷新）
pi-exec tail -f           # 在终端跨仓库实时跟踪最新 Pi 进度
pi-exec status            # 汇总当前仓库所有任务的轮次、Token 与费用
pi-exec clean --dry-run   # 预览可清理的旧 .jsonl 日志
```

---

## 项目结构与开发

```text
plugin.json                                 Antigravity 插件清单（同时声明技能、Logo 与 MCP）
assets/
├── logo.svg                                插件矢量图标（霓虹流光 π）
└── screenshots/                            README 效果预览截图
mcp_config.json                             stdio 启动 ${PLUGIN_ROOT}/server.py
server.py                                   MCP App 薄入口与热重载调度器（免重启原地重载核心模块）
board_core.py                               MCP App 核心业务逻辑（结构化 JSONL 解析 + 缓存 + 工具实现）
updater.py                                  GitHub Release 版本检测、自动升级设置与 SHA256 原子更新器
install.sh                                  一键安装脚本（插件 + pi-exec 软链 + 可选重建）
scripts/build_release.py                    打包 GitHub Release 产物（.zip + .zip.sha256）
.github/workflows/release.yml               推送 v* tag 自动测试、构建并发布 GitHub Release
skills/pi-exec/
├── SKILL.md                                /pi-exec 闭环工作流指令
├── scripts/pi_exec.py                      Pi CLI 编排执行器与智能体注册表（纯 Python 标准库）
└── references/brief-template.md            Round 1 / Round N+1 落盘任务简报模板
ui/
├── src/main.ts                             MCP Apps 任务看板前端（@modelcontextprotocol/ext-apps）
├── src/template.html                       Pi Web 风格样式与主题变量
├── build.mjs                               esbuild 单文件打包脚本
└── dist/board.html                         预构建单文件 HTML（开箱即用）
```

修改前端 UI 后重新打包：
```bash
cd ui
npm ci
npm run build
```

### 发布新版本（触发客户端一键更新）
1. 同步更新 `plugin.json`（及 `ui/package.json`）中的 `version`（如 `1.3.1`），重建 `ui/dist/board.html` 并提交到 `main`。
2. 推送对应版本标签即可由 GitHub Actions 自动测试、打包 `agy-pi-flow-v1.3.1.zip` + `.sha256` 并发布 Release：
```bash
git tag v1.3.1
git push origin v1.3.1
```
已安装用户打开侧边栏看板后，会自动检测到新版本并在后台完成热升级（后端与 `/pi-exec` 立即生效，无需重启客户端；如前端 UI 有变更则提示重开面板加载新界面）。

## 验证与排错

```bash
python3 -m py_compile server.py skills/pi-exec/scripts/pi_exec.py
python3 skills/pi-exec/scripts/pi_exec.py models
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"resources/read","params":{"uri":"ui://agy-pi-flow/board.html"}}' \
  | python3 server.py
```

## License

[MIT License](LICENSE)
