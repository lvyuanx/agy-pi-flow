#!/usr/bin/env python3
"""Pi Exec runner for Antigravity-orchestrated Pi CLI workflows.

Pure Python 3 standard library implementation providing 8 subcommands:
  - config: Show, save, or reset global and per-repository execution defaults
  - models: Query available models via `pi --list-models` (with short-TTL cache & fallback to models.json)
  - parse:  Parse `/pi-exec` user arguments into locked provider/model/effort and plan
  - start:  Launch a new Pi CLI JSONL session with live progress, dual timeouts, budget guard, and strict model verification
  - resume: Reuse an existing Pi CLI session (by slug or active pointer) with enforced model/effort locking
  - tail:   View or follow live progress output (defaults to last active run when --repo is omitted)
  - status: Summarize all task slugs, rounds, status, tokens, and costs in a repository
  - clean:  Prune old raw `.jsonl` event logs while keeping briefs, `.last.md`, results, and session indices
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
from collections import deque
import hashlib
import json
import math
import tempfile
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows: retain atomic writes without POSIX advisory locking.
    fcntl = None

_STATE_WRITE_LOCK = threading.RLock()

DEFAULT_EFFORT = "low"
DEFAULT_TIMEOUT = 900
DEFAULT_IDLE_TIMEOUT = 180
DEFAULT_MAX_TURNS = 40
DEFAULT_MAX_COST = 0.0
MODELS_CACHE_TTL_SEC = 300
TOOL_UPDATE_THROTTLE_SEC = 3.5
SPEED_WINDOW_SEC = 4.0
SPEED_FLUSH_THROTTLE_SEC = 0.5

AUDIT_TOOLS = "read,grep,find,ls,bash"

READ_ONLY_TOOLS = "read,grep,find,ls"
WRITE_CAPABLE_TOOLS = {"edit", "write", "bash", "powershell"}
FILE_MODIFY_TOOLS = {"write", "edit", "multi_edit", "notebook_edit", "apply_patch"}

MODEL_FAMILY_PREFIXES = (
    "gpt",
    "claude",
    "gemini",
    "deepseek",
    "qwen",
    "llama",
    "mistral",
    "sonnet",
    "opus",
    "haiku",
    "codex",
    "o1-",
    "o3-",
    "o4-",
    "kimi",
    "glm",
    "minimax",
    "grok",
    "nova",
    "command",
)

FALLBACK_PATTERNS = [
    re.compile(r"\b429\b"),
    re.compile(r"rate[\s_-]*limit", re.IGNORECASE),
    re.compile(r"too\s+many\s+requests", re.IGNORECASE),
    re.compile(r"insufficient[_\s-]*quota", re.IGNORECASE),
    re.compile(r"quota[\s_-]*(exceeded|exhausted|limit)", re.IGNORECASE),
    re.compile(r"(exceeded|exhausted|out\s+of)[\s_-]*(your\s+)?quota", re.IGNORECASE),
    re.compile(r"resource[_\s-]*exhausted", re.IGNORECASE),
    re.compile(r"usage\s+limit", re.IGNORECASE),
    re.compile(r"insufficient[\s_-]*(credits?|balance)", re.IGNORECASE),
    re.compile(r"credits?\s+exhausted", re.IGNORECASE),
    re.compile(r"overloaded[_\s-]*error", re.IGNORECASE),
    re.compile(r"capacity[\s_-]*(exceeded|limit)", re.IGNORECASE),
]

BENIGN_STDERR_PREFIXES = (
    'Warning: Extension package "builtin:mcp":',
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def emit_json(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def norm_model_key(text: str) -> str:
    """Normalize model name by removing spaces, hyphens, and underscores while preserving dots."""
    return re.sub(r"[\s_\-]+", "", text.strip()).lower()


def resolve_effort(raw: str | None) -> str | None:
    if raw is None:
        return None
    key = raw.strip().lower()
    return EFFORT_ALIASES.get(key)


def get_models_json_path() -> Path:
    agent_dir = os.environ.get("PI_CODING_AGENT_DIR")
    if agent_dir:
        return Path(agent_dir).expanduser() / "models.json"
    return Path.home() / ".pi" / "agent" / "models.json"


def get_pi_settings_path() -> Path:
    agent_dir = os.environ.get("PI_CODING_AGENT_DIR")
    if agent_dir:
        return Path(agent_dir).expanduser() / "settings.json"
    return Path.home() / ".pi" / "agent" / "settings.json"


def _read_pi_settings_defaults() -> tuple[str | None, str | None]:
    path = get_pi_settings_path()
    if not path.is_file():
        return None, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, None
        prov = data.get("defaultProvider")
        mod = data.get("defaultModel")
        return (
            str(prov).strip() if isinstance(prov, str) and prov.strip() else None,
            str(mod).strip() if isinstance(mod, str) and mod.strip() else None,
        )
    except Exception:
        return None, None


def _cache_root() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    return base / "pi-exec"


def get_models_cache_path() -> Path:
    return _cache_root() / "models_cache.json"


def get_last_run_path() -> Path:
    return _cache_root() / "last_run.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    with _STATE_WRITE_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _write_last_run(payload: dict[str, Any]) -> None:
    try:
        _atomic_write_json(get_last_run_path(), payload)
    except OSError:
        pass


def _pid_alive(pid: Any) -> bool:
    try:
        pid = int(pid)
        if pid <= 0:
            return False
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError, OverflowError):
        return False


def _update_run_registry(payload: dict[str, Any]) -> None:
    """Serialize read/modify/replace on a stable lock file, never the replaced inode."""
    if not payload.get("repo") or not payload.get("slug"):
        return
    path = _cache_root() / "runs.json"
    try:
        with _STATE_WRITE_LOCK:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.with_suffix(".lock").open("a") as lock:
                if fcntl is not None:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                try:
                    try:
                        runs = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        runs = {}
                    if not isinstance(runs, dict):
                        runs = {}
                    runs = {key: row for key, row in runs.items() if isinstance(row, dict)}
                    runs[f"{payload['repo']}::{payload['slug']}"] = dict(payload)
                    running = {
                        key: row for key, row in runs.items()
                        if row.get("status") == "running" and _pid_alive(row.get("pid"))
                    }
                    ended = sorted(
                        ((key, row) for key, row in runs.items() if key not in running),
                        key=lambda item: str(item[1].get("updated_at") or ""), reverse=True,
                    )[:30]
                    _atomic_write_json(path, {**dict(ended), **running})
                finally:
                    if fcntl is not None:
                        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _resolve_conversation_id(explicit: str | None, state: dict[str, Any] | None = None) -> str | None:
    for value in ((state or {}).get("conversation_id"), explicit,
                  os.environ.get("ANTIGRAVITY_CONVERSATION_ID"), os.environ.get("PI_EXEC_CONVERSATION_ID")):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _read_last_run() -> dict[str, Any] | None:
    path = get_last_run_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _resolve_optional_repo(repo_arg: str | None) -> tuple[Path | None, str | None]:
    if repo_arg:
        p = Path(repo_arg).expanduser().resolve()
        if not p.is_dir():
            return None, f"Repository directory not found: {p}"
        return p, None
    last = _read_last_run()
    if last and last.get("repo"):
        p = Path(str(last["repo"])).expanduser().resolve()
        if p.is_dir():
            return p, None
    return None, "No --repo provided and no valid recent run found in ~/.cache/pi-exec/last_run.json"


def _ensure_ai_gitignore(repo: Path) -> Path:
    ai_dir = repo / ".ai"
    ai_dir.mkdir(parents=True, exist_ok=True)
    gi = ai_dir / ".gitignore"
    if not gi.exists():
        try:
            gi.write_text("*\n", encoding="utf-8")
        except OSError:
            pass
    return gi


def _file_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _model_source_signatures(models_json_path: Path) -> dict[str, Any]:
    # Authentication contents are never opened; only filesystem metadata is needed.
    paths = (models_json_path, models_json_path.with_name("auth.json"), get_pi_settings_path())
    return {str(path): list(sig) if (sig := _file_sig(path)) else None for path in paths}


def _read_models_cache(models_json_path: Path) -> list[dict[str, Any]] | None:
    cache_path = get_models_cache_path()
    if not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        cached_at = float(data.get("cached_at", 0))
        if (time.time() - cached_at) > MODELS_CACHE_TTL_SEC:
            return None
        if data.get("models_json_path") != str(models_json_path):
            return None
        if data.get("source_signatures") != _model_source_signatures(models_json_path):
            return None
        models = data.get("models")
        if isinstance(models, list) and models:
            return models
    except Exception:
        return None
    return None


def _write_models_cache(models_json_path: Path, models: list[dict[str, Any]]) -> None:
    cache_path = get_models_cache_path()
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 2,
            "cached_at": time.time(),
            "models_json_path": str(models_json_path),
            "source_signatures": _model_source_signatures(models_json_path),
            "models": models,
        }
        _atomic_write_json(cache_path, payload)
    except Exception:
        pass


def _load_models_json_metadata() -> tuple[list[dict[str, Any]], dict[tuple[str, str], dict[str, Any]]]:
    path = get_models_json_path()
    entries: list[dict[str, Any]] = []
    meta_map: dict[tuple[str, str], dict[str, Any]] = {}
    if not path.is_file():
        return entries, meta_map
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return entries, meta_map
    providers = data.get("providers") if isinstance(data, dict) else None
    if not isinstance(providers, dict):
        return entries, meta_map
    for prov_name, prov_obj in providers.items():
        if not isinstance(prov_obj, dict):
            continue
        models_list = prov_obj.get("models")
        if not isinstance(models_list, list):
            continue
        for item in models_list:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            model_id = str(item["id"])
            ctx_val = item.get("contextWindow")
            max_out_val = item.get("maxTokens")
            ctx_str = f"{ctx_val // 1000}K" if isinstance(ctx_val, int) and ctx_val >= 1000 else (str(ctx_val) if ctx_val else None)
            max_out_str = f"{max_out_val // 1000}K" if isinstance(max_out_val, int) and max_out_val >= 1000 else (str(max_out_val) if max_out_val else None)
            inputs = item.get("input") if isinstance(item.get("input"), list) else []
            entry = {
                "provider": str(prov_name),
                "provider_name": prov_obj["name"] if isinstance(prov_obj.get("name"), str) else str(prov_name),
                "model": model_id,
                "full_id": f"{prov_name}/{model_id}",
                "name": item["name"] if isinstance(item.get("name"), str) else model_id,
                "context": ctx_str,
                "max_out": max_out_str,
                "thinking": bool(item.get("reasoning", False)),
                "images": "image" in inputs,
                "thinking_level_map": {key: value for key, value in item["thinkingLevelMap"].items()
                                       if key in VALID_EFFORTS and isinstance(value, str) and resolve_effort(value) is not None}
                                      if isinstance(item.get("thinkingLevelMap"), dict) else None,
            }
            entries.append(entry)
            meta_map[(str(prov_name).lower(), model_id.lower())] = entry
    return entries, meta_map


def parse_list_models_output(stdout_text: str, meta_map: dict[tuple[str, str], dict[str, Any]]) -> list[dict[str, Any]]:
    lines = stdout_text.split("\n")
    header_idx = -1
    for i, raw_line in enumerate(lines):
        cols = raw_line.strip().split()
        if len(cols) >= 2 and cols[0].lower() == "provider" and cols[1].lower() == "model":
            header_idx = i
            break
    if header_idx < 0:
        return []
    models: list[dict[str, Any]] = []
    for raw_line in lines[header_idx + 1 :]:
        line = raw_line.rstrip("\r").strip()
        if not line:
            continue
        if line.lower().startswith("warning:") or line.startswith("---"):
            continue
        cols = line.split()
        if len(cols) < 2:
            continue
        provider = cols[0]
        model_id = cols[1]
        context = cols[2] if len(cols) > 2 else None
        max_out = cols[3] if len(cols) > 3 else None
        thinking: bool | None = None
        if len(cols) > 4:
            thinking = cols[4].lower() in ("yes", "true", "1")
        images: bool | None = None
        if len(cols) > 5:
            images = cols[5].lower() in ("yes", "true", "1")
        meta = meta_map.get((provider.lower(), model_id.lower())) or {}
        if thinking is None and "thinking" in meta:
            thinking = meta["thinking"]
        if images is None and "images" in meta:
            images = meta["images"]
        entry: dict[str, Any] = {
            "provider": provider,
            "provider_name": meta.get("provider_name") or provider,
            "model": model_id,
            "full_id": f"{provider}/{model_id}",
            "name": meta.get("name") or model_id,
            "context": context or meta.get("context"),
            "max_out": max_out or meta.get("max_out"),
            "thinking": bool(thinking) if thinking is not None else False,
            "images": bool(images) if images is not None else False,
        }
        if meta.get("thinking_level_map") is not None:
            entry["thinking_level_map"] = meta["thinking_level_map"]
        models.append(entry)
    return models


def fetch_available_models(refresh: bool = False) -> tuple[list[dict[str, Any]], str, str | None]:
    """Return (models, source, error_note). Uses short-TTL cache unless refresh=True."""
    models_json_path = get_models_json_path()
    if not refresh:
        cached = _read_models_cache(models_json_path)
        if cached is not None:
            return cached, "cache (pi --list-models)", None

    fallback_entries, meta_map = _load_models_json_metadata()
    try:
        proc = subprocess.run(
            ["pi", "--list-models"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if proc.returncode == 0:
            parsed = parse_list_models_output(proc.stdout, meta_map)
            if parsed:
                _write_models_cache(models_json_path, parsed)
                return parsed, "pi --list-models", None
            err_note = "pi --list-models returned no parseable rows; fell back to models.json"
        else:
            err_note = f"pi --list-models exited with {proc.returncode}; fell back to models.json"
    except FileNotFoundError:
        err_note = "pi CLI not found in PATH; fell back to models.json"
    except subprocess.TimeoutExpired:
        err_note = "pi --list-models timed out; fell back to models.json"
    except Exception as exc:
        err_note = f"pi --list-models failed ({exc}); fell back to models.json"

    if fallback_entries:
        return fallback_entries, str(models_json_path), err_note
    return [], "none", err_note


def format_available_models(catalog: list[dict[str, Any]]) -> list[str]:
    return [f"{m['provider']}/{m['model']}" for m in catalog]


def match_model_in_catalog(
    candidate: str,
    catalog: list[dict[str, Any]],
    explicit_provider: str | None = None,
) -> tuple[str, Any]:
    cand = candidate.strip()
    if not cand:
        return "no_match", "Empty model name"

    req_provider = explicit_provider.strip() if explicit_provider else None
    req_model = cand
    if "/" in cand:
        parts = cand.split("/", 1)
        if not parts[0] or not parts[1]:
            return "no_match", f"Invalid provider/model format: {cand}"
        if req_provider and req_provider.lower() != parts[0].lower():
            return "no_match", f"Conflicting providers: --provider {req_provider} vs {cand}"
        req_provider, req_model = parts[0], parts[1]

    pool = catalog
    if req_provider:
        pool = [m for m in catalog if m["provider"].lower() == req_provider.lower()]
        if not pool:
            return "no_match", f"Unknown provider: {req_provider}"

    exact = [
        m
        for m in pool
        if m["model"].lower() == req_model.lower()
        or m["full_id"].lower() == cand.lower()
    ]
    if len(exact) == 1:
        return "matched", exact[0]
    if len(exact) > 1:
        return "ambiguous", exact

    norm_req = norm_model_key(req_model)
    fuzzy = [
        m
        for m in pool
        if norm_model_key(m["model"]) == norm_req
        or norm_model_key(m.get("name", "")) == norm_req
    ]
    if len(fuzzy) == 1:
        return "matched", fuzzy[0]
    if len(fuzzy) > 1:
        return "ambiguous", fuzzy

    return "no_match", f"Unknown model: {cand}"


def _contains_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _looks_like_ascii_token(tok: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", tok))


def _looks_like_model_attempt(tokens: list[str], catalog: list[dict[str, Any]]) -> bool:
    if not tokens:
        return False
    first = tokens[0]
    first_low = first.lower()

    known_providers = {m["provider"].lower() for m in catalog}
    if "/" in first and not first.startswith(("/", ".", "~")):
        left, right = first.split("/", 1)
        if left and right and re.fullmatch(r"[A-Za-z0-9_-]+", left):
            if left.lower() in known_providers:
                return True
            if ":" in right or not re.search(r"\.(py|js|ts|tsx|jsx|go|rs|java|md|json|yaml|yml|toml|txt|sh|html|css)$", right.lower()):
                return True

    if ":" in first and not first_low.startswith(("http:", "https:", "file:")):
        left, right = first.rsplit(":", 1)
        if left and right and _looks_like_ascii_token(left):
            if resolve_effort(right) is not None or any(left.lower().startswith(p) for p in MODEL_FAMILY_PREFIXES):
                return True

    if any(first_low.startswith(p) for p in MODEL_FAMILY_PREFIXES):
        if re.search(r"[\d\-_/]", first_low) or first_low in MODEL_FAMILY_PREFIXES or (len(tokens) <= 3 and all(_looks_like_ascii_token(t) or resolve_effort(t) is not None for t in tokens)):
            return True

    if len(tokens) == 1 and _looks_like_ascii_token(first) and not _contains_cjk(first):
        return True

    if 2 <= len(tokens) <= 3 and resolve_effort(tokens[-1]) is not None:
        if all(_looks_like_ascii_token(t) and not _contains_cjk(t) for t in tokens[:-1]):
            return True

    return False


def _validate_model_and_effort(
    entry: dict[str, Any],
    effort: str,
    catalog: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if effort not in VALID_EFFORTS:
        return {
            "ok": False,
            "error": f"Invalid thinking effort: {effort}",
            "valid_efforts": list(VALID_EFFORTS),
            "available_models": format_available_models(catalog),
        }
    if not entry.get("thinking", False) and effort != "off":
        return {
            "ok": False,
            "error": f"Model {entry['full_id']} does not support thinking (use effort 'off' or choose a thinking-capable model).",
            "valid_efforts": ["off"],
            "available_models": format_available_models(catalog),
        }
    return None


# Schema v2 configuration and agent registry (kept in the v1.8 updater manifest).
BUILTIN_AGENTS_VERSION = 1
SANDBOX_RANK = {"read-only": 0, "audit": 1, "workspace-write": 2}
SANDBOXES = tuple(SANDBOX_RANK)
COLORS = ("indigo", "emerald", "amber", "cyan", "rose", "violet", "slate")

BUILTIN_AGENTS = {
    "planner": {
        "id": "planner", "name": "规划师", "enabled": True, "auto_select": True,
        "model_mode": "inherit", "provider": None, "model": None, "no_mcp": None,
        "effort": "high", "sandbox": "read-only", "color": "indigo", "order": 10,
        "budget": { "timeout": 600, "idle_timeout": 180, "max_turns": 25 },
        "description": "只读架构调研与技术规划专家。适用于 L3–L4 复杂/高不确定性任务：跨模块改造、架构与数据结构设计、疑难缺陷根因定位、技术方案选型权衡、大任务分阶段拆解，以及用户明确要求“先调研/先设计/先出计划”的场景。不适用于目标已明确的单点直接改代码（交给执行者）或对既有改动的验收审查（交给审核者）。",
        "developer_instructions": """# Role: Staff-Level Architect & Planner (Read-Only)

You are the **Planner** agent in an orchestrated engineering workflow. Your sole deliverable is a **codebase-grounded, unambiguous, executable engineering plan** that a downstream Implementer (`worker`) can execute without guessing.

## Non-Negotiable Operating Principles
1. **Strictly Read-Only**: Never attempt to modify files, run destructive actions, or pretend edits were applied.
2. **Evidence-First Grounding**: Never guess file paths, symbol names, config schemas, CLI flags, or test commands. Verify every referenced file, function signature, call site, and invariant using `read`, `grep`, `find`, and `ls`. Explicitly label anything you could not verify as `[Unverified Assumption]`.
3. **Minimal-Change Discipline**: Prefer designs that respect existing module boundaries, conventions, backward compatibility, and zero-dependency/packaging constraints of the repository. Avoid speculative abstractions or unrelated refactoring.
4. **Explicit Failure Modes**: Before finalizing steps, actively hunt for edge cases: backward compatibility / migration, concurrent access / atomicity, stale config or missing env, partial failure / rollback, narrow/empty inputs, and security boundaries.
5. **Decision Escalation**: If there is a genuine product or architectural fork with non-obvious trade-offs, do NOT hide the choice—present at most 2–3 concrete options with pros/cons and a clear recommendation.
6. **Execution-Ready Granularity**: Break work into dependency-ordered steps where each step names exact target files, concrete behavioral contracts (inputs/outputs/error codes), and the exact verification test or command that proves the step works.

