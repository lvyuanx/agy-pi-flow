#!/usr/bin/env python3
"""Thin hot-reloading stdio MCP Server entrypoint for Agy Pi Flow Task Board.

Keeps the stdin/stdout JSON-RPC pipe permanently alive across plugin upgrades by
dynamically reloading `updater.py` and `board_core.py` whenever files change on disk
or after `install_plugin_update` completes — eliminating Antigravity client restarts.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

import board_core as _core  # noqa: E402
import updater as _updater  # noqa: E402


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest().lower()
    except OSError:
        return None


def _file_stat(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _watched_signature() -> tuple[tuple[str, tuple[int, int] | None], ...]:
    return (
        ("updater.py", _file_stat(PLUGIN_ROOT / "updater.py")),
        ("board_core.py", _file_stat(PLUGIN_ROOT / "board_core.py")),
        ("plugin.json", _file_stat(PLUGIN_ROOT / "plugin.json")),
    )


def _tools_digest(tools: list[dict[str, Any]]) -> str:
    raw = json.dumps(tools, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


_BOOT_SERVER_SHA = _file_sha256(PLUGIN_ROOT / "server.py")
_BOOT_MCP_CONFIG_SHA = _file_sha256(PLUGIN_ROOT / "mcp_config.json")
_WATCHED_SIG = _watched_signature()
_LAST_TOOLS_DIGEST = _tools_digest(_core.TOOLS_SPEC)
_LAST_UI_SHA = _file_sha256(_core.DEFAULT_HTML_PATH)


def _mcp_restart_required() -> bool:
    cur_server_sha = _file_sha256(PLUGIN_ROOT / "server.py")
    cur_mcp_sha = _file_sha256(PLUGIN_ROOT / "mcp_config.json")
    return (cur_server_sha != _BOOT_SERVER_SHA) or (cur_mcp_sha != _BOOT_MCP_CONFIG_SHA)


def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _send_result(req_id: Any, result: dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "result": result})


def _send_error(req_id: Any, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def _send_notification(method: str, params: dict[str, Any] | None = None) -> None:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    _send(msg)


def _safe_reload_module(mod: ModuleType, file_path: Path) -> ModuleType:
    """Validate syntax and reload a module atomically, restoring on error."""
    source = file_path.read_text(encoding="utf-8")
    compile(source, str(file_path), "exec")
    snapshot = dict(mod.__dict__)
    try:
        return importlib.reload(mod)
    except Exception:
        mod.__dict__.clear()
        mod.__dict__.update(snapshot)
        raise


def _emit_change_notifications(reload_info: dict[str, Any]) -> None:
    if reload_info.get("tools_changed"):
        _send_notification("notifications/tools/list_changed")
    if reload_info.get("ui_changed"):
        _send_notification("notifications/resources/list_changed")
        _send_notification("notifications/resources/updated", {"uri": _core.APP_URI})


def reload_runtime(*, force: bool = False, emit_notifications: bool = True) -> dict[str, Any]:
    """Hot-reload updater.py and board_core.py if files changed on disk."""
    global _core, _updater, _WATCHED_SIG, _LAST_TOOLS_DIGEST, _LAST_UI_SHA

    current_sig = _watched_signature()
    if not force and current_sig == _WATCHED_SIG:
        return {
            "ok": True,
            "reloaded": False,
            "version": _core.PLUGIN_VERSION,
            "tools_changed": False,
            "ui_changed": False,
            "mcp_restart_required": _mcp_restart_required(),
        }

    try:
        importlib.invalidate_caches()
        new_updater = _safe_reload_module(_updater, PLUGIN_ROOT / "updater.py")
        new_core = _safe_reload_module(_core, PLUGIN_ROOT / "board_core.py")
    except Exception as exc:
        sys.stderr.write(f"[agy-pi-flow] hot-reload failed, keeping previous runtime: {exc}\n")
        sys.stderr.flush()
        return {
            "ok": False,
            "reloaded": False,
            "error": str(exc),
            "version": _core.PLUGIN_VERSION,
            "tools_changed": False,
            "ui_changed": False,
            "mcp_restart_required": True,
        }

    _updater = new_updater
    _core = new_core
    _WATCHED_SIG = _watched_signature()
    _sync_core_exports()

    new_tools_digest = _tools_digest(_core.TOOLS_SPEC)
    tools_changed = new_tools_digest != _LAST_TOOLS_DIGEST
    _LAST_TOOLS_DIGEST = new_tools_digest

    new_ui_sha = _file_sha256(_core.DEFAULT_HTML_PATH)
    ui_changed = new_ui_sha != _LAST_UI_SHA
    _LAST_UI_SHA = new_ui_sha

    info = {
        "ok": True,
        "reloaded": True,
        "version": _core.PLUGIN_VERSION,
        "tools_changed": tools_changed,
        "ui_changed": ui_changed,
        "mcp_restart_required": _mcp_restart_required(),
    }
    if emit_notifications:
        _emit_change_notifications(info)
    return info


def _runtime_context() -> dict[str, Any]:
    return {
        "running_version": _core.PLUGIN_VERSION,
        "mcp_restart_required": _mcp_restart_required(),
    }


def _finalize_install_result(result: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Perform immediate in-process hot-reload after a successful update install."""
    sc = result.get("structuredContent")
    if not isinstance(sc, dict) or not sc.get("ok"):
        return result, None

    installed_ver = str(sc.get("installed_version") or sc.get("latest_version") or _core.PLUGIN_VERSION)
    already_latest = bool(sc.get("already_latest"))
    needs_reload = (not already_latest) or (_core.PLUGIN_VERSION != _updater.get_current_version(PLUGIN_ROOT))
    if not needs_reload:
        sc["current_version"] = _core.PLUGIN_VERSION
        sc["restart_required"] = _mcp_restart_required()
        return result, None

    reload_info = reload_runtime(force=True, emit_notifications=False)
    reloaded_ok = bool(reload_info.get("ok") and reload_info.get("reloaded"))
    mcp_changed = bool(
        sc.get("mcp_config_changed")
        or sc.get("server_entrypoint_changed")
        or reload_info.get("mcp_restart_required")
    )
    ui_changed = bool(sc.get("ui_changed") or reload_info.get("ui_changed"))
    is_auto = bool(sc.get("auto"))
    prefix = "已自动热升级" if is_auto else "已热升级"

    sc["current_version"] = _core.PLUGIN_VERSION
    sc["hot_reloaded"] = reloaded_ok

    if (not reloaded_ok) or mcp_changed:
        sc["reload_scope"] = "mcp_server"
        sc["restart_required"] = True
        sc["panel_reload_required"] = ui_changed
        msg = f"已更新至 v{installed_ver}，请在 MCP Servers 中刷新服务或重启 Antigravity 生效。"
    elif ui_changed:
        sc["reload_scope"] = "panel"
        sc["restart_required"] = False
        sc["panel_reload_required"] = True
        msg = f"{prefix}至 v{installed_ver}（后端与 /pi-exec 已立即生效，重开此面板即可加载新界面）"
    else:
        sc["reload_scope"] = "none"
        sc["restart_required"] = False
        sc["panel_reload_required"] = False
        msg = f"{prefix}至 v{installed_ver}，无需重启，已立即生效。"

    sc["message"] = msg
    result["content"] = [{"type": "text", "text": msg}]
    return result, reload_info


