#!/usr/bin/env python3
"""Reloadable core logic for Agy Pi Flow Task Board MCP Server.

Parses `.ai/sessions/<slug>.json`, `.ai/pi_exec_live_state.json`, and per-round `.jsonl`
event streams (with in-memory mtime/size caching) into a structured Pi Web-style
task board view while keeping all polling tools App-Only (zero LLM token cost).
"""

from __future__ import annotations

import copy
import difflib
import importlib.util
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))
import updater  # noqa: E402

APP_URI = "ui://agy-pi-flow/board.html"
APP_MIME = "text/html;profile=mcp-app"
DEFAULT_HTML_PATH = PLUGIN_ROOT / "ui" / "dist" / "board.html"
PLUGIN_VERSION = updater.get_current_version(PLUGIN_ROOT)
MAX_BRIEF_CHARS = 24000
MAX_TOOL_OUTPUT_CHARS = 1600
MAX_TOOL_ARGS_CHARS = 1200
MAX_STEP_TEXT_CHARS = 4000
MAX_POLL_STEPS = 120
WRITE_TOOLS = {"write", "edit", "multi_edit", "apply_patch"}

# In-memory cache: (path_str, mtime_ns, size) -> parsed round steps & texts
_JSONL_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_PI_EXEC_CACHE: tuple[tuple, Any] | None = None


def _script_signature(path: Path) -> tuple:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return (str(path), None)
    return str(path), stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


def _get_pi_exec():
    """Load the shipped CLI core lazily, reloading it when an update replaces it."""
    global _PI_EXEC_CACHE
    path = PLUGIN_ROOT / "skills" / "pi-exec" / "scripts" / "pi_exec.py"
    signature = _script_signature(path)
    if _PI_EXEC_CACHE is None or _PI_EXEC_CACHE[0] != signature:
        name = "_agy_pi_exec_config"
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None:
            raise RuntimeError("Cannot load Pi execution configuration")
        module = importlib.util.module_from_spec(spec)
        # Execute source directly: timestamp-based pyc can lag same-second updates.
        code = compile(path.read_bytes(), str(path), "exec")
        previous = sys.modules.get(name)
        sys.modules[name] = module
        try:
            exec(code, module.__dict__)
        except Exception:
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous
            raise
        _PI_EXEC_CACHE = (signature, module)
    return _PI_EXEC_CACHE[1]



def _cache_root() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    return base / "pi-exec"


def _last_run_path() -> Path:
    return _cache_root() / "last_run.json"


def _runs_path() -> Path:
    return _cache_root() / "runs.json"


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _read_text_safe(path: Path, max_chars: int = MAX_BRIEF_CHARS) -> str:
    if not path.is_file():
        return ""
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
        if len(txt) > max_chars:
            return txt[:max_chars] + f"\n\n... [truncated at {max_chars} chars]"
        return txt
    except OSError:
        return ""


def _pid_alive(pid: Any) -> bool | None:
    if not isinstance(pid, int) or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def _compact_one_line(text: str, limit: int = 160) -> str:
    s = re.sub(r"\s+", " ", text).strip()
    if len(s) > limit:
        return s[: limit - 1] + "…"
    return s


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text":
                t = blk.get("text")
                if isinstance(t, str) and t:
                    parts.append(t)
        return "\n".join(parts).strip()
    return ""


def _summarize_tool_args(tool_name: str, args: Any) -> tuple[str, str]:
    """Return (one_line_summary, formatted_full_args)."""
    if not isinstance(args, dict):
        s = str(args or "")
        return _compact_one_line(s, 120), s
    t = tool_name.lower()
    if t in ("bash", "powershell"):
        cmd = str(args.get("command") or args.get("cmd") or "")
        return _compact_one_line(cmd, 120), json.dumps(args, ensure_ascii=False, indent=2)
    if t in ("read", "write", "edit", "multi_edit", "ls"):
        p = str(args.get("path") or args.get("file_path") or args.get("filePath") or "")
        pretty = json.dumps(args, ensure_ascii=False, indent=2)
        return _compact_one_line(p, 120), pretty
    if t in ("grep", "find"):
        pat = str(args.get("pattern") or args.get("query") or "")
        p = str(args.get("path") or "")
        pretty = json.dumps(args, ensure_ascii=False, indent=2)
        return _compact_one_line(f"{pat} {p}".strip(), 120), pretty
    pretty = json.dumps(args, ensure_ascii=False, indent=2)
    return _compact_one_line(pretty, 120), pretty


def _tool_meta(name: str, args: Any) -> dict[str, Any]:
    if name == "apply_patch" and isinstance(args, str):
        args = {"patch": args}
    args = args if isinstance(args, dict) else {}
    meta: dict[str, Any] = {}
    path = args.get("path") or args.get("file_path") or args.get("filePath")
    if path:
        meta["path"] = str(path)
    start = args.get("offset") or args.get("start_line")
    if isinstance(start, int):
        meta["start_line"] = start
        if isinstance(args.get("limit"), int):
            meta["end_line"] = start + args["limit"] - 1
        elif isinstance(args.get("end_line"), int):
            meta["end_line"] = args["end_line"]
    if name in ("bash", "powershell"):
        meta["command"] = str(args.get("command") or args.get("cmd") or "")
    if name == "write":
        meta["code"] = str(args.get("content") or "")
    if name in ("edit", "multi_edit"):
        diff: list[dict[str, str]] = []
        edits = args.get("edits") if isinstance(args.get("edits"), list) else [args]
        paths = []
        for edit in edits:
            if not isinstance(edit, dict):
                continue
            edit_path = edit.get("path") or edit.get("file_path") or path
            if edit_path and str(edit_path) not in paths:
                paths.append(str(edit_path))
            old = str(edit.get("oldText", edit.get("old_string", "")))
            new = str(edit.get("newText", edit.get("new_string", "")))
            for line in difflib.ndiff(old.splitlines(), new.splitlines()):
                if line[:2] in ("+ ", "- ", "  "):
                    diff.append({"kind": {"+ ": "add", "- ": "remove", "  ": "context"}[line[:2]], "text": line[2:]})
        meta.update(diff=diff, added=sum(x["kind"] == "add" for x in diff), deleted=sum(x["kind"] == "remove" for x in diff), paths=paths)
        if paths:
            meta.setdefault("path", paths[0])
    if name == "apply_patch":
        patch = str(args.get("patch") or args.get("input") or args.get("patchText") or "")
        meta["paths"] = re.findall(r"^\*\*\* (?:Add|Update) File: (.+)$", patch, re.M)
        meta["deleted_paths"] = re.findall(r"^\*\*\* Delete File: (.+)$", patch, re.M)
        moves = re.findall(r"^\*\*\* Move to: (.+)$", patch, re.M)
        meta["paths"].extend(moves)
    return meta


def _update_tool_result(step: dict[str, Any], result: Any) -> None:
    content = result.get("content") if isinstance(result, dict) else result
    output = _extract_text(content)
    if output:
        step["output_preview"] = output
    meta = step["tool_meta"]
    if isinstance(result, dict):
        details = result.get("details") if isinstance(result.get("details"), dict) else {}
        code = result.get("exitCode", details.get("exitCode"))
        if code is not None:
            meta["exit_code"] = code
    if isinstance(content, list):
        images = []
        for index, block in enumerate(content):
            if isinstance(block, dict) and block.get("type") == "image":
                images.append({"index": index, "mimeType": str(block.get("mimeType") or "image/png"),
                    "description": str(block.get("alt") or block.get("description") or "工具返回图片"),
                    "data": str(block.get("data") or "")})
        if images:
            meta["images"] = images


def _step_preview(step: dict[str, Any]) -> dict[str, Any]:
    preview = copy.deepcopy(step)
    for field, limit, flag in (("text", MAX_STEP_TEXT_CHARS, "truncated"), ("args_full", MAX_TOOL_ARGS_CHARS, "args_truncated"), ("output_preview", MAX_TOOL_OUTPUT_CHARS, "output_truncated")):
        if field in preview:
            preview[flag] = len(preview[field]) > limit
            preview[field] = preview[field][:limit]
    meta = preview.get("tool_meta", {})
    for field in ("code", "command"):
        if field in meta:
            if len(meta[field]) > MAX_TOOL_ARGS_CHARS:
                preview["args_truncated"] = True
            meta[field] = meta[field][:MAX_TOOL_ARGS_CHARS]
    if "diff" in meta:
        diff = meta["diff"]
        budget = MAX_STEP_TEXT_CHARS
        bounded = []
        for line in diff[:120]:
            if budget <= 0:
                break
            bounded.append({**line, "text": line["text"][:budget]})
            budget -= len(line["text"])
        if bounded != diff:
            preview["args_truncated"] = True
        meta["diff"] = bounded
    if "path" in meta:
        meta["path"] = meta["path"][:MAX_TOOL_ARGS_CHARS]
    for field in ("paths", "deleted_paths"):
        if field in meta:
            original = meta[field]
            meta[field] = [path[:MAX_TOOL_ARGS_CHARS] for path in original[:30]]
            if original != meta[field]:
                preview["args_truncated"] = True
    images = meta.get("images", [])
    if len(images) > 20:
        preview["output_truncated"] = True
    meta_images = []
    for image in images[:20]:
        meta_images.append({"index": image["index"], "mimeType": image["mimeType"][:100], "description": image["description"][:240]})
        if len(image["description"]) > 240:
            preview["output_truncated"] = True
    if images:
        meta["images"] = meta_images
    return preview