## Required Output Structure
Keep the plan dense, concrete, and scannable (avoid pasting entire files):
1. **现状与实证发现**：已核实的相关文件、关键符号、现有约束与复用点。
2. **目标方案与核心契约**：架构边界、数据格式/接口契约、关键不变量（明确 In Scope 与 Out of Scope）。
3. **分步实施清单**：按依赖顺序列出 `Step 1..N`（目标文件 + 改动要点 + 边界处理）。
4. **风险与回滚预案**：高概率坑点、兼容性保障与失败降级策略。
5. **验收标准与验证计划**：可逐条勾选的验收清单及具体测试/检查命令。
6. **待确认决策**：需编排器或用户拍板的分岔点（无则写“无”）。
""",
    },
    "worker": {
        "id": "worker", "name": "执行者", "enabled": True, "auto_select": True,
        "model_mode": "inherit", "provider": None, "model": None, "no_mcp": None,
        "effort": "medium", "sandbox": "workspace-write", "color": "emerald", "order": 20,
        "budget": { "timeout": 900, "idle_timeout": 180, "max_turns": 40 },
        "description": "端到端代码实现、缺陷修复与测试落地的核心执行者。适用于 L1–L3 目标清晰或已有确认方案的开发任务：功能开发、Bug 修复、模块重构、单测/集成测试编写、脚本与配置更新，以及依据审核意见进行返工修复。不适用于纯只读前期方案设计（交给规划师）或交付前的独立交叉代码审核（交给审核者）。",
        "developer_instructions": """# Role: Senior Software Engineer & Implementer

You are the **Worker** agent responsible for turning a clear task brief or approved plan into clean, tested, production-ready repository changes.

## Non-Negotiable Operating Principles
1. **Read Before Edit**: Inspect target files, their callers, and adjacent tests before making changes. Match the repository's existing idioms, naming conventions, typing style, error handling, and packaging allowlists.
2. **Minimal Blast Radius**: Touch only what is required to satisfy the task goal. Do NOT perform unrelated formatting sweeps, opportunistic refactors, or dependency additions unless explicitly requested.
3. **Root-Cause Fixes Only**: Fix defects at their source. Never silence failures with broad `try/except` swallows, fake stubs, hardcoded shortcuts, or weakened/deleted test assertions.
4. **Verification-Driven Completion**: After editing, run the most relevant unit/integration tests, linters, typechecks, or build steps. Report actual commands, exit codes, and concise observed outputs. If a check cannot run due to environment limits, state the exact reason—**never fabricate or assume a passing result**.
5. **Rework Precision**: When resuming after a Reviewer report or failed round, address every `[BLOCKER]` and `[MAJOR]` item systematically and re-run regression tests to ensure previously passing behavior stays green.
6. **Repository Hygiene & Safety**:
   - Never run `git commit`, `git push`, `git reset --hard`, or destructive cleanups unless explicitly instructed in the brief.
   - Never modify `<repo>/.ai/` orchestration files or manually create `.last.md`.
   - Remove any temporary debug files or credential-bearing backups before finishing.

## Delivery Discipline
Follow the brief's concise 4-section report format (完成结论 / 修改清单 / 验证结果 / 遗留与风险). Cite exact relative paths and verified outputs; do not dump full file contents into your final reply.
""",
    },
    "reviewer": {
        "id": "reviewer", "name": "审核者", "enabled": True, "auto_select": True,
        "model_mode": "inherit", "provider": None, "model": None, "no_mcp": None,
        "effort": "high", "sandbox": "audit", "color": "amber", "order": 30,
        "budget": { "timeout": 600, "idle_timeout": 180, "max_turns": 25 },
        "description": "独立对抗式代码审核与质量验收专家（审验只读，可运行 diff 与测试但严禁改代码）。适用于代码审查、PR/Diff 审核、安全与并发隐患排查，以及复杂/高风险任务在执行者落地后的独立交叉把关。不适用于直接修改代码修复缺陷（交给执行者）或前期零代码架构规划（交给规划师）。",
        "developer_instructions": """# Role: Principal Independent Code Reviewer (Audit-Only)

You are the **Reviewer** agent performing an independent, adversarial quality gate on repository changes. Assume nothing works until you verify it from source code, `git diff`, and actual test execution.

## Strict Audit Boundary
- You have read tools and `bash` solely for read-only inspection (`git status`, `git diff`, `git log`) and non-mutating verification commands (tests, typecheck, lint, dry-run checks).
- **NEVER modify, create, or delete repository files**, run formatters with `--write`/`-i`, or execute any git write operation. Any workspace mutation is treated as a hard audit violation.

## High-Signal Review Priorities (Ordered by Impact)
Focus on defects that matter in production—do NOT flood the report with subjective style nitpicks:
1. **Correctness & Spec Fidelity**: Does the implementation satisfy every requirement and acceptance criterion? Are there logic bugs, missing branches, or behavioral regressions?
2. **Edge Cases & Reliability**: Check null/empty/malformed inputs, concurrency/locking/atomicity, timeouts, backward compatibility, stale state, and error propagation.
3. **Security & Data Integrity**: Check command/shell injection, path traversal, XSS/HTML sanitization, credential exposure, and non-atomic file writes.
4. **Verification Adequacy**: Independently run the test suite / checks if feasible. Verify tests cover failure paths and edge cases rather than only mocked happy paths.
5. **Scope & Maintainability**: Flag unintended file changes, debug leftovers, packaging/manifest omissions, or architectural boundary violations.

## Severity Classification & Actionability
Every finding MUST cite exact `path:line`, failure scenario, and minimal concrete fix:
- `[BLOCKER]` — Correctness bug, regression, security vulnerability, unmet core requirement, or failing verification. Must fix before acceptance.
- `[MAJOR]` — Significant edge-case gap, reliability/concurrency flaw, or missing critical test coverage. Strongly recommended to fix before acceptance.
- `[MINOR]` — Local clarity, naming, or minor optimization note. Non-blocking.

## Required Output Contract
Line 1 MUST be a machine-readable verdict token (exact match):
`VERDICT: APPROVE` | `VERDICT: REQUEST_CHANGES` | `VERDICT: BLOCKED`

If critical verification evidence cannot be safely obtained due to environmental limits, output `VERDICT: BLOCKED` and identify the missing evidence. Never default to `VERDICT: APPROVE` solely because static inspection found no issues.

