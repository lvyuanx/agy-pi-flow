#!/usr/bin/env python3
"""Zero-dependency Python stdio MCP Server for Agy Pi Flow Task Board (Antigravity MCP App).

Parses `.ai/sessions/<slug>.json`, `.ai/pi_exec_live_state.json`, and per-round `.jsonl`
event streams (with in-memory mtime/size caching) into a structured Pi Web-style
task board view while keeping all polling tools App-Only (zero LLM token cost).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parent
APP_URI = "ui://agy-pi-flow/board.html"
APP_MIME = "text/html;profile=mcp-app"
DEFAULT_HTML_PATH = PLUGIN_ROOT / "ui" / "dist" / "board.html"
MAX_BRIEF_CHARS = 24000
MAX_TOOL_OUTPUT_CHARS = 1600
MAX_TOOL_ARGS_CHARS = 1200

# In-memory cache: (path_str, mtime_ns, size) -> parsed round steps & texts
_JSONL_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


def _cache_root() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    return base / "pi-exec"


def _last_run_path() -> Path:
    return _cache_root() / "last_run.json"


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
        return _compact_one_line(s, 120), s[:MAX_TOOL_ARGS_CHARS]
    t = tool_name.lower()
    if t in ("bash", "powershell"):
        cmd = str(args.get("command") or args.get("cmd") or "")
        return _compact_one_line(cmd, 120), cmd[:MAX_TOOL_ARGS_CHARS]
    if t in ("read", "write", "edit", "multi_edit", "ls"):
        p = str(args.get("path") or args.get("file_path") or args.get("filePath") or "")
        pretty = json.dumps(args, ensure_ascii=False, indent=2)[:MAX_TOOL_ARGS_CHARS]
        return _compact_one_line(p, 120), pretty
    if t in ("grep", "find"):
        pat = str(args.get("pattern") or args.get("query") or "")
        p = str(args.get("path") or "")
        pretty = json.dumps(args, ensure_ascii=False, indent=2)[:MAX_TOOL_ARGS_CHARS]
        return _compact_one_line(f"{pat} {p}".strip(), 120), pretty
    pretty = json.dumps(args, ensure_ascii=False, indent=2)[:MAX_TOOL_ARGS_CHARS]
    return _compact_one_line(pretty, 120), pretty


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


def _parse_jsonl_cached(jsonl_path: Path) -> dict[str, Any]:
    """Parse Pi JSONL into structured steps, streaming text, and usage with mtime/size cache."""
    if not jsonl_path.is_file():
        return {
            "steps": [],
            "final_markdown": "",
            "streaming_markdown": "",
            "assistant_turns": 0,
            "tool_calls_count": 0,
            "usage": {"input": 0, "output": 0, "cacheRead": 0, "totalTokens": 0, "cost": {"total": 0.0}},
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
            "usage": {"input": 0, "output": 0, "cacheRead": 0, "totalTokens": 0, "cost": {"total": 0.0}},
            "error_message": None,
        }

    steps: list[dict[str, Any]] = []
    tool_index_by_id: dict[str, int] = {}
    assistant_turns = 0
    tool_calls_count = 0
    final_markdown = ""
    streaming_chunks: list[str] = []
    error_message: str | None = None
    usage_total = {
        "input": 0,
        "output": 0,
        "cacheRead": 0,
        "totalTokens": 0,
        "cost": {"total": 0.0},
    }
    turn_num = 0

    for raw_line in raw.split("\n"):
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
            streaming_chunks = []
        elif ev_type == "message_update":
            sub = ev.get("assistantMessageEvent")
            if not isinstance(sub, dict):
                continue
            sub_type = sub.get("type")
            if sub_type == "thinking_end":
                txt = sub.get("content")
                if isinstance(txt, str) and txt.strip():
                    steps.append({"kind": "think", "turn": turn_num, "text": txt.strip()[:1200]})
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
                "output_preview": "",
                "is_error": False,
                "duration_ms": None,
                "running": True,
            }
            tool_index_by_id[call_id] = len(steps)
            steps.append(item)
        elif ev_type == "tool_execution_update":
            call_id = str(ev.get("toolCallId") or "")
            idx = tool_index_by_id.get(call_id)
            if idx is not None:
                out_txt = _extract_text((ev.get("partialResult") or {}).get("content") if isinstance(ev.get("partialResult"), dict) else ev.get("partialResult"))
                if out_txt:
                    steps[idx]["output_preview"] = out_txt[-MAX_TOOL_OUTPUT_CHARS:]
        elif ev_type == "tool_execution_end":
            call_id = str(ev.get("toolCallId") or "")
            idx = tool_index_by_id.get(call_id)
            if idx is not None:
                steps[idx]["running"] = False
                steps[idx]["is_error"] = bool(ev.get("isError"))
                steps[idx]["duration_ms"] = ev.get("durationMs")
                res_obj = ev.get("result")
                out_txt = _extract_text(res_obj.get("content") if isinstance(res_obj, dict) else res_obj)
                if out_txt:
                    if len(out_txt) > MAX_TOOL_OUTPUT_CHARS:
                        out_txt = out_txt[:MAX_TOOL_OUTPUT_CHARS] + "\n… [truncated]"
                    steps[idx]["output_preview"] = out_txt
        elif ev_type == "message_end":
            msg = ev.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                assistant_turns += 1
                stop_reason = msg.get("stopReason")
                err = msg.get("errorMessage")
                if isinstance(err, str) and err.strip():
                    err_clean = err.strip()
                    error_message = err_clean
                    steps.append({"kind": "retry_warn", "turn": turn_num, "text": err_clean[:500]})
                elif stop_reason != "error":
                    # Subsequent healthy assistant turn cleared earlier transient error
                    error_message = None
                u = msg.get("usage")
                if isinstance(u, dict):
                    for k in ("input", "output", "cacheRead", "totalTokens"):
                        v = u.get(k)
                        if isinstance(v, (int, float)):
                            usage_total[k] += int(v)
                    c = u.get("cost")
                    if isinstance(c, dict) and isinstance(c.get("total"), (int, float)):
                        usage_total["cost"]["total"] = round(usage_total["cost"]["total"] + float(c["total"]), 6)
                txt = _extract_text(msg.get("content"))
                if txt:
                    if stop_reason == "toolUse":
                        # Intermediate commentary before a tool call goes into the collapsible process drawer
                        steps.append({"kind": "commentary", "turn": turn_num, "text": txt[:1200]})
                    else:
                        final_markdown = txt
                streaming_chunks = []
        elif ev_type == "error":
            err = ev.get("message") or ev.get("error")
            if err:
                error_message = str(err).strip()

    streaming_markdown = "".join(streaming_chunks).strip()
    result = {
        "steps": steps[-120:],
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


def _collect_tasks(repo: Path) -> dict[str, Any]:
    sessions_dir = repo / ".ai" / "sessions"
    files: list[Path] = []
    if sessions_dir.is_dir():
        files = sorted(sessions_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    else:
        active = repo / ".ai" / "pi_exec_session.json"
        if active.is_file():
            files = [active]

    tasks: list[dict[str, Any]] = []
    grand_tokens = 0
    grand_cost = 0.0
    for sf in files:
        st = _read_json(sf)
        if not st:
            continue
        rounds = st.get("rounds") or []
        last_r = rounds[-1] if rounds else {}
        tot_dur = round(sum(float(r.get("duration_sec") or 0.0) for r in rounds), 2)
        tot_toks = sum(int(((r.get("usage") or {}).get("totalTokens")) or 0) for r in rounds)
        tot_cost = round(
            sum(float((((r.get("usage") or {}).get("cost") or {}).get("total")) or 0.0) for r in rounds),
            6,
        )
        grand_tokens += tot_toks
        grand_cost = round(grand_cost + tot_cost, 6)
        tasks.append(
            {
                "slug": str(st.get("slug") or sf.stem),
                "session_id": st.get("session_id"),
                "provider": st.get("provider"),
                "model": st.get("model"),
                "effort": st.get("effort"),
                "locked": f"{st.get('provider')}/{st.get('model')}:{st.get('effort')}",
                "rounds_count": len(rounds),
                "last_status": last_r.get("status"),
                "head_changed": any(bool(r.get("head_changed")) for r in rounds if isinstance(r, dict)),
                "duration_sec": tot_dur,
                "total_tokens": tot_toks,
                "total_cost": tot_cost,
                "updated_at": st.get("updated_at"),
            }
        )
    return {
        "repo": str(repo),
        "tasks_count": len(tasks),
        "grand_tokens": grand_tokens,
        "grand_cost": grand_cost,
        "tasks": tasks,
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


def _build_chat_rounds(repo: Path, slug: str | None) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Build the full multi-round Pi Web conversation thread + latest state."""
    live_state = _read_json(repo / ".ai" / "pi_exec_live_state.json")
    live_matches = bool(live_state and (not slug or str(live_state.get("slug") or "") == slug))

    eff_slug = slug or (str(live_state.get("slug") or "") if live_state else None)
    session_state: dict[str, Any] | None = None
    if eff_slug:
        session_state = _read_json(repo / ".ai" / "sessions" / f"{eff_slug}.json")
        if session_state is None:
            active_cand = _read_json(repo / ".ai" / "pi_exec_session.json")
            # Only use active session fallback when its slug actually matches eff_slug!
            if active_cand and str(active_cand.get("slug") or "") == eff_slug:
                session_state = active_cand
    else:
        session_state = _read_json(repo / ".ai" / "pi_exec_session.json")
        if session_state:
            eff_slug = str(session_state.get("slug") or "")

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
        for r in session_state["rounds"]:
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

            usage = r.get("usage") or (parsed["usage"] if parsed else {})
            tool_calls_dict = r.get("tool_calls") or {}
            tool_total = parsed["tool_calls_count"] if parsed else sum(int(v) for v in tool_calls_dict.values())
            steps = parsed["steps"] if parsed else []
            final_md = (parsed["final_markdown"] if parsed and parsed["final_markdown"] else last_md).strip()
            model_id = r.get("observed_model") or locked_model

            chat_rounds.append(
                {
                    "round": rnum,
                    "command": r.get("command") or ("start" if rnum == 1 else "resume"),
                    "status": r.get("status") or "ok",
                    "running": False,
                    "started_at": r.get("started_at"),
                    "finished_at": r.get("finished_at"),
                    "started_epoch": None,
                    "duration_sec": r.get("duration_sec"),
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
                    "messages_count": max(0, int(r.get("assistant_turns") or (parsed["assistant_turns"] if parsed else 0)) - (1 if final_md else 0)),
                    "turns_total": int(r.get("assistant_turns") or (parsed["assistant_turns"] if parsed else 0)),
                    "tool_calls_count": tool_total,
                    "final_markdown": final_md,
                    "error_message": (
                        parsed["error_message"]
                        if parsed is not None and r.get("stop_reason") == "stop" and r.get("process_exit_code") == 0
                        else (r.get("error_message") or (parsed["error_message"] if parsed else None))
                    ),
                    "usage": {
                        "input": int(usage.get("input") or 0),
                        "output": int(usage.get("output") or 0),
                        "cacheRead": int(usage.get("cacheRead") or 0),
                        "totalTokens": int(usage.get("totalTokens") or 0),
                        "cost": float(((usage.get("cost") or {}).get("total")) or 0.0),
                    },
                    "head_changed": bool(r.get("head_changed")),
                    "commits_created": r.get("commits_created") or [],
                    "files_changed": r.get("files_changed") or [],
                    "diff_stat": r.get("diff_stat") or {"files": [], "total_files": 0, "total_added": 0, "total_deleted": 0},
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
            locked = live_state.get("locked") if isinstance(live_state.get("locked"), dict) else {}
            obs = live_state.get("observed") if isinstance(live_state.get("observed"), dict) else {}
            usage = live_state.get("usage") or (parsed["usage"] if parsed else {})
            tool_calls_dict = live_state.get("tool_calls") or {}
            tool_total = parsed["tool_calls_count"] if parsed else sum(int(v) for v in tool_calls_dict.values())
            steps = parsed["steps"] if parsed else []
            live_md = ""
            if parsed:
                live_md = parsed["final_markdown"] or parsed["streaming_markdown"]
            # Never duplicate truncated tool-use commentary into final_markdown while actively running
            if not live_md and not live_running:
                last_p = _safe_ai_file(repo, art.get("last_md"))
                live_md = _read_text_safe(last_p) if last_p else str(live_state.get("last_text_preview") or "")
            model_id = obs.get("model") or locked.get("model")

            chat_rounds.append(
                {
                    "round": lr_num,
                    "command": live_state.get("command") or ("start" if lr_num == 1 else "resume"),
                    "status": live_state.get("status") or "running",
                    "running": live_running,
                    "started_at": live_state.get("started_at"),
                    "finished_at": None if live_running else live_state.get("updated_at"),
                    "started_epoch": live_state.get("started_epoch"),
                    "duration_sec": live_state.get("duration_sec"),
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
                    "messages_count": max(0, int(live_state.get("current_turn") or 0) - (1 if live_md and not live_running else 0)),
                    "turns_total": int(live_state.get("current_turn") or (parsed["assistant_turns"] if parsed else 0)),
                    "tool_calls_count": tool_total,
                    "final_markdown": live_md,
                    "error_message": (
                        parsed["error_message"]
                        if parsed is not None and live_running
                        else (live_state.get("error_message") if not live_running else None)
                    ),
                    "usage": {
                        "input": int(usage.get("input") or 0),
                        "output": int(usage.get("output") or 0),
                        "cacheRead": int(usage.get("cacheRead") or 0),
                        "totalTokens": int(usage.get("totalTokens") or 0),
                        "cost": float(((usage.get("cost") or {}).get("total")) or 0.0),
                    },
                    "head_changed": bool(live_state.get("head_changed")),
                    "commits_created": live_state.get("commits_created") or [],
                    "files_changed": live_state.get("files_changed") or [],
                    "diff_stat": live_state.get("diff_stat") or {"files": [], "total_files": 0, "total_added": 0, "total_deleted": 0},
                    "tool_touched_paths": live_state.get("tool_touched_paths") or [],
                    "tool_calls": tool_calls_dict,
                }
            )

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
            "head_changed": latest["head_changed"],
            "commits_created": latest["commits_created"],
            "files_changed": latest["files_changed"],
            "diff_stat": latest["diff_stat"],
            "tool_touched_paths": latest["tool_touched_paths"],
            "tool_calls": latest["tool_calls"],
            "error_message": latest["error_message"],
        }

    return summary_state, chat_rounds


def _build_monitor_payload(
    *,
    repo_arg: str | None,
    slug_arg: str | None,
    auto_follow: bool,
    pinned_repo: bool = False,
    pinned_slug: bool = False,
) -> dict[str, Any]:
    last_run = _read_json(_last_run_path())
    switched_repo = False

    if auto_follow and last_run and last_run.get("repo"):
        cand_repo = Path(str(last_run["repo"])).expanduser().resolve()
        if cand_repo.is_dir():
            if repo_arg and str(cand_repo) != str(Path(repo_arg).expanduser().resolve()):
                switched_repo = True
            repo = cand_repo
            slug = str(last_run.get("slug") or "") or slug_arg
        else:
            repo, _ = _resolve_repo(repo_arg)
            slug = slug_arg
    else:
        repo, _ = _resolve_repo(repo_arg)
        slug = slug_arg

    if repo is None:
        return {
            "has_data": False,
            "repo": None,
            "slug": slug_arg,
            "pinned_repo": pinned_repo,
            "pinned_slug": pinned_slug,
            "switched_repo": False,
            "state": None,
            "rounds": [],
            "tasks_summary": {"repo": None, "tasks_count": 0, "grand_tokens": 0, "grand_cost": 0.0, "tasks": []},
            "server_time": time.time(),
        }

    state, rounds = _build_chat_rounds(repo, slug)
    tasks_summary = _collect_tasks(repo)
    return {
        "has_data": bool(rounds) or tasks_summary["tasks_count"] > 0,
        "repo": str(repo),
        "slug": (state or {}).get("slug") or slug,
        "pinned_repo": pinned_repo,
        "pinned_slug": pinned_slug,
        "switched_repo": switched_repo,
        "state": state,
        "rounds": rounds,
        "tasks_summary": tasks_summary,
        "server_time": time.time(),
    }


def tool_open_pi_board(args: dict[str, Any]) -> dict[str, Any]:
    repo_arg = args.get("repo") if isinstance(args.get("repo"), str) and args.get("repo").strip() else None
    slug_arg = args.get("slug") if isinstance(args.get("slug"), str) and args.get("slug").strip() else None
    structured = _build_monitor_payload(
        repo_arg=repo_arg,
        slug_arg=slug_arg,
        auto_follow=not bool(repo_arg or slug_arg),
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


TOOLS_SPEC: list[dict[str, Any]] = [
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
]

TOOL_HANDLERS = {
    "open_pi_board": tool_open_pi_board,
    "poll_pi_progress": tool_poll_pi_progress,
    "list_pi_tasks": tool_list_pi_tasks,
    "clean_pi_logs": tool_clean_pi_logs,
}


def _load_app_html() -> str:
    override = os.environ.get("AGY_PI_FLOW_HTML") or os.environ.get("PI_EXEC_MONITOR_HTML")
    path = Path(override).expanduser() if override else DEFAULT_HTML_PATH
    if not path.is_file():
        return "<!doctype html><html><body><h3>Agy Pi Flow Task Board UI not built</h3></body></html>"
    return path.read_text(encoding="utf-8", errors="replace")


def _send(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _send_result(req_id: Any, result: dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "result": result})


def _send_error(req_id: Any, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})


def handle_request(req: dict[str, Any]) -> None:
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    if req_id is None:
        return

    if method == "initialize":
        proto = params.get("protocolVersion") or "2025-03-26"
        _send_result(
            req_id,
            {
                "protocolVersion": proto,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "agy-pi-flow", "version": "1.2.0"},
            },
        )
        return

    if method == "ping":
        _send_result(req_id, {})
        return

    if method == "tools/list":
        _send_result(req_id, {"tools": TOOLS_SPEC})
        return

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        handler = TOOL_HANDLERS.get(str(name))
        if handler is None:
            _send_error(req_id, -32602, f"Unknown tool: {name}")
            return
        try:
            _send_result(req_id, handler(arguments))
        except Exception as exc:
            _send_result(req_id, {"isError": True, "content": [{"type": "text", "text": f"Tool error: {exc}"}]})
        return

    if method == "resources/list":
        _send_result(
            req_id,
            {
                "resources": [
                    {
                        "uri": APP_URI,
                        "name": "Agy Pi Flow",
                        "description": "Antigravity × Pi CLI live side-pane task board for /pi-exec workflows",
                        "mimeType": APP_MIME,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        )
        return

    if method == "resources/read":
        uri = params.get("uri")
        if uri != APP_URI:
            _send_error(req_id, -32602, f"Unknown resource URI: {uri}")
            return
        _send_result(
            req_id,
            {
                "contents": [
                    {
                        "uri": APP_URI,
                        "mimeType": APP_MIME,
                        "text": _load_app_html(),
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


if __name__ == "__main__":
    main()