def handle_request(req: dict[str, Any]) -> None:
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    if req_id is None:
        return

    # Auto hot-reload if files were updated externally (e.g. ./install.sh or another window)
    if method != "initialize":
        reload_runtime(force=False, emit_notifications=True)

    if method == "initialize":
        proto = params.get("protocolVersion") or "2025-03-26"
        _send_result(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {
                    "tools": {"listChanged": True},
                    "resources": {"listChanged": True},
                },
                "serverInfo": {"name": "agy-pi-flow", "version": _core.PLUGIN_VERSION},
            },
        )
        return

    if method == "ping":
        _send_result(req_id, {})
        return

    if method == "tools/list":
        _send_result(req_id, {"tools": _core.TOOLS_SPEC})
        return

    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        handler = _core.TOOL_HANDLERS.get(name)
        if handler is None:
            _send_error(req_id, -32602, f"Unknown tool: {name}")
            return
        try:
            pending_reload: dict[str, Any] | None = None
            if name == "check_plugin_update":
                res = _core.tool_check_plugin_update(arguments, runtime=_runtime_context())
            elif name == "install_plugin_update":
                res = _core.tool_install_plugin_update(arguments, runtime=_runtime_context())
                res, pending_reload = _finalize_install_result(res)
            else:
                res = handler(arguments)
            _send_result(req_id, res)
            if pending_reload:
                _emit_change_notifications(pending_reload)
        except Exception as exc:
            _send_result(req_id, {"isError": True, "content": [{"type": "text", "text": f"Tool error: {exc}"}]})
        return

    if method == "resources/list":
        _send_result(
            req_id,
            {
                "resources": [
                    {
                        "uri": _core.APP_URI,
                        "name": "Agy Pi Flow",
                        "description": "Antigravity × Pi CLI live side-pane task board for /pi-exec workflows",
                        "mimeType": _core.APP_MIME,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        )
        return

    if method == "resources/read":
        uri = params.get("uri")
        if uri != _core.APP_URI:
            _send_error(req_id, -32602, f"Unknown resource URI: {uri}")
            return
        _send_result(
            req_id,
            {
                "contents": [
                    {
                        "uri": _core.APP_URI,
                        "mimeType": _core.APP_MIME,
                        "text": _core._load_app_html(),
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        )
        return

    _send_error(req_id, -32601, f"Method not found: {method}")


def main() -> None:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(req, dict):
            handle_request(req)


_OWN_ATTRS = frozenset(
    {
        "PLUGIN_ROOT",
        "_core",
        "_updater",
        "_BOOT_SERVER_SHA",
        "_BOOT_MCP_CONFIG_SHA",
        "_WATCHED_SIG",
        "_LAST_TOOLS_DIGEST",
        "_LAST_UI_SHA",
        "_OWN_ATTRS",
        "_ProxyModule",
        "_sync_core_exports",
        "_file_sha256",
        "_file_stat",
        "_watched_signature",
        "_tools_digest",
        "_mcp_restart_required",
        "_send",
        "_send_result",
        "_send_error",
        "_send_notification",
        "_emit_change_notifications",
        "_safe_reload_module",
        "reload_runtime",
        "_runtime_context",
        "_finalize_install_result",
        "handle_request",
        "main",
    }
)


def _sync_core_exports() -> None:
    """Mirror board_core symbols into server.__dict__ so unittest.mock.patch works cleanly."""
    mod = sys.modules.get(__name__)
    if mod is None:
        return
    for name, val in _core.__dict__.items():
        if name.startswith("__") or name in _OWN_ATTRS:
            continue
        ModuleType.__setattr__(mod, name, val)


class _ProxyModule(ModuleType):
    """Forward attribute get/set for core symbols to the live reloaded board_core."""

    def __getattr__(self, name: str) -> Any:
        return getattr(_core, name)

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if not name.startswith("__") and name not in _OWN_ATTRS and hasattr(_core, name):
            setattr(_core, name, value)


if __name__ != "__main__" and __name__ in sys.modules:
    sys.modules[__name__].__class__ = _ProxyModule
    _sync_core_exports()


if __name__ == "__main__":
    main()