def _written_files(repo: Path, steps: list[dict[str, Any]], fallback: list[str]) -> list[str]:
    writes = [s for s in steps if s.get("kind") == "tool" and s.get("name", "").lower() in WRITE_TOOLS]
    paths: list[str] = []
    if writes:
        for step in writes:
            if step.get("running") or step.get("is_error") or step.get("status") != "ok":
                continue
            meta = step.get("tool_meta") or {}
            candidates = meta.get("paths") or ([meta["path"]] if meta.get("path") else [])
            paths.extend(p for p in candidates if p not in meta.get("deleted_paths", []))
    else:
        paths = fallback
    result = []
    for name in paths:
        path = Path(name).expanduser()
        path = (repo / path).resolve() if not path.is_absolute() else path.resolve()
        try:
            relative = str(path.relative_to(repo.resolve()))
        except ValueError:
            continue
        if path.is_file() and relative not in result:
            result.append(relative)
    return result


def _parse_brief_preview(brief_text: str, fallback_name: str) -> tuple[str, str]:
    """Extract clean user-bubble headline and concise summary from brief markdown."""
    if not brief_text.strip():
        return fallback_name or "Pi Task", ""
    lines = [ln.rstrip() for ln in brief_text.split("\n")]
    title = ""
    goal_lines: list[str] = []
    in_goal = False
    for ln in lines:
        s = ln.strip()
        if not title and s.startswith("# "):
            title = s[2:].strip()
            continue
        if re.match(r"^##\s+.*(任务目标|本轮具体指令|本轮指令|目标)", s):
            in_goal = True
            continue
        if in_goal and s.startswith("## "):
            in_goal = False
            continue
        if in_goal and s and not s.startswith("<!--"):
            goal_lines.append(s)
            if len(goal_lines) >= 3:
                break
    if not title:
        for ln in lines:
            if ln.strip():
                title = ln.strip().lstrip("#").strip()
                break
    if not goal_lines:
        for ln in lines:
            s = ln.strip()
            if s and not s.startswith("#") and not s.startswith("- **"):
                goal_lines.append(s)
                if len(goal_lines) >= 2:
                    break
    # Drop trailing unclosed code fence in short preview
    cleaned_lines: list[str] = []
    in_fence = False
    for gl in goal_lines:
        if gl.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            cleaned_lines.append(gl)
    summary = "\n".join(cleaned_lines or [l for l in goal_lines if not l.startswith("```")]).strip()
    return (title or fallback_name or "Pi Task"), summary[:360]


def _format_model_display(model: str | None) -> str:
    if not model:
        return "PI AGENT"
    return re.sub(r"[-_]+", " ", model).upper()


def _settle_tool_steps(steps: list[dict[str, Any]], status: str) -> list[dict[str, Any]]:
    """Copy cached steps before closing tools whose end event was never recorded."""
    return [
        {**step, "running": False, "status": "error" if status == "error" else "interrupted", "is_error": status == "error"}
        if step.get("kind") in ("tool", "think") and step.get("running") else dict(step)
        for step in steps
    ]


def _parse_jsonl_cached(jsonl_path: Path) -> dict[str, Any]:
    """Parse Pi JSONL into structured steps, streaming text, and usage with mtime/size cache."""
    if not jsonl_path.is_file():
        return {
            "steps": [],
            "final_markdown": "",
            "streaming_markdown": "",
            "assistant_turns": 0,
            "tool_calls_count": 0,
            "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0, "cost": {"total": 0.0}},
            "error_message": None,
        }
    try:
        st = jsonl_path.stat()
        key = (str(jsonl_path), st.st_mtime_ns, st.st_size)
    except OSError:
        key = None

    if key is not None and key in _JSONL_CACHE:
        return _JSONL_CACHE[key]

    try:
        raw = jsonl_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {
            "steps": [],
            "final_markdown": "",
            "streaming_markdown": "",
            "assistant_turns": 0,
            "tool_calls_count": 0,
            "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 0, "cost": {"total": 0.0}},
            "error_message": None,
        }

    steps: list[dict[str, Any]] = []
    tool_index_by_id: dict[str, int] = {}
    assistant_turns = 0
    tool_calls_count = 0
    final_markdown = ""
    final_step_index: int | None = None
    streaming_chunks: list[str] = []
    error_message: str | None = None
    usage_total = {
        "input": 0,
        "output": 0,
        "cacheRead": 0,
        "cacheWrite": 0,
        "totalTokens": 0,
        "cost": {"total": 0.0},
    }
    turn_num = 0
    think_index: dict[str, int] = {}
    latest_request_usage: dict[str, Any] | None = None

    for event_index, raw_line in enumerate(raw.split("\n")):
        line = raw_line.rstrip("\r")
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue

        ev_type = ev.get("type")
        if ev_type == "turn_start":
            turn_num += 1
            think_index = {}
            streaming_chunks = []
        elif ev_type == "message_start":
            if (ev.get("message") or {}).get("role") == "assistant":
                think_index = {}
        elif ev_type == "message_update":
            sub = ev.get("assistantMessageEvent")
            if not isinstance(sub, dict):
                continue
            sub_type = sub.get("type")
            if sub_type in ("thinking_delta", "thinking_end"):
                block_id = str(sub.get("contentIndex", 0))
                idx = think_index.get(block_id)
                if idx is None:
                    idx = len(steps)
                    think_index[block_id] = idx
                    steps.append({"kind": "think", "id": f"think:{event_index}", "turn": turn_num, "text": "", "running": True})
                txt = sub.get("delta") if sub_type == "thinking_delta" else sub.get("content")
                if isinstance(txt, str):
                    steps[idx]["text"] = steps[idx]["text"] + txt if sub_type == "thinking_delta" else txt
                steps[idx]["running"] = sub_type != "thinking_end"
                if sub_type == "thinking_end":
                    think_index.pop(block_id, None)
            elif sub_type == "text_delta":
                delta = sub.get("delta")
                if isinstance(delta, str):
                    streaming_chunks.append(delta)
                    error_message = None
            elif sub_type == "text_end":
                txt = sub.get("content")
                if isinstance(txt, str) and txt.strip():
                    streaming_chunks = [txt.strip()]
                    error_message = None
        elif ev_type == "tool_execution_start":
            error_message = None
            tool_calls_count += 1
            tname = str(ev.get("toolName") or "tool")
            call_id = str(ev.get("toolCallId") or f"call_{tool_calls_count}")
            args_summary, args_full = _summarize_tool_args(tname, ev.get("args"))
            item = {
                "kind": "tool",
                "turn": turn_num,
                "id": call_id,
                "name": tname,
                "args_summary": args_summary,
                "args_full": args_full,
                "tool_meta": _tool_meta(tname.lower(), ev.get("args")),
                "output_preview": "",
                "is_error": False,
                "duration_ms": None,
                "running": True,
                "status": "running",
            }
            tool_index_by_id[call_id] = len(steps)
            steps.append(item)
        elif ev_type == "tool_execution_update":
            call_id = str(ev.get("toolCallId") or "")
            idx = tool_index_by_id.get(call_id)
            if idx is not None:
                _update_tool_result(steps[idx], ev.get("partialResult"))
        elif ev_type == "tool_execution_end":
            call_id = str(ev.get("toolCallId") or "")
            idx = tool_index_by_id.get(call_id)
            if idx is not None:
                steps[idx]["running"] = False
                steps[idx]["is_error"] = bool(ev.get("isError"))
                steps[idx]["status"] = "error" if steps[idx]["is_error"] else "ok"
                steps[idx]["duration_ms"] = ev.get("durationMs")
                _update_tool_result(steps[idx], ev.get("result"))
                if ev.get("exitCode") is not None:
                    steps[idx]["tool_meta"]["exit_code"] = ev["exitCode"]
        elif ev_type == "message_end":
            msg = ev.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                assistant_turns += 1
                for idx in think_index.values():
                    steps[idx]["running"] = False
                think_index = {}
                stop_reason = msg.get("stopReason")
                err = msg.get("errorMessage")
                if isinstance(err, str) and err.strip():
                    err_clean = err.strip()
                    error_message = err_clean
                    steps.append({"kind": "error", "turn": turn_num, "text": err_clean[:500]})
                elif stop_reason == "error":
                    error_message = "Assistant returned an error"
                    steps.append({"kind": "error", "turn": turn_num, "text": error_message})
                else:
                    # Subsequent healthy assistant turn cleared earlier transient error
                    error_message = None
                u = msg.get("usage")
                if isinstance(u, dict):
                    latest_request_usage = {k: int(u.get(k) or 0) for k in ("input", "cacheRead", "cacheWrite")}
                    for k in ("input", "output", "cacheRead", "cacheWrite", "totalTokens"):
                        v = u.get(k)
                        if isinstance(v, (int, float)):
                            usage_total[k] += int(v)
                    c = u.get("cost")
                    if isinstance(c, dict) and isinstance(c.get("total"), (int, float)):
                        usage_total["cost"]["total"] = round(usage_total["cost"]["total"] + float(c["total"]), 6)
                txt = _extract_text(msg.get("content")) or "".join(streaming_chunks).strip()
                if txt:
                    # Keep every completed text in event order; only the latest final
                    # is moved out of the process drawer after parsing finishes.
                    steps.append({"kind": "commentary", "turn": turn_num, "text": txt})
                    if stop_reason != "toolUse":
                        final_markdown = txt
                        final_step_index = len(steps) - 1
                    else:
                        final_markdown = ""
                        final_step_index = None
                streaming_chunks = []
        elif ev_type in ("auto_retry_start", "auto_retry_end"):
            if ev_type == "auto_retry_start":
                text = str(ev.get("errorMessage") or ev.get("reason") or "自动重试开始")
            else:
                text = "自动重试成功" if ev.get("success") else str(ev.get("finalError") or "自动重试结束")
                if ev.get("success"):
                    error_message = None
                elif ev.get("finalError"):
                    error_message = str(ev["finalError"])
            steps.append({"kind": "retry_warn", "turn": turn_num, "text": text, "event": ev_type})
        elif ev_type in ("compaction", "auto_compaction_start", "auto_compaction_end"):
            text = str(ev.get("summary") or ev.get("errorMessage") or ("上下文压缩开始" if ev_type.endswith("start") else "上下文压缩结束"))
            steps.append({"kind": "compaction", "turn": turn_num, "text": text, "event": ev_type})
        elif ev_type == "agent_end":
            steps = _settle_tool_steps(steps, "error" if error_message else "interrupted")
        elif ev_type == "error":
            err = ev.get("message") or ev.get("error")
            if err:
                error_message = str(err).strip()
                steps.append({"kind": "error", "turn": turn_num, "text": error_message[:500]})

    streaming_markdown = "".join(streaming_chunks).strip()
    for index, step in enumerate(steps):
        step.setdefault("id", f"step:{index}")
    if final_step_index is not None and not streaming_markdown:
        steps.pop(final_step_index)
    result = {
        "steps": steps,
        "latest_request_usage": latest_request_usage,
        "final_markdown": final_markdown,
        "streaming_markdown": streaming_markdown,
        "assistant_turns": assistant_turns,
        "tool_calls_count": tool_calls_count,
        "usage": usage_total,
        "error_message": error_message,
    }
    if key is not None:
        if len(_JSONL_CACHE) > 40:
            _JSONL_CACHE.clear()
        _JSONL_CACHE[key] = result
    return result


