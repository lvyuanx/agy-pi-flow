#!/usr/bin/env python3
"""Zero-dependency GitHub Release update checker and atomic installer for Agy Pi Flow.

Features:
  - Strict SemVer parsing & comparison (supports pre-release tags)
  - 30-minute local check cache in ~/.cache/agy-pi-flow/update_check.json
  - GitHub Releases API primary check with releases.atom XML fallback on rate-limit
  - IPv4-first / dual-stack resilient HTTPS fetching (respects HTTP_PROXY / HTTPS_PROXY)
  - Strict GitHub domain allowlist, SHA256 verification, Zip Slip protection, and
    atomic staged installation with automatic rollback on failure
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

DEFAULT_REPO_URL = "https://github.com/lvyuanx/agy-pi-flow"
CACHE_TTL_SEC = 1800  # 30 minutes
HTTP_TIMEOUT_SEC = 12
DOWNLOAD_TIMEOUT_SEC = 60
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024  # 25 MiB safety cap
MAX_SHA256_BYTES = 4096

ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "api.github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "codeload.github.com",
    }
)

MANAGED_PLUGIN_FILES = (
    "plugin.json",
    "assets/logo.svg",
    "mcp_config.json",
    "server.py",
    "board_core.py",
    "updater.py",
    "README.md",
    "LICENSE",
    "install.sh",
    "skills/pi-exec/SKILL.md",
    "skills/pi-exec/scripts/pi_exec.py",
    "skills/pi-exec/references/brief-template.md",
    "ui/package.json",
    "ui/package-lock.json",
    "ui/build.mjs",
    "ui/src/main.ts",
    "ui/src/template.html",
    "ui/dist/board.html",
)

REQUIRED_UPDATE_FILES = (
    "plugin.json",
    "mcp_config.json",
    "server.py",
    "board_core.py",
    "updater.py",
    "skills/pi-exec/SKILL.md",
    "skills/pi-exec/scripts/pi_exec.py",
    "ui/dist/board.html",
)

EXECUTABLE_PLUGIN_FILES = (
    "install.sh",
    "server.py",
    "updater.py",
    "skills/pi-exec/scripts/pi_exec.py",
)

SEMVER_RE = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cache_dir() -> Path:
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".cache")
    return base / "agy-pi-flow"


def _update_cache_path() -> Path:
    return _cache_dir() / "update_check.json"


def _settings_path() -> Path:
    return _cache_dir() / "settings.json"


def _update_lock_path() -> Path:
    return _cache_dir() / "update.lock"


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest().lower()
    except OSError:
        return None


def _parse_bool_env(raw: str | None) -> bool | None:
    if raw is None:
        return None
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    return None


def get_update_settings() -> dict[str, Any]:
    """Return persistent update preferences (auto_update defaults to True)."""
    auto_update = True
    path = _settings_path()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("auto_update"), bool):
                auto_update = data["auto_update"]
        except Exception:
            pass
    env_override = _parse_bool_env(os.environ.get("AGY_PI_FLOW_AUTO_UPDATE"))
    if env_override is not None:
        auto_update = env_override
    return {"auto_update": auto_update}


def set_update_settings(*, auto_update: bool | None = None) -> dict[str, Any]:
    current = get_update_settings()
    if isinstance(auto_update, bool):
        current["auto_update"] = auto_update
    payload = {
        "auto_update": bool(current["auto_update"]),
        "updated_at": _utc_now_iso(),
    }
    try:
        _atomic_write_json(_settings_path(), payload)
    except Exception:
        pass
    return {"auto_update": bool(current["auto_update"])}


@contextlib.contextmanager
def _update_lock() -> Iterator[None]:
    """Cross-process exclusive lock to prevent concurrent updates from racing."""
    lock_path = _update_lock_path()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = None
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fd is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def parse_semver(raw: str | None) -> tuple[int, int, int, tuple[str, ...]] | None:
    if not isinstance(raw, str):
        return None
    m = SEMVER_RE.match(raw.strip())
    if not m:
        return None
    pre_raw = m.group(4)
    pre: tuple[str, ...] = ()
    if pre_raw:
        parts = tuple(pre_raw.split("."))
        for part in parts:
            if re.match(r"^0\d+$", part):
                return None
        pre = parts
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), pre


def normalize_version(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not parse_semver(text):
        return None
    return text[1:] if text.lower().startswith("v") else text


def compare_versions(a: str | None, b: str | None) -> int | None:
    pa = parse_semver(a)
    pb = parse_semver(b)
    if pa is None or pb is None:
        return None
    for i in range(3):
        if pa[i] != pb[i]:
            return 1 if pa[i] > pb[i] else -1
    pre_a, pre_b = pa[3], pb[3]
    if not pre_a and not pre_b:
        return 0
    if not pre_a:
        return 1
    if not pre_b:
        return -1
    for i in range(max(len(pre_a), len(pre_b))):
        if i >= len(pre_a):
            return -1
        if i >= len(pre_b):
            return 1
        la, rb = pre_a[i], pre_b[i]
        if la == rb:
            continue
        a_num, b_num = la.isdigit(), rb.isdigit()
        if a_num and b_num:
            ai, bi = int(la), int(rb)
            if ai != bi:
                return 1 if ai > bi else -1
        elif a_num != b_num:
            return -1 if a_num else 1
        else:
            return 1 if la > rb else -1
    return 0


def parse_github_repo(url: str | None) -> tuple[str, str] | None:
    if not isinstance(url, str) or not url.strip():
        return None
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return None
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        return None
    if parsed.port or parsed.username or parsed.password or parsed.query or parsed.fragment:
        return None
    m = re.match(r"^/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", parsed.path)
    if not m:
        return None
    return m.group(1), m.group(2)


def read_plugin_manifest(plugin_root: Path) -> dict[str, Any]:
    manifest_path = plugin_root / "plugin.json"
    if not manifest_path.is_file():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def get_current_version(plugin_root: Path) -> str:
    manifest = read_plugin_manifest(plugin_root)
    ver = normalize_version(manifest.get("version"))
    return ver or "0.0.0"


def get_repo_slug(plugin_root: Path) -> tuple[str, str]:
    override = os.environ.get("AGY_PI_FLOW_REPO_URL")
    if override:
        parsed = parse_github_repo(override)
        if parsed:
            return parsed
    manifest = read_plugin_manifest(plugin_root)
    parsed = parse_github_repo(manifest.get("repository"))
    if parsed:
        return parsed
    return parse_github_repo(DEFAULT_REPO_URL) or ("lvyuanx", "agy-pi-flow")


def is_allowed_download_url(url: str | None, *, allow_localhost: bool = False) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return False
    if allow_localhost and parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
        return True
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_DOWNLOAD_HOSTS


def _http_get_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = HTTP_TIMEOUT_SEC,
    max_bytes: int = MAX_DOWNLOAD_BYTES,
    allow_localhost: bool = False,
) -> tuple[int, bytes, dict[str, str]]:
    if not is_allowed_download_url(url, allow_localhost=allow_localhost):
        raise ValueError(f"Disallowed update URL host: {url}")

    req = urllib.request.Request(url, headers=headers or {}, method="GET")

    class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req_obj, fp, code, msg, hdrs, newurl):
            if not is_allowed_download_url(newurl, allow_localhost=allow_localhost):
                raise urllib.error.URLError(f"Blocked redirect to untrusted host: {newurl}")
            return super().redirect_request(req_obj, fp, code, msg, hdrs, newurl)

    opener = urllib.request.build_opener(_SafeRedirectHandler())

    # Prefer IPv4 when IPv6 stalls on dual-stack macOS networks, while staying thread-safe.
    orig_getaddrinfo = socket.getaddrinfo

    def _open_once(ipv4_only: bool) -> tuple[int, bytes, dict[str, str]]:
        if ipv4_only:
            def _ipv4_getaddrinfo(host, port, family=0, type_=0, proto=0, flags=0):
                return orig_getaddrinfo(host, port, socket.AF_INET, type_, proto, flags)
            socket.getaddrinfo = _ipv4_getaddrinfo  # type: ignore[assignment]
        try:
            with opener.open(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                chunks: list[bytes] = []
                total = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"Response exceeded limit ({max_bytes} bytes)")
                    chunks.append(chunk)
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return status, b"".join(chunks), resp_headers
        finally:
            if ipv4_only:
                socket.getaddrinfo = orig_getaddrinfo  # type: ignore[assignment]

    try:
        return _open_once(ipv4_only=True)
    except Exception:
        return _open_once(ipv4_only=False)


def _parse_github_release_json(data: dict[str, Any], owner: str, repo: str) -> dict[str, Any] | None:
    tag = str(data.get("tag_name") or "").strip()
    version = normalize_version(tag)
    if not version:
        return None
    assets = data.get("assets") if isinstance(data.get("assets"), list) else []
    expected_zip = f"agy-pi-flow-v{version}.zip"
    expected_sha = f"{expected_zip}.sha256"

    download_url: str | None = None
    sha256_url: str | None = None
    zip_fallback: str | None = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not url:
            continue
        if name == expected_zip:
            download_url = url
        elif name == expected_sha:
            sha256_url = url
        elif name.endswith(".zip") and not zip_fallback:
            zip_fallback = url
        elif name.endswith(".zip.sha256") and not sha256_url:
            sha256_url = url

    if not download_url:
        download_url = zip_fallback or (
            str(data.get("zipball_url") or "")
            or f"https://github.com/{owner}/{repo}/archive/refs/tags/{tag}.zip"
        )

    return {
        "latest_version": version,
        "tag_name": tag,
        "release_url": str(data.get("html_url") or f"https://github.com/{owner}/{repo}/releases/tag/{tag}"),
        "release_notes": str(data.get("body") or "").strip()[:4000],
        "published_at": str(data.get("published_at") or ""),
        "download_url": download_url,
        "sha256_url": sha256_url,
        "source": "github_api",
    }


def _parse_releases_atom(xml_bytes: bytes, owner: str, repo: str) -> dict[str, Any] | None:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    for entry in root.findall("atom:entry", ns):
        link_el = entry.find("atom:link", ns)
        href = link_el.attrib.get("href", "") if link_el is not None else ""
        title_el = entry.find("atom:title", ns)
        updated_el = entry.find("atom:updated", ns)
        tag = ""
        m = re.search(r"/releases/tag/([^/?#]+)$", href)
        if m:
            tag = urllib.parse.unquote(m.group(1))
        elif title_el is not None and title_el.text:
            tag = title_el.text.strip().split()[0]
        version = normalize_version(tag)
        if not version:
            continue
        asset_name = f"agy-pi-flow-v{version}.zip"
        return {
            "latest_version": version,
            "tag_name": tag,
            "release_url": href or f"https://github.com/{owner}/{repo}/releases/tag/{tag}",
            "release_notes": "",
            "published_at": (updated_el.text or "").strip() if updated_el is not None else "",
            "download_url": f"https://github.com/{owner}/{repo}/releases/download/{tag}/{asset_name}",
            "sha256_url": f"https://github.com/{owner}/{repo}/releases/download/{tag}/{asset_name}.sha256",
            "source": "releases_atom",
        }
    return None


def _read_update_cache() -> dict[str, Any] | None:
    path = _update_cache_path()
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _is_git_checkout(plugin_root: Path) -> bool:
    return (plugin_root / ".git").exists()


def check_for_updates(
    plugin_root: Path,
    *,
    force: bool = False,
    fetcher: Any | None = None,
    running_version: str | None = None,
    client_version: str | None = None,
    mcp_restart_required: bool = False,
) -> dict[str, Any]:
    disk_version = get_current_version(plugin_root)
    current_version = normalize_version(running_version) or disk_version
    client_ver = normalize_version(client_version)
    owner, repo = get_repo_slug(plugin_root)
    repo_url = f"https://github.com/{owner}/{repo}"
    cache = _read_update_cache() or {}
    settings = get_update_settings()
    auto_update = bool(settings.get("auto_update", True))
    now = time.time()

    disk_ahead = (compare_versions(disk_version, current_version) or 0) > 0
    restart_required = bool(mcp_restart_required) or disk_ahead
    panel_reload_required = bool(
        not restart_required
        and client_ver
        and (compare_versions(current_version, client_ver) or 0) > 0
    )
    installed_ver = disk_version if (restart_required or panel_reload_required) else None

    if not force and cache.get("repo") == f"{owner}/{repo}":
        cached_at = float(cache.get("checked_epoch") or 0)
        if cached_at > 0 and (now - cached_at) < CACHE_TTL_SEC and cache.get("latest_version"):
            latest_ver = str(cache["latest_version"])
            cmp_val = compare_versions(latest_ver, disk_version)
            has_update = bool(cmp_val is not None and cmp_val > 0 and not restart_required)
            return {
                "ok": True,
                "cached": True,
                "current_version": current_version,
                "disk_version": disk_version,
                "latest_version": latest_ver,
                "has_update": has_update,
                "auto_update": auto_update,
                "restart_required": restart_required,
                "panel_reload_required": panel_reload_required,
                "installed_version": installed_ver,
                "is_git_checkout": _is_git_checkout(plugin_root),
                "repo_url": repo_url,
                "release_url": cache.get("release_url") or f"{repo_url}/releases",
                "release_notes": cache.get("release_notes") or "",
                "published_at": cache.get("published_at") or "",
                "download_url": cache.get("download_url") or "",
                "sha256_url": cache.get("sha256_url"),
                "checked_at": cache.get("checked_at") or _utc_now_iso(),
                "source": cache.get("source") or "cache",
            }

    fetch_fn = fetcher or _http_get_bytes
    allow_local = bool(os.environ.get("AGY_PI_FLOW_ALLOW_LOCALHOST_UPDATE"))
    base_api = os.environ.get("AGY_PI_FLOW_RELEASE_API_URL") or f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    atom_url = os.environ.get("AGY_PI_FLOW_RELEASE_ATOM_URL") or f"https://github.com/{owner}/{repo}/releases.atom"

    headers = {
        "User-Agent": f"agy-pi-flow/{current_version}",
        "Accept": "application/vnd.github+json",
    }

    release_info: dict[str, Any] | None = None
    last_error: str | None = None

    try:
        status, body, _hdrs = fetch_fn(base_api, headers=headers, timeout=HTTP_TIMEOUT_SEC, allow_localhost=allow_local)
        if status == 200:
            parsed = json.loads(body.decode("utf-8", errors="replace"))
            if isinstance(parsed, dict):
                release_info = _parse_github_release_json(parsed, owner, repo)
        elif status == 404:
            # Repository has no published GitHub Releases yet.
            checked_at = _utc_now_iso()
            out = {
                "ok": True,
                "cached": False,
                "no_releases": True,
                "current_version": current_version,
                "disk_version": disk_version,
                "latest_version": disk_version,
                "has_update": False,
                "auto_update": auto_update,
                "restart_required": restart_required,
                "panel_reload_required": panel_reload_required,
                "installed_version": installed_ver,
                "is_git_checkout": _is_git_checkout(plugin_root),
                "repo_url": repo_url,
                "release_url": f"{repo_url}/releases",
                "release_notes": "",
                "published_at": "",
                "download_url": "",
                "sha256_url": None,
                "checked_at": checked_at,
                "source": "github_api",
            }
            return out
        else:
            last_error = f"GitHub API returned HTTP {status}"
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {
                "ok": True,
                "cached": False,
                "no_releases": True,
                "current_version": current_version,
                "disk_version": disk_version,
                "latest_version": disk_version,
                "has_update": False,
                "auto_update": auto_update,
                "restart_required": restart_required,
                "panel_reload_required": panel_reload_required,
                "installed_version": installed_ver,
                "is_git_checkout": _is_git_checkout(plugin_root),
                "repo_url": repo_url,
                "release_url": f"{repo_url}/releases",
                "release_notes": "",
                "published_at": "",
                "download_url": "",
                "sha256_url": None,
                "checked_at": _utc_now_iso(),
                "source": "github_api",
            }
        last_error = f"GitHub API HTTP {exc.code}"
    except Exception as exc:
        last_error = str(exc)

    if release_info is None:
        try:
            atom_headers = {"User-Agent": f"agy-pi-flow/{current_version}", "Accept": "application/atom+xml"}
            status, body, _hdrs = fetch_fn(atom_url, headers=atom_headers, timeout=HTTP_TIMEOUT_SEC, allow_localhost=allow_local)
            if status == 200:
                release_info = _parse_releases_atom(body, owner, repo)
        except Exception as exc:
            last_error = last_error or str(exc)

    if release_info is None:
        return {
            "ok": False,
            "error": last_error or "无法检查 GitHub Release 更新",
            "current_version": current_version,
            "disk_version": disk_version,
            "latest_version": None,
            "has_update": False,
            "auto_update": auto_update,
            "restart_required": restart_required,
            "panel_reload_required": panel_reload_required,
            "installed_version": installed_ver,
            "is_git_checkout": _is_git_checkout(plugin_root),
            "repo_url": repo_url,
            "release_url": f"{repo_url}/releases",
            "checked_at": _utc_now_iso(),
        }

    latest_ver = release_info["latest_version"]
    cmp_val = compare_versions(latest_ver, disk_version)
    has_update = bool(cmp_val is not None and cmp_val > 0 and not restart_required)
    checked_at = _utc_now_iso()

    cache_payload = {
        "repo": f"{owner}/{repo}",
        "checked_epoch": now,
        "checked_at": checked_at,
        "latest_version": latest_ver,
        "tag_name": release_info.get("tag_name"),
        "release_url": release_info["release_url"],
        "release_notes": release_info["release_notes"],
        "published_at": release_info["published_at"],
        "download_url": release_info["download_url"],
        "sha256_url": release_info.get("sha256_url"),
        "source": release_info["source"],
        "installed_version": installed_ver,
    }
    try:
        _atomic_write_json(_update_cache_path(), cache_payload)
    except Exception:
        pass

    return {
        "ok": True,
        "cached": False,
        "current_version": current_version,
        "disk_version": disk_version,
        "latest_version": latest_ver,
        "has_update": has_update,
        "auto_update": auto_update,
        "restart_required": restart_required,
        "panel_reload_required": panel_reload_required,
        "installed_version": installed_ver,
        "is_git_checkout": _is_git_checkout(plugin_root),
        "repo_url": repo_url,
        "release_url": release_info["release_url"],
        "release_notes": release_info["release_notes"],
        "published_at": release_info["published_at"],
        "download_url": release_info["download_url"],
        "sha256_url": release_info.get("sha256_url"),
        "checked_at": checked_at,
        "source": release_info["source"],
    }


def parse_sha256_file(text: str) -> str | None:
    for line in text.splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})(?:\s+.*)?$", line)
        if m:
            return m.group(1).lower()
    return None


def _safe_extract_release_zip(zip_path: Path, dest_dir: Path) -> Path:
    dest_resolved = dest_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = zf.infolist()
        if not infos:
            raise ValueError("更新包为空")
        for info in infos:
            # Reject symlinks inside zip (Unix mode 0120000)
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise ValueError(f"更新包包含非法符号链接: {info.filename}")
            rel = Path(info.filename)
            if rel.is_absolute() or ".." in rel.parts:
                raise ValueError(f"更新包包含非法路径: {info.filename}")
            target = (dest_resolved / rel).resolve()
            if dest_resolved != target and dest_resolved not in target.parents:
                raise ValueError(f"更新包路径越界: {info.filename}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

    # Locate root containing plugin.json (handles both top-level and single wrapper folder)
    if (dest_resolved / "plugin.json").is_file():
        return dest_resolved
    subdirs = [p for p in dest_resolved.iterdir() if p.is_dir() and not p.name.startswith("__MACOSX")]
    if len(subdirs) == 1 and (subdirs[0] / "plugin.json").is_file():
        return subdirs[0]
    raise ValueError("更新包中未找到有效的 plugin.json")


def _refresh_bin_symlink(plugin_root: Path) -> bool:
    bin_dir = Path(os.environ.get("PI_EXEC_BIN_DIR") or (Path.home() / ".local" / "bin")).expanduser()
    link = bin_dir / "pi-exec"
    target = plugin_root / "skills" / "pi-exec" / "scripts" / "pi_exec.py"
    if not target.is_file():
        return False
    try:
        if link.is_symlink():
            cur = Path(os.readlink(link))
            if cur.resolve() == target.resolve() or plugin_root.resolve() in cur.resolve().parents:
                link.unlink()
                link.symlink_to(target)
                return True
    except Exception:
        pass
    return False


def apply_update(
    plugin_root: Path,
    *,
    target_version: str | None = None,
    fetcher: Any | None = None,
    running_version: str | None = None,
) -> dict[str, Any]:
    plugin_root = plugin_root.resolve()
    initial_version = normalize_version(running_version) or get_current_version(plugin_root)

    if _is_git_checkout(plugin_root) and not os.environ.get("AGY_PI_FLOW_ALLOW_DEV_UPDATE"):
        return {
            "ok": False,
            "error": "当前运行在 Git 开发仓库中，请使用 `git pull && ./install.sh` 更新，避免覆盖本地开发代码。",
            "current_version": initial_version,
            "is_git_checkout": True,
        }

    with _update_lock():
        return _apply_update_locked(
            plugin_root,
            target_version=target_version,
            fetcher=fetcher,
            running_version=running_version,
        )


def _apply_update_locked(
    plugin_root: Path,
    *,
    target_version: str | None = None,
    fetcher: Any | None = None,
    running_version: str | None = None,
) -> dict[str, Any]:
    disk_version = get_current_version(plugin_root)
    current_version = normalize_version(running_version) or disk_version

    info = check_for_updates(plugin_root, force=True, fetcher=fetcher, running_version=current_version)
    if not info.get("ok"):
        return {
            "ok": False,
            "error": info.get("error") or "检查更新失败",
            "current_version": current_version,
        }

    latest_version = str(info.get("latest_version") or "")
    if target_version:
        norm_target = normalize_version(target_version)
        if not norm_target:
            return {"ok": False, "error": f"无效目标版本号: {target_version}", "current_version": current_version}
        if latest_version and norm_target != latest_version:
            return {
                "ok": False,
                "error": f"目标版本 v{norm_target} 与最新 Release v{latest_version} 不一致，请先刷新检查更新。",
                "current_version": current_version,
                "latest_version": latest_version,
            }

    cmp_val = compare_versions(latest_version, disk_version)
    if cmp_val is None or cmp_val <= 0:
        return {
            "ok": True,
            "already_latest": True,
            "current_version": current_version,
            "disk_version": disk_version,
            "installed_version": disk_version,
            "latest_version": latest_version or disk_version,
            "restart_required": bool(info.get("restart_required")),
            "panel_reload_required": bool(info.get("panel_reload_required")),
            "hot_reloaded": False,
            "release_url": info.get("release_url") or "",
            "message": f"当前已是最新版本 v{disk_version}",
        }

    download_url = str(info.get("download_url") or "")
    sha256_url = info.get("sha256_url")
    allow_local = bool(os.environ.get("AGY_PI_FLOW_ALLOW_LOCALHOST_UPDATE"))
    if not is_allowed_download_url(download_url, allow_localhost=allow_local):
        return {
            "ok": False,
            "error": f"不安全的下载地址，已拒绝: {download_url}",
            "current_version": current_version,
            "latest_version": latest_version,
        }

    fetch_fn = fetcher or _http_get_bytes
    dl_headers = {"User-Agent": f"agy-pi-flow/{current_version}"}

    try:
        status, zip_bytes, _hdrs = fetch_fn(
            download_url,
            headers=dl_headers,
            timeout=DOWNLOAD_TIMEOUT_SEC,
            max_bytes=MAX_DOWNLOAD_BYTES,
            allow_localhost=allow_local,
        )
        if status != 200 or not zip_bytes:
            return {
                "ok": False,
                "error": f"下载更新包失败（HTTP {status}）",
                "current_version": current_version,
                "latest_version": latest_version,
            }
    except Exception as exc:
        return {
            "ok": False,
            "error": f"下载更新包失败: {exc}",
            "current_version": current_version,
            "latest_version": latest_version,
        }

    actual_sha = hashlib.sha256(zip_bytes).hexdigest().lower()
    sha_verified = False
    if sha256_url and is_allowed_download_url(str(sha256_url), allow_localhost=allow_local):
        try:
            s_status, s_bytes, _ = fetch_fn(
                str(sha256_url),
                headers=dl_headers,
                timeout=HTTP_TIMEOUT_SEC,
                max_bytes=MAX_SHA256_BYTES,
                allow_localhost=allow_local,
            )
            if s_status == 200:
                expected_sha = parse_sha256_file(s_bytes.decode("utf-8", errors="replace"))
                if not expected_sha:
                    return {
                        "ok": False,
                        "error": "SHA256 校验文件格式无效，已中止更新。",
                        "current_version": current_version,
                        "latest_version": latest_version,
                    }
                if actual_sha != expected_sha:
                    return {
                        "ok": False,
                        "error": f"SHA256 校验失败（期望 {expected_sha[:12]}…，实际 {actual_sha[:12]}…），已中止更新。",
                        "current_version": current_version,
                        "latest_version": latest_version,
                    }
                sha_verified = True
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                return {
                    "ok": False,
                    "error": f"下载 SHA256 校验文件失败（HTTP {exc.code}）",
                    "current_version": current_version,
                    "latest_version": latest_version,
                }
        except Exception as exc:
            return {
                "ok": False,
                "error": f"SHA256 校验失败: {exc}",
                "current_version": current_version,
                "latest_version": latest_version,
            }

    before_ui_sha = _file_sha256(plugin_root / "ui" / "dist" / "board.html")
    before_mcp_sha = _file_sha256(plugin_root / "mcp_config.json")
    before_server_sha = _file_sha256(plugin_root / "server.py")

    staging_root = Path(tempfile.mkdtemp(prefix=".agy-pi-flow-stage-", dir=str(plugin_root.parent)))
    backup_root = Path(tempfile.mkdtemp(prefix=".agy-pi-flow-backup-", dir=str(plugin_root.parent)))
    backed_up: list[str] = []
    copied_new: list[str] = []
    try:
        zip_path = staging_root / "release.zip"
        zip_path.write_bytes(zip_bytes)
        extract_dir = staging_root / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)
        src_root = _safe_extract_release_zip(zip_path, extract_dir)

        for req_rel in REQUIRED_UPDATE_FILES:
            if not (src_root / req_rel).is_file():
                raise ValueError(f"更新包缺少必需文件: {req_rel}")

        pkg_ver = get_current_version(src_root)
        if compare_versions(pkg_ver, latest_version) != 0:
            raise ValueError(f"更新包版本不匹配: manifest=v{pkg_ver}, release=v{latest_version}")

        # Backup existing managed files before replacing
        for rel in MANAGED_PLUGIN_FILES:
            dst = plugin_root / rel
            if dst.is_file():
                bak = backup_root / rel
                bak.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dst, bak)
                backed_up.append(rel)

        # Install staged files into plugin_root
        updated_files: list[str] = []
        for rel in MANAGED_PLUGIN_FILES:
            src = src_root / rel
            if not src.is_file():
                continue
            dst = plugin_root / rel
            existed = dst.is_file()
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst = dst.with_name(dst.name + ".updating")
            shutil.copy2(src, tmp_dst)
            tmp_dst.replace(dst)
            if not existed:
                copied_new.append(rel)
            updated_files.append(rel)

        for exec_rel in EXECUTABLE_PLUGIN_FILES:
            p = plugin_root / exec_rel
            if p.is_file():
                try:
                    os.chmod(p, 0o755)
                except OSError:
                    pass

        _refresh_bin_symlink(plugin_root)

        after_ui_sha = _file_sha256(plugin_root / "ui" / "dist" / "board.html")
        after_mcp_sha = _file_sha256(plugin_root / "mcp_config.json")
        after_server_sha = _file_sha256(plugin_root / "server.py")
        ui_changed = after_ui_sha != before_ui_sha
        mcp_config_changed = after_mcp_sha != before_mcp_sha
        server_entrypoint_changed = after_server_sha != before_server_sha

        # Persist update metadata in cache
        cache = _read_update_cache() or {}
        cache["installed_version"] = latest_version
        cache["latest_version"] = latest_version
        cache["updated_at"] = _utc_now_iso()
        try:
            _atomic_write_json(_update_cache_path(), cache)
        except Exception:
            pass

        return {
            "ok": True,
            "previous_version": current_version,
            "installed_version": latest_version,
            "sha256": actual_sha,
            "sha256_verified": sha_verified,
            "files_updated": len(updated_files),
            "updated_files": updated_files,
            "ui_changed": ui_changed,
            "mcp_config_changed": mcp_config_changed,
            "server_entrypoint_changed": server_entrypoint_changed,
            "restart_required": True,
            "panel_reload_required": ui_changed,
            "hot_reloaded": False,
            "reload_scope": "mcp_server",
            "release_url": info.get("release_url") or "",
            "message": f"已更新至 v{latest_version}，请重载插件或重启 Antigravity 生效。",
        }
    except Exception as exc:
        rolled_back = False
        try:
            for rel in copied_new:
                p = plugin_root / rel
                if p.is_file():
                    p.unlink()
            for rel in backed_up:
                bak = backup_root / rel
                dst = plugin_root / rel
                if bak.is_file():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bak, dst)
            rolled_back = True
        except Exception:
            rolled_back = False
        return {
            "ok": False,
            "error": f"安装更新失败: {exc}",
            "rolled_back": rolled_back,
            "current_version": current_version,
            "latest_version": latest_version,
        }
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)
        shutil.rmtree(backup_root, ignore_errors=True)
