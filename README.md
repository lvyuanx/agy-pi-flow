# Pi Exec Monitor

Antigravity MCP App 原生侧边栏监控器，以 Pi Web 风格的对话界面展示 `/pi-exec` 的执行进度、多轮结果和费用。Python 服务读取本地任务文件，前端通过 App-only MCP 工具轮询，**轮询本身不调用 LLM、不消耗 LLM Token**；被监控任务的模型调用仍会产生正常费用。

## 功能

- 多轮对话、实时文本、可折叠工具调用与执行过程。
- Token、缓存命中、费用、耗时与模型信息。
- 改动文件、提交和差异统计，以及任务列表。
- 自动跟随最近任务，或固定仓库与任务 slug。
- 原始 JSONL 日志清理：先预览，再确认清理超过 7 天的日志。
- Python 服务仅依赖标准库；提交预构建 HTML，日常安装无需 Node.js。

## 环境要求

- 支持 MCP Apps 和 `com.google.antigravity/ui` 原生侧栏入口的 Antigravity 宿主。
- Python 3.10+，且宿主进程的 PATH 中可找到 `python3`。
- 构建或开发 UI 时需要 Node.js 18+ 与 npm。
- macOS / Linux 的 Bash 安装环境。
- 已配置能生成下述文件的 `/pi-exec` 工作流。本项目仅提供监控器，不安装或启动该工作流。

## 安装

```bash
git clone https://github.com/lvyuanx/pi-exec-monitor.git
cd pi-exec-monitor
./install.sh
```

默认安装/更新至 `~/.gemini/config/plugins/pi-exec-monitor/`。脚本按文件白名单复制，不复制 `.git`、`.ai`、`node_modules` 或本地凭据；更新会覆盖对应插件文件，保留目录中的其他文件。缺少 `ui/dist/monitor.html` 时自动构建，也可强制重建：

```bash
./install.sh --rebuild
```

如需自定义位置，可设置 `PI_EXEC_MONITOR_INSTALL_DIR`。安装后重新加载 Antigravity 插件（必要时重启宿主），调用 `open_pi_monitor`，或让助手“打开 Pi Exec Monitor 侧边栏”。

也可直接克隆为插件目录（目标目录须不存在）：

```bash
mkdir -p ~/.gemini/config/plugins
git clone https://github.com/lvyuanx/pi-exec-monitor.git ~/.gemini/config/plugins/pi-exec-monitor
```

该方式已包含预构建界面；更新用 `git pull --ff-only`。若源文件改变，按下节重新构建。

## 开发与架构

```bash
cd ui
npm ci
npm run build
```

生成的 `ui/dist/monitor.html` 是包含 SDK 和样式的单文件资源，应随源码变更一起提交。

```text
plugin.json                 Antigravity 插件描述与建议提示
mcp_config.json             使用 ${PLUGIN_ROOT}/server.py 启动 stdio 服务
server.py                   本地状态解析、JSONL 缓存、MCP 工具和资源
ui/src/main.ts              MCP Apps 前端与对话界面
ui/src/template.html        页面结构与样式
ui/build.mjs                esbuild 单文件打包
ui/dist/monitor.html        可直接安装的构建产物
install.sh                  安装与可选构建入口
```

宿主启动 Python stdio 服务，通过 `open_pi_monitor` 关联资源 `ui://pi-exec-monitor/app.html`。前端调用 `poll_pi_progress`、`list_pi_tasks`、`clean_pi_logs`；这三个工具声明 `visibility: ["app"]`，由支持该约定的宿主提供 App-only 调用。服务使用逐行 JSON-RPC，标准输出仅用于协议。

## `/pi-exec` 数据约定

| 文件 | 用途与主要字段 |
| --- | --- |
| `~/.cache/pi-exec/last_run.json` | 最近任务索引，包含 `repo`（仓库绝对路径）、`slug`；设置 `XDG_CACHE_HOME` 时改用该缓存根目录 |
| `<repo>/.ai/pi_exec_live_state.json` | 当前轮次：`slug`、`round`、`status`、`pid`、`locked` / `observed`、`usage`、`artifacts` 等 |
| `<repo>/.ai/sessions/<slug>.json` | 持久会话：`slug`、`provider`、`model`、`effort`、`rounds` 数组 |
| `<repo>/.ai/pi_exec_session.json` | 兼容旧工作流的当前会话回退文件 |
| `<repo>/.ai/*.jsonl` | 由 `artifacts.jsonl` 指向的事件流，包括 `message_update`、`message_end`、`tool_execution_start/update/end` 等 |

每轮可包含 `brief_file`、`artifacts.jsonl`、`artifacts.last_md`、`usage`、`files_changed` 和 `commits_created`。简报与产物路径应为绝对路径，且解析后位于当前仓库 `.ai/` 内。监控器读取已有产物，不创建 `.last.md`。数据缺失时显示空状态；日志清理工具仅针对 `.ai/` 根目录的原始 `*.jsonl`，不会删除会话 JSON。

可向 `open_pi_monitor` 传入 `repo` / `slug` 固定视图。默认无参数时跟随最近任务。任务文本和工具输出可能包含本地敏感信息，请仅在可信本地环境加载插件与任务数据，勿将运行产物提交到公开仓库。

## 验证与排错

```bash
python3 -m py_compile server.py
printf '%s\n' \
  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"smoke","version":"1"}}}' \
  '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
  '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
  '{"jsonrpc":"2.0","id":3,"method":"resources/read","params":{"uri":"ui://pi-exec-monitor/app.html"}}' \
  | python3 server.py
```

没有数据显示时，先检查最近任务索引和仓库 `.ai/` 文件。显示 UI 未构建时运行 `./install.sh --rebuild`。侧栏入口不可用时，检查宿主是否支持对应 MCP Apps 扩展，以及插件是否成功加载。命令行协议验证不替代宿主内的界面兼容性验证。

## License

项目源码采用 [MIT License](LICENSE)。UI 构建会打包第三方依赖；其许可证与构建产物中的版权声明仍然适用。