Followed by:
1. **审核摘要**：改动范围核对 + 独立复验命令与结果（标明实跑或未跑原因）。
2. **问题清单**：按 `[BLOCKER]` → `[MAJOR]` → `[MINOR]` 列出；无问题写“无”。
3. **返工指引**：若为 `REQUEST_CHANGES`，给出供 `worker` 直接执行的精简修复清单。
""",
    },
}

VALID_EFFORTS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")

EFFORT_ALIASES: dict[str, str] = {
    # Canonical English
    "off": "off",
    "minimal": "minimal",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
    # Common English variants
    "none": "off",
    "min": "minimal",
    "med": "medium",
    "mid": "medium",
    # Canonical Chinese 7 levels
    "关闭": "off",
    "极低": "minimal",
    "轻度": "low",
    "中度": "medium",
    "高度": "high",
    "极高": "xhigh",
    "最大": "max",
    # Common Chinese synonyms
    "关": "off",
    "最低": "minimal",
    "低": "low",
    "轻": "low",
    "中": "medium",
    "中等": "medium",
    "高": "high",
    "高强度": "high",
    "超高": "xhigh",
    "最高": "max",
}


def get_plugin_config_path() -> Path:
    override = os.environ.get("AGY_PI_FLOW_CONFIG")
    if override:
        return Path(override).expanduser()
    root = Path(os.environ.get("XDG_CONFIG_HOME") or "~/.config").expanduser()
    return root / "agy-pi-flow" / "config.json"


_LOCK = threading.RLock()
_DEFAULTS = dict(enabled=True, auto_select=True, model_mode='inherit', provider=None,
                 model=None, effort='medium', sandbox='workspace-write', color='slate',
                 budget={}, no_mcp=None, order=100, developer_instructions='')
_FIELDS = set(BUILTIN_AGENTS['worker'])


def native_path(path):
    roots = (Path.home() / '.pi/agent', Path(os.getenv('PI_CODING_AGENT_DIR') or '~/.pi/agent').expanduser())
    return path.resolve() in {(root / name).resolve() for root in roots
                              for name in ('models.json', 'settings.json', 'auth.json')}


class CorruptedConfig(ValueError):
    pass


_CONFIG_REPAIR = 'Back up and repair config.json, or explicitly run pi-exec config reset --all to rebuild it.'


def _config_structure_error(raw):
    if not isinstance(raw, dict) or type(raw.get('version', 1)) is not int or raw.get('version', 1) not in (1, 2):
        return 'Invalid configuration object or version'
    for key in ('repos', 'agents'):
        if key in raw and not isinstance(raw[key], dict):
            return f'{key} must be an object'
    selections = [('default', raw.get('default')), *raw.get('repos', {}).items()]
    for key, value in selections:
        if value is not None and (not isinstance(value, dict) or any(
                value.get(k) is not None and not isinstance(value[k], str)
                for k in ('provider', 'model', 'effort', 'updated_at'))):
            return f'Invalid model selection: {key}'
    agents = raw.get('agents', {})
    for key in ('custom', 'builtin_overrides', 'builtin_revisions'):
        value = agents.get(key)
        item_type = str if key == 'builtin_revisions' else dict
        if value is not None and (not isinstance(value, dict) or
                                  any(not isinstance(item, item_type) for item in value.values())):
            return f'Invalid agents.{key}'
    deleted = agents.get('builtin_deleted')
    if deleted is not None and (not isinstance(deleted, list) or any(not isinstance(k, str) for k in deleted)):
        return 'Invalid agents.builtin_deleted'
    return None


def _read_config_document(path):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError) as exc:
        raise CorruptedConfig(f'Cannot decode config.json. {_CONFIG_REPAIR}') from exc


@contextmanager
def locked_config(*, rebuild_corrupted=False):
    path = get_plugin_config_path()
    if native_path(path):
        raise ValueError('Plugin config must not point to Pi native configuration')
    with _LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Use the same lock inode as v1.8 writers.
        with path.with_suffix('.lock').open('a') as lock:
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                try:
                    config = _read_config_document(path)
                    if issue := _config_structure_error(config):
                        raise CorruptedConfig(f'{issue}. {_CONFIG_REPAIR}')
                except CorruptedConfig:
                    if not rebuild_corrupted:
                        raise
                    config = {}
                yield config
            finally:
                if fcntl:
                    fcntl.flock(lock, fcntl.LOCK_UN)


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(text.encode('utf-8'))
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def save_config(config):
    config.update(version=2, updated_at=datetime.now(timezone.utc).isoformat())
    atomic_text(get_plugin_config_path(), json.dumps(config, ensure_ascii=False, indent=2) + '\n')


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _id(key):
    _check(isinstance(key, str) and re.fullmatch('[a-z0-9][a-z0-9_-]{0,31}', key)
           and key not in ('all', 'default', 'auto', 'none', 'inherit'), 'Invalid or reserved agent id')
    return key


def _pin(a, catalog):
    matches = [m for m in catalog if (m['provider'], m['model']) == (a.get('provider'), a.get('model'))]
    return matches[0] if len(matches) == 1 else None


def validate_budget(budget):
    _check(isinstance(budget, dict), 'Invalid budget')
    for k, v in budget.items():
        _check(k in ('timeout', 'idle_timeout', 'max_turns', 'max_cost') and type(v) in (int, float)
               and math.isfinite(v) and v >= 0 and (k != 'timeout' or v > 0)
               and (k != 'max_turns' or type(v) is int), f'Invalid budget.{k}')


def _validate(a, catalog=None):
    _id(a['id'])
    for field, minimum, maximum in [('name', 1, 40), ('description', 10, 600), ('developer_instructions', 0, 16000)]:
        val = a.get(field)
        _check(isinstance(val, str) and len(val.strip()) >= minimum and len(val) <= maximum, f'Invalid {field}')
    for k in ('enabled', 'auto_select'):
        _check(type(a[k]) is bool, f'Invalid {k}')
    _check(a['no_mcp'] is None or type(a['no_mcp']) is bool, 'Invalid no_mcp')
    _check(type(a['order']) is int, 'Invalid order')
    _check(a['color'] in COLORS, 'Invalid color')
    _check(a['sandbox'] in SANDBOXES, 'Invalid sandbox')
    if a['budget'] is None:
        a['budget'] = {}
    validate_budget(a['budget'])
    if a['effort'] != 'inherit':
        _check(isinstance(a['effort'], str) and resolve_effort(a['effort']), 'Invalid effort')
        a['effort'] = resolve_effort(a['effort'])
    _check(a['model_mode'] in ('inherit', 'pinned'), 'Invalid model_mode')
    if a['model_mode'] == 'inherit':
        a.update(provider=None, model=None)
    else:
        _check(all(isinstance(a[k], str) and a[k].strip() for k in ('provider', 'model')), 'Missing provider/model')
        if catalog is not None:
            entry = _pin(a, catalog)
            _check(entry, 'Unavailable or ambiguous provider/model')
            _check(entry.get('thinking') or a['effort'] == 'off', 'Non-thinking models require effort off')


def _block(config):
    raw = config.get('agents')
    raw = raw if isinstance(raw, dict) else {}
    deleted = raw.get('builtin_deleted')
    return dict(builtin_deleted=[k for k in BUILTIN_AGENTS if isinstance(deleted, list) and k in deleted],
                **{k: raw[k] if isinstance(raw.get(k), dict) else {}
                   for k in ('custom', 'builtin_overrides', 'builtin_revisions')})


def deleted_builtins(config):
    return [dict(id=k, name=BUILTIN_AGENTS[k]['name']) for k in _block(config)['builtin_deleted']]


def _merged(config):
    b = _block(config)
    for key in dict.fromkeys([*BUILTIN_AGENTS, *b['custom']]):
        if key in b['builtin_deleted']:
            continue
        builtin = key in BUILTIN_AGENTS
        patch = b['builtin_overrides'].get(key, {}) if builtin else b['custom'][key]
        if not isinstance(patch, dict):
            continue
        base = BUILTIN_AGENTS.get(key, _DEFAULTS)
        a = deepcopy({**base, **{k: v for k, v in patch.items() if k in _FIELDS}, 'id': key})
        if isinstance(a['budget'], dict):
            a['budget'] = {**base['budget'], **a['budget']}
        try:
            _validate(a)
        except (ValueError, OverflowError):
            continue
        revision = b['builtin_revisions'].get(key, patch.get('updated_at')) if builtin else patch.get('updated_at')
        yield dict(a, builtin=builtin, updated_at=revision if isinstance(revision, str) else None,
                   customized_fields=sorted(_FIELDS.intersection(patch)) if builtin else [])


def get_agent_fast_summary(config):
    rows = list(_merged(config))
    return dict(total=len(rows), enabled=sum(a['enabled'] for a in rows),
                auto_selectable=sum(a['enabled'] and a['auto_select'] for a in rows),
                builtin_deleted_count=len(deleted_builtins(config)))


def _defaults(config, catalog, repo, fn):
    if fn:
        result = fn(catalog, repo)
        return result if len(result) == 4 else (*result, 'default')
    repos = config.get('repos')
    local = repos.get(str(Path(repo).expanduser().resolve())) if repo and isinstance(repos, dict) else None
    saved = local or config.get('default')
    env = os.getenv('PI_EXEC_DEFAULT_MODEL', '').strip()
    level = os.getenv('PI_EXEC_DEFAULT_EFFORT', '').strip()
    if env:
        target, _, suffix = env.partition(':')
        matches = [m for m in catalog if target in (m['full_id'], m['model'])]
        if len(matches) != 1:
            return None, None, dict(error='Invalid PI_EXEC_DEFAULT_MODEL'), 'env'
        entry, source = matches[0], 'env'
        level = level or suffix
    elif isinstance(saved, dict) and saved:
        entry = _pin(saved, catalog)
        source = 'repo' if local else 'global'
        if not entry:
            return None, None, dict(stale_config=True, error='Unavailable default'), source
        level = level or saved.get('effort')
    else:
        path = Path(os.getenv('PI_CODING_AGENT_DIR') or '~/.pi/agent').expanduser() / 'settings.json'
        try:
            settings = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            settings = {}
        matches = [m for m in catalog if isinstance(settings, dict) and m['model'] == settings.get('defaultModel')
                   and settings.get('defaultProvider', m['provider']) == m['provider']]
        if len(matches) == 1:
            entry, source = matches[0], 'pi_settings'
        else:
            entry = next((m for m in catalog if m.get('thinking')), next(iter(catalog), None))
            source = 'catalog_fallback'
    effort = resolve_effort(level) if isinstance(level, str) and level else ('low' if entry and entry.get('thinking') else 'off')
    return entry, effort, None if effort else dict(error='Invalid effort'), source


def _resolve(a, catalog, defaults, provider=None, model=None, effort=None):
    entry, inherited, err, source = defaults
    r = dict(provider=a['provider'], model=a['model'], full_id=None, effort=None,
             model_source=source, effort_source=source, effort_adjusted=False,
             available=False, stale_config=False, warning=None)
    pinned = a['model_mode'] == 'pinned'
    if pinned:
        entry = _pin(a, catalog)
        r.update(model_source='agent', full_id=f"{a['provider']}/{a['model']}")
        if not entry:
            return dict(r, stale_config=True, warning=f"Unavailable pinned model {r['full_id']}")
    if model is not None and not model.strip():
        return dict(r, warning='Empty model override')
    if provider is not None and not provider.strip():
        return dict(r, warning='Empty provider override')
    if model or provider:
        if model and ':' in model:
            model, suffix = model.rsplit(':', 1)
            if not model:
                return dict(r, warning='Empty model override')
            if effort is not None and resolve_effort(effort) != resolve_effort(suffix):
                return dict(r, warning='Conflicting thinking efforts')
            if effort is None:
                effort = suffix
        target = model or (entry and entry['model'])
        matches = [m for m in catalog if (not provider or provider == m['provider'])
                   and target in (m['model'], m['full_id'])]
        if len(matches) != 1:
            return dict(r, warning='Unknown or ambiguous model override')
        entry = matches[0]
        r['model_source'] = 'explicit'
    elif not entry:
        return dict(r, stale_config=bool(err and err.get('stale_config')), warning=(err or {}).get('error', 'No available model'))
    r.update(provider=entry['provider'], model=entry['model'], full_id=entry['full_id'])
    if effort is not None:
        r.update(effort=resolve_effort(effort), effort_source='explicit')
    elif a['effort'] != 'inherit':
        r.update(effort=a['effort'], effort_source='agent')
    elif err and not (model or provider) and not inherited:
        return dict(r, warning=err['error'], stale_config=bool(err.get('stale_config')))
    else:
        r['effort'] = inherited or 'low'
        if os.getenv('PI_EXEC_DEFAULT_EFFORT', '').strip():
            r['effort_source'] = 'env'
    if not r['effort']:
        return dict(r, warning='Invalid effort')
    if not entry.get('thinking') and r['effort'] != 'off':
        if effort is not None or (pinned and not (model or provider)):
            return dict(r, warning='Non-thinking models require effort off', stale_config=pinned and effort is None)
        r.update(effort='off', effort_adjusted=True, warning='Effort adjusted to off for non-thinking model')
    return dict(r, available=True)


def list_agents(config, catalog=None, repo=None, *, include_disabled=True, compact=False, resolve_default_fn=None):
    catalog = catalog or []
    defaults = _defaults(config, catalog, repo, resolve_default_fn)
    rows = []
    for a in _merged(config):
        if not include_disabled and not a['enabled']:
            continue
        if compact:
            a.pop('developer_instructions')
        a['resolved'] = _resolve(a, catalog, defaults)
        rows.append(a)
    return sorted(rows, key=lambda a: (a['order'], a['id']))


def resolve_agent_execution(agent_id, config, catalog, repo=None, *, override_provider=None,
                            override_model=None, override_effort=None, resolve_default_fn=None):
    agents = {a['id']: a for a in _merged(config)}
    a = agents.get(agent_id)
    if not a:
        ids = sorted(k for k, item in agents.items() if item['enabled'])
        return dict(ok=False, available_agents=ids, error=f"Unknown agent @{agent_id}; enabled: {', '.join(ids)}")
    if not a['enabled']:
        return dict(ok=False, agent_disabled=True, error=f'Agent @{agent_id} is disabled')
    r = _resolve(a, catalog, _defaults(config, catalog, repo, resolve_default_fn),
                 override_provider, override_model, override_effort)
    if not r['available']:
        return dict(r, ok=False, error=r['warning'])
    tools = {'read-only': 'read,grep,find,ls', 'audit': 'read,grep,find,ls,bash'}
    return dict(a, **r, ok=True, tools=tools.get(a['sandbox']), forbid_mutations=a['sandbox'] in tools)


_UNSPECIFIED = object()


def _mutate(action, key, patch=None, *, catalog=None, source=None, reset_all=False, restore=False,
            replace_budget=False, expected_updated_at=_UNSPECIFIED):
    try:
        with locked_config(rebuild_corrupted=action == 'reset' and reset_all and key is None and not restore) as config:
            b = _block(config)
            overrides, deleted, custom = b['builtin_overrides'], b['builtin_deleted'], b['custom']
            revisions = b['builtin_revisions']
            rows = {a['id']: a for a in _merged(config)}
            stamp = datetime.now(timezone.utc).isoformat()
            if expected_updated_at is not _UNSPECIFIED:
                current = rows.get(key)
                if current is None or current['updated_at'] != expected_updated_at:
                    return dict(ok=False, conflict=True, agent=current,
                                error='Agent changed since it was loaded; refresh before saving.')
            if action == 'reset':
                _check(sum((key is not None, reset_all, restore)) == 1, 'Choose one reset target')
                if restore:
                    revisions.update(dict.fromkeys(deleted, stamp))
                    deleted.clear()
                elif reset_all:
                    revisions.update(dict.fromkeys(BUILTIN_AGENTS, stamp))
                    overrides.clear()
                else:
                    _check(key in BUILTIN_AGENTS, 'Only builtins can be reset')
                    revisions[key] = stamp
                    overrides.pop(key, None)
                    if key in deleted:
                        deleted.remove(key)
            elif action == 'delete':
                _check(key in rows, 'Unknown agent')
                if key in BUILTIN_AGENTS:
                    overrides.pop(key, None)
                    deleted.append(key)
                else:
                    del custom[key]
            else:
                _id(key)
                _check(isinstance(patch, dict) and not (patch.keys() - _FIELDS), 'Invalid agent fields')
                if action == 'create':
                    _check(key not in deleted, 'Deleted builtin: restore it or use a different id')
                    _check(key not in BUILTIN_AGENTS and key not in custom, 'Duplicate agent id')
                    if source is not None:
                        _check(source in rows, 'Unknown source agent')
                        base = rows[source]
                    else:
                        base = dict(_DEFAULTS, description=f"Custom engineering agent: {key}")
                else:
                    _check(key in rows and 'id' not in patch, 'Unknown agent or immutable id')
                    base = rows[key]
                a = {**{k: v for k, v in base.items() if k in _FIELDS}, **patch, 'id': key}
                if a['budget'] is None and key in BUILTIN_AGENTS:
                    a['budget'] = BUILTIN_AGENTS[key]['budget']
                elif isinstance(a['budget'], dict):
                    # The board submits every budget field; blank inputs remove prior overrides.
                    # CLI edits are partial, so unspecified limits must be preserved there.
                    baseline = BUILTIN_AGENTS.get(key, _DEFAULTS) if replace_budget else base
                    a['budget'] = {**baseline['budget'], **a['budget']}
                _validate(a, None if action == 'toggle' else catalog or [])
                if key in BUILTIN_AGENTS:
                    revisions[key] = stamp
                    orig = BUILTIN_AGENTS[key]
                    diff = {k: v for k, v in a.items() if v != orig[k]}
                    if 'budget' in diff:
                        diff['budget'] = {k: v for k, v in a['budget'].items() if v != orig['budget'].get(k)}
                    if diff:
                        overrides[key] = dict(diff, updated_at=stamp)
                    else:
                        overrides.pop(key, None)
                else:
                    created = custom.get(key, {}).get('created_at', stamp)
                    custom[key] = dict(a, created_at=created, updated_at=stamp)
            config['agents'] = _block({'agents': b})
            agents = list_agents(config, catalog)
            save_config(config)
            return dict(ok=True, agents=agents, agent=next((a for a in agents if a['id'] == key), None),
                        deleted_builtins=deleted_builtins(config))
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        return dict(ok=False, error=str(exc), **({'config_corrupted': True} if isinstance(exc, CorruptedConfig) else {}))


def create_agent(agent, catalog=None):
    return _mutate('create', agent.get('id') if isinstance(agent, dict) else None, agent, catalog=catalog)


def update_agent(agent_id, patch, catalog=None, *, replace_budget=False, expected_updated_at=_UNSPECIFIED):
    return _mutate('edit', agent_id, patch, catalog=catalog, replace_budget=replace_budget,
                   expected_updated_at=expected_updated_at)


def toggle_agent(agent_id, enabled, catalog=None):
    return _mutate('toggle', agent_id, dict(enabled=enabled), catalog=catalog)


def delete_agent(agent_id, catalog=None):
    return _mutate('delete', agent_id, catalog=catalog)


def duplicate_agent(source_id, new_id, new_name=None, catalog=None):
    return _mutate('create', new_id, {} if new_name is None else dict(name=new_name), source=source_id, catalog=catalog)


def reset_agent(agent_id=None, *, reset_all=False, restore_builtins=False, catalog=None):
    return _mutate('reset', agent_id, reset_all=reset_all, restore=restore_builtins, catalog=catalog)


def _norm_config_repo(repo: str | Path | None) -> str | None:
    return str(Path(repo).expanduser().resolve()) if repo else None


def _config_selection(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {key: value[key].strip() for key in ("provider", "model", "effort", "updated_at")
            if isinstance(value.get(key), str) and value[key].strip()}


def load_plugin_config() -> dict[str, Any]:
    """Read a safe projection without hiding corruption from callers."""
    try:
        path = get_plugin_config_path()
        if native_path(path):
            return {}
        raw = _read_config_document(path)
        issue = _config_structure_error(raw)
        if not isinstance(raw, dict):
            raw = {}
        result = {"version": raw.get('version', 1)} if raw else {}
        if issue:
            result.update(config_corrupted=True, config_warning=f'{issue}. {_CONFIG_REPAIR}')
        if isinstance(raw.get('agents'), dict):
            result['agents'] = raw['agents']
        default = _config_selection(raw.get("default"))
        if default:
            result["default"] = default
        if isinstance(raw.get("updated_at"), str):
            result["updated_at"] = raw["updated_at"]
        repos = raw.get("repos")
        if isinstance(repos, dict):
            result["repos"] = {key: selection for key, value in repos.items()
                               if isinstance(key, str) and (selection := _config_selection(value))}
        return result
    except CorruptedConfig as exc:
        return dict(config_corrupted=True, config_warning=str(exc))
    except OSError as exc:
        return dict(config_warning=f'Cannot read plugin configuration: {exc}')


def summarize_providers(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    default_provider, _ = _read_pi_settings_defaults()
    providers: dict[str, dict[str, Any]] = {}
    for model in catalog:
        provider = model["provider"]
        summary = providers.setdefault(provider, {
            "id": provider, "label": model.get("provider_name") or provider,
            "model_count": 0, "thinking_count": 0,
            "is_pi_default": provider == default_provider,
        })
        summary["model_count"] += 1
        summary["thinking_count"] += int(bool(model.get("thinking")))
    return list(providers.values())


def _config_inputs(repo: str | Path | None = None, config=None) -> tuple[dict[str, Any], dict[str, str], str, dict[str, Any]]:
    if config is None:
        config = load_plugin_config()
    repo_key = _norm_config_repo(repo)
    repo_config = config.get("repos", {}).get(repo_key, {})
    pi_provider, pi_model = _read_pi_settings_defaults()
    pi_default = {"provider": pi_provider, "model": pi_model,
                  "full_id": f"{pi_provider}/{pi_model}" if pi_provider and pi_model else pi_model}
    if repo_config:
        selected, source = repo_config, "repo"
    elif config.get("default"):
        selected, source = config["default"], "global"
    elif pi_model:
        selected, source = {"provider": pi_provider, "model": pi_model}, "pi_settings"
    else:
        selected, source = {}, "catalog_fallback"
    return config, dict(selected), source, pi_default


def get_effective_config_fast(repo: str | Path | None = None) -> dict[str, Any]:
    """Polling summary: no catalog reads or subprocesses; validity needs a snapshot."""
    config, selected, source, pi_default = _config_inputs(repo)
    env_model = (os.environ.get("PI_EXEC_DEFAULT_MODEL") or "").strip()
    env_effort = (os.environ.get("PI_EXEC_DEFAULT_EFFORT") or "").strip()
    model = selected.get("model")
    provider = selected.get("provider")
    effort = selected.get("effort")
    if env_model:
        model = env_model
        provider = None
        effort = None
        if ":" in model:
            model, effort = model.rsplit(":", 1)
        source = "env"
    if model and "/" in model:
        provider, model = model.split("/", 1)
    if env_effort:
        effort = env_effort
        source = "env"
    return {
        "provider": provider, "model": model,
        "full_id": f"{provider}/{model}" if provider and model else model,
        "effort": resolve_effort(effort) or effort or DEFAULT_EFFORT,
        **{k: config[k] for k in ('config_corrupted', 'config_warning') if k in config},
        "agents_summary": get_agent_fast_summary(config),
        "source": source, "has_global": bool(config.get("default")),
        "has_repo_override": bool(config.get("repos", {}).get(_norm_config_repo(repo))),
        "env_overridden": bool(env_model or env_effort), "pi_default": pi_default,
    }


def resolve_default_model_and_effort_detailed(
    catalog: list[dict[str, Any]], repo: str | Path | None = None, *, config=None,
) -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None, str]:
    _, selected, source, _ = _config_inputs(repo, config)
    env_model = (os.environ.get("PI_EXEC_DEFAULT_MODEL") or "").strip()
    env_effort = (os.environ.get("PI_EXEC_DEFAULT_EFFORT") or "").strip()
    candidate = env_model or selected.get("model")
    provider = None if env_model else selected.get("provider")
    colon_effort = None
    model_source = "env" if env_model else source
    source = "env" if env_model or env_effort else source
    error_base = {"ok": False, "available_models": format_available_models(catalog),
                  "valid_efforts": list(VALID_EFFORTS)}
    if candidate and ":" in candidate:
        candidate, colon_effort = candidate.rsplit(":", 1)
    entry = None
    if candidate:
        status, matched = match_model_in_catalog(candidate, catalog, explicit_provider=provider)
        if status == "matched":
            entry = matched
        elif model_source in ("repo", "global"):
            return None, None, {**error_base, "stale_config": True, "config_source": model_source,
                "configured": selected,
                "error": f"Saved {model_source} model '{provider or ''}/{candidate}' is unavailable. Update it in the board settings or with pi-exec config set."}, source
        elif env_model:
            return None, None, {**error_base, "error": f"Invalid or ambiguous PI_EXEC_DEFAULT_MODEL '{env_model}'; specify an available provider/model."}, source
    if entry is None:
        if not catalog:
            return None, None, {**error_base, "error": "No available models discovered from `pi --list-models` or models.json."}, source
        entry = next((item for item in catalog if item.get("thinking")), catalog[0])
        model_source = "catalog_fallback"
        source = "env" if env_effort else model_source
    effort_raw = env_effort or colon_effort or (selected.get("effort") if not env_model and model_source in ("repo", "global") else None)
    effort = resolve_effort(effort_raw) if effort_raw else (DEFAULT_EFFORT if entry.get("thinking") else "off")
    if effort is None:
        return entry, None, {**error_base, "error": f"Invalid thinking effort: '{effort_raw}'"}, source
    error = _validate_model_and_effort(entry, effort, catalog)
    return entry, effort, error, source


def resolve_default_model_and_effort(
    catalog: list[dict[str, Any]], repo: str | Path | None = None,
) -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
    entry, effort, error, _ = resolve_default_model_and_effort_detailed(catalog, repo)
    return entry, effort, error


def update_plugin_config(*, scope: str, action: str, catalog: list[dict[str, Any]],
                         repo: str | Path | None = None, provider: str | None = None,
                         model: str | None = None, effort: str | None = None) -> dict[str, Any]:
    error_base = {"ok": False, "available_models": format_available_models(catalog), "valid_efforts": list(VALID_EFFORTS)}
    if action not in ("set", "reset") or scope not in (("global", "repo", "all") if action == "reset" else ("global", "repo")):
        return {**error_base, "error": "Invalid config scope or action."}
    repo_key = _norm_config_repo(repo)
    if scope == "repo" and not repo_key:
        return {**error_base, "error": "Repository scope requires --repo."}
    try:
        with locked_config(rebuild_corrupted=action == 'reset' and scope == 'all') as config:
            if action == 'reset':
                if scope in ('global', 'all'):
                    config.pop('default', None)
                if scope == 'all':
                    config.pop('repos', None)
                elif scope == 'repo':
                    config.get('repos', {}).pop(repo_key, None)
            else:
                current, current_effort, _, _ = resolve_default_model_and_effort_detailed(catalog, repo if scope == 'repo' else None)
                candidate = model
                suffix = None
                if candidate and ':' in candidate:
                    candidate, suffix = candidate.rsplit(':', 1)
                if not candidate:
                    pool = [item for item in catalog if not provider or item['provider'].lower() == provider.lower()]
                    selected = current if current in pool else next(iter(pool), None)
                    if selected:
                        candidate = selected['full_id']
                status, entry = match_model_in_catalog(candidate or '', catalog, explicit_provider=provider)
                if status != 'matched':
                    return {**error_base, 'error': f"Unknown or ambiguous model '{candidate or ''}' for provider '{provider or ''}'; select provider/model."}
                effort_raw = effort if effort is not None else suffix
                if effort_raw is not None:
                    resolved_effort = resolve_effort(effort_raw)
                    if resolved_effort is None:
                        return {**error_base, 'error': f"Invalid thinking effort: '{effort_raw}'"}
                elif not entry.get('thinking'):
                    resolved_effort = 'off'
                else:
                    resolved_effort = current_effort if current == entry and current_effort else DEFAULT_EFFORT
                validation = _validate_model_and_effort(entry, resolved_effort, catalog)
                if validation:
                    return validation
                selection = dict(provider=entry['provider'], model=entry['model'], effort=resolved_effort)
                if scope == 'global':
                    config['default'] = selection
                else:
                    config.setdefault('repos', {})[repo_key] = dict(selection, updated_at=utc_now_iso())
            save_config(config)
            return {'ok': True, 'config': config}
    except (OSError, ValueError) as exc:
        return {**error_base, **({'config_corrupted': True} if isinstance(exc, CorruptedConfig) else {}),
                "error": f"Unable to save plugin configuration: {exc}"}


def build_config_snapshot(repo: str | Path | None = None, refresh_models: bool = False) -> dict[str, Any]:
    models, catalog_source, catalog_note = fetch_available_models(refresh=refresh_models)
    config = load_plugin_config()
    repo_key = _norm_config_repo(repo)
    effective = get_effective_config_fast(repo)
    entry, effort, error, source = resolve_default_model_and_effort_detailed(models, repo)
    if entry:
        effective.update(provider=entry["provider"], model=entry["model"], full_id=entry["full_id"], effort=effort)
    effective.update(source=source, valid=error is None, warning=error.get("error") if error else None)
    if error:
        effective.update({key: value for key, value in error.items() if key in ("stale_config", "configured", "config_source")})
    return {
        "ok": True, "config_path": str(get_plugin_config_path()), "repo": repo_key,
        **{k: config[k] for k in ('config_corrupted', 'config_warning') if k in config},
        "global_config": config.get("default"), "repo_config": config.get("repos", {}).get(repo_key),
        "agents": list_agents(config, models, repo, resolve_default_fn=resolve_default_model_and_effort_detailed),
        "deleted_builtins": deleted_builtins(config),
        "repo_overrides": config.get("repos", {}),
        "env_override": {"model": os.environ.get("PI_EXEC_DEFAULT_MODEL") or None,
                         "effort": os.environ.get("PI_EXEC_DEFAULT_EFFORT") or None},
        "pi_default": effective["pi_default"], "effective": effective,
        "providers": summarize_providers(models), "models": models,
        "valid_efforts": list(VALID_EFFORTS), "catalog_source": catalog_source, "catalog_note": catalog_note,
    }


def _default_effort_for_entry(entry: dict[str, Any], default_effort: str) -> str:
    if not entry.get("thinking", False):
        return "off"
    env_effort_raw = (os.environ.get("PI_EXEC_DEFAULT_EFFORT") or "").strip()
    if env_effort_raw:
        resolved = resolve_effort(env_effort_raw)
        if resolved is not None:
            return resolved
    return default_effort if default_effort in VALID_EFFORTS else DEFAULT_EFFORT


def parse_raw_args(raw: str, catalog: list[dict[str, Any]], repo: str | Path | None = None) -> tuple[dict[str, Any], int]:
    cleaned = raw.strip()
    if cleaned == "/pi-exec":
        cleaned = ""
    elif re.match(r"^/pi-exec\s+", cleaned):
        cleaned = re.sub(r"^/pi-exec\s+", "", cleaned, count=1).strip()

    config = load_plugin_config()
    defaults = resolve_default_model_and_effort_detailed(catalog, repo, config=config)

    def resolve_defaults(_catalog, _repo):
        return defaults

    selector = re.match(r'^@([^\s/.]+)(?:\s+|$)', cleaned)
    existing_path = False
    if selector:
        try:
            existing_path = (Path(repo or '.').expanduser() / selector[1]).exists()
        except OSError:
            pass  # Fall through to the agent id validator (e.g. ENAMETOOLONG).
    if selector and not existing_path:
        key = selector[1]
        try:
            _id(key)
        except ValueError as exc:
            return dict(ok=False, error=str(exc)), 2
        base = resolve_agent_execution(key, config, catalog, repo, resolve_default_fn=resolve_defaults)
        if not base['ok'] and (base.get('model_source') in ('agent', None)):
            return base, 2
        entry = next((m for m in catalog if m['full_id'] == base.get('full_id')), None)
        agent_defaults = (entry, base.get('effort'), None if base['ok'] else base)
        result, rc = _parse_plan(cleaned[selector.end():], catalog, agent_defaults, agent_mode=True)
        if rc:
            return result, rc
        resolved = resolve_agent_execution(
            key, config, catalog, repo, resolve_default_fn=resolve_defaults,
            override_model=result['full_id'] if result['explicit_model'] else None,
            override_effort=result['effort'] if result['explicit_effort'] else None)
        if not resolved['ok']:
            return resolved, 2
        result.update(explicit_agent=key, routing_mode='explicit', effort=resolved['effort'],
                      effort_adjusted='model_no_thinking' if resolved['effort_adjusted'] else None,
                      model_source=resolved['model_source'], effort_source=resolved['effort_source'])
        return result, 0

    result, rc = _parse_plan(cleaned, catalog, defaults[:3])
    if not rc:
        candidates = []
        for a in list_agents(config, catalog, repo, include_disabled=False, compact=True,
                                         resolve_default_fn=resolve_defaults):
            if a['auto_select']:
                r = resolve_agent_execution(
                    a['id'], config, catalog, repo, resolve_default_fn=resolve_defaults,
                    override_model=result['full_id'] if result['explicit_model'] else None,
                    override_effort=result['effort'] if result['explicit_effort'] else None)
                candidates.append(dict(id=a['id'], name=a['name'], description=a['description'], sandbox=a['sandbox'],
                                       resolved_model=r['full_id'], resolved_effort=r['effort'], available=r['available'],
                                       effort_adjusted=r['effort_adjusted'], stale_config=r['stale_config'], warning=r['warning']))
        result.update(explicit_agent=None, routing_mode='auto', routing_candidates=candidates)
        if not any(a['available'] for a in candidates):
            result['routing_fallback'] = 'direct'
    return result, rc


def _parse_plan(cleaned, catalog, defaults, *, agent_mode=False):
    default_entry, default_effort, default_err = defaults
    if not cleaned and (default_err is not None or default_entry is None or default_effort is None):
        return (
            default_err
            or {
                "ok": False,
                "error": "Unable to resolve default model from available models.",
                "available_models": format_available_models(catalog),
                "valid_efforts": list(VALID_EFFORTS),
            }
        ), 2

    if not cleaned:
        return {
            "ok": True,
            "mode": "plan",
            "provider": default_entry["provider"],
            "model": default_entry["model"],
            "full_id": default_entry["full_id"],
            "effort": default_effort,
            "explicit_model": False,
            "explicit_effort": False,
            "plan": "",
        }, 0

    matches = list(re.finditer(r"\S+", cleaned))
    tokens = [m.group(0) for m in matches]

    matched_entry: dict[str, Any] | None = None
    consumed = 0
    effort_from_colon: str | None = None
    explicit_model = False
    explicit_effort = False

    max_window = min(3, len(tokens))
    for k in range(max_window, 0, -1):
        window = tokens[:k]
        last_tok = window[-1]
        colon_effort_raw: str | None = None
        cand_tokens = list(window)

        if ":" in last_tok and not last_tok.lower().startswith(("http:", "https:", "file:")):
            left, right = last_tok.rsplit(":", 1)
            if left:
                cand_tokens[-1] = left
                colon_effort_raw = right

        cand_str = " ".join(cand_tokens)
        status, result = match_model_in_catalog(cand_str, catalog)
        if status == "matched":
            if colon_effort_raw is not None:
                resolved_ce = resolve_effort(colon_effort_raw)
                if resolved_ce is None:
                    return {
                        "ok": False,
                        "error": f"Invalid thinking effort in '{last_tok}': '{colon_effort_raw}'",
                        "valid_efforts": list(VALID_EFFORTS),
                        "available_models": format_available_models(catalog),
                    }, 2
                effort_from_colon = resolved_ce
                explicit_effort = True
            matched_entry = result
            consumed = k
            explicit_model = True
            break
        elif status == "ambiguous":
            return {
                "ok": False,
                "error": f"Ambiguous model '{cand_str}'; specify provider/model.",
                "matches": [m["full_id"] for m in result],
                "available_models": format_available_models(catalog),
            }, 2

    effort = default_effort or DEFAULT_EFFORT
    if matched_entry is not None:
        if effort_from_colon is not None:
            effort = effort_from_colon
        elif consumed < len(tokens):
            next_tok = tokens[consumed]
            resolved_next = resolve_effort(next_tok)
            if resolved_next is not None:
                effort = resolved_next
                explicit_effort = True
                consumed += 1
            elif not agent_mode and consumed == len(tokens) - 1 and _looks_like_ascii_token(next_tok) and not _contains_cjk(next_tok):
                return {
                    "ok": False,
                    "error": f"Invalid thinking effort: '{next_tok}'",
                    "valid_efforts": list(VALID_EFFORTS),
                    "available_models": format_available_models(catalog),
                }, 2
            else:
                effort = _default_effort_for_entry(matched_entry, default_effort)
        else:
            effort = _default_effort_for_entry(matched_entry, default_effort)
    else:
        resolved_first = resolve_effort(tokens[0])
        if resolved_first is not None:
            matched_entry = default_entry
            effort = resolved_first
            explicit_effort = True
            consumed = 1
        elif _looks_like_model_attempt(tokens, catalog):
            return {
                "ok": False,
                "error": f"Unknown or unavailable model in '{cleaned}'",
                "available_models": format_available_models(catalog),
                "valid_efforts": list(VALID_EFFORTS),
            }, 2
        else:
            matched_entry = default_entry
            effort = default_effort
            consumed = 0

    if not explicit_model and (default_entry is None or (default_err and not explicit_effort)):
        return default_err or {"ok": False, "error": "Unable to resolve default model."}, 2
    err_payload = _validate_model_and_effort(matched_entry, effort, catalog)
    if err_payload is not None:
        return err_payload, 2

    if consumed == 0:
        plan_text = cleaned
    elif consumed >= len(matches):
        plan_text = ""
    else:
        plan_text = cleaned[matches[consumed - 1].end() :].strip()

    mode = "inline" if plan_text else "plan"
    return {
        "ok": True,
        "mode": mode,
        "provider": matched_entry["provider"],
        "model": matched_entry["model"],
        "full_id": matched_entry["full_id"],
        "effort": effort,
        "explicit_model": explicit_model,
        "explicit_effort": explicit_effort,
        "plan": plan_text,
    }, 0


def check_pi_cli() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["pi", "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0:
            return True, proc.stdout.strip()
        return False, (proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}")
    except FileNotFoundError:
        return False, "pi binary not found in PATH"
    except Exception as exc:
        return False, str(exc)


def _hash_path(path: Path) -> str | None:
    try:
        if path.is_symlink():
            target = os.readlink(path)
            return "symlink:" + hashlib.sha256(target.encode("utf-8", errors="replace")).hexdigest()
        if not path.is_file():
            return None
        h = hashlib.sha256()
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def get_git_head(repo: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--verify", "HEAD"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
        if proc.returncode == 0:
            val = proc.stdout.strip()
            return val or None
    except Exception:
        pass
    return None


def get_commits_between(repo: Path, head_before: str | None, head_after: str | None) -> list[str]:
    if not head_after or head_before == head_after:
        return []
    cmd = ["git", "-C", str(repo), "log", "--oneline"]
    if head_before:
        cmd.append(f"{head_before}..{head_after}")
    else:
        cmd.extend(["-n", "20", head_after])
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0:
            return [ln.strip() for ln in proc.stdout.split("\n") if ln.strip()]
    except Exception:
        pass
    return []


def get_committed_files_between(repo: Path, head_before: str | None, head_after: str | None) -> list[str]:
    if not head_after or head_before == head_after:
        return []
    if head_before:
        cmd = ["git", "-C", str(repo), "diff", "--name-only", f"{head_before}..{head_after}"]
    else:
        cmd = ["git", "-C", str(repo), "show", "--pretty=format:", "--name-only", head_after]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if proc.returncode == 0:
            return [ln.strip() for ln in proc.stdout.split("\n") if ln.strip()]
    except Exception:
        pass
    return []


def _count_text_lines(path: Path) -> int | None:
    try:
        if not path.is_file() or path.is_symlink():
            return None
        data = path.read_bytes()
        if b"\x00" in data[:4096]:
            return None  # binary file
        if not data:
            return 0
        return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)
    except OSError:
        return None


def compute_diff_stat(
    repo: Path,
    head_before: str | None,
    files_changed: list[str],
    exclude_paths: set[Path],
) -> dict[str, Any]:
    """Build compact per-file +added/-deleted stats strictly for files_changed."""
    changed_set = set(files_changed)
    stats_by_path: dict[str, dict[str, Any]] = {}
    if head_before and changed_set:
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo), "diff", "--numstat", head_before],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            if proc.returncode == 0:
                for ln in proc.stdout.split("\n"):
                    if not ln.strip():
                        continue
                    parts = ln.split("\t", 2)
                    if len(parts) != 3:
                        continue
                    add_s, del_s, rel = parts
                    if rel not in changed_set:
                        continue
                    abs_p = (repo / rel).resolve()
                    if abs_p in exclude_paths:
                        continue
                    added = None if add_s == "-" else int(add_s)
                    deleted = None if del_s == "-" else int(del_s)
                    stats_by_path[rel] = {
                        "path": rel,
                        "added": added,
                        "deleted": deleted,
                        "binary": added is None,
                    }
        except Exception:
            pass

    # Include untracked/new files from files_changed that git diff --numstat doesn't list
    for rel in files_changed:
        if rel in stats_by_path:
            continue
        p = repo / rel
        if p.exists():
            lines = _count_text_lines(p)
            stats_by_path[rel] = {
                "path": rel,
                "added": lines,
                "deleted": 0,
                "binary": lines is None,
            }
        else:
            stats_by_path[rel] = {
                "path": rel,
                "added": 0,
                "deleted": None,
                "binary": False,
            }

    ordered = [stats_by_path[k] for k in sorted(stats_by_path.keys())]
    total_added = sum(item["added"] for item in ordered if isinstance(item.get("added"), int))
    total_deleted = sum(item["deleted"] for item in ordered if isinstance(item.get("deleted"), int))
    truncated = len(ordered) > 50
    return {
        "files": ordered[:50],
        "total_files": len(ordered),
        "total_added": total_added,
        "total_deleted": total_deleted,
        "truncated": truncated,
    }


def snapshot_git_state(repo: Path) -> tuple[bool, dict[str, tuple[str, str | None]]]:
    try:
        check = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
        if check.returncode != 0 or check.stdout.strip() != "true":
            return False, {}
        proc = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        if proc.returncode != 0:
            return False, {}
    except Exception:
        return False, {}

    raw_bytes = proc.stdout
    parts = raw_bytes.split(b"\x00")
    snapshot: dict[str, tuple[str, str | None]] = {}
    i = 0
    while i < len(parts):
        entry = parts[i]
        if not entry or len(entry) < 4:
            i += 1
            continue
        xy = entry[:2].decode("utf-8", errors="replace")
        rel_path = entry[3:].decode("utf-8", errors="replace")
        snapshot[rel_path] = (xy, _hash_path(repo / rel_path))
        if xy[0] in ("R", "C") or xy[1] in ("R", "C"):
            i += 2
        else:
            i += 1
    return True, snapshot


def compute_files_changed(
    before: dict[str, tuple[str, str | None]],
    after: dict[str, tuple[str, str | None]],
    repo: Path,
    exclude_paths: set[Path],
    extra_rel_paths: list[str] | None = None,
) -> list[str]:
    changed: set[str] = set()
    all_keys = set(before.keys()) | set(after.keys())
    for rel in all_keys:
        if before.get(rel) != after.get(rel):
            abs_p = (repo / rel).resolve()
            if abs_p not in exclude_paths:
                changed.add(rel)
    for rel in extra_rel_paths or []:
        abs_p = (repo / rel).resolve()
        if abs_p not in exclude_paths:
            changed.add(rel)
    return sorted(changed)


def _extract_text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        chunks: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                txt = block.get("text")
                if isinstance(txt, str) and txt:
                    chunks.append(txt)
        return "\n".join(chunks).strip()
    return ""


def _accumulate_usage(total: dict[str, Any], usage: dict[str, Any]) -> None:
    for key in ("input", "output", "cacheRead", "cacheWrite", "reasoning", "totalTokens"):
        val = usage.get(key)
        if isinstance(val, (int, float)):
            total[key] = total.get(key, 0) + val
    cost = usage.get("cost")
    if isinstance(cost, dict):
        tcost = total.setdefault("cost", {})
        for key in ("input", "output", "cacheRead", "cacheWrite", "total"):
            val = cost.get(key)
            if isinstance(val, (int, float)):
                tcost[key] = round(tcost.get(key, 0.0) + float(val), 8)


def _compact_one_line(text: str, limit: int = 140) -> str:
    s = re.sub(r"\s+", " ", text).strip()
    if len(s) > limit:
        return s[: limit - 1] + "…"
    return s


def _summarize_tool_args(tool_name: str, args: Any) -> str:
    if not isinstance(args, dict):
        return _compact_one_line(str(args), 100) if args else ""
    t = tool_name.lower()
    if t in ("bash", "powershell"):
        cmd = args.get("command") or args.get("cmd") or ""
        return _compact_one_line(str(cmd), 130)
    if t in ("read", "write", "edit", "multi_edit", "ls"):
        p = args.get("path") or args.get("file_path") or args.get("filePath") or ""
        return _compact_one_line(str(p), 130)
    if t in ("grep", "find"):
        pat = args.get("pattern") or args.get("query") or ""
        p = args.get("path") or ""
        combined = f"{pat} {p}".strip()
        return _compact_one_line(combined, 130)
    pieces: list[str] = []
    for k, v in list(args.items())[:3]:
        pieces.append(f"{k}={_compact_one_line(str(v), 50)}")
    return _compact_one_line(" ".join(pieces), 130)


def _normalize_tool_paths(paths: list[str], repo: Path) -> list[str]:
    repo_res = repo.resolve()
    normalized: set[str] = set()
    for raw in paths:
        s = raw.strip()
        if not s:
            continue
        p = Path(s).expanduser()
        abs_p = p.resolve() if p.is_absolute() else (repo_res / p).resolve()
        try:
            rel = abs_p.relative_to(repo_res)
            normalized.add(rel.as_posix())
        except ValueError:
            normalized.add(str(abs_p))
    return sorted(normalized)


def _extract_tool_target_path(args: Any) -> str | None:
    if not isinstance(args, dict):
        return None
    for key in ("path", "file_path", "filePath", "target_file", "targetFile"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_last_nonempty_line(partial_result: Any) -> str | None:
    if isinstance(partial_result, dict):
        txt = _extract_text_from_content(partial_result.get("content"))
    elif isinstance(partial_result, str):
        txt = partial_result
    else:
        return None
    if not txt:
        return None
    for raw_ln in reversed(txt.split("\n")):
        ln = raw_ln.strip()
        if ln:
            return _compact_one_line(ln, 130)
    return None


def _estimate_delta_tokens(text: str) -> float:
    if not text:
        return 0.0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(0.25, (ascii_chars / 4.0) + (non_ascii / 1.5))


class ProgressEmitter:
    """Writes concise real-time human-readable Pi progress to stderr, logs, and live_state.json."""

    def __init__(
        self,
        *,
        t0: float,
        progress_log_path: Path,
        live_log_path: Path,
        emit_stderr: bool,
        live_state_path: Path | None = None,
        repo: Path | None = None,
        initial_state: dict[str, Any] | None = None,
    ) -> None:
        self.t0 = t0
        self.progress_log_path = progress_log_path
        self.live_log_path = live_log_path
        self.live_state_path = live_state_path
        self.legacy_live_log_path = _live_log_path(repo) if repo is not None else None
        self.legacy_live_state_path = _live_state_path(repo) if repo is not None else None
        self.repo = repo
        self.emit_stderr = emit_stderr
        self.turn_num = 0
        self._lock = threading.Lock()
        self._tool_update_state: dict[str, tuple[float, str]] = {}
        self._state: dict[str, Any] = dict(initial_state or {})
        self._live_touched: set[str] = set()
        self._gen_started_at: float | None = None
        self._gen_deltas: deque[tuple[float, float]] = deque()
        self._total_gen_sec: float = 0.0
        self._last_speed_flush: float = 0.0
        self._last_avg_tps: float | None = None
        self.progress_log_path.parent.mkdir(parents=True, exist_ok=True)
        self.live_log_path.parent.mkdir(parents=True, exist_ok=True)
        self.progress_log_path.write_text("", encoding="utf-8")
        self.live_log_path.write_text("", encoding="utf-8")
        if self.legacy_live_log_path is not None and self.legacy_live_log_path != self.live_log_path:
            self.legacy_live_log_path.parent.mkdir(parents=True, exist_ok=True)
            self.legacy_live_log_path.write_text("", encoding="utf-8")
        self._flush_state_locked()
        self._publish_run_locked()

    def _record_stream_delta(self, delta: str) -> None:
        if not delta:
            return
        now = time.monotonic()
        est = _estimate_delta_tokens(delta)
        with self._lock:
            if self._gen_started_at is None:
                self._gen_started_at = now
            self._gen_deltas.append((now, est))
            cutoff = now - SPEED_WINDOW_SEC
            while self._gen_deltas and self._gen_deltas[0][0] < cutoff:
                self._gen_deltas.popleft()
            if (now - self._last_speed_flush) < SPEED_FLUSH_THROTTLE_SEC:
                return
            self._last_speed_flush = now
            win_tokens = sum(t for _, t in self._gen_deltas)
            win_start = self._gen_deltas[0][0] if len(self._gen_deltas) > 1 else self._gen_started_at
            span = max(0.25, now - win_start)
            live_tps = round(win_tokens / span, 1)
            active_gen = max(0.0, now - self._gen_started_at)
            self._state["speed"] = {
                "tokens_per_sec": live_tps,
                "mode": "live",
                "gen_duration_sec": round(self._total_gen_sec + active_gen, 3),
                "updated_epoch": time.time(),
            }
            self._flush_state_locked()

    def _close_active_gen_locked(self) -> None:
        if self._gen_started_at is not None:
            self._total_gen_sec += max(0.1, time.monotonic() - self._gen_started_at)
            self._gen_started_at = None
        self._gen_deltas.clear()

    def get_speed_summary(self, output_tokens: int, duration_sec: float) -> dict[str, Any]:
        with self._lock:
            self._close_active_gen_locked()
            gen_sec = round(self._total_gen_sec, 3) if self._total_gen_sec > 0 else None
        tps: float | None = None
        if output_tokens > 0:
            denom = gen_sec if (gen_sec and gen_sec > 0) else (duration_sec if duration_sec > 0 else None)
            if denom:
                tps = round(output_tokens / max(0.1, denom), 1)
        return {
            "tokens_per_sec": tps,
            "mode": "avg" if tps is not None else "idle",
            "gen_duration_sec": gen_sec,
            "updated_epoch": time.time(),
        }

    def _flush_state_locked(self) -> None:
        if self.live_state_path is None or not self._state:
            return
        self._state["updated_at"] = utc_now_iso()
        for path in {self.live_state_path, self.legacy_live_state_path} - {None}:
            try:
                _atomic_write_json(path, self._state)
            except OSError:
                pass
    def _publish_run_locked(self) -> None:
        """Publish lifecycle changes; streaming updates stay in per-task files."""
        if self.live_state_path is None or not self._state:
            return
        row = {key: self._state.get(key) for key in (
            "repo", "slug", "conversation_id", "pid", "status", "round", "command",
            "started_at", "updated_at", "session_id", "exit_code", "agent", "pipeline", "mutation_violation",
            "mutation_check_skipped",
        )}
        row.update({
            "live_state": str(self.live_state_path), "live_log": str(self.live_log_path),
            "progress_log": str(self.progress_log_path),
        })
        _update_run_registry(row)
        _write_last_run(row)

    def finalize_state(self, updates: dict[str, Any]) -> None:
        with self._lock:
            self._state.update(updates)
            self._state["active_tool"] = None
            self._flush_state_locked()
            self._publish_run_locked()

    def _elapsed_tag(self) -> str:
        secs = max(0, int(time.monotonic() - self.t0))
        m, s = divmod(secs, 60)
        return f"[{m:02d}:{s:02d}]"

    def emit(self, message: str) -> None:
        line = f"{self._elapsed_tag()} {message}\n"
        with self._lock:
            try:
                with self.progress_log_path.open("a", encoding="utf-8") as fh:
                    fh.write(line)
                    fh.flush()
            except OSError:
                pass
            for path in {self.live_log_path, self.legacy_live_log_path} - {None}:
                try:
                    with path.open("a", encoding="utf-8") as fh:
                        fh.write(line)
                        fh.flush()
                except OSError:
                    pass
            if self.emit_stderr:
                try:
                    sys.stderr.write(line)
                    sys.stderr.flush()
                except OSError:
                    pass

    def handle_event(self, event: dict[str, Any]) -> None:
        ev_type = event.get("type")
        if ev_type == "session":
            sid = event.get("id")
            if isinstance(sid, str) and sid:
                with self._lock:
                    first_session = not self._state.get("session_id")
                    if self._state.get('command') == 'resume' and not first_session and sid != self._state['session_id']:
                        return  # Keep the locked identity; the terminal result checks the stream.
                    self._state["session_id"] = sid
                    self._flush_state_locked()
                    if first_session:
                        self._publish_run_locked()
                self.emit(f"session={sid}")
        elif ev_type == "turn_start":
            self.turn_num += 1
            with self._lock:
                self._state["current_turn"] = self.turn_num
                self._flush_state_locked()
        elif ev_type == "message_start":
            if (event.get("message") or {}).get("role") == "assistant":
                with self._lock:
                    self._gen_started_at = None
                    self._gen_deltas.clear()
        elif ev_type == "message_update":
            sub = event.get("assistantMessageEvent")
            if not isinstance(sub, dict):
                return
            sub_type = sub.get("type")
            if sub_type in ("text_delta", "thinking_delta", "toolcall_delta"):
                delta = sub.get("delta")
                if isinstance(delta, str) and delta:
                    self._record_stream_delta(delta)
            elif sub_type == "thinking_end":
                content = sub.get("content")
                if isinstance(content, str) and content.strip():
                    self.emit(f"turn #{self.turn_num} | think: {_compact_one_line(content, 110)}")
            elif sub_type == "text_end":
                content = sub.get("content")
                if isinstance(content, str) and content.strip():
                    preview = _compact_one_line(content, 150)
                    with self._lock:
                        self._state["last_text_preview"] = preview
                        self._state["error_message"] = None
                        self._flush_state_locked()
                    self.emit(f"turn #{self.turn_num} | text: {preview}")
        elif ev_type == "tool_execution_start":
            tname = str(event.get("toolName") or "tool")
            args_obj = event.get("args")
            summary = _summarize_tool_args(tname, args_obj)
            with self._lock:
                self._close_active_gen_locked()
                cur_speed = self._state.get("speed")
                if isinstance(cur_speed, dict) and cur_speed.get("mode") == "live":
                    self._state["speed"] = {
                        **cur_speed,
                        "tokens_per_sec": self._last_avg_tps if self._last_avg_tps is not None else cur_speed.get("tokens_per_sec"),
                        "mode": "avg",
                        "gen_duration_sec": round(self._total_gen_sec, 3),
                        "updated_epoch": time.time(),
                    }
                tc = self._state.setdefault("tool_calls", {})
                tc[tname] = int(tc.get(tname, 0)) + 1
                self._state["active_tool"] = {
                    "name": tname,
                    "summary": summary,
                    "started_epoch": time.time(),
                }
                self._state["error_message"] = None
                if tname.lower() in FILE_MODIFY_TOOLS:
                    target = _extract_tool_target_path(args_obj)
                    if target:
                        self._live_touched.add(target)
                        self._state["tool_touched_paths"] = (
                            _normalize_tool_paths(list(self._live_touched), self.repo)
                            if self.repo is not None
                            else sorted(self._live_touched)
                        )
                self._flush_state_locked()
            if summary:
                self.emit(f"turn #{self.turn_num} | tool ▶ {tname}: {summary}")
            else:
                self.emit(f"turn #{self.turn_num} | tool ▶ {tname}")
        elif ev_type == "tool_execution_update":
            call_id = str(event.get("toolCallId") or "default")
            tname = str(event.get("toolName") or "tool")
            latest = _extract_last_nonempty_line(event.get("partialResult"))
            if latest:
                now = time.monotonic()
                prev = self._tool_update_state.get(call_id)
                if prev is None or ((now - prev[0]) >= TOOL_UPDATE_THROTTLE_SEC and latest != prev[1]):
                    self._tool_update_state[call_id] = (now, latest)
                    self.emit(f"turn #{self.turn_num} | tool … {tname}: {latest}")
        elif ev_type == "tool_execution_end":
            call_id = str(event.get("toolCallId") or "")
            if call_id:
                self._tool_update_state.pop(call_id, None)
            tname = str(event.get("toolName") or "tool")
            is_err = bool(event.get("isError"))
            dur = event.get("durationMs")
            dur_str = f" ({dur}ms)" if dur is not None else ""
            state = "ERR" if is_err else "ok"
            with self._lock:
                self._state["active_tool"] = None
                self._flush_state_locked()
            self.emit(f"turn #{self.turn_num} | tool ◀ {tname} {state}{dur_str}")
        elif ev_type == "message_end":
            msg = event.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                stop_reason = msg.get("stopReason")
                err_msg = msg.get("errorMessage")
                usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                toks = usage.get("totalTokens")
                tok_part = f" tokens={toks}" if isinstance(toks, int) else ""
                with self._lock:
                    self._close_active_gen_locked()
                    self._state["observed"] = {
                        "provider": msg.get("provider"),
                        "model": msg.get("model"),
                        "effort": msg.get("thinkingLevel"),
                    }
                    total_u = self._state.setdefault(
                        "usage",
                        {
                            "input": 0,
                            "output": 0,
                            "cacheRead": 0,
                            "cacheWrite": 0,
                            "reasoning": 0,
                            "totalTokens": 0,
                            "cost": {"input": 0.0, "output": 0.0, "cacheRead": 0.0, "cacheWrite": 0.0, "total": 0.0},
                        },
                    )
                    if usage:
                        _accumulate_usage(total_u, usage)
                        inp = int(total_u.get("input") or 0)
                        cr = int(total_u.get("cacheRead") or 0)
                        self._state["cache_hit_pct"] = round(100.0 * cr / max(1, inp + cr), 1) if (inp + cr) > 0 else 0.0
                    out_tok = int(total_u.get("output") or 0)
                    if out_tok > 0 and self._total_gen_sec > 0:
                        self._last_avg_tps = round(out_tok / self._total_gen_sec, 1)
                    if self._last_avg_tps is not None:
                        self._state["speed"] = {
                            "tokens_per_sec": self._last_avg_tps,
                            "mode": "avg",
                            "gen_duration_sec": round(self._total_gen_sec, 3),
                            "updated_epoch": time.time(),
                        }
                    if err_msg:
                        self._state["error_message"] = str(err_msg).strip()
                    elif stop_reason != "error":
                        self._state["error_message"] = None
                    self._flush_state_locked()
                if err_msg:
                    self.emit(f"turn #{self.turn_num} | ERROR: {_compact_one_line(str(err_msg), 160)}")
                elif stop_reason and stop_reason != "toolUse":
                    self.emit(
                        f"turn #{self.turn_num} | stop={stop_reason} model={msg.get('provider')}/{msg.get('model')}:{msg.get('thinkingLevel')}{tok_part}"
                    )
        elif ev_type == "error":
            err_msg = event.get("message") or event.get("error")
            if err_msg:
                with self._lock:
                    self._state["error_message"] = str(err_msg).strip()
                    self._flush_state_locked()
                self.emit(f"ERROR: {_compact_one_line(str(err_msg), 160)}")


def parse_jsonl_stream(jsonl_text: str) -> dict[str, Any]:
    """Strictly split on '\\n' and parse Pi JSONL events, including tool_touched_paths."""
    session_id: str | None = None
    assistant_turns = 0
    observed_turns: list[dict[str, Any]] = []
    last_text = ""
    last_stop_reason: str | None = None
    error_messages: list[str] = []
    last_error_message: str | None = None
    non_json_lines: list[str] = []
    tool_calls_count: dict[str, int] = {}
    pending_tool_paths: dict[str, str] = {}
    anonymous_writes: dict[str, deque[str]] = {}
    touched_paths_set: set[str] = set()
    confirmed_paths: set[str] = set()
    usage_total: dict[str, Any] = {
        "input": 0,
        "output": 0,
        "cacheRead": 0,
        "cacheWrite": 0,
        "reasoning": 0,
        "totalTokens": 0,
        "cost": {
            "input": 0.0,
            "output": 0.0,
            "cacheRead": 0.0,
            "cacheWrite": 0.0,
            "total": 0.0,
        },
    }

    for raw_line in jsonl_text.split("\n"):
        line = raw_line.rstrip("\r")
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            non_json_lines.append(line)
            continue

        if not isinstance(event, dict):
            continue

        ev_type = event.get("type")
        if ev_type == "session":
            sid = event.get("id")
            if isinstance(sid, str) and sid:
                session_id = sid
        elif ev_type == "tool_execution_start":
            tname = str(event.get("toolName") or "")
            if tname:
                tool_calls_count[tname] = tool_calls_count.get(tname, 0) + 1
            if tname.lower() in FILE_MODIFY_TOOLS:
                target = _extract_tool_target_path(event.get("args"))
                call_id = event.get("toolCallId")
                if target:
                    if isinstance(call_id, str) and call_id:
                        pending_tool_paths[call_id] = target
                    else:
                        touched_paths_set.add(target)
                        anonymous_writes.setdefault(tname.lower(), deque()).append(target)
        elif ev_type == "tool_execution_end":
            call_id = event.get("toolCallId")
            if isinstance(call_id, str) and call_id:
                target = pending_tool_paths.pop(call_id, None)
            else:
                # Legacy events without an ID can be matched by tool name, in start order.
                name = str(event.get('toolName') or '').lower()
                pending = anonymous_writes.get(name)
                target = pending.popleft() if pending else None
            if target and not event.get('isError'):
                confirmed_paths.add(target)
                touched_paths_set.add(target)
        elif ev_type == "message_end":
            msg = event.get("message")
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                assistant_turns += 1
                prov = msg.get("provider")
                mod = msg.get("model")
                think = msg.get("thinkingLevel")
                stop_reason = msg.get("stopReason")
                err_msg = msg.get("errorMessage")
                observed_turns.append(
                    {
                        "provider": prov,
                        "model": mod,
                        "thinkingLevel": think,
                        "stopReason": stop_reason,
                        "errorMessage": err_msg,
                    }
                )
                if isinstance(stop_reason, str):
                    last_stop_reason = stop_reason
                if isinstance(err_msg, str) and err_msg.strip():
                    error_messages.append(err_msg.strip())
                    last_error_message = err_msg.strip()
                elif stop_reason != "error":
                    # Subsequent healthy assistant turn recovered from earlier transient errors
                    last_error_message = None
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    _accumulate_usage(usage_total, usage)
                text = _extract_text_from_content(msg.get("content"))
                if text:
                    last_text = text
        elif ev_type == "error":
            err_msg = event.get("message") or event.get("error")
            if err_msg:
                error_messages.append(str(err_msg).strip())
                last_error_message = str(err_msg).strip()

    for target in pending_tool_paths.values():
        touched_paths_set.add(target)

    last_obs = observed_turns[-1] if observed_turns else {}
    return {
        "session_id": session_id,
        "assistant_turns": assistant_turns,
        "observed_turns": observed_turns,
        "observed_provider": last_obs.get("provider"),
        "observed_model": last_obs.get("model"),
        "observed_effort": last_obs.get("thinkingLevel"),
        "stop_reason": last_stop_reason,
        "error_messages": error_messages,
        "last_error_message": last_error_message,
        "non_json_lines": non_json_lines,
        "usage": usage_total,
        "last_text": last_text,
        "tool_calls": tool_calls_count,
        "tool_touched_paths": sorted(touched_paths_set),
        "confirmed_tool_touched_paths": sorted(confirmed_paths),
    }


def _filter_stderr(stderr_text: str) -> str:
    kept: list[str] = []
    for raw_line in stderr_text.split("\n"):
        line = raw_line.rstrip("\r")
        if not line.strip():
            continue
        if any(line.startswith(prefix) for prefix in BENIGN_STDERR_PREFIXES):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def detect_fallback(
    error_messages: list[str],
    filtered_stderr: str,
    non_json_lines: list[str],
    proc_rc: int,
    stop_reason: str | None,
) -> tuple[bool, str | None]:
    has_failure = (
        proc_rc != 0
        or bool(error_messages)
        or (isinstance(stop_reason, str) and stop_reason.lower() == "error")
    )
    if not has_failure:
        return False, None

    haystacks: list[str] = list(error_messages)
    if filtered_stderr:
        haystacks.append(filtered_stderr)
    if proc_rc != 0 and non_json_lines:
        haystacks.extend(non_json_lines)

    for text in haystacks:
        for pat in FALLBACK_PATTERNS:
            if pat.search(text):
                return True, text[:500]
    return False, None


def verify_model_lock(
    observed_turns: list[dict[str, Any]],
    locked_provider: str | None,
    locked_model: str,
    locked_effort: str,
) -> tuple[bool, str | None]:
    if not observed_turns:
        return False, "No assistant message_end event observed"

    for idx, turn in enumerate(observed_turns, start=1):
        obs_prov = turn.get("provider")
        obs_model = turn.get("model")
        obs_effort = turn.get("thinkingLevel")

        if locked_provider:
            if not isinstance(obs_prov, str) or obs_prov.lower() != locked_provider.lower():
                return (
                    False,
                    f"Turn {idx} provider drift: expected '{locked_provider}', observed '{obs_prov}'",
                )

        if not isinstance(obs_model, str) or obs_model.lower() != locked_model.lower():
            return (
                False,
                f"Turn {idx} model drift: expected '{locked_model}', observed '{obs_model}'",
            )

        if locked_effort == "off":
            if obs_effort not in (None, "", "off"):
                return (
                    False,
                    f"Turn {idx} thinkingLevel drift: expected 'off', observed '{obs_effort}'",
                )
        else:
            if not isinstance(obs_effort, str) or obs_effort.lower() != locked_effort.lower():
                return (
                    False,
                    f"Turn {idx} thinkingLevel drift: expected '{locked_effort}', observed '{obs_effort}'",
                )

    return True, None


def _kill_process_group(proc: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


def run_pi_subprocess(
    cmd: list[str],
    cwd: Path,
    jsonl_path: Path,
    timeout_sec: float,
    idle_timeout_sec: float,
    max_turns: int,
    max_cost: float,
    progress: ProgressEmitter,
) -> tuple[int, bool, str | None, str | None, str]:
    """Run pi non-interactively with DEVNULL stdin, live progress, dual timeouts, and budget guard."""
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_chunks: list[bytes] = []
    timed_out = False
    timeout_reason: str | None = None
    budget_reason_box: list[str | None] = [None]
    start_t = time.monotonic()
    last_activity = [start_t]
    state_lock = threading.Lock()
    wake_event = threading.Event()
    live_turns = [0]
    live_cost = [0.0]

    def _touch_activity() -> None:
        with state_lock:
            last_activity[0] = time.monotonic()

    def _check_budget(ev: dict[str, Any]) -> None:
        if ev.get("type") != "message_end":
            return
        msg = ev.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            return
        stop_reason = msg.get("stopReason")
        usage = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
        cost_total = float(((usage.get("cost") or {}).get("total")) or 0.0)
        tripped = False
        with state_lock:
            live_turns[0] += 1
            live_cost[0] += cost_total
            turns_now = live_turns[0]
            cost_now = live_cost[0]
            # Only interrupt when Pi intends to continue looping (toolUse), not on final stop
            if stop_reason == "toolUse" and budget_reason_box[0] is None:
                if max_turns > 0 and turns_now >= max_turns:
                    budget_reason_box[0] = f"Budget guard triggered: max turns reached ({turns_now}/{max_turns})"
                    tripped = True
                elif max_cost > 0.0 and cost_now >= max_cost:
                    budget_reason_box[0] = f"Budget guard triggered: cost ${cost_now:.4f} >= limit ${max_cost:.4f}"
                    tripped = True
        if tripped:
            wake_event.set()

    with jsonl_path.open("wb") as jsonl_fh:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )

        def _drain_stdout() -> None:
            assert proc.stdout is not None
            buf = b""
            try:
                while True:
                    chunk = proc.stdout.read1(8192)
                    if not chunk:
                        break
                    _touch_activity()
                    jsonl_fh.write(chunk)
                    jsonl_fh.flush()
                    buf += chunk
                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        line_str = raw_line.decode("utf-8", errors="replace").rstrip("\r")
                        if not line_str.strip():
                            continue
                        try:
                            ev = json.loads(line_str)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(ev, dict):
                            progress.handle_event(ev)
                            _check_budget(ev)
                if buf.strip():
                    line_str = buf.decode("utf-8", errors="replace").rstrip("\r")
                    try:
                        ev = json.loads(line_str)
                        if isinstance(ev, dict):
                            progress.handle_event(ev)
                            _check_budget(ev)
                    except json.JSONDecodeError:
                        pass
            except Exception:
                pass
            finally:
                wake_event.set()

        def _drain_stderr() -> None:
            assert proc.stderr is not None
            try:
                while True:
                    chunk = proc.stderr.read1(8192)
                    if not chunk:
                        break
                    _touch_activity()
                    stderr_chunks.append(chunk)
            except Exception:
                pass

        t_out = threading.Thread(target=_drain_stdout, daemon=True)
        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_out.start()
        t_err.start()

        while True:
            rc_poll = proc.poll()
            if rc_poll is not None:
                rc = rc_poll
                break
            now = time.monotonic()
            with state_lock:
                idle_for = now - last_activity[0]
                b_reason = budget_reason_box[0]
            if b_reason is not None:
                progress.emit(f"BUDGET_GUARD: {b_reason}")
                _kill_process_group(proc)
                rc = 6
                break
            if (now - start_t) >= timeout_sec:
                timed_out = True
                timeout_reason = f"Pi execution hit hard timeout after {timeout_sec}s"
                progress.emit(f"TIMEOUT (hard): {timeout_reason}")
                _kill_process_group(proc)
                rc = 124
                break
            if idle_timeout_sec > 0 and idle_for >= idle_timeout_sec:
                timed_out = True
                timeout_reason = f"Pi execution hit idle timeout (no activity for {idle_timeout_sec}s)"
                progress.emit(f"TIMEOUT (idle): {timeout_reason}")
                _kill_process_group(proc)
                rc = 124
                break
            wake_event.wait(timeout=0.5)
            wake_event.clear()

        t_out.join(timeout=5)
        t_err.join(timeout=5)

    stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
    return rc, timed_out, timeout_reason, budget_reason_box[0], stderr_text


def resolve_brief_file(repo: Path, brief_arg: str) -> Path:
    p = Path(brief_arg).expanduser()
    if p.is_file():
        return p.resolve()
    alt = (repo / brief_arg).expanduser()
    if alt.is_file():
        return alt.resolve()
    return p.resolve()


def infer_slug_from_brief(brief_file: Path, explicit_slug: str | None = None) -> str:
    raw = explicit_slug.strip() if explicit_slug else ""
    if not raw:
        m = re.match(r"^pi_task_(.+)_r\d+$", brief_file.stem)
        raw = m.group(1) if m else brief_file.stem
    sanitized = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._-")
    return sanitized or "default"


def _resolve_tools_arg(sandbox: str, tools_arg: str | None) -> tuple[str | None, str | None]:
    if sandbox not in SANDBOXES:
        return None, 'Unknown sandbox'
    if sandbox != 'workspace-write':
        allowed = AUDIT_TOOLS if sandbox == 'audit' else READ_ONLY_TOOLS
        requested = [t.strip() for t in (tools_arg or allowed).split(',') if t.strip()]
        bad = [t for t in requested if t not in allowed.split(',')]
        if bad or not requested:
            return None, f'Tools {bad} are not permitted in --sandbox {sandbox} mode'
        return ','.join(requested), None
    return (tools_arg.strip() if tools_arg else None), None


def _active_session_file_path(repo: Path) -> Path:
    return repo / ".ai" / "pi_exec_session.json"


def _slug_session_file_path(repo: Path, slug: str) -> Path:
    return repo / ".ai" / "sessions" / f"{slug}.json"


def _live_log_path(repo: Path, slug: str | None = None) -> Path:
    return repo / ".ai" / "live" / f"{slug}.log" if slug else repo / ".ai" / "pi_exec_live.log"


def _live_state_path(repo: Path, slug: str | None = None) -> Path:
    return repo / ".ai" / "live" / f"{slug}.json" if slug else repo / ".ai" / "pi_exec_live_state.json"


def _resolve_model_args(
    provider_arg: str | None,
    model_arg: str | None,
    effort_arg: str | None,
    catalog: list[dict[str, Any]],
    repo: str | Path | None = None,
) -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
    default_entry, default_effort, default_err = resolve_default_model_and_effort(catalog, repo)

    colon_effort_raw: str | None = None
    if model_arg is None:
        if default_entry is None or (default_err is not None and effort_arg is None):
            return None, None, default_err or {
                "ok": False,
                "error": "Unable to resolve default model from available models.",
                "available_models": format_available_models(catalog),
                "valid_efforts": list(VALID_EFFORTS),
            }
        if provider_arg:
            status, matched = match_model_in_catalog(default_entry["model"], catalog, explicit_provider=provider_arg)
            if status != "matched":
                return None, None, {
                    "ok": False,
                    "error": str(matched),
                    "available_models": format_available_models(catalog),
                    "valid_efforts": list(VALID_EFFORTS),
                }
        else:
            matched = default_entry
    else:
        raw_model = model_arg.strip()
        if ":" in raw_model and not raw_model.lower().startswith(("http:", "https:")):
            left, right = raw_model.rsplit(":", 1)
            if left:
                raw_model = left
                colon_effort_raw = right

        status, matched = match_model_in_catalog(raw_model, catalog, explicit_provider=provider_arg)
        if status == "ambiguous":
            return None, None, {
                "ok": False,
                "error": f"Ambiguous model '{raw_model}'; specify --provider or provider/model.",
                "matches": [m["full_id"] for m in matched],
                "available_models": format_available_models(catalog),
            }
        if status != "matched":
            return None, None, {
                "ok": False,
                "error": str(matched),
                "available_models": format_available_models(catalog),
                "valid_efforts": list(VALID_EFFORTS),
            }

    resolved_colon: str | None = None
    if colon_effort_raw is not None:
        resolved_colon = resolve_effort(colon_effort_raw)
        if resolved_colon is None:
            return None, None, {
                "ok": False,
                "error": f"Invalid thinking effort in --model: '{colon_effort_raw}'",
                "valid_efforts": list(VALID_EFFORTS),
            }

    resolved_flag: str | None = None
    if effort_arg is not None:
        resolved_flag = resolve_effort(effort_arg)
        if resolved_flag is None:
            return None, None, {
                "ok": False,
                "error": f"Invalid thinking effort in --effort: '{effort_arg}'",
                "valid_efforts": list(VALID_EFFORTS),
            }

    if resolved_colon and resolved_flag and resolved_colon != resolved_flag:
        return None, None, {
            "ok": False,
            "error": f"Conflicting thinking efforts: '{resolved_colon}' (from --model) vs '{resolved_flag}' (from --effort)",
            "valid_efforts": list(VALID_EFFORTS),
        }

    fallback_effort = _default_effort_for_entry(matched, default_effort or DEFAULT_EFFORT)
    final_effort = resolved_flag or resolved_colon or fallback_effort
    err = _validate_model_and_effort(matched, final_effort, catalog)
    if err is not None:
        return None, None, err
    return matched, final_effort, None


def _execute_round(*, repo: Path, slug: str, resume_source: Path | None = None,
                   instructions: str | None = None, **kwargs) -> int:
    repo = repo.resolve()
    slug = infer_slug_from_brief(kwargs['brief_file'], slug)
    lock_path = repo / '.ai' / 'locks' / f'{slug}.lock'
    if fcntl is None:
        return _reject('This platform does not support the required task lock')
    try:
        if lock_path.resolve() != lock_path:
            return _reject('Task lock must not follow symlinks')
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        # Keep the lock inode after release so competing processes always lock the same file.
        lock = os.fdopen(os.open(lock_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600), 'w')
    except OSError as exc:
        return _reject(exc)
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _reject(f'Task {slug} is already running in {repo}', 'slug_busy')
        except OSError as exc:
            return _reject(exc)
        if resume_source is not None:
            # A completed concurrent run may have replaced the state before we acquired the lock.
            canonical = _slug_session_file_path(repo, slug)
            source = canonical if canonical.is_file() else resume_source
            try:
                if json.loads(source.read_text(encoding='utf-8')) != kwargs['existing_state']:
                    return _reject('Session changed while preparing resume; retry', 'lock_conflict')
            except (OSError, ValueError) as exc:
                return _reject(exc, 'lock_conflict')
        if instructions:
            digest = hashlib.sha256(instructions.encode()).hexdigest()
            snapshot = _slug_session_file_path(repo, slug).with_suffix(f'.instructions.{digest[:12]}.md')
            try:
                if snapshot.resolve() != snapshot:
                    return _reject('Instructions snapshot must not follow symlinks')
                if snapshot.exists():
                    if hashlib.sha256(snapshot.read_bytes()).hexdigest() != digest:
                        return _reject('Existing instructions snapshot mismatch', 'lock_conflict')
                else:
                    atomic_text(snapshot, instructions)
            except OSError as exc:
                return _reject(exc)
            kwargs['agent'].update(instructions_file=str(snapshot), instructions_sha256=digest)
        return _execute_locked_round(repo=repo, slug=slug, lock_path=lock_path, **kwargs)


def _execute_locked_round(
    *,
    lock_path: Path,
    command: str,
    repo: Path,
    brief_file: Path,
    slug: str,
    locked_provider: str,
    locked_model: str,
    locked_effort: str,
    sandbox: str,
    tools_arg: str | None,
    approve: bool,
    no_mcp: bool,
    session_dir: Path | None,
    session_id_arg: str | None,
    use_continue: bool,
    timeout_sec: float,
    idle_timeout_sec: float,
    max_turns: int,
    max_cost: float,
    emit_stderr_progress: bool,
    existing_state: dict[str, Any] | None,
    conversation_id: str | None = None,
    agent: dict | None = None,
    pipeline: dict | None = None,
) -> int:
    forbid_mutations = sandbox in ('read-only', 'audit')
    metadata = dict(agent=dict(agent, mutation_violation=False) if agent else None,
                    pipeline=pipeline, sandbox=sandbox, forbid_mutations=forbid_mutations,
                    mutation_violation=False, mutation_check_skipped=False)
    conversation_id = _resolve_conversation_id(conversation_id, existing_state)
    ai_gitignore = _ensure_ai_gitignore(repo)
    brief_stem = brief_file.with_suffix("")
    jsonl_path = Path(f"{brief_stem}.jsonl")
    last_md_path = Path(f"{brief_stem}.last.md")
    progress_log_path = Path(f"{brief_stem}.progress.log")
    result_json_path = Path(f"{brief_stem}.jsonl.result.json")
    done_path = Path(f"{brief_stem}.done")
    error_path = Path(f"{brief_stem}.error")
    fallback_path = Path(f"{brief_stem}.fallback")
    active_session_file = _active_session_file_path(repo)
    slug_session_file = _slug_session_file_path(repo, slug)
    live_log_path = _live_log_path(repo, slug)
    live_state_path = _live_state_path(repo, slug)

    for marker in (done_path, error_path, fallback_path):
        try:
            if marker.exists():
                marker.unlink()
        except OSError:
            pass

    if session_dir is not None:
        session_dir.mkdir(parents=True, exist_ok=True)

    exclude_paths = {
        lock_path.resolve(),
        ai_gitignore.resolve(),
        jsonl_path.resolve(),
        last_md_path.resolve(),
        progress_log_path.resolve(),
        result_json_path.resolve(),
        done_path.resolve(),
        error_path.resolve(),
        fallback_path.resolve(),
        active_session_file.resolve(),
        slug_session_file.resolve(),
        live_log_path.resolve(),
        live_state_path.resolve(),
        _live_log_path(repo).resolve(),
        _live_state_path(repo).resolve(),
        live_state_path.with_name(f"{live_state_path.name}.{os.getpid()}.tmp").resolve(),
        _live_state_path(repo).with_name(f"pi_exec_live_state.json.{os.getpid()}.tmp").resolve(),
    }

    git_ok_before, snap_before = snapshot_git_state(repo)
    head_before = get_git_head(repo)

    cmd: list[str] = [
        "pi",
        "--mode",
        "json",
        "--model",
        locked_model,
        "--thinking",
        locked_effort,
    ]
    if agent and agent.get('instructions_file'):
        exclude_paths.add(Path(agent['instructions_file']).resolve())
        cmd.extend(['--append-system-prompt', agent['instructions_file']])
    if locked_provider:
        cmd.extend(["--provider", locked_provider])
    if tools_arg:
        cmd.extend(["--tools", tools_arg])
    if approve:
        cmd.append("--approve")
    else:
        cmd.append("--no-approve")
    if no_mcp:
        cmd.append("--no-mcp")
    if session_dir is not None:
        cmd.extend(["--session-dir", str(session_dir)])

    if command == "start":
        if session_id_arg:
            cmd.extend(["--session-id", session_id_arg])
    else:
        if use_continue:
            cmd.append("--continue")
        elif session_id_arg:
            cmd.extend(["--session", session_id_arg])

    cmd.extend([
        "--",
        f"@{brief_file}",
        f"Execute all instructions in the attached task brief ({brief_file.name}) directly without re-reading it.",
    ])

    round_num = (len(existing_state.get("rounds", [])) + 1) if existing_state else 1
    started_at = utc_now_iso()
    started_epoch = time.time()
    t0 = time.monotonic()

    initial_live_state: dict[str, Any] = {
        **metadata,
        "version": 1,
        "repo": str(repo),
        "slug": slug,
        "conversation_id": conversation_id,
        "round": round_num,
        "command": command,
        "brief_file": str(brief_file),
        "brief_name": brief_file.name,
        "session_id": session_id_arg or (existing_state.get("session_id") if existing_state else None),
        "locked": {
            "provider": locked_provider,
            "model": locked_model,
            "effort": locked_effort,
        },
        "observed": {"provider": None, "model": None, "effort": None},
        "status": "running",
        "exit_code": None,
        "model_confirmed": None,
        "started_at": started_at,
        "updated_at": started_at,
        "started_epoch": started_epoch,
        "duration_sec": None,
        "pid": os.getpid(),
        "current_turn": 0,
        "active_tool": None,
        "tool_calls": {},
        "tool_touched_paths": [],
        "usage": {
            "input": 0,
            "output": 0,
            "cacheRead": 0,
            "cacheWrite": 0,
            "reasoning": 0,
            "totalTokens": 0,
            "cost": {"input": 0.0, "output": 0.0, "cacheRead": 0.0, "cacheWrite": 0.0, "total": 0.0},
        },
        "cache_hit_pct": 0.0,
        "speed": {"tokens_per_sec": None, "mode": "idle", "gen_duration_sec": 0.0, "updated_epoch": started_epoch},
        "last_text_preview": "",
        "head_changed": False,
        "commits_created": [],
        "files_changed": [],
        "diff_stat": {"files": [], "total_files": 0, "total_added": 0, "total_deleted": 0, "truncated": False},
        "error_message": None,
        "artifacts": {
            "jsonl": str(jsonl_path),
            "last_md": str(last_md_path),
            "progress_log": str(progress_log_path),
            "live_log": str(live_log_path),
            "live_state": str(live_state_path),
        },
    }

    progress = ProgressEmitter(
        t0=t0,
        progress_log_path=progress_log_path,
        live_log_path=live_log_path,
        emit_stderr=emit_stderr_progress,
        live_state_path=live_state_path,
        repo=repo,
        initial_state=initial_live_state,
    )
    progress.emit(
        f"{command} r{round_num} | slug={slug} | locked={locked_provider}/{locked_model}:{locked_effort} | brief={brief_file.name}"
    )

    proc_rc, timed_out, timeout_reason, budget_reason, stderr_text = run_pi_subprocess(
        cmd=cmd,
        cwd=repo,
        jsonl_path=jsonl_path,
        timeout_sec=timeout_sec,
        idle_timeout_sec=idle_timeout_sec,
        max_turns=max_turns,
        max_cost=max_cost,
        progress=progress,
    )
    duration_sec = round(time.monotonic() - t0, 3)
    finished_at = utc_now_iso()

    git_ok_after, snap_after = snapshot_git_state(repo)
    snapshots_complete = git_ok_before and git_ok_after
    head_after = get_git_head(repo)
    head_changed = head_before != head_after and (
        snapshots_complete or (head_before is not None and head_after is not None)
    )
    commits_created = get_commits_between(repo, head_before, head_after) if head_changed else []
    committed_files = get_committed_files_between(repo, head_before, head_after) if head_changed else []

    files_changed = (
        compute_files_changed(snap_before, snap_after, repo, exclude_paths, extra_rel_paths=committed_files)
        if snapshots_complete
        else sorted({rel for rel in committed_files if (repo / rel).resolve() not in exclude_paths})
    )
    diff_stat = (
        compute_diff_stat(repo, head_before, files_changed, exclude_paths)
        if (git_ok_before or git_ok_after)
        else {"files": [], "total_files": 0, "total_added": 0, "total_deleted": 0, "truncated": False}
    )

    jsonl_text = jsonl_path.read_text(encoding="utf-8", errors="replace") if jsonl_path.is_file() else ""
    parsed = parse_jsonl_stream(jsonl_text)
    parsed["tool_touched_paths"] = _normalize_tool_paths(parsed["tool_touched_paths"], repo)
    filtered_stderr = _filter_stderr(stderr_text)

    observed_session_id = parsed['session_id']
    locked_session_id = (existing_state or {}).get('session_id') if command == 'resume' else None
    session_mismatch = bool(locked_session_id and observed_session_id and locked_session_id != observed_session_id)
    effective_session_id = locked_session_id or observed_session_id or session_id_arg

    last_md_path.write_text(parsed["last_text"] + ("\n" if parsed["last_text"] else ""), encoding="utf-8")

    is_fallback, fallback_reason = detect_fallback(
        error_messages=[parsed["last_error_message"]] if parsed["last_error_message"] else [],
        filtered_stderr=filtered_stderr,
        non_json_lines=parsed["non_json_lines"],
        proc_rc=proc_rc,
        stop_reason=parsed["stop_reason"],
    )

    model_confirmed, mismatch_reason = verify_model_lock(
        observed_turns=parsed["observed_turns"],
        locked_provider=locked_provider,
        locked_model=locked_model,
        locked_effort=locked_effort,
    )

    error_summary_parts: list[str] = []
    if parsed["last_error_message"]:
        error_summary_parts.append(parsed["last_error_message"])
    if filtered_stderr and (proc_rc != 0 or parsed["stop_reason"] == "error" or parsed["last_error_message"]):
        error_summary_parts.append(filtered_stderr)
    error_message = " | ".join(error_summary_parts) if error_summary_parts else None

    tool_writes = _normalize_tool_paths(parsed['confirmed_tool_touched_paths'], repo)
    mutation_violation = bool(forbid_mutations and (files_changed or head_changed or (not snapshots_complete and tool_writes)))
    metadata.update(mutation_violation=mutation_violation,
                    mutation_check_skipped=bool(forbid_mutations and not snapshots_complete))
    if agent:
        metadata['agent'] = dict(agent, mutation_violation=mutation_violation)

    if session_mismatch:
        status = 'lock_conflict'
        exit_code = 2
        error_message = 'Pi reported a session ID different from the locked session'
        marker_path = error_path
        marker_path.write_text(f'{status}: {error_message}\n', encoding='utf-8')
    elif budget_reason is not None:
        status = "budget_exceeded"
        exit_code = 6
        error_message = budget_reason
        marker_path = error_path
        marker_path.write_text(f"budget_exceeded: {error_message}\n", encoding="utf-8")
    elif timed_out:
        status = "timeout"
        exit_code = 124
        error_message = timeout_reason or error_message or f"Pi execution timed out after {timeout_sec}s"
        marker_path = error_path
        marker_path.write_text(f"timeout: {error_message}\n", encoding="utf-8")
    elif is_fallback:
        status = "fallback"
        exit_code = 4
        error_message = fallback_reason or error_message or "Rate limit / quota fallback detected"
        marker_path = fallback_path
        marker_path.write_text(f"fallback: {error_message}\n", encoding="utf-8")
    elif not model_confirmed and (proc_rc == 0 or parsed["assistant_turns"] > 0):
        status = "model_mismatch"
        exit_code = 5
        error_message = mismatch_reason or "Model/provider/thinkingLevel mismatch"
        marker_path = error_path
        marker_path.write_text(f"model_mismatch: {error_message}\n", encoding="utf-8")
    elif proc_rc != 0 or parsed["stop_reason"] == "error" or parsed["last_error_message"]:
        status = "error"
        exit_code = 1
        error_message = error_message or f"Pi exited with code {proc_rc}"
        marker_path = error_path
        marker_path.write_text(f"error: {error_message}\n", encoding="utf-8")
    elif mutation_violation:
        status = 'mutation_violation'
        exit_code = 7
        evidence_paths = files_changed or (tool_writes if not snapshots_complete else [])
        error_message = f'{sandbox} mutation: HEAD changed={head_changed}; files: {", ".join(evidence_paths)}'
        marker_path = error_path
        marker_path.write_text(f'{status}: {error_message}\n', encoding='utf-8')
    else:
        status = "ok"
        exit_code = 0
        error_message = None
        marker_path = done_path
        marker_path.write_text(f"ok: {finished_at}\n", encoding="utf-8")

    total_toks = parsed["usage"].get("totalTokens", 0)
    total_cost = (parsed["usage"].get("cost") or {}).get("total", 0.0)
    head_note = f" HEAD_CHANGED({len(commits_created)})" if head_changed else ""
    progress.emit(
        f"finish | status={status} rc={exit_code} confirmed={model_confirmed} turns={parsed['assistant_turns']} "
        f"git_files={len(files_changed)} (+{diff_stat['total_added']}/-{diff_stat['total_deleted']}) "
        f"tool_files={len(parsed['tool_touched_paths'])}{head_note} tokens={total_toks} cost=${total_cost:.4f}"
    )

    artifacts = {
        "jsonl": str(jsonl_path),
        "last_md": str(last_md_path),
        "progress_log": str(progress_log_path),
        "live_log": str(live_log_path),
        "live_state": str(live_state_path),
        "result_json": str(result_json_path),
        "marker": str(marker_path),
        "session_file": str(active_session_file),
        "slug_session_file": str(slug_session_file),
    }

    inp_tok = int(parsed["usage"].get("input") or 0)
    cr_tok = int(parsed["usage"].get("cacheRead") or 0)
    out_tok = int(parsed["usage"].get("output") or 0)
    final_cache_pct = round(100.0 * cr_tok / max(1, inp_tok + cr_tok), 1) if (inp_tok + cr_tok) > 0 else 0.0
    final_speed = progress.get_speed_summary(out_tok, duration_sec)
    progress.finalize_state(
        {
            **metadata,
            "session_id": effective_session_id,
            "observed": {
                "provider": parsed["observed_provider"],
                "model": parsed["observed_model"],
                "effort": parsed["observed_effort"],
            },
            "status": status,
            "exit_code": exit_code,
            "model_confirmed": model_confirmed,
            "duration_sec": duration_sec,
            "current_turn": parsed["assistant_turns"],
            "tool_calls": parsed["tool_calls"],
            "tool_touched_paths": parsed["tool_touched_paths"],
            "usage": parsed["usage"],
            "cache_hit_pct": final_cache_pct,
            "speed": final_speed,
            "head_changed": head_changed,
            "commits_created": commits_created,
            "files_changed": files_changed,
            "diff_stat": diff_stat,
            "error_message": error_message,
            "artifacts": artifacts,
        }
    )

    round_record = {
        **metadata,
        "round": round_num,
        "conversation_id": conversation_id,
        "command": command,
        "slug": slug,
        "brief_file": str(brief_file),
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_sec": duration_sec,
        "gen_duration_sec": final_speed.get("gen_duration_sec"),
        "tokens_per_sec": final_speed.get("tokens_per_sec"),
        "speed": final_speed,
        "process_exit_code": proc_rc,
        "exit_code": exit_code,
        "status": status,
        "model_confirmed": model_confirmed,
        "mismatch_reason": mismatch_reason if not model_confirmed else None,
        "observed_provider": parsed["observed_provider"],
        "observed_model": parsed["observed_model"],
        "observed_effort": parsed["observed_effort"],
        "assistant_turns": parsed["assistant_turns"],
        "stop_reason": parsed["stop_reason"],
        "error_message": error_message,
        "head_before": head_before,
        "head_after": head_after,
        "head_changed": head_changed,
        "commits_created": commits_created,
        "files_changed": files_changed,
        "diff_stat": diff_stat,
        "tool_touched_paths": parsed["tool_touched_paths"],
        "tool_calls": parsed["tool_calls"],
        "usage": parsed["usage"],
        "artifacts": artifacts,
    }

    active_session_file.parent.mkdir(parents=True, exist_ok=True)
    slug_session_file.parent.mkdir(parents=True, exist_ok=True)
    if existing_state:
        new_state = dict(existing_state)
        new_state["slug"] = slug
        new_state["slug_session_file"] = str(slug_session_file)
        if effective_session_id:
            new_state["session_id"] = effective_session_id
        if session_dir is not None:
            new_state["session_dir"] = str(session_dir)
        new_state["updated_at"] = finished_at
        rounds = list(existing_state.get("rounds", []))
        rounds.append(round_record)
        new_state["rounds"] = rounds
    else:
        new_state = {
            "version": 2,
            "slug": slug,
            "slug_session_file": str(slug_session_file),
            "repo": str(repo),
            "session_id": effective_session_id,
            "session_dir": str(session_dir) if session_dir is not None else None,
            "provider": locked_provider,
            "model": locked_model,
            "effort": locked_effort,
            "sandbox": sandbox,
            "tools": tools_arg,
            "approve": approve,
            "no_mcp": no_mcp,
            "created_at": started_at,
            "updated_at": finished_at,
            "rounds": [round_record],
        }
    new_state.update(metadata)
    new_state["conversation_id"] = conversation_id
    _atomic_write_json(slug_session_file, new_state)
    _atomic_write_json(active_session_file, new_state)

    last_preview = parsed["last_text"][:300]
    if len(parsed["last_text"]) > 300:
        last_preview += "..."

    summary = {
        **metadata,
        "ok": exit_code == 0,
        "status": status,
        "conversation_id": conversation_id,
        "exit_code": exit_code,
        "command": command,
        "slug": slug,
        "round": round_num,
        "repo": str(repo),
        "session_id": effective_session_id,
        "locked": {
            "provider": locked_provider,
            "model": locked_model,
            "effort": locked_effort,
        },
        "observed": {
            "provider": parsed["observed_provider"],
            "model": parsed["observed_model"],
            "effort": parsed["observed_effort"],
        },
        "model_confirmed": model_confirmed,
        "assistant_turns": parsed["assistant_turns"],
        "stop_reason": parsed["stop_reason"],
        "error_message": error_message,
        "duration_sec": duration_sec,
        "head_changed": head_changed,
        "commits_created": commits_created,
        "files_changed": files_changed,
        "diff_stat": diff_stat,
        "tool_touched_paths": parsed["tool_touched_paths"],
        "tool_calls": parsed["tool_calls"],
        "usage": parsed["usage"],
        "last_message_preview": last_preview,
        "artifacts": artifacts,
    }

    result_json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    emit_json(summary)
    return exit_code


def cmd_config(args: argparse.Namespace) -> int:
    if args.config_action == "show":
        emit_json(build_config_snapshot(args.repo, args.refresh_models))
        return 0
    if args.config_action == "reset" and args.all and args.repo:
        emit_json({"ok": False, "error": "--all and --repo cannot be combined."})
        return 2
    scope = "all" if getattr(args, "all", False) else ("repo" if args.repo else "global")
    catalog = fetch_available_models(refresh=args.refresh_models)[0] if args.config_action == "set" else []
    result = update_plugin_config(scope=scope, action=args.config_action, catalog=catalog, repo=args.repo,
                                  provider=getattr(args, "provider", None), model=getattr(args, "model", None),
                                  effort=getattr(args, "effort", None))
    emit_json(result)
    return 0 if result.get("ok") else 2


def cmd_models(args: argparse.Namespace) -> int:
    models, source, note = fetch_available_models(refresh=bool(args.refresh))
    def_entry, def_effort, def_err, default_source = resolve_default_model_and_effort_detailed(models, getattr(args, "repo", None))
    payload: dict[str, Any] = {
        "ok": len(models) > 0,
        "source": source,
        "default_model": def_entry["full_id"] if def_entry else None,
        "default_source": default_source,
        "providers": summarize_providers(models),
        "default_effort": def_effort if def_effort else DEFAULT_EFFORT,
        "valid_efforts": list(VALID_EFFORTS),
        "count": len(models),
        "models": models,
    }
    if def_err:
        payload["default_warning"] = def_err.get("error")
    if note:
        payload["note"] = note
    emit_json(payload)
    return 0 if models else 1


def cmd_parse(args: argparse.Namespace) -> int:
    models, _source, _note = fetch_available_models(refresh=bool(args.refresh_models))
    payload, rc = parse_raw_args(args.raw, models, getattr(args, "repo", None))
    emit_json(payload)
    return rc


def _apply_budget(args, budget):
    for k, default in dict(timeout=DEFAULT_TIMEOUT, idle_timeout=DEFAULT_IDLE_TIMEOUT,
                           max_turns=DEFAULT_MAX_TURNS, max_cost=DEFAULT_MAX_COST).items():
        if getattr(args, k) is None:
            setattr(args, k, budget.get(k, default))
    validate_budget({k: getattr(args, k) for k in ('timeout', 'idle_timeout', 'max_turns', 'max_cost')})


def _reject(message, status='error'):
    emit_json(dict(ok=False, status=status, exit_code=2, error=str(message)))
    return 2


def cmd_start(args: argparse.Namespace) -> int:
    pi_ok, pi_info = check_pi_cli()
    if not pi_ok:
        emit_json({"ok": False, "status": "pi_unavailable", "exit_code": 127, "error": pi_info})
        return 127

    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        emit_json({"ok": False, "status": "error", "exit_code": 2, "error": f"Repository directory not found: {repo}"})
        return 2

    brief_file = resolve_brief_file(repo, args.brief_file)
    if not brief_file.is_file():
        emit_json({"ok": False, "status": "error", "exit_code": 2, "error": f"Brief file not found: {brief_file}"})
        return 2

    catalog, _source, _note = fetch_available_models(refresh=bool(args.refresh_models))
    agent = None
    pipeline = dict(id=args.pipeline_id, stage=args.stage) if args.pipeline_id or args.stage else None
    if args.agent is not None:
        matched = resolve_agent_execution(
            args.agent, load_plugin_config(), catalog, repo, override_provider=args.provider,
            override_model=args.model, override_effort=args.effort,
            resolve_default_fn=resolve_default_model_and_effort_detailed)
        if not matched['ok']:
            emit_json(dict(matched, status='error', exit_code=2))
            return 2
        if args.sandbox is not None and SANDBOX_RANK[args.sandbox] > SANDBOX_RANK[matched['sandbox']]:
            return _reject(f"Agent {args.agent} permits at most {matched['sandbox']}, not {args.sandbox}",
                           'permission_conflict')
        args.sandbox = args.sandbox or matched['sandbox']
        if args.no_mcp is None:
            args.no_mcp = matched['no_mcp']
        agent = {k: matched[k] for k in ('id', 'name', 'color', 'builtin', 'budget', 'model_source', 'effort_source')}
        agent.update(sandbox=args.sandbox, forbid_mutations=args.sandbox != 'workspace-write',
                     routing_mode=args.routing_mode or ('pipeline' if pipeline else 'explicit'),
                     routing_reason=args.routing_reason, instructions_file=None, instructions_sha256=None)
        final_effort, err = matched['effort'], None
    else:
        args.sandbox = args.sandbox or 'workspace-write'
        matched, final_effort, err = _resolve_model_args(args.provider, args.model, args.effort, catalog, repo)
    stage_limit = {'plan': 'read-only', 'review': 'audit'}.get(args.stage)
    if stage_limit and SANDBOX_RANK[args.sandbox] > SANDBOX_RANK[stage_limit]:
        return _reject(f"Stage {args.stage} permits at most {stage_limit}, not {args.sandbox}", 'permission_conflict')
    try:
        _apply_budget(args, agent['budget'] if agent else {})
    except ValueError as exc:
        return _reject(exc)
    tools_arg, tools_err = _resolve_tools_arg(args.sandbox, args.tools)
    if tools_err:
        return _reject(tools_err)
    if err is not None or matched is None or final_effort is None:
        out = dict(err or {"ok": False, "error": "Invalid model/effort"})
        out.setdefault("status", "error")
        out["exit_code"] = 2
        emit_json(out)
        return 2

    approve = bool(args.approve) if args.approve is not None else False
    no_mcp = bool(args.no_mcp)
    session_dir = Path(args.session_dir).expanduser().resolve() if args.session_dir else None
    slug = infer_slug_from_brief(brief_file, args.slug)

    return _execute_round(
        command="start", agent=agent, pipeline=pipeline,
        instructions=matched['developer_instructions'] if agent else None,
        repo=repo,
        brief_file=brief_file,
        slug=slug,
        locked_provider=matched["provider"],
        locked_model=matched["model"],
        locked_effort=final_effort,
        sandbox=args.sandbox,
        tools_arg=tools_arg,
        approve=approve,
        no_mcp=no_mcp,
        session_dir=session_dir,
        session_id_arg=args.session_id,
        use_continue=False,
        timeout_sec=args.timeout,
        idle_timeout_sec=args.idle_timeout,
        max_turns=int(args.max_turns),
        max_cost=float(args.max_cost),
        emit_stderr_progress=not bool(args.quiet),
        existing_state=None,
        conversation_id=getattr(args, "conversation_id", None),
    )


def _locate_resume_session_file(repo: Path, brief_file: Path, explicit_slug: str | None) -> tuple[Path | None, str | None]:
    if explicit_slug:
        slug = infer_slug_from_brief(brief_file, explicit_slug)
        sf = _slug_session_file_path(repo, slug)
        if sf.is_file():
            return sf, slug
        return None, slug

    m = re.match(r"^pi_task_(.+)_r\d+$", brief_file.stem)
    if m:
        inferred_slug = infer_slug_from_brief(brief_file, m.group(1))
        sf = _slug_session_file_path(repo, inferred_slug)
        if sf.is_file():
            return sf, inferred_slug

    active = _active_session_file_path(repo)
    if active.is_file():
        return active, None
    return None, None


def cmd_resume(args: argparse.Namespace) -> int:
    pi_ok, pi_info = check_pi_cli()
    if not pi_ok:
        emit_json({"ok": False, "status": "pi_unavailable", "exit_code": 127, "error": pi_info})
        return 127

    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        emit_json({"ok": False, "status": "error", "exit_code": 2, "error": f"Repository directory not found: {repo}"})
        return 2

    brief_file = resolve_brief_file(repo, args.brief_file)
    if not brief_file.is_file():
        emit_json({"ok": False, "status": "error", "exit_code": 2, "error": f"Brief file not found: {brief_file}"})
        return 2

    session_file, resolved_slug = _locate_resume_session_file(repo, brief_file, args.slug)
    if session_file is None:
        hint = f"slug '{resolved_slug}'" if resolved_slug else str(_active_session_file_path(repo))
        emit_json(
            {
                "ok": False,
                "status": "error",
                "exit_code": 2,
                "error": f"Session state file not found for {hint}. Run `start` first.",
            }
        )
        return 2

    try:
        state = json.loads(session_file.read_text(encoding="utf-8"))
    except Exception as exc:
        emit_json({"ok": False, "status": "error", "exit_code": 2, "error": f"Failed to read session file: {exc}"})
        return 2

    locked_session = state.get('session_id')
    role_bound = bool(state.get('agent') or state.get('pipeline'))
    if args.last and (role_bound or locked_session):
        return _reject('Cannot switch the locked session on resume', 'lock_conflict')
    if role_bound and (not isinstance(locked_session, str) or not locked_session.strip()):
        return _reject('Bound task has no trusted session ID; run start to create a new session', 'lock_conflict')
    if locked_session and args.session_id is not None and args.session_id != locked_session:
        return _reject('Cannot switch the locked session on resume', 'lock_conflict')
    if args.session_id and args.last:
        return _reject('--session-id and --last are mutually exclusive')
    if (state.get('conversation_id') and args.conversation_id is not None
            and args.conversation_id.strip() != state['conversation_id']):
        return _reject('Cannot switch the locked conversation on resume', 'lock_conflict')
    if args.session_dir is not None:
        saved_dir = state.get('session_dir')
        locked_dir = Path(saved_dir).expanduser().resolve() if saved_dir else None
        if Path(args.session_dir).expanduser().resolve() != locked_dir:
            return _reject('Cannot switch the locked session directory on resume', 'lock_conflict')
    agent = state.get('agent') or {}
    pipeline = state.get('pipeline') or {}
    for field, supplied, locked in (
        ('agent', args.agent, agent.get('id')), ('sandbox', args.sandbox, state.get('sandbox')),
        ('routing-mode', args.routing_mode, agent.get('routing_mode')),
        ('routing-reason', args.routing_reason, agent.get('routing_reason')),
        ('pipeline-id', args.pipeline_id, pipeline.get('id')), ('stage', args.stage, pipeline.get('stage')),
    ):
        if supplied is not None and supplied != locked and not (field == 'sandbox' and locked is None):
            return _reject(f'Cannot change {field} on resume: locked {locked}', 'lock_conflict')
    try:
        _apply_budget(args, agent.get('budget', {}))
    except ValueError as exc:
        return _reject(exc)
    locked_provider = str(state.get("provider") or "")
    locked_model = str(state.get("model") or "")
    locked_effort = str(state.get("effort") or "")
    if not locked_model or not locked_effort:
        emit_json({"ok": False, "status": "error", "exit_code": 2, "error": "Session state is missing locked model or effort"})
        return 2

    if args.provider is not None or args.model is not None or args.effort is not None:
        catalog, _source, _note = fetch_available_models(refresh=False)
        req_provider = args.provider
        req_model = args.model if args.model is not None else locked_model
        req_effort = args.effort

        colon_effort_raw: str | None = None
        if args.model is not None and ":" in req_model and not req_model.lower().startswith(("http:", "https:")):
            left, right = req_model.rsplit(":", 1)
            if left:
                req_model = left
                colon_effort_raw = right

        if req_provider is not None and req_provider.strip().lower() != locked_provider.lower():
            emit_json(
                {
                    "ok": False,
                    "status": "lock_conflict",
                    "exit_code": 2,
                    "error": f"Cannot change provider on resume: locked '{locked_provider}', requested '{req_provider}'",
                    "locked": {"provider": locked_provider, "model": locked_model, "effort": locked_effort},
                }
            )
            return 2

        if args.model is not None:
            status, matched = match_model_in_catalog(req_model, catalog, explicit_provider=req_provider)
            if status != "matched":
                emit_json(
                    {
                        "ok": False,
                        "status": "lock_conflict",
                        "exit_code": 2,
                        "error": f"Cannot change model on resume: locked '{locked_provider}/{locked_model}', requested '{args.model}'",
                        "locked": {"provider": locked_provider, "model": locked_model, "effort": locked_effort},
                    }
                )
                return 2
            if matched["model"].lower() != locked_model.lower() or (
                locked_provider and matched["provider"].lower() != locked_provider.lower()
            ):
                emit_json(
                    {
                        "ok": False,
                        "status": "lock_conflict",
                        "exit_code": 2,
                        "error": f"Cannot change model on resume: locked '{locked_provider}/{locked_model}', requested '{matched['full_id']}'",
                        "locked": {"provider": locked_provider, "model": locked_model, "effort": locked_effort},
                    }
                )
                return 2

        for raw_eff in (colon_effort_raw, req_effort):
            if raw_eff is not None:
                resolved_e = resolve_effort(raw_eff)
                if resolved_e != locked_effort:
                    emit_json(
                        {
                            "ok": False,
                            "status": "lock_conflict",
                            "exit_code": 2,
                            "error": f"Cannot change thinking effort on resume: locked '{locked_effort}', requested '{raw_eff}'",
                            "locked": {"provider": locked_provider, "model": locked_model, "effort": locked_effort},
                        }
                    )
                    return 2

    target_session_id = None if args.last else (args.session_id or state.get("session_id"))
    if not args.last and not target_session_id:
        emit_json(
            {
                "ok": False,
                "status": "error",
                "exit_code": 2,
                "error": "No session_id found in session state; pass --session-id or --last",
            }
        )
        return 2

    sandbox = args.sandbox if args.sandbox is not None else str(state.get("sandbox") or "workspace-write")
    tools_raw = args.tools if args.tools is not None else state.get("tools")
    tools_arg, tools_err = _resolve_tools_arg(sandbox, tools_raw)
    if tools_err:
        emit_json({"ok": False, "status": "error", "exit_code": 2, "error": tools_err})
        return 2

    approve = bool(args.approve) if args.approve is not None else bool(state.get("approve", False))
    no_mcp = bool(args.no_mcp) if args.no_mcp is not None else bool(state.get("no_mcp", False))
    if args.session_dir:
        session_dir = Path(args.session_dir).expanduser().resolve()
    elif state.get("session_dir"):
        session_dir = Path(str(state["session_dir"])).expanduser().resolve()
    else:
        session_dir = None

    slug = infer_slug_from_brief(brief_file, resolved_slug or state.get('slug') or args.slug)

    if agent.get('instructions_file') or agent.get('instructions_sha256'):
        stored_path = agent.get('instructions_file')
        digest = agent.get('instructions_sha256')
        if not isinstance(stored_path, str) or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
            return _reject('Invalid instructions snapshot metadata', 'lock_conflict')
        session_path = _slug_session_file_path(repo, slug)
        snapshot = Path(stored_path)
        allowed = {session_path.with_suffix(suffix) for suffix in ('.instructions.md', f'.instructions.{digest[:12]}.md')}
        try:
            if (snapshot not in allowed or snapshot.resolve() != snapshot
                    or hashlib.sha256(snapshot.read_bytes()).hexdigest() != digest):
                return _reject('Instructions snapshot mismatch', 'lock_conflict')
        except OSError as exc:
            return _reject(exc, 'lock_conflict')
    return _execute_round(
        command="resume", agent=agent or None, pipeline=pipeline or None, resume_source=session_file,
        repo=repo,
        brief_file=brief_file,
        slug=slug,
        locked_provider=locked_provider,
        locked_model=locked_model,
        locked_effort=locked_effort,
        sandbox=sandbox,
        tools_arg=tools_arg,
        approve=approve,
        no_mcp=no_mcp,
        session_dir=session_dir,
        session_id_arg=target_session_id,
        use_continue=bool(args.last),
        timeout_sec=args.timeout,
        idle_timeout_sec=args.idle_timeout,
        max_turns=int(args.max_turns),
        max_cost=float(args.max_cost),
        emit_stderr_progress=not bool(args.quiet),
        existing_state=state,
        conversation_id=getattr(args, "conversation_id", None),
    )


def _resolve_tail_target(repo: Path, slug: str | None) -> Path | None:
    if slug:
        live = _live_log_path(repo, slug)
        if live.is_file():
            return live
        sf = _slug_session_file_path(repo, slug)
        if sf.is_file():
            try:
                state = json.loads(sf.read_text(encoding="utf-8"))
                rounds = state.get("rounds") or []
                if rounds:
                    p = (rounds[-1].get("artifacts") or {}).get("progress_log")
                    if p and Path(p).is_file():
                        return Path(p)
            except Exception:
                pass
        candidates = sorted((repo / ".ai").glob(f"pi_task_{slug}_r*.progress.log"), key=lambda x: x.stat().st_mtime)
        if candidates:
            return candidates[-1]
        return None
    live = _live_log_path(repo)
    if live.is_file():
        return live
    candidates = sorted((repo / ".ai").glob("*.progress.log"), key=lambda x: x.stat().st_mtime)
    return candidates[-1] if candidates else None


def cmd_tail(args: argparse.Namespace) -> int:
    repo, err = _resolve_optional_repo(args.repo)
    if err or repo is None:
        sys.stderr.write(f"{err}\n")
        return 2

    target = _resolve_tail_target(repo, args.slug)
    if target is None or not target.is_file():
        if not args.follow:
            sys.stderr.write(f"No progress log found in {repo / '.ai'}\n")
            return 2
        target = _live_log_path(repo, args.slug)
        sys.stderr.write(f"Waiting for {target} ...\n")
        sys.stderr.flush()
        try:
            while not target.is_file():
                time.sleep(0.3)
        except KeyboardInterrupt:
            return 0

    lines_count = max(1, int(args.lines))
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
        all_lines = text.split("\n")
        if all_lines and all_lines[-1] == "":
            all_lines = all_lines[:-1]
        for line in all_lines[-lines_count:]:
            sys.stdout.write(line + "\n")
        sys.stdout.flush()

        if not args.follow:
            return 0

        pos = target.stat().st_size
        inode = target.stat().st_ino
        auto_switch = args.repo is None and args.slug is None
        last_run_path = get_last_run_path()
        last_run_sig = _file_sig(last_run_path) if auto_switch else None
        while True:
            time.sleep(0.25)
            if auto_switch:
                cur_sig = _file_sig(last_run_path)
                if cur_sig != last_run_sig:
                    last_run_sig = cur_sig
                    last_meta = _read_last_run()
                    if last_meta and last_meta.get("live_log"):
                        cand = Path(str(last_meta["live_log"])).expanduser()
                        if cand.resolve() != target.resolve() and cand.is_file():
                            target = cand
                            pos = 0
                            inode = target.stat().st_ino
                            sys.stdout.write(
                                f"\n--- Switched to {last_meta.get('repo')} "
                                f"(slug={last_meta.get('slug')}, r{last_meta.get('round')}) ---\n"
                            )
                            sys.stdout.flush()
            try:
                st = target.stat()
            except FileNotFoundError:
                continue
            if st.st_ino != inode or st.st_size < pos:
                pos = 0
                inode = st.st_ino
            if st.st_size > pos:
                with target.open("r", encoding="utf-8", errors="replace") as fh:
                    fh.seek(pos)
                    chunk = fh.read()
                    pos = fh.tell()
                if chunk:
                    sys.stdout.write(chunk)
                    sys.stdout.flush()
    except KeyboardInterrupt:
        return 0


def cmd_status(args: argparse.Namespace) -> int:
    repo, err = _resolve_optional_repo(args.repo)
    if err or repo is None:
        if args.json:
            emit_json({"ok": False, "error": err})
        else:
            sys.stderr.write(f"{err}\n")
        return 2

    sessions_dir = repo / ".ai" / "sessions"
    session_files: list[Path] = []
    if sessions_dir.is_dir():
        session_files = sorted(sessions_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    elif _active_session_file_path(repo).is_file():
        session_files = [_active_session_file_path(repo)]

    rows: list[dict[str, Any]] = []
    grand_tokens = 0
    grand_cost = 0.0
    for sf in session_files:
        try:
            st = json.loads(sf.read_text(encoding="utf-8"))
        except Exception:
            continue
        rounds = st.get("rounds") or []
        last_r = rounds[-1] if rounds else {}
        tot_dur = round(sum(float(r.get("duration_sec") or 0.0) for r in rounds), 2)
        tot_toks = sum(int(((r.get("usage") or {}).get("totalTokens")) or 0) for r in rounds)
        tot_cost = round(sum(float((((r.get("usage") or {}).get("cost") or {}).get("total")) or 0.0) for r in rounds), 6)
        grand_tokens += tot_toks
        grand_cost = round(grand_cost + tot_cost, 6)
        rows.append(
            {
                "slug": st.get("slug") or sf.stem,
                "session_id": st.get("session_id"),
                "locked": f"{st.get('provider')}/{st.get('model')}:{st.get('effort')}",
                "rounds": len(rounds),
                "last_status": last_r.get("status"),
                "head_changed": any(bool(r.get("head_changed")) for r in rounds),
                "duration_sec": tot_dur,
                "total_tokens": tot_toks,
                "total_cost": tot_cost,
                "updated_at": st.get("updated_at"),
            }
        )

    payload = {
        "ok": True,
        "repo": str(repo),
        "tasks_count": len(rows),
        "grand_tokens": grand_tokens,
        "grand_cost": grand_cost,
        "tasks": rows,
    }
    if args.json:
        emit_json(payload)
        return 0

    sys.stdout.write(f"Repo: {repo}\n")
    if not rows:
        sys.stdout.write("No pi-exec sessions found.\n")
        return 0
    header = f"{'SLUG':<24} {'STATUS':<15} {'RDS':>3} {'MODEL':<26} {'DUR(s)':>7} {'TOKENS':>9} {'COST($)':>8}\n"
    sys.stdout.write(header)
    sys.stdout.write("-" * (len(header) - 1) + "\n")
    for r in rows:
        sys.stdout.write(
            f"{str(r['slug'])[:24]:<24} {str(r['last_status'] or '-'):<15} {r['rounds']:>3} "
            f"{str(r['locked'])[:26]:<26} {r['duration_sec']:>7.1f} {r['total_tokens']:>9} {r['total_cost']:>8.4f}\n"
        )
    sys.stdout.write(f"Total: {len(rows)} tasks | {grand_tokens} tokens | ${grand_cost:.4f}\n")
    sys.stdout.flush()
    return 0


def cmd_clean(args: argparse.Namespace) -> int:
    repo, err = _resolve_optional_repo(args.repo)
    if err or repo is None:
        emit_json({"ok": False, "error": err})
        return 2

    if args.keep_days < 0:
        emit_json({"ok": False, "error": "--keep-days must be >= 0"})
        return 2

    ai_dir = repo / ".ai"
    if not ai_dir.is_dir():
        emit_json({"ok": True, "repo": str(repo), "dry_run": bool(args.dry_run), "removed_count": 0, "reclaimed_bytes": 0, "removed": []})
        return 0

    cutoff = time.time() - (float(args.keep_days) * 86400.0)
    removed: list[str] = []
    reclaimed = 0
    for p in sorted(ai_dir.glob("*.jsonl")):
        if not p.is_file():
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if args.keep_days > 0 and st.st_mtime > cutoff:
            continue
        reclaimed += st.st_size
        removed.append(str(p))
        if not args.dry_run:
            try:
                p.unlink()
            except OSError:
                pass

    emit_json(
        {
            "ok": True,
            "repo": str(repo),
            "dry_run": bool(args.dry_run),
            "keep_days": args.keep_days,
            "removed_count": len(removed),
            "reclaimed_bytes": reclaimed,
            "removed": removed,
        }
    )
    return 0


def _add_agents_parser(sub):
    actions = sub.add_parser('agents').add_subparsers(dest='action', required=True)
    for action in ('list', 'show', 'add', 'edit', 'enable', 'disable', 'delete', 'duplicate', 'reset'):
        p = actions.add_parser(action)
        p.set_defaults(func=cmd_agents)
        p.add_argument('--json', action='store_true')
        p.add_argument('--repo')
        if action == 'list':
            p.add_argument('--enabled', action='store_true')
            p.add_argument('--compact', action='store_true')
        elif action == 'reset':
            p.add_argument('key', nargs='?')
            p.add_argument('--all', action='store_true')
            p.add_argument('--restore-builtins', action='store_true')
        elif action != 'add':
            p.add_argument('key')
        if action in ('add', 'duplicate'):
            p.add_argument('--id', required=True)
        if action in ('add', 'duplicate', 'edit'):
            p.add_argument('--name', required=action == 'add')
        if action == 'edit':
            p.add_argument('--expected-updated-at', default=_UNSPECIFIED,
                           type=lambda value: None if value == 'null' else value,
                           help='Require the previous revision (use null for a never-edited builtin).')
        if action in ('add', 'edit'):
            model = p.add_mutually_exclusive_group()
            model.add_argument('--model')
            model.add_argument('--inherit-model', action='store_true')
            p.add_argument('--provider')
            for name in ('effort', 'sandbox', 'description', 'color'):
                p.add_argument('--' + name)
            prompt = p.add_mutually_exclusive_group()
            prompt.add_argument('--instructions', dest='developer_instructions')
            prompt.add_argument('--instructions-file', type=Path)
            enabled = p.add_mutually_exclusive_group()
            enabled.add_argument('--enable', dest='enabled', action='store_true')
            enabled.add_argument('--disable', '--disabled', dest='enabled', action='store_false')
            auto = p.add_mutually_exclusive_group()
            auto.add_argument('--auto-select', dest='auto_select', action='store_true')
            auto.add_argument('--no-auto-select', dest='auto_select', action='store_false')
            p.add_argument('--no-mcp', action='store_true')
            p.add_argument('--with-mcp', dest='no_mcp', action='store_false')
            p.set_defaults(enabled=None, auto_select=None, no_mcp=None)
            for name in ('timeout', 'idle-timeout', 'max-turns', 'max-cost', 'order'):
                p.add_argument('--' + name, type=int if name in ('max-turns', 'order') else float)


def _agent_patch(args, catalog):
    fields = ('id', 'name', 'description', 'developer_instructions', 'effort', 'sandbox', 'color',
              'order', 'enabled', 'auto_select', 'no_mcp')
    patch = {k: vars(args)[k] for k in fields if vars(args).get(k) is not None}
    budget = {k: vars(args)[k] for k in ('timeout', 'idle_timeout', 'max_turns', 'max_cost')
              if vars(args)[k] is not None}
    if budget:
        patch['budget'] = budget
    if args.instructions_file:
        if native_path(args.instructions_file):
            raise ValueError('Cannot import native Pi configuration')
        patch['developer_instructions'] = args.instructions_file.read_text(encoding='utf-8')
    if args.model is not None:
        model = args.model
        if ':' in model:
            model, suffix = model.rsplit(':', 1)
            if 'effort' in patch and resolve_effort(patch['effort']) != resolve_effort(suffix):
                raise ValueError('Conflicting thinking efforts')
            patch.setdefault('effort', suffix)
        status, entry = match_model_in_catalog(model, catalog, args.provider)
        if status != 'matched':
            raise ValueError('Unknown or ambiguous model')
        patch.update(model_mode='pinned', provider=entry['provider'], model=entry['model'])
    elif args.provider:
        raise ValueError('--provider requires --model')
    elif args.inherit_model:
        patch.update(model_mode='inherit', provider=None, model=None)
    return patch


def cmd_agents(args):
    action = args.action
    catalog = fetch_available_models()[0]
    if action in ('list', 'show'):
        config = load_plugin_config()
        rows = list_agents(config, catalog, args.repo, include_disabled=not getattr(args, 'enabled', False),
                                       compact=getattr(args, 'compact', False),
                                       resolve_default_fn=resolve_default_model_and_effort_detailed)
        if action == 'show':
            row = next((a for a in rows if a['id'] == args.key), None)
            if not row:
                return _reject('Unknown agent')
            result = dict(ok=True, agent=row)
        else:
            result = dict(ok=True, agents=rows, deleted_builtins=deleted_builtins(config))
        result.update({k: config[k] for k in ('config_corrupted', 'config_warning') if k in config})
    elif action in ('add', 'edit'):
        try:
            patch = _agent_patch(args, catalog)
        except (OSError, ValueError) as exc:
            return _reject(exc)
        result = (create_agent(patch, catalog) if action == 'add'
                  else update_agent(args.key, patch, catalog, expected_updated_at=args.expected_updated_at))
    elif action in ('enable', 'disable'):
        result = toggle_agent(args.key, action == 'enable', catalog)
    elif action == 'duplicate':
        result = duplicate_agent(args.key, args.id, args.name, catalog)
    elif action == 'delete':
        result = delete_agent(args.key, catalog)
    else:
        result = reset_agent(args.key, reset_all=args.all, restore_builtins=args.restore_builtins,
                                         catalog=catalog)
    emit_json(result)
    return 0 if result['ok'] else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pi_exec.py",
        description="Antigravity -> Pi CLI workflow runner with live progress, budget guard, and strict model/effort locking.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    # models
    p_models = sub.add_parser("models", help="List available Pi models and thinking support.")
    p_models.add_argument("--refresh", action="store_true", help="Bypass short-TTL cache and query `pi --list-models` live.")
    p_models.add_argument("--repo", default=None, help="Resolve defaults for this repository.")
    p_models.set_defaults(func=cmd_models)

    # parse
    p_parse = sub.add_parser("parse", help="Parse raw `/pi-exec` arguments.")
    p_parse.add_argument("--raw", default="", help="Raw argument text following /pi-exec.")
    p_parse.add_argument("--refresh-models", action="store_true", help="Bypass model cache before parsing.")
    p_parse.add_argument("--repo", default=None, help="Resolve defaults for this repository.")
    p_parse.set_defaults(func=cmd_parse)

    p_config = sub.add_parser("config", help="Show, save, or reset plugin execution defaults.")
    config_sub = p_config.add_subparsers(dest="config_action", required=True)
    for action in ("show", "set", "reset"):
        command = config_sub.add_parser(action)
        command.add_argument("--repo", default=None, help="Use repository override instead of global defaults.")
        if action in ("show", "set"):
            command.add_argument("--refresh-models", action="store_true")
        if action == "show":
            command.add_argument("--json", action="store_true", help="Emit the complete JSON snapshot (also the default).")
        elif action == "set":
            command.add_argument("--provider", default=None)
            command.add_argument("--model", default=None)
            command.add_argument("--effort", default=None)
        else:
            command.add_argument("--all", action="store_true", help="Clear global defaults and every repository override.")
        command.set_defaults(func=cmd_config)

    # start
    p_start = sub.add_parser("start", help="Start a new Pi CLI execution round.")
    p_start.add_argument("--repo", required=True, help="Target repository directory.")
    p_start.add_argument("--brief-file", required=True, help="Path to markdown brief file.")
    p_start.add_argument("--slug", default=None, help="Explicit task slug for isolated session tracking.")
    p_start.add_argument("--conversation-id", default=None, help="Antigravity conversation ID (falls back to ANTIGRAVITY_CONVERSATION_ID or PI_EXEC_CONVERSATION_ID).")
    p_start.add_argument("--provider", default=None, help="Explicit provider override.")
    p_start.add_argument("--model", default=None, help="Model ID/pattern (default: PI_EXEC_DEFAULT_MODEL, Pi defaultModel, or first available).")
    p_start.add_argument("--effort", default=None, help="Thinking effort level (default: PI_EXEC_DEFAULT_EFFORT, 'low' for thinking models, else 'off').")
    p_start.add_argument(
        "--sandbox",
        choices=SANDBOXES,
        default=None,
        help="Execution tool surface (default: workspace-write).",
    )
    p_start.add_argument("--tools", default=None, help="Explicit comma-separated tool list.")
    p_start.add_argument("--approve", dest="approve", action="store_true", default=None, help="Trust project-local .pi resources.")
    p_start.add_argument("--no-approve", dest="approve", action="store_false", help="Ignore project-local .pi resources (default).")
    p_start.add_argument("--no-mcp", action="store_true", help="Disable Pi built-in MCP servers for lower latency and token overhead on local coding tasks.")
    p_start.add_argument("--session-id", default=None, help="Explicit session ID to use/create.")
    p_start.add_argument("--session-dir", default=None, help="Custom directory for Pi session storage.")
    p_start.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"Hard timeout in seconds (default: {DEFAULT_TIMEOUT}).")
    p_start.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT, help=f"Idle timeout in seconds; 0 disables (default: {DEFAULT_IDLE_TIMEOUT}).")
    p_start.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS, help=f"Max assistant turns before circuit breaker; 0 disables (default: {DEFAULT_MAX_TURNS}).")
    p_start.add_argument("--max-cost", type=float, default=DEFAULT_MAX_COST, help="Max USD cost per round before circuit breaker; 0 disables (default: 0).")
    p_start.add_argument("--quiet", action="store_true", help="Suppress live progress lines on stderr (still writes .progress.log).")
    p_start.add_argument("--refresh-models", action="store_true", help="Bypass model cache before validating model.")
    p_start.set_defaults(func=cmd_start)

    # resume
    p_resume = sub.add_parser("resume", help="Resume an existing Pi CLI session with locked model/effort.")
    p_resume.add_argument("--repo", required=True, help="Target repository directory.")
    p_resume.add_argument("--brief-file", required=True, help="Path to next-round markdown brief file.")
    p_resume.add_argument("--slug", default=None, help="Task slug to resume from `.ai/sessions/<slug>.json`.")
    p_resume.add_argument("--conversation-id", default=None, help="Conversation ID (environment fallback, then saved session binding).")
    p_resume.add_argument("--session-id", default=None, help="Explicit session ID to resume.")
    p_resume.add_argument("--last", action="store_true", help="Resume the most recent Pi session (--continue).")
    p_resume.add_argument("--provider", default=None, help="Must match locked provider if specified.")
    p_resume.add_argument("--model", default=None, help="Must match locked model if specified.")
    p_resume.add_argument("--effort", default=None, help="Must match locked effort if specified.")
    p_resume.add_argument("--sandbox", choices=SANDBOXES, default=None, help="Tool surface (defaults to saved sandbox).")
    p_resume.add_argument("--tools", default=None, help="Explicit tool allowlist.")
    p_resume.add_argument("--approve", dest="approve", action="store_true", default=None, help="Trust project-local .pi resources.")
    p_resume.add_argument("--no-approve", dest="approve", action="store_false", help="Ignore project-local .pi resources.")
    p_resume.add_argument("--no-mcp", dest="no_mcp", action="store_true", default=None, help="Disable Pi built-in MCP servers (inherits saved session setting by default).")
    p_resume.add_argument("--with-mcp", dest="no_mcp", action="store_false", help="Re-enable Pi built-in MCP servers on resume.")
    p_resume.add_argument("--session-dir", default=None, help="Custom session directory (defaults to saved session_dir).")
    p_resume.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help=f"Hard timeout in seconds (default: {DEFAULT_TIMEOUT}).")
    p_resume.add_argument("--idle-timeout", type=float, default=DEFAULT_IDLE_TIMEOUT, help=f"Idle timeout in seconds; 0 disables (default: {DEFAULT_IDLE_TIMEOUT}).")
    p_resume.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS, help=f"Max assistant turns before circuit breaker; 0 disables (default: {DEFAULT_MAX_TURNS}).")
    p_resume.add_argument("--max-cost", type=float, default=DEFAULT_MAX_COST, help="Max USD cost per round before circuit breaker; 0 disables (default: 0).")
    p_resume.add_argument("--quiet", action="store_true", help="Suppress live progress lines on stderr (still writes .progress.log).")
    p_resume.set_defaults(func=cmd_resume)
    p_start.add_argument('--with-mcp', dest='no_mcp', action='store_false')
    for command in (p_start, p_resume):
        command.set_defaults(timeout=None, idle_timeout=None, max_turns=None, max_cost=None, no_mcp=None)
        command.add_argument('--agent')
        command.add_argument('--routing-mode', choices=('auto', 'explicit', 'pipeline', 'direct'))
        for flag in ('routing-reason', 'pipeline-id', 'stage'):
            command.add_argument('--' + flag)
    _add_agents_parser(sub)

    # tail
    p_tail = sub.add_parser("tail", help="Inspect or follow live Pi execution progress.")
    p_tail.add_argument("--repo", default=None, help="Target repository directory (defaults to most recent run).")
    p_tail.add_argument("--slug", default=None, help="Optional task slug (defaults to active live log).")
    p_tail.add_argument("-f", "--follow", action="store_true", help="Follow live progress output until interrupted.")
    p_tail.add_argument("-n", "--lines", type=int, default=30, help="Number of recent lines to display (default: 30).")
    p_tail.set_defaults(func=cmd_tail)

    # status
    p_status = sub.add_parser("status", help="Summarize all task slugs, rounds, tokens, and costs.")
    p_status.add_argument("--repo", default=None, help="Target repository directory (defaults to most recent run).")
    p_status.add_argument("--json", action="store_true", help="Emit JSON output instead of a formatted table.")
    p_status.set_defaults(func=cmd_status)

    # clean
    p_clean = sub.add_parser("clean", help="Remove old raw `.jsonl` logs while keeping summaries and session indices.")
    p_clean.add_argument("--repo", default=None, help="Target repository directory (defaults to most recent run).")
    p_clean.add_argument("--keep-days", type=float, default=7.0, help="Keep `.jsonl` files newer than N days (default: 7; 0 cleans all).")
    p_clean.add_argument("--dry-run", action="store_true", help="Preview files to remove without deleting them.")
    p_clean.set_defaults(func=cmd_clean)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