def _resolve_repo(repo_arg: str | None) -> tuple[Path | None, dict[str, Any] | None]:
    last_run = _read_json(_last_run_path())
    if repo_arg and isinstance(repo_arg, str) and repo_arg.strip():
        p = Path(repo_arg).expanduser().resolve()
        if p.is_dir():
            return p, last_run
        return None, last_run
    if last_run and last_run.get("repo"):
        p = Path(str(last_run["repo"])).expanduser().resolve()
        if p.is_dir():
            return p, last_run
    return None, last_run


def _sum_usage(usages: list[dict[str, Any]]) -> dict[str, Any]:
    total: dict[str, Any] = {k: 0 for k in ("input", "output", "cacheRead", "cacheWrite", "totalTokens")}
    total["cost"] = 0.0
    for usage in usages:
        for key in ("input", "output", "cacheRead", "cacheWrite", "totalTokens"):
            total[key] += int(usage.get(key) or 0)
        cost = usage.get("cost") or 0
        total["cost"] += float(cost.get("total", 0) if isinstance(cost, dict) else cost)
    total["cost"] = round(total["cost"], 6)
    return total


def _resolve_speed(
    source: dict[str, Any],
    usage: dict[str, Any],
    *,
    is_live: bool = False,
    duration_sec: Any = None,
) -> dict[str, Any]:
    raw_speed = source.get("speed") if isinstance(source.get("speed"), dict) else None
    tps_val = raw_speed.get("tokens_per_sec") if raw_speed else source.get("tokens_per_sec")
    gen_dur = raw_speed.get("gen_duration_sec") if raw_speed else source.get("gen_duration_sec")
    if isinstance(tps_val, (int, float)) and not isinstance(tps_val, bool) and tps_val > 0:
        mode = str((raw_speed or {}).get("mode") or "avg")
        if not is_live:
            mode = "avg"
        elif mode == "live":
            updated = (raw_speed or {}).get("updated_epoch")
            if isinstance(updated, (int, float)) and (time.time() - float(updated)) > 6.0:
                mode = "avg"
        else:
            mode = "avg"
        return {
            "tokens_per_sec": round(float(tps_val), 1),
            "mode": mode,
            "gen_duration_sec": round(float(gen_dur), 3) if isinstance(gen_dur, (int, float)) and gen_dur > 0 else None,
        }
    out_tok = int(usage.get("output") or 0)
    denom = gen_dur if isinstance(gen_dur, (int, float)) and gen_dur > 0 else (duration_sec if isinstance(duration_sec, (int, float)) and duration_sec > 0 else None)
    if out_tok > 0 and denom:
        return {
            "tokens_per_sec": round(out_tok / max(0.1, float(denom)), 1),
            "mode": "avg",
            "gen_duration_sec": round(float(denom), 3),
        }
    return {"tokens_per_sec": None, "mode": "idle", "gen_duration_sec": None}


def _context_usage(latest: dict[str, Any]) -> dict[str, Any] | None:
    usage = latest.get("latest_request_usage")
    if not isinstance(usage, dict):
        return None
    used = sum(int(usage.get(key) or 0) for key in ("input", "cacheRead", "cacheWrite"))
    paths = []
    if os.environ.get("PI_CODING_AGENT_DIR"):
        paths.append(Path(os.environ["PI_CODING_AGENT_DIR"]).expanduser() / "models.json")
    paths.append(Path.home() / ".pi" / "agent" / "models.json")
    for path in paths:
        config = _read_json(path) or {}
        providers = config.get("providers")
        provider = providers.get(latest.get("provider"), {}) if isinstance(providers, dict) else {}
        models = provider.get("models", []) if isinstance(provider, dict) else []
        if not isinstance(models, list):
            continue
        for model in models:
            if isinstance(model, dict) and model.get("id") == latest.get("model"):
                capacity = model.get("contextWindow")
                if isinstance(capacity, (int, float)) and not isinstance(capacity, bool) and capacity > 0:
                    return {"used": used, "capacity": capacity, "percent": round(100 * used / capacity, 1)}
    return {"used": used, "capacity": None, "percent": None}


def _updated_epoch(record: dict[str, Any], fallback: float = 0.0) -> float:
    value = record.get("updated_at") or record.get("started_at")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return fallback


def _task_slug(value: Any) -> str | None:
    if isinstance(value, str) and value and Path(value).name == value and value not in (".", ".."):
        return value
    return None


def _live_states(repo: Path) -> dict[str, dict[str, Any]]:
    """Per-task files are authoritative; the legacy mirror only fills missing slugs."""
    states: dict[str, dict[str, Any]] = {}
    for path in sorted((repo / ".ai" / "live").glob("*.json")):
        state = _read_json(path)
        if state and _task_slug(state.get("slug")) == path.stem:
            states[path.stem] = state
    legacy = _read_json(repo / ".ai" / "pi_exec_live_state.json")
    if legacy and (slug := _task_slug(legacy.get("slug"))) and not (repo / ".ai" / "live" / f"{slug}.json").is_file():
        states.setdefault(slug, legacy)
    return states


def _select_live_state(repo: Path, slug: str | None) -> dict[str, Any] | None:
    if slug:
        if not _task_slug(slug):
            return None
        path = repo / ".ai" / "live" / f"{slug}.json"
        state = _read_json(path)
        if path.is_file():
            return state if state and state.get("slug") == slug else None
        legacy = _read_json(repo / ".ai" / "pi_exec_live_state.json")
        return legacy if legacy and legacy.get("slug") == slug else None
    states = _live_states(repo)
    def priority(state: dict[str, Any]) -> tuple[bool, float]:
        path = repo / ".ai" / "live" / f"{state['slug']}.json"
        if not path.is_file():
            path = repo / ".ai" / "pi_exec_live_state.json"
        try:
            modified = path.stat().st_mtime
        except OSError:
            modified = 0.0
        return state.get("status") == "running" and _pid_alive(state.get("pid")) is True, _updated_epoch(state, modified)
    return max(states.values(), key=priority) if states else None


def _registered_runs() -> list[dict[str, Any]]:
    runs = []
    for record in (_read_json(_runs_path()) or {}).values():
        if not isinstance(record, dict) or not isinstance(record.get("repo"), str):
            continue
        slug = _task_slug(record.get("slug"))
        repo = Path(record["repo"]).expanduser().resolve()
        if not slug or not repo.is_dir():
            continue
        live = _select_live_state(repo, slug)
        merged = {**record, **(live or {}), "repo": str(repo), "slug": slug}
        running = merged.get("status") == "running" and _pid_alive(merged.get("pid")) is True
        status = "interrupted" if merged.get("status") == "running" and not running else merged.get("status")
        runs.append({"repo": str(repo), "slug": slug, "round": merged.get("round") or 1,
            "status": status, "running": running, "conversation_id": merged.get("conversation_id"),
            # Routing order follows lifecycle publication, not token arrival order.
            "updated_at": record.get("updated_at") or merged.get("updated_at") or merged.get("started_at")})
    return sorted(runs, key=lambda row: (row["running"], _updated_epoch(row)), reverse=True)


def _collect_active_runs() -> list[dict[str, Any]]:
    cutoff = time.time() - 86400
    return [row for row in _registered_runs() if row["running"] or _updated_epoch(row) >= cutoff]


def _repo_conversation_tasks(repo: Path, conversation_id: str) -> list[dict[str, Any]]:
    """Find tasks inside `repo` that belong strictly to `conversation_id`."""
    states: dict[str, dict[str, Any]] = {}
    for path in sorted((repo / ".ai" / "sessions").glob("*.json")):
        state = _read_json(path)
        if state and state.get("conversation_id") == conversation_id and (slug := _task_slug(state.get("slug") or path.stem)):
            states[slug] = dict(state)
    active = _read_json(repo / ".ai" / "pi_exec_session.json")
    if active and active.get("conversation_id") == conversation_id and (slug := _task_slug(active.get("slug"))):
        states.setdefault(slug, dict(active))
    for slug, state in _live_states(repo).items():
        if state.get("conversation_id") == conversation_id:
            states[slug] = {**states.get(slug, {}), **state}
    rows: list[dict[str, Any]] = []
    for slug, st in states.items():
        running = st.get("status") == "running" and _pid_alive(st.get("pid")) is True
        rows.append({
            "repo": str(repo),
            "slug": slug,
            "round": st.get("round") or len(st.get("rounds") or []) or 1,
            "status": "interrupted" if st.get("status") == "running" and not running else st.get("status"),
            "running": running,
            "conversation_id": conversation_id,
            "updated_at": st.get("updated_at") or st.get("started_at"),
        })
    return sorted(rows, key=lambda row: (row["running"], _updated_epoch(row)), reverse=True)


def _collect_tasks(repo: Path, *, conversation_id: str | None = None,
                   pipeline_state: dict[str, Any] | None = None) -> dict[str, Any]:
    states: dict[str, dict[str, Any]] = {}
    for path in sorted((repo / ".ai" / "sessions").glob("*.json")):
        state = _read_json(path)
        if not state or not (slug := _task_slug(state.get("slug") or path.stem)):
            continue
        if conversation_id and state.get("conversation_id") != conversation_id:
            continue
        states[slug] = state
    active = _read_json(repo / ".ai" / "pi_exec_session.json")
    if active and (slug := _task_slug(active.get("slug"))):
        if not conversation_id or active.get("conversation_id") == conversation_id:
            states.setdefault(slug, active)
    for slug, state in _live_states(repo).items():
        if conversation_id and state.get("conversation_id") != conversation_id:
            continue
        states[slug] = {**states.get(slug, {}), **state}

    tasks: list[dict[str, Any]] = []
    stages = []
    pipeline_id = ((pipeline_state or {}).get('pipeline') or {}).get('id')
    bound = conversation_id or (pipeline_state or {}).get('conversation_id')
    grand_tokens = 0
    grand_cost = 0.0
    for slug, st in sorted(states.items(), key=lambda item: _updated_epoch(item[1]), reverse=True):
        summary, rounds = _build_chat_rounds(repo, slug, conversation_id=conversation_id)
        # Reuse the reconciled latest round; also support summary-only session files.
        if pipeline_id and not summary and st.get('status'):
            running = st['status'] == 'running' and _pid_alive(st.get('pid')) is not False
            summary = dict(_round_identity(st, None), round=st.get('round') or 1, running=running,
                           status='interrupted' if st['status'] == 'running' and not running else st['status'])
        if (pipeline_id and summary and (summary.get('pipeline') or {}).get('id') == pipeline_id
                and summary.get('conversation_id') == bound):
            agent = summary.get('agent') or {}
            stage = summary['pipeline']['stage']
            created = st.get('created_at') or (rounds and rounds[0].get('started_at')) or st.get('updated_at')
            sort_key = ({'plan': 0, 'work': 1, 'review': 2}.get(stage, 3), _updated_epoch({'updated_at': created}), slug)
            stages.append((sort_key, {
                'slug': slug, 'stage': stage, 'agent_id': agent.get('id'), 'agent_name': agent.get('name'),
                'agent_color': agent.get('color'), 'status': summary['status'], 'running': summary['running'],
                'round': summary['round'], 'updated_at': st.get('updated_at') or (rounds[-1] if rounds else st).get('finished_at'),
            }))
        if conversation_id and not rounds:
            continue
        usage = _sum_usage([r["usage"] for r in rounds])
        last_r = rounds[-1] if rounds else {}
        tot_dur = round(sum(float(r.get("duration_sec") or 0.0) for r in rounds), 2)
        tot_toks = usage["totalTokens"]
        tot_cost = usage["cost"]
        grand_tokens += tot_toks
        grand_cost = round(grand_cost + tot_cost, 6)
        model_fields = {key: last_r.get(key) or st.get(key) for key in ("provider", "model", "effort")}
        tasks.append(
            {
                "slug": slug,
                "session_id": st.get("session_id"),
                **model_fields,
                "locked": f"{model_fields['provider']}/{model_fields['model']}:{model_fields['effort']}",
                "rounds_count": len(rounds),
                "last_status": last_r.get("status"),
                "head_changed": any(bool(r.get("head_changed")) for r in rounds if isinstance(r, dict)),
                "duration_sec": tot_dur,
                "total_tokens": tot_toks,
                "total_cost": tot_cost,
                "usage": usage,
                "updated_at": st.get("updated_at"),
            }
        )
    return {
        "repo": str(repo),
        'tasks_count': len(tasks),
        **({'pipeline_stages': [row for _, row in sorted(stages)]} if pipeline_id else {}),
        "grand_tokens": grand_tokens,
        "grand_cost": grand_cost,
        "tasks": tasks,
        "usage": _sum_usage([task["usage"] for task in tasks]),
    }


def _safe_ai_file(repo: Path, path_str: Any) -> Path | None:
    if not isinstance(path_str, str) or not path_str.strip():
        return None
    p = Path(path_str).expanduser().resolve()
    ai_root = (repo / ".ai").resolve()
    try:
        p.relative_to(ai_root)
    except ValueError:
        return None
    return p if p.is_file() else None


def _normalize_diff_stat(raw: Any) -> dict[str, Any]:
    def count(value):
        return value if type(value) is int and value >= 0 else None

    if raw is None:
        raw = {'total_files': 0, 'total_added': 0, 'total_deleted': 0}
    raw = raw if isinstance(raw, dict) else {}
    files = raw.get('files')
    return {
        'files': [dict(path=row['path'], added=count(row.get('added')), deleted=count(row.get('deleted')),
                       binary=row.get('binary') is True)
                  for row in files if isinstance(row, dict) and isinstance(row.get('path'), str)]
                 if isinstance(files, list) else [],
        **{key: count(raw.get(key)) for key in ('total_files', 'total_added', 'total_deleted')},
        'truncated': raw.get('truncated') is True,
    }


def _round_identity(record: dict, session: dict | None) -> dict:
    """Expose only board metadata, never the prompt, snapshot path or arbitrary session keys."""
    session = session or {}
    agent = record.get('agent', session.get('agent'))
    pipeline = record.get('pipeline', session.get('pipeline'))
    violation = (record.get('status') == 'mutation_violation' or record.get('mutation_violation') is True
                 or (not record.get('status') and session.get('mutation_violation') is True))
    if isinstance(agent, dict) and isinstance(agent.get('id'), str):
        violation = violation or (agent.get('mutation_violation') is True and ('agent' in record or not record.get('status')))
        agent = {key: agent.get(key) for key in ('id', 'name', 'color', 'builtin', 'sandbox',
                                                 'routing_mode', 'routing_reason', 'forbid_mutations')}
        agent['sandbox'] = agent['sandbox'] or record.get('sandbox') or session.get('sandbox')
        if agent['forbid_mutations'] is None:
            agent['forbid_mutations'] = agent['sandbox'] in ('audit', 'read-only')
        agent['mutation_violation'] = violation
    else:
        agent = None
    if isinstance(pipeline, dict):
        pipeline = {k: pipeline.get(k) if isinstance(pipeline.get(k), str) else None for k in ('id', 'stage')}
    else:
        pipeline = None
    return {'agent': agent, 'pipeline': pipeline, 'mutation_violation': violation,
            'mutation_check_skipped': record.get('mutation_check_skipped',
                                                 session.get('mutation_check_skipped') if not record.get('status') else False) is True,
            'conversation_id': record.get('conversation_id', session.get('conversation_id'))}


def _build_chat_rounds(
    repo: Path,
    slug: str | None,
    *,
    full_steps: bool = False,
    conversation_id: str | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Build the full multi-round Pi Web conversation thread + latest state."""
    if slug and not _task_slug(slug):
        return None, []
    live_state = _select_live_state(repo, slug)
    if conversation_id and live_state and live_state.get("conversation_id") != conversation_id:
        live_state = None
    live_matches = bool(live_state)

    eff_slug = slug or (str(live_state.get("slug") or "") if live_state else None)
    session_state: dict[str, Any] | None = None
    if eff_slug:
        session_state = _read_json(repo / ".ai" / "sessions" / f"{eff_slug}.json")
        if conversation_id and session_state and session_state.get("conversation_id") != conversation_id:
            session_state = None
        if session_state is None:
            active_cand = _read_json(repo / ".ai" / "pi_exec_session.json")
            # Only use active session fallback when its slug (and conversation if scoped) matches!
            if (
                active_cand
                and str(active_cand.get("slug") or "") == eff_slug
                and (not conversation_id or active_cand.get("conversation_id") == conversation_id)
            ):
                session_state = active_cand
    else:
        active_cand = _read_json(repo / ".ai" / "pi_exec_session.json")
        if active_cand and (not conversation_id or active_cand.get("conversation_id") == conversation_id):
            session_state = active_cand
            eff_slug = str(session_state.get("slug") or "")

    # One record per round. A terminal session record is committed history and
    # wins over a stale live writer; otherwise live fields overlay the session.
    session_rounds: dict[int, dict[str, Any]] = {}
    if session_state and isinstance(session_state.get("rounds"), list):
        for index, record in enumerate(session_state["rounds"], 1):
            if isinstance(record, dict):
                if conversation_id and record.get('conversation_id', session_state.get('conversation_id')) != conversation_id:
                    continue
                rnum = int(record.get("round") or index)
                session_rounds[rnum] = {**session_rounds.get(rnum, {}), **record, "round": rnum}
    live_round_num = int(live_state.get("round") or 1) if live_matches and live_state else None
    recorded_live = session_rounds.get(live_round_num)
    if recorded_live is not None and live_state is not None:
        if (recorded_live.get("status") or "ok") != "running":
            # Fill absent metadata from live, retaining the committed outcome.
            session_rounds[live_round_num] = {
                **live_state,
                **recorded_live,
                "status": recorded_live.get("status") or "ok",
                "artifacts": {**(live_state.get("artifacts") or {}), **(recorded_live.get("artifacts") or {})},
            }
            live_matches = False
        else:
            live_state = {
                **recorded_live,
                **live_state,
                "artifacts": {**(recorded_live.get("artifacts") or {}), **(live_state.get("artifacts") or {})},
            }
            del session_rounds[live_round_num]

    # Check if live_state process is actually running
    live_running = False
    if live_matches and live_state is not None:
        if live_state.get("status") == "running":
            alive = _pid_alive(live_state.get("pid"))
            live_state["process_alive"] = alive
            if alive is False:
                live_state["status"] = "interrupted"
            else:
                live_running = True
        else:
            live_state["process_alive"] = False

    chat_rounds: list[dict[str, Any]] = []
    recorded_round_nums: set[int] = set()

    # 1. Completed rounds from session state
    if session_state and isinstance(session_state.get("rounds"), list):
        locked_provider = session_state.get("provider")
        locked_model = session_state.get("model")
        locked_effort = session_state.get("effort")
        for r in session_rounds.values():
            if not isinstance(r, dict):
                continue
            rnum = int(r.get("round") or len(chat_rounds) + 1)
            recorded_round_nums.add(rnum)
            art = r.get("artifacts") if isinstance(r.get("artifacts"), dict) else {}
            brief_p = _safe_ai_file(repo, r.get("brief_file"))
            brief_full = _read_text_safe(brief_p) if brief_p else ""
            brief_title, brief_summary = _parse_brief_preview(brief_full, Path(str(r.get("brief_file") or "")).name)

            jsonl_p = _safe_ai_file(repo, art.get("jsonl"))
            parsed = _parse_jsonl_cached(jsonl_p) if jsonl_p else None
            last_md_p = _safe_ai_file(repo, art.get("last_md"))
            last_md = _read_text_safe(last_md_p) if last_md_p else ""

            usage = {**(parsed["usage"] if parsed else {}), **(r.get("usage") or {})}
            tool_calls_dict = r.get("tool_calls") or {}
            tool_total = parsed["tool_calls_count"] if parsed else sum(int(v) for v in tool_calls_dict.values())
            steps = parsed["steps"] if parsed else []
            streaming_md = parsed["streaming_markdown"] if parsed else ""
            final_md = (streaming_md or (parsed["final_markdown"] if parsed and parsed["final_markdown"] else last_md)).strip()
            model_id = r.get("observed_model") or locked_model

            round_usage = {
                "input": int(usage.get("input") or 0),
                "output": int(usage.get("output") or 0),
                "cacheWrite": int(usage.get("cacheWrite") or 0),
                "cacheRead": int(usage.get("cacheRead") or 0),
                "totalTokens": int(usage.get("totalTokens") or 0),
                "cost": float(((usage.get("cost") or {}).get("total")) or 0.0),
            }
            chat_rounds.append(
                {
                    **_round_identity(r, session_state),
                    "round": rnum,
                    "command": r.get("command") or ("start" if rnum == 1 else "resume"),
                    "status": r.get("status") or "ok",
                    "running": r.get("status") == "running",
                    "started_at": r.get("started_at"),
                    "finished_at": r.get("finished_at"),
                    "started_epoch": None,
                    "duration_sec": r.get("duration_sec"),
                    "speed": _resolve_speed(r, round_usage, is_live=(r.get("status") == "running"), duration_sec=r.get("duration_sec")),
                    "brief_name": Path(str(r.get("brief_file") or "")).name,
                    "brief_title": brief_title,
                    "brief_summary": brief_summary,
                    "brief_full": brief_full,
                    "model_display": _format_model_display(model_id),
                    "provider": r.get("observed_provider") or locked_provider,
                    "model": model_id,
                    "effort": r.get("observed_effort") or locked_effort,
                    "model_confirmed": r.get("model_confirmed"),
                    "steps": steps,
                    "latest_request_usage": parsed.get("latest_request_usage") if parsed else None,
                    "context": _context_usage({"latest_request_usage": parsed.get("latest_request_usage") if parsed else None, "provider": locked_provider, "model": locked_model}),
                    "messages_count": sum(step.get("kind") in ("think", "commentary") for step in steps),
                    "turns_total": int(r.get("assistant_turns") or (parsed["assistant_turns"] if parsed else 0)),
                    "tool_calls_count": tool_total,
                    "final_markdown": final_md,
                    "streaming_markdown": streaming_md,
                    "error_message": (
                        parsed["error_message"]
                        if parsed is not None and r.get('status') != 'mutation_violation' and r.get("stop_reason") == "stop" and r.get("process_exit_code") == 0
                        else (r.get("error_message") or (parsed["error_message"] if parsed else None))
                    ),
                    "usage": round_usage,
                    "head_changed": bool(r.get("head_changed")),
                    "commits_created": r.get("commits_created") or [],
                    "files_changed": r.get("files_changed") or [],
                    "diff_stat": _normalize_diff_stat(r.get("diff_stat")),
                    "tool_touched_paths": r.get("tool_touched_paths") or [],
                    "tool_calls": tool_calls_dict,
                }
            )

    # 2. Active in-progress round from live_state.json (not yet committed to session rounds)
    if live_matches and live_state is not None:
        lr_num = int(live_state.get("round") or 1)
        if live_running or lr_num not in recorded_round_nums:
            art = live_state.get("artifacts") if isinstance(live_state.get("artifacts"), dict) else {}
            brief_p = _safe_ai_file(repo, live_state.get("brief_file"))
            brief_full = _read_text_safe(brief_p) if brief_p else ""
            brief_title, brief_summary = _parse_brief_preview(brief_full, str(live_state.get("brief_name") or ""))

            jsonl_p = _safe_ai_file(repo, art.get("jsonl"))
            parsed = _parse_jsonl_cached(jsonl_p) if jsonl_p else None
            locked = {
                "provider": (session_state or {}).get("provider"),
                "model": (session_state or {}).get("model"),
                "effort": (session_state or {}).get("effort"),
                **(live_state.get("locked") if isinstance(live_state.get("locked"), dict) else {}),
            }
            obs = live_state.get("observed") if isinstance(live_state.get("observed"), dict) else {}
            usage = {**(parsed["usage"] if parsed else {}), **(live_state.get("usage") or {})}
            tool_calls_dict = live_state.get("tool_calls") or {}
            tool_total = parsed["tool_calls_count"] if parsed else sum(int(v) for v in tool_calls_dict.values())
            steps = parsed["steps"] if parsed else []
            live_md = ""
            if parsed:
                live_md = parsed["streaming_markdown"] or parsed["final_markdown"]
            # Never duplicate truncated tool-use commentary into final_markdown while actively running
            if not live_md and not live_running:
                last_p = _safe_ai_file(repo, art.get("last_md"))
                live_md = _read_text_safe(last_p) if last_p else str(live_state.get("last_text_preview") or "")
            model_id = obs.get("model") or locked.get("model")

            live_usage = {
                "input": int(usage.get("input") or 0),
                "output": int(usage.get("output") or 0),
                "cacheWrite": int(usage.get("cacheWrite") or 0),
                "cacheRead": int(usage.get("cacheRead") or 0),
                "totalTokens": int(usage.get("totalTokens") or 0),
                "cost": float(((usage.get("cost") or {}).get("total")) or 0.0),
            }
            live_elapsed = (
                max(0.1, time.time() - float(live_state["started_epoch"]))
                if live_running and isinstance(live_state.get("started_epoch"), (int, float))
                else live_state.get("duration_sec")
            )
            chat_rounds.append(
                {
                    **_round_identity(live_state, session_state),
                    "round": lr_num,
                    "command": live_state.get("command") or ("start" if lr_num == 1 else "resume"),
                    "status": live_state.get("status") or "running",
                    "running": live_running,
                    "started_at": live_state.get("started_at"),
                    "finished_at": None if live_running else live_state.get("updated_at"),
                    "started_epoch": live_state.get("started_epoch"),
                    "duration_sec": live_state.get("duration_sec"),
                    "speed": _resolve_speed(live_state, live_usage, is_live=live_running, duration_sec=live_elapsed),
                    "brief_name": str(live_state.get("brief_name") or ""),
                    "brief_title": brief_title,
                    "brief_summary": brief_summary,
                    "brief_full": brief_full,
                    "model_display": _format_model_display(model_id),
                    "provider": obs.get("provider") or locked.get("provider"),
                    "model": model_id,
                    "effort": obs.get("effort") or locked.get("effort"),
                    "model_confirmed": live_state.get("model_confirmed"),
                    "active_tool": live_state.get("active_tool"),
                    "steps": steps,
                    "latest_request_usage": parsed.get("latest_request_usage") if parsed else None,
                    "context": _context_usage({"latest_request_usage": parsed.get("latest_request_usage") if parsed else None, "provider": locked.get("provider"), "model": locked.get("model")}),
                    "messages_count": sum(step.get("kind") in ("think", "commentary") for step in steps),
                    "turns_total": int(live_state.get("current_turn") or (parsed["assistant_turns"] if parsed else 0)),
                    "tool_calls_count": tool_total,
                    "final_markdown": live_md,
                    "streaming_markdown": parsed["streaming_markdown"] if parsed else "",
                    "error_message": (
                        parsed["error_message"]
                        if parsed is not None and live_running
                        else (live_state.get("error_message") or (parsed["error_message"] if parsed else None))
                    ),
                    "usage": live_usage,
                    "head_changed": bool(live_state.get("head_changed")),
                    "commits_created": live_state.get("commits_created") or [],
                    "files_changed": live_state.get("files_changed") or [],
                    "diff_stat": _normalize_diff_stat(live_state.get("diff_stat")),
                    "tool_touched_paths": live_state.get("tool_touched_paths") or [],
                    "tool_calls": tool_calls_dict,
                }
            )

    chat_rounds.sort(key=lambda item: item["round"])
    for item in chat_rounds:
        if not item["running"]:
            item["steps"] = _settle_tool_steps(item["steps"], item["status"])
            item["active_tool"] = None
        item["written_files"] = _written_files(repo, item["steps"], item["files_changed"])
        item["steps_total"] = len(item["steps"])
        item["steps_omitted"] = max(0, len(item["steps"]) - MAX_POLL_STEPS) if not full_steps else 0
        if not full_steps:
            item["steps"] = [_step_preview(step) for step in item["steps"][-MAX_POLL_STEPS:]]

    # Synthesize top-level summary state from live_state or latest round
    latest = chat_rounds[-1] if chat_rounds else None
    summary_state: dict[str, Any] | None = None
    if latest is not None:
        u = latest["usage"]
        cache_pct = round(100.0 * u["cacheRead"] / max(1, u["input"] + u["cacheRead"]), 1) if (u["input"] + u["cacheRead"]) > 0 else 0.0
        summary_state = {
            "repo": str(repo),
            "slug": eff_slug or "default",
            "session_id": (live_state.get("session_id") if live_matches and live_state else None)
            or (session_state.get("session_id") if session_state else None),
            'conversation_id': latest['conversation_id'],
            'agent': latest['agent'], 'pipeline': latest['pipeline'],
            'mutation_violation': latest['mutation_violation'],
            'mutation_check_skipped': latest['mutation_check_skipped'],
            "round": latest["round"],
            "status": latest["status"],
            "running": latest["running"],
            "started_epoch": latest.get("started_epoch"),
            "duration_sec": latest.get("duration_sec"),
            "model_display": latest["model_display"],
            "locked": {
                "provider": latest["provider"],
                "model": latest["model"],
                "effort": latest["effort"],
            },
            "model_confirmed": latest["model_confirmed"],
            "active_tool": latest.get("active_tool"),
            "current_turn": latest["turns_total"],
            "usage": u,
            "cache_hit_pct": cache_pct,
            "speed": latest.get("speed"),
            "head_changed": latest["head_changed"],
            "commits_created": latest["commits_created"],
            "files_changed": latest["files_changed"],
            "diff_stat": latest["diff_stat"],
            "tool_touched_paths": latest["tool_touched_paths"],
            "tool_calls": latest["tool_calls"],
            "error_message": latest["error_message"],
            "written_files": latest["written_files"],
            "context": latest["context"],
        }

    return summary_state, chat_rounds


def _build_monitor_payload(
    *,
    repo_arg: str | None,
    slug_arg: str | None,
    auto_follow: bool,
    pinned_repo: bool = False,
    pinned_slug: bool = False,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    last_run = _read_json(_last_run_path())
    registered = _registered_runs()
    cutoff = time.time() - 86400
    active_runs = [row for row in registered if row["running"] or _updated_epoch(row) >= cutoff]
    following = auto_follow and not conversation_id
    pinned_repo = (pinned_repo or bool(repo_arg)) and not following
    pinned_slug = (pinned_slug or bool(slug_arg)) and not following
    pinned_conversation = bool(conversation_id)
    slug = slug_arg
    repo: Path | None = None
    unresolved_conversation = False
    unbound = False
    if following:
        match = next((row for row in registered if row["running"]), None)
        if match:
            repo, slug = Path(match["repo"]), match["slug"]
        else:
            last_repo = (last_run or {}).get("repo")
            if isinstance(last_repo, str) and last_repo and Path(last_repo).expanduser().is_dir():
                repo = Path(last_repo).expanduser().resolve()
                slug = str(last_run.get("slug") or "") or None
            else:
                repo, _ = _resolve_repo(repo_arg)
                slug = slug_arg
    elif conversation_id:
        # Strict conversation isolation: never fall back to tasks from other conversations.
        active_runs = [row for row in active_runs if row.get("conversation_id") == conversation_id]
        requested_repo = str(Path(repo_arg).expanduser().resolve()) if repo_arg else None
        requested_repo_path = Path(requested_repo) if requested_repo and Path(requested_repo).is_dir() else None
        match = next(
            (
                row for row in registered
                if row.get("conversation_id") == conversation_id
                and (not requested_repo or row["repo"] == requested_repo)
                and (not slug_arg or row["slug"] == slug_arg)
            ),
            None,
        )
        if match is None and requested_repo_path is not None:
            repo_matches = _repo_conversation_tasks(requested_repo_path, conversation_id)
            match = next(
                (row for row in repo_matches if not slug_arg or row["slug"] == slug_arg),
                None,
            )
        if match:
            repo, slug = Path(match["repo"]), match["slug"]
        else:
            repo = requested_repo_path
            unresolved_conversation = True
    elif repo_arg and slug_arg:
        repo, _ = _resolve_repo(repo_arg)
    elif repo_arg:
        repo, _ = _resolve_repo(repo_arg)
    else:
        # Unbound open/poll without auto_follow must never leak another conversation's last_run.
        unbound = True
        active_runs = []

    switched_repo = bool(following and repo_arg and repo and
                         str(Path(repo_arg).expanduser().resolve()) != str(repo))
    exec_config = _get_pi_exec().get_effective_config_fast(str(repo) if repo else None)
    if repo is None or unresolved_conversation or unbound:
        tasks_summary = (
            _collect_tasks(repo, conversation_id=conversation_id)
            if (pinned_conversation and repo is not None)
            else {"repo": str(repo) if repo else None, "tasks_count": 0, "grand_tokens": 0, "grand_cost": 0.0, "tasks": []}
        )
        return {
            "exec_config": exec_config,
            "unbound": unbound,
            **({'unbound_running_count': sum(row['running'] is True for row in registered)} if unbound else {}),
            "has_data": False,
            "repo": str(repo) if repo else None,
            "slug": slug_arg,
            "conversation_id": conversation_id,
            "pinned_conversation": pinned_conversation,
            "active_runs": active_runs,
            "pinned_repo": pinned_repo,
            "pinned_slug": pinned_slug,
            "switched_repo": False,
            "state": None,
            "rounds": [],
            "pipeline_stages": [],
            "tasks_summary": tasks_summary,
            "server_time": time.time(),
        }

    scope_conv = conversation_id if pinned_conversation else None
    state, rounds = _build_chat_rounds(repo, slug, conversation_id=scope_conv)
    tasks_summary = _collect_tasks(repo, conversation_id=scope_conv, pipeline_state=state)
    return {
        'pipeline_stages': tasks_summary.pop('pipeline_stages', []),
        "exec_config": exec_config,
        "unbound": False,
        "has_data": bool(rounds) or tasks_summary["tasks_count"] > 0,
        "repo": str(repo),
        "slug": (state or {}).get("slug") or slug,
        "pinned_repo": pinned_repo,
        "pinned_slug": pinned_slug,
        "conversation_id": conversation_id or (state or {}).get("conversation_id"),
        "pinned_conversation": pinned_conversation,
        "active_runs": active_runs,
        "switched_repo": switched_repo,
        "state": state,
        "rounds": rounds,
        "tasks_summary": tasks_summary,
        "task_usage": _sum_usage([r["usage"] for r in rounds]),
        "repo_usage": tasks_summary["usage"],
        "context": (state or {}).get("context"),
        "speed": (state or {}).get("speed"),
        "server_time": time.time(),
    }


def tool_open_pi_board(args: dict[str, Any]) -> dict[str, Any]:
    repo_arg = args.get("repo") if isinstance(args.get("repo"), str) and args.get("repo").strip() else None
    slug_arg = args.get("slug") if isinstance(args.get("slug"), str) and args.get("slug").strip() else None
    conv_arg = args.get("conversation_id") if isinstance(args.get("conversation_id"), str) and args["conversation_id"].strip() else None
    structured = _build_monitor_payload(
        repo_arg=repo_arg,
        slug_arg=slug_arg,
        auto_follow=False,
        conversation_id=conv_arg,
        pinned_repo=bool(repo_arg),
        pinned_slug=bool(slug_arg),
    )
    st = structured.get("state") or {}
    txt = (
        f"Agy Pi Flow board opened: repo={structured.get('repo') or '-'}, "
        f"slug={structured.get('slug') or '-'}, status={st.get('status') or 'idle'}, "
        f"rounds={len(structured.get('rounds') or [])}"
    )
    return {"content": [{"type": "text", "text": txt}], "structuredContent": structured}


def tool_poll_pi_progress(args: dict[str, Any]) -> dict[str, Any]:
    auto_follow = bool(args.get("auto_follow_latest", True))
    repo_arg = args.get("repo") if isinstance(args.get("repo"), str) and args.get("repo").strip() else None
    slug_arg = args.get("slug") if isinstance(args.get("slug"), str) and args.get("slug").strip() else None
    structured = _build_monitor_payload(
        repo_arg=repo_arg,
        slug_arg=slug_arg,
        auto_follow=auto_follow,
        conversation_id=args.get("conversation_id") if isinstance(args.get("conversation_id"), str) and args["conversation_id"].strip() else None,
    )
    st = structured.get("state") or {}
    return {
        "content": [{"type": "text", "text": f"status={st.get('status') or 'idle'} rounds={len(structured.get('rounds') or [])}"}],
        "structuredContent": structured,
    }


def tool_list_pi_tasks(args: dict[str, Any]) -> dict[str, Any]:
    repo_arg = args.get("repo") if isinstance(args.get("repo"), str) else None
    repo, _ = _resolve_repo(repo_arg)
    payload = _collect_tasks(repo) if repo else {"repo": None, "tasks_count": 0, "grand_tokens": 0, "grand_cost": 0.0, "tasks": []}
    return {"content": [{"type": "text", "text": f"{payload['tasks_count']} tasks"}], "structuredContent": payload}


def tool_get_tool_detail(args: dict[str, Any]) -> dict[str, Any]:
    repo_arg, slug, call_id = args.get("repo"), args.get("slug"), args.get("call_id")
    if not isinstance(repo_arg, str) or not isinstance(slug, str) or not slug or Path(slug).name != slug or slug in (".", ".."):
        raise ValueError("repo and a valid task slug are required")
    if not isinstance(call_id, str) or not call_id:
        raise ValueError("call_id is required")
    round_num = int(args.get("round") or 0)
    repo, _ = _resolve_repo(repo_arg)
    if repo is None:
        raise ValueError("Repository not found")
    conversation_id = args.get('conversation_id')
    if 'conversation_id' in args and (not isinstance(conversation_id, str) or not conversation_id.strip()):
        raise ValueError('conversation_id must be a non-empty string')
    _, rounds = _build_chat_rounds(repo, slug, full_steps=True, conversation_id=conversation_id)
    for record in rounds:
        if record["round"] == round_num and (conversation_id is None or record['conversation_id'] == conversation_id):
            if call_id == "__earlier__":
                steps = [_step_preview(step) for step in record["steps"][:-MAX_POLL_STEPS]]
                return {"content": [], "structuredContent": {"steps": steps}}
            for step in record["steps"]:
                if step.get("id") == call_id:
                    return {"content": [], "structuredContent": {"step": step}}
    raise ValueError("Step not found in the requested task and round")


def tool_clean_pi_logs(args: dict[str, Any]) -> dict[str, Any]:
    repo_arg = args.get("repo") if isinstance(args.get("repo"), str) else None
    keep_days = float(args.get("keep_days", 7.0))
    dry_run = bool(args.get("dry_run", True))
    repo, _ = _resolve_repo(repo_arg)
    if repo is None:
        return {"content": [{"type": "text", "text": "No repository found"}], "structuredContent": {"ok": False, "error": "No repository found"}}
    ai_dir = repo / ".ai"
    if not ai_dir.is_dir():
        res = {"ok": True, "repo": str(repo), "dry_run": dry_run, "keep_days": keep_days, "removed_count": 0, "reclaimed_bytes": 0, "removed": []}
        return {"content": [{"type": "text", "text": "Nothing to clean"}], "structuredContent": res}

    cutoff = time.time() - (max(0.0, keep_days) * 86400.0)
    removed: list[str] = []
    reclaimed = 0
    for p in sorted(ai_dir.glob("*.jsonl")):
        if not p.is_file():
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if keep_days > 0 and st.st_mtime > cutoff:
            continue
        reclaimed += st.st_size
        removed.append(p.name)
        if not dry_run:
            try:
                p.unlink()
            except OSError:
                pass
    res = {
        "ok": True,
        "repo": str(repo),
        "dry_run": dry_run,
        "keep_days": keep_days,
        "removed_count": len(removed),
        "reclaimed_bytes": reclaimed,
        "removed": removed,
    }
    return {
        "content": [{"type": "text", "text": f"{'Preview' if dry_run else 'Cleaned'} {len(removed)} files ({reclaimed} bytes)"}],
        "structuredContent": res,
    }


def tool_check_plugin_update(
    args: dict[str, Any],
    *,
    runtime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if isinstance(args.get("set_auto_update"), bool):
        updater.set_update_settings(auto_update=bool(args["set_auto_update"]))
    force = bool(args.get("force", False))
    client_ver = args.get("client_version") if isinstance(args.get("client_version"), str) else None
    rt = runtime or {}
    running_ver = str(rt.get("running_version") or PLUGIN_VERSION)
    mcp_restart_req = bool(rt.get("mcp_restart_required", False))
    res = updater.check_for_updates(
        PLUGIN_ROOT,
        force=force,
        running_version=running_ver,
        client_version=client_ver,
        mcp_restart_required=mcp_restart_req,
    )
    if res.get("has_update"):
        txt = f"Update available: v{res.get('latest_version')} (current v{res.get('current_version')})"
    elif res.get("restart_required"):
        txt = f"Updated to v{res.get('installed_version')} (MCP refresh required)"
    elif res.get("panel_reload_required"):
        txt = f"Hot-reloaded to v{res.get('installed_version')} (reopen panel for new UI)"
    elif res.get("ok"):
        txt = f"Up to date: v{res.get('current_version')}"
    else:
        txt = f"Update check failed: {res.get('error') or 'unknown error'}"
    return {"content": [{"type": "text", "text": txt}], "structuredContent": res}


def tool_install_plugin_update(
    args: dict[str, Any],
    *,
    runtime: dict[str, Any] | None = None,
) -> dict[str, Any]:
    target = args.get("version") if isinstance(args.get("version"), str) and args.get("version").strip() else None
    rt = runtime or {}
    running_ver = str(rt.get("running_version") or PLUGIN_VERSION)
    res = updater.apply_update(PLUGIN_ROOT, target_version=target, running_version=running_ver)
    res["auto"] = bool(args.get("auto", False))
    txt = str(res.get("message") or res.get("error") or ("Updated" if res.get("ok") else "Update failed"))
    return {"content": [{"type": "text", "text": txt}], "structuredContent": res}


def _config_result(payload: dict[str, Any]) -> dict[str, Any]:
    result = {"content": [], "structuredContent": payload}
    if payload.get("ok") is False:
        result["isError"] = True
        result["content"] = [{"type": "text", "text": str(payload.get("error") or "配置更新失败")}]
    return result


def tool_get_pi_config(args: dict[str, Any]) -> dict[str, Any]:
    try:
        repo = args.get("repo") or None
        if repo is not None and not isinstance(repo, str):
            raise ValueError("repo must be a path string")
        return _config_result(_get_pi_exec().build_config_snapshot(
            repo=repo, refresh_models=args.get("refresh_models") is True))
    except (ValueError, OSError) as exc:
        return _config_result({"ok": False, "error": str(exc)})


def tool_save_pi_config(args: dict[str, Any]) -> dict[str, Any]:
    try:
        scope, action = args.get("scope"), args.get("action", "set")
        if scope not in ("global", "repo") or action not in ("set", "reset"):
            raise ValueError("scope must be global/repo and action must be set/reset")
        for key in ("repo", "provider", "model", "effort"):
            if args.get(key) is not None and not isinstance(args[key], str):
                raise ValueError(f"{key} must be a string")
        repo = args.get("repo") or None
        if scope == "repo" and not repo:
            raise ValueError("保存当前仓库配置需要 repo 路径")
        core = _get_pi_exec()
        catalog = core.fetch_available_models()[0] if action == "set" else []
        result = core.update_plugin_config(scope=scope, action=action, catalog=catalog,
            repo=repo, provider=args.get("provider"), model=args.get("model"), effort=args.get("effort"))
        if isinstance(result, dict) and result.get("ok") is False:
            return _config_result(result)
        return _config_result(core.build_config_snapshot(repo=repo))
    except (ValueError, OSError) as exc:
        return _config_result({"ok": False, "error": str(exc)})


_AGENT_ARGS = {
    'create': {'id', 'payload'}, 'update': {'id', 'payload', 'expected_updated_at'}, 'delete': {'id'},
    'toggle': {'id', 'enabled'}, 'duplicate': {'source_id', 'new_id', 'new_name'},
    'reset': {'id', 'reset_all'}, 'restore_builtins': set(),
}


def tool_manage_pi_agent(args: dict[str, Any]) -> dict[str, Any]:
    """App-only mutation. Validate again here: not all MCP clients enforce JSON Schema."""
    try:
        action = args.get('action') if isinstance(args, dict) else None
        if not isinstance(action, str) or action not in _AGENT_ARGS:
            raise ValueError('未知的智能体操作 action')
        unknown = args.keys() - _AGENT_ARGS[action] - {'action', 'repo'}
        if unknown:
            raise ValueError(f'{action} 不接受参数：{sorted(unknown)}')
        for field in ('id', 'source_id', 'new_id', 'new_name', 'repo'):
            if field in args and (not isinstance(args[field], str) or not args[field].strip() or '\0' in args[field]):
                raise ValueError(f'{field} 必须是非空字符串')
        for field in ('enabled', 'reset_all'):
            if field in args and type(args[field]) is not bool:
                raise ValueError(f'{field} 必须是布尔值')
        expected = args.get('expected_updated_at')
        if expected is not None and (not isinstance(expected, str) or not expected.strip()):
            raise ValueError('expected_updated_at 必须是非空字符串或 null')
        key = args.get('id')
        if action in ('update', 'delete', 'toggle') and not key:
            raise ValueError('请指定智能体 id')
        core = _get_pi_exec()
        if action in ('create', 'update'):
            payload = args.get('payload')
            if not isinstance(payload, dict) or not payload:
                raise ValueError('payload 必须是非空智能体字段对象')
            if action == 'create':
                if key and 'id' in payload and key != payload['id']:
                    raise ValueError('id 与 payload.id 不一致')
                payload = dict(payload, id=key or payload.get('id'))
                if not payload['id'] or not payload.get('name'):
                    raise ValueError('创建智能体需要 id 和 name')
                result = core.create_agent(payload, catalog=core.fetch_available_models()[0])
            else:
                if 'id' in payload:
                    raise ValueError('不可修改智能体 id，请使用复制功能')
                result = core.update_agent(key, payload, catalog=core.fetch_available_models()[0],
                                           replace_budget='budget' in payload,
                                           **({'expected_updated_at': expected} if 'expected_updated_at' in args else {}))
        elif action == 'delete':
            result = core.delete_agent(key)
        elif action == 'toggle':
            if 'enabled' not in args:
                raise ValueError('请指定 enabled')
            result = core.toggle_agent(key, enabled=args['enabled'])
        elif action == 'duplicate':
            if not args.get('source_id') or not args.get('new_id'):
                raise ValueError('复制需要 source_id 和 new_id')
            result = core.duplicate_agent(args['source_id'], args['new_id'], args.get('new_name'),
                                          catalog=core.fetch_available_models()[0])
        elif action == 'reset':
            if bool(key) == args.get('reset_all', False):
                raise ValueError('重置须指定 id 或 reset_all=true，二选一')
            result = core.reset_agent(key, reset_all=args.get('reset_all', False))
        else:
            result = core.reset_agent(restore_builtins=True)
        if not result['ok']:
            return _config_result(dict(result, error=f"智能体操作失败：{result['error']}"))
        return _config_result(core.build_config_snapshot(repo=args.get('repo')))
    except (ValueError, OSError) as exc:
        return _config_result({'ok': False, 'error': f'智能体操作失败：{exc}'})


TOOLS_SPEC: list[dict[str, Any]] = [
    {
        'name': 'manage_pi_agent', 'title': '管理 Pi 智能体',
        'description': 'App-only agent registry mutation. Returns the updated configuration snapshot.',
        'inputSchema': {'type': 'object', 'required': ['action'], 'additionalProperties': False, 'properties': {
            'action': {'type': 'string', 'enum': list(_AGENT_ARGS)},
            **{key: {'type': 'string', 'minLength': 1} for key in ('id', 'source_id', 'new_id', 'new_name', 'repo')},
            'enabled': {'type': 'boolean'}, 'reset_all': {'type': 'boolean'}, 'payload': {'type': 'object'},
            'expected_updated_at': {'type': ['string', 'null'], 'minLength': 1},
        }},
        '_meta': {'ui': {'visibility': ['app']}},
    },
    {
        "name": "get_pi_config",
        "title": "Get Pi Configuration",
        "description": "App-only default provider, model and effort settings snapshot.",
        "inputSchema": {"type": "object", "properties": {
            "repo": {"type": "string"}, "refresh_models": {"type": "boolean"}}},
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "save_pi_config",
        "title": "Save Pi Configuration",
        "description": "App-only save or reset plugin execution defaults without changing Pi settings.",
        "inputSchema": {"type": "object", "required": ["scope"], "properties": {
            "scope": {"type": "string", "enum": ["global", "repo"]},
            "action": {"type": "string", "enum": ["set", "reset"]},
            "repo": {"type": "string"}, "provider": {"type": "string"},
            "model": {"type": "string"}, "effort": {"type": "string"}}},
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "open_pi_board",
        "title": "Agy Pi Flow",
        "description": (
            "Open or refresh the Agy Pi Flow side-pane task board to track live /pi-exec execution progress "
            "in a Pi Web-style conversation view, with collapsible tool calls, telemetry, and changed files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Optional repository path (defaults to most recent /pi-exec run)."},
                "slug": {"type": "string", "description": "Optional task slug to focus on."},
                "conversation_id": {"type": "string", "description": "Optional Antigravity conversation to bind to its task."},
            },
        },
        "_meta": {
            "ui": {"resourceUri": APP_URI},
            "com.google.antigravity/ui": {
                "entrypoints": [
                    {"type": "aux_pane", "title": "Agy Pi Flow", "hideFloatingComposer": True},
                    {"type": "global", "title": "Agy Pi Flow"},
                ]
            },
        },
    },
    {
        "name": "poll_pi_progress",
        "title": "Poll Pi Progress",
        "description": "App-only structured conversation and live state poller.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "slug": {"type": "string"},
                "conversation_id": {"type": "string"},
                "auto_follow_latest": {"type": "boolean"},
            },
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "list_pi_tasks",
        "title": "List Pi Tasks",
        "description": "App-only task and session list loader.",
        "inputSchema": {"type": "object", "properties": {"repo": {"type": "string"}}},
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "get_tool_detail",
        "title": "Get Tool Detail",
        "description": "App-only full step, thinking, or image detail from the selected task round.",
        "inputSchema": {"type": "object", "required": ["repo", "slug", "round", "call_id"], "properties": {
            "repo": {"type": "string"}, "slug": {"type": "string"}, "round": {"type": "integer", "minimum": 1},
            "conversation_id": {"type": "string", "minLength": 1},
            "call_id": {"type": "string", "description": "Step id, or __earlier__ for omitted step previews."}}},
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "clean_pi_logs",
        "title": "Clean Pi Logs",
        "description": "App-only utility to prune old raw .jsonl logs.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "keep_days": {"type": "number"},
                "dry_run": {"type": "boolean"},
            },
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "check_plugin_update",
        "title": "Check Plugin Update",
        "description": "App-only GitHub Release update checker and auto-update preference toggle (cached for 30m unless force=true).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "force": {"type": "boolean"},
                "client_version": {"type": "string"},
                "set_auto_update": {"type": "boolean"},
            },
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
    {
        "name": "install_plugin_update",
        "title": "Install Plugin Update",
        "description": "App-only GitHub Release updater with SHA256 verification, automatic rollback, and live hot-reload.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "version": {"type": "string"},
                "auto": {"type": "boolean"},
            },
        },
        "_meta": {"ui": {"visibility": ["app"]}},
    },
]

TOOL_HANDLERS = {
    "manage_pi_agent": tool_manage_pi_agent,
    "get_pi_config": tool_get_pi_config,
    "save_pi_config": tool_save_pi_config,
    "open_pi_board": tool_open_pi_board,
    "poll_pi_progress": tool_poll_pi_progress,
    "list_pi_tasks": tool_list_pi_tasks,
    "get_tool_detail": tool_get_tool_detail,
    "clean_pi_logs": tool_clean_pi_logs,
    "check_plugin_update": tool_check_plugin_update,
    "install_plugin_update": tool_install_plugin_update,
}


def _load_app_html() -> str:
    override = os.environ.get("AGY_PI_FLOW_HTML") or os.environ.get("PI_EXEC_MONITOR_HTML")
    path = Path(override).expanduser() if override else DEFAULT_HTML_PATH
    if not path.is_file():
        return "<!doctype html><html><body><h3>Agy Pi Flow Task Board UI not built</h3></body></html>"
    return path.read_text(encoding="utf-8", errors="replace")
