import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import updater
from scripts import build_release


# Frozen from git tag v1.8.0:updater.py, not the current release manifest.
V180_MANAGED_PLUGIN_FILES = (
    'plugin.json', 'assets/logo.svg', 'mcp_config.json', 'server.py', 'board_core.py', 'updater.py',
    'README.md', 'LICENSE', 'install.sh', 'skills/pi-exec/SKILL.md', 'skills/pi-exec/scripts/pi_exec.py',
    'skills/pi-exec/references/brief-template.md', 'ui/package.json', 'ui/package-lock.json',
    'ui/build.mjs', 'ui/src/main.ts', 'ui/src/template.html', 'ui/dist/board.html',
)


def make_fake_plugin(dest: Path, version: str, marker: str = "old") -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for rel in updater.MANAGED_PLUGIN_FILES:
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if rel == "plugin.json":
            p.write_text(
                json.dumps(
                    {
                        "name": "agy-pi-flow",
                        "displayName": "Agy Pi Flow",
                        "version": version,
                        "repository": "https://github.com/lvyuanx/agy-pi-flow",
                    }
                ),
                encoding="utf-8",
            )
        else:
            p.write_text(f"{rel}:{version}:{marker}\n", encoding="utf-8")
    return dest


def make_release_zip(version: str, *, marker: str = "new", extra_entries: dict[str, bytes] | None = None, symlink_entry: str | None = None, missing_file: str | None = None) -> tuple[bytes, str]:
    with tempfile.TemporaryDirectory() as td:
        zpath = Path(td) / f"agy-pi-flow-v{version}.zip"
        prefix = f"agy-pi-flow-v{version}"
        with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in updater.MANAGED_PLUGIN_FILES:
                if rel == missing_file:
                    continue
                if rel == "plugin.json":
                    data = json.dumps({"name": "agy-pi-flow", "version": version}).encode("utf-8")
                else:
                    data = f"{rel}:{version}:{marker}\n".encode("utf-8")
                zf.writestr(f"{prefix}/{rel}", data)
            for name, data in (extra_entries or {}).items():
                zf.writestr(name, data)
            if symlink_entry:
                zi = zipfile.ZipInfo(symlink_entry)
                zi.external_attr = (0o120777) << 16
                zf.writestr(zi, b"/etc/passwd")
        raw = zpath.read_bytes()
        return raw, hashlib.sha256(raw).hexdigest()


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache_home = self.base / "cache"
        self.bin_dir = self.base / "bin"
        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "XDG_CACHE_HOME": str(self.cache_home),
                "PI_EXEC_BIN_DIR": str(self.bin_dir),
            },
            clear=False,
        )
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()
        self.tmp.cleanup()

    def test_semver_comparison(self):
        self.assertEqual(updater.compare_versions("v1.3.0", "1.3.0"), 0)
        self.assertEqual(updater.compare_versions("1.3.1", "1.3.0"), 1)
        self.assertEqual(updater.compare_versions("1.10.0", "1.2.9"), 1)
        self.assertEqual(updater.compare_versions("1.3.0-beta.2", "1.3.0-beta.1"), 1)
        self.assertEqual(updater.compare_versions("1.3.0", "1.3.0-beta.9"), 1)
        self.assertIsNone(updater.compare_versions("invalid", "1.3.0"))

    def test_download_url_allowlist(self):
        self.assertTrue(updater.is_allowed_download_url("https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip"))
        self.assertTrue(updater.is_allowed_download_url("https://objects.githubusercontent.com/github-production-release-asset/foo.zip"))
        self.assertFalse(updater.is_allowed_download_url("http://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/a.zip"))
        self.assertFalse(updater.is_allowed_download_url("https://evil.example.com/a.zip"))
        self.assertFalse(updater.is_allowed_download_url("javascript:alert(1)"))

    def test_check_for_updates_api_cache_and_atom_fallback(self):
        plugin = make_fake_plugin(self.base / "plugin", "1.3.0")
        calls: list[str] = []

        def api_fetcher(url, **_kwargs):
            calls.append(url)
            body = json.dumps(
                {
                    "tag_name": "v1.4.0",
                    "html_url": "https://github.com/lvyuanx/agy-pi-flow/releases/tag/v1.4.0",
                    "body": "Release notes",
                    "published_at": "2026-12-30T10:00:00Z",
                    "assets": [
                        {"name": "agy-pi-flow-v1.4.0.zip", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.4.0/agy-pi-flow-v1.4.0.zip"},
                        {"name": "agy-pi-flow-v1.4.0.zip.sha256", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.4.0/agy-pi-flow-v1.4.0.zip.sha256"},
                    ],
                }
            ).encode("utf-8")
            return 200, body, {}

        r1 = updater.check_for_updates(plugin, force=False, fetcher=api_fetcher)
        self.assertTrue(r1["ok"] and r1["has_update"] and not r1["cached"])
        self.assertEqual(r1["latest_version"], "1.4.0")
        self.assertEqual(len(calls), 1)

        # Second call within TTL hits cache without network
        r2 = updater.check_for_updates(plugin, force=False, fetcher=api_fetcher)
        self.assertTrue(r2["cached"] and r2["has_update"])
        self.assertEqual(len(calls), 1)

        # Rate-limited API (403) falls back cleanly to releases.atom
        atom_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>v1.5.0</title>
            <link rel="alternate" href="https://github.com/lvyuanx/agy-pi-flow/releases/tag/v1.5.0"/>
            <updated>2026-12-30T12:00:00Z</updated>
          </entry>
        </feed>"""

        def atom_fallback_fetcher(url, **_kwargs):
            if "api.github.com" in url:
                return 403, b"rate limited", {}
            return 200, atom_xml, {}

        r3 = updater.check_for_updates(plugin, force=True, fetcher=atom_fallback_fetcher)
        self.assertTrue(r3["ok"] and r3["has_update"])
        self.assertEqual(r3["latest_version"], "1.5.0")
        self.assertEqual(r3["source"], "releases_atom")

    def test_apply_update_verifies_sha256_installs_and_refreshes_symlink(self):
        plugin = make_fake_plugin(self.base / "plugin", "1.3.0", marker="v130")
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        link = self.bin_dir / "pi-exec"
        link.symlink_to(plugin / "skills/pi-exec/scripts/pi_exec.py")

        zip_bytes, sha = make_release_zip("1.3.1", marker="v131")

        def mock_fetcher(url, **_kwargs):
            if "api.github.com" in url:
                return 200, json.dumps(
                    {
                        "tag_name": "v1.3.1",
                        "html_url": "https://github.com/lvyuanx/agy-pi-flow/releases/tag/v1.3.1",
                        "assets": [
                            {"name": "agy-pi-flow-v1.3.1.zip", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip"},
                            {"name": "agy-pi-flow-v1.3.1.zip.sha256", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip.sha256"},
                        ],
                    }
                ).encode("utf-8"), {}
            if url.endswith(".sha256"):
                return 200, f"{sha}  agy-pi-flow-v1.3.1.zip\n".encode("utf-8"), {}
            return 200, zip_bytes, {}

        res = updater.apply_update(plugin, target_version="1.3.1", fetcher=mock_fetcher)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["sha256_verified"])
        self.assertTrue(res["restart_required"])
        self.assertEqual(updater.get_current_version(plugin), "1.3.1")
        self.assertIn("v131", (plugin / "server.py").read_text(encoding="utf-8"))
        self.assertTrue(os.access(plugin / "skills/pi-exec/scripts/pi_exec.py", os.X_OK))
        script = 'skills/pi-exec/scripts/pi_exec.py'
        self.assertIn(script, updater.REQUIRED_UPDATE_FILES)
        self.assertIn('v131', (plugin / script).read_text(encoding='utf-8'))
        self.assertEqual(link.resolve(), (plugin / "skills/pi-exec/scripts/pi_exec.py").resolve())

    def test_v180_manifest_upgrades_current_release_without_new_files(self):
        plugin = self.base / 'legacy-install'
        script = 'skills/pi-exec/scripts/pi_exec.py'
        for rel in V180_MANAGED_PLUGIN_FILES:
            path = plugin / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('old v1.8.0 installation')
        package = build_release.build_release(self.base / 'release')
        self.assertEqual(package['version'], updater.get_current_version(ROOT))
        archive = Path(package['archive'])
        # Replay the old updater's managed-file copy against the actual built ZIP.
        with zipfile.ZipFile(archive) as release:
            for rel in V180_MANAGED_PLUGIN_FILES:
                (plugin / rel).write_bytes(release.read(f'{archive.stem}/{rel}'))
        self.assertFalse((plugin / script).with_name('agents_core.py').exists())
        agent_dir = self.base / 'pi-agent'
        agent_dir.mkdir()
        (agent_dir / 'models.json').write_text(json.dumps({'providers': {'demo': {
            'baseUrl': 'https://example.invalid', 'api': 'openai-completions',
            'models': [{'id': 'demo-model', 'reasoning': True}],
        }}}))
        repo = self.base / 'repo'
        sessions = repo / '.ai' / 'sessions'
        sessions.mkdir(parents=True)
        (sessions / 'upgrade.json').write_text(json.dumps(dict(slug='upgrade', conversation_id='upgrade-chat',
                                                              rounds=[dict(round=1, status='ok')])))
        env = dict(os.environ, AGY_PI_FLOW_CONFIG=str(self.base / 'config.json'),
                   PI_CODING_AGENT_DIR=str(agent_dir), XDG_CACHE_HOME=str(self.cache_home), PATH='')
        for key in ('PYTHONPATH', 'PI_EXEC_DEFAULT_MODEL', 'PI_EXEC_DEFAULT_EFFORT'):
            env.pop(key, None)

        def run(*args):
            proc = subprocess.run([sys.executable, *args], cwd=plugin, env=env,
                                  check=True, capture_output=True, text=True, timeout=15)
            return json.loads(proc.stdout)

        listed = run(script, 'agents', 'list', '--json')
        self.assertEqual([a['id'] for a in listed['agents']], ['planner', 'worker', 'reviewer'])
        code = '''
import board_core, json, sys
args = dict(repo=sys.argv[1], slug='upgrade', conversation_id='upgrade-chat', auto_follow_latest=False)
poll = board_core.tool_poll_pi_progress(args)['structuredContent']
config = board_core.tool_get_pi_config({'repo': sys.argv[1]})['structuredContent']
print(json.dumps([poll, config]))
'''
        poll, config = run('-c', code, str(repo))
        self.assertTrue(poll['has_data'])
        self.assertEqual(poll['state']['status'], 'ok')
        self.assertEqual(poll['exec_config']['agents_summary']['enabled'], 3)
        self.assertTrue(config['ok'])
        self.assertEqual([a['id'] for a in config['agents']], ['planner', 'worker', 'reviewer'])
        self.assertTrue(config['agents'][0]['resolved']['available'])

    def test_apply_update_rejects_bad_sha256_zip_slip_symlink_and_git_checkout(self):
        plugin = make_fake_plugin(self.base / "plugin_sec", "1.3.0", marker="orig")
        zip_bytes, _sha = make_release_zip("1.3.1", marker="tampered")

        def bad_sha_fetcher(url, **_kwargs):
            if "api.github.com" in url:
                return 200, json.dumps(
                    {
                        "tag_name": "v1.3.1",
                        "assets": [
                            {"name": "agy-pi-flow-v1.3.1.zip", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip"},
                            {"name": "agy-pi-flow-v1.3.1.zip.sha256", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip.sha256"},
                        ],
                    }
                ).encode("utf-8"), {}
            if url.endswith(".sha256"):
                return 200, ("0" * 64 + "  agy-pi-flow-v1.3.1.zip\n").encode("utf-8"), {}
            return 200, zip_bytes, {}

        r_sha = updater.apply_update(plugin, fetcher=bad_sha_fetcher)
        self.assertFalse(r_sha["ok"])
        self.assertIn("SHA256", r_sha["error"])
        self.assertIn("orig", (plugin / "server.py").read_text(encoding="utf-8"))

        # Zip Slip rejected
        slip_bytes, slip_sha = make_release_zip("1.3.1", extra_entries={"../escape.txt": b"boom"})

        def slip_fetcher(url, **_kwargs):
            if "api.github.com" in url:
                return 200, json.dumps(
                    {
                        "tag_name": "v1.3.1",
                        "assets": [
                            {"name": "agy-pi-flow-v1.3.1.zip", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip"},
                            {"name": "agy-pi-flow-v1.3.1.zip.sha256", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip.sha256"},
                        ],
                    }
                ).encode("utf-8"), {}
            if url.endswith(".sha256"):
                return 200, f"{slip_sha}  agy-pi-flow-v1.3.1.zip\n".encode("utf-8"), {}
            return 200, slip_bytes, {}

        r_slip = updater.apply_update(plugin, fetcher=slip_fetcher)
        self.assertFalse(r_slip["ok"])
        self.assertFalse((self.base / "escape.txt").exists())

        # Symlink inside zip rejected
        sym_bytes, sym_sha = make_release_zip("1.3.1", symlink_entry="agy-pi-flow-v1.3.1/evil_link")

        def sym_fetcher(url, **_kwargs):
            if "api.github.com" in url:
                return 200, json.dumps(
                    {
                        "tag_name": "v1.3.1",
                        "assets": [
                            {"name": "agy-pi-flow-v1.3.1.zip", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip"},
                            {"name": "agy-pi-flow-v1.3.1.zip.sha256", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip.sha256"},
                        ],
                    }
                ).encode("utf-8"), {}
            if url.endswith(".sha256"):
                return 200, f"{sym_sha}  agy-pi-flow-v1.3.1.zip\n".encode("utf-8"), {}
            return 200, sym_bytes, {}

        r_sym = updater.apply_update(plugin, fetcher=sym_fetcher)
        self.assertFalse(r_sym["ok"])
        self.assertIn("符号链接", r_sym["error"])

        # Missing required file rejected cleanly without modifying existing install
        miss_bytes, miss_sha = make_release_zip("1.3.1", missing_file="ui/dist/board.html")

        def miss_fetcher(url, **_kwargs):
            if "api.github.com" in url:
                return 200, json.dumps(
                    {
                        "tag_name": "v1.3.1",
                        "assets": [
                            {"name": "agy-pi-flow-v1.3.1.zip", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip"},
                            {"name": "agy-pi-flow-v1.3.1.zip.sha256", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip.sha256"},
                        ],
                    }
                ).encode("utf-8"), {}
            if url.endswith(".sha256"):
                return 200, f"{miss_sha}  agy-pi-flow-v1.3.1.zip\n".encode("utf-8"), {}
            return 200, miss_bytes, {}

        r_miss = updater.apply_update(plugin, fetcher=miss_fetcher)
        self.assertFalse(r_miss["ok"])
        self.assertIn("board.html", r_miss["error"])
        self.assertIn("orig", (plugin / "server.py").read_text(encoding="utf-8"))

        # Git checkout guard blocks accidental overwrite
        (plugin / ".git").mkdir()
        r_git = updater.apply_update(plugin, fetcher=bad_sha_fetcher)
        self.assertFalse(r_git["ok"])
        self.assertTrue(r_git.get("is_git_checkout"))

    def test_build_release_creates_valid_archive_and_checksum(self):
        out = self.base / "release_dist"
        summary = build_release.build_release(out)
        self.assertTrue(summary["ok"])
        zip_path = Path(str(summary["archive"]))
        sha_path = Path(str(summary["sha256_file"]))
        self.assertTrue(zip_path.is_file() and sha_path.is_file())
        expected = updater.parse_sha256_file(sha_path.read_text(encoding="utf-8"))
        actual = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        self.assertEqual(expected, actual)
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            prefix = f"agy-pi-flow-v{summary['version']}/"
            for rel in updater.MANAGED_PLUGIN_FILES:
                self.assertIn(prefix + rel, names)

    def test_auto_update_settings_default_on_persistence_and_env_override(self):
        self.assertTrue(updater.get_update_settings()["auto_update"])
        updated = updater.set_update_settings(auto_update=False)
        self.assertFalse(updated["auto_update"])
        self.assertFalse(updater.get_update_settings()["auto_update"])
        with mock.patch.dict(os.environ, {"AGY_PI_FLOW_AUTO_UPDATE": "1"}, clear=False):
            self.assertTrue(updater.get_update_settings()["auto_update"])
        with mock.patch.dict(os.environ, {"AGY_PI_FLOW_AUTO_UPDATE": "false"}, clear=False):
            self.assertFalse(updater.get_update_settings()["auto_update"])

    def test_running_version_panel_reload_and_ui_diff_flags(self):
        plugin = make_fake_plugin(self.base / "plugin_diff", "1.3.0", marker="same")
        same_ui = (plugin / "ui/dist/board.html").read_bytes()
        same_mcp = (plugin / "mcp_config.json").read_bytes()
        same_server = (plugin / "server.py").read_bytes()

        # Build a v1.3.1 release where UI, mcp_config, and server.py are byte-identical
        with tempfile.TemporaryDirectory() as td:
            zpath = Path(td) / "agy-pi-flow-v1.3.1.zip"
            prefix = "agy-pi-flow-v1.3.1"
            with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for rel in updater.MANAGED_PLUGIN_FILES:
                    if rel == "plugin.json":
                        data = json.dumps({"name": "agy-pi-flow", "version": "1.3.1"}).encode("utf-8")
                    elif rel == "ui/dist/board.html":
                        data = same_ui
                    elif rel == "mcp_config.json":
                        data = same_mcp
                    elif rel == "server.py":
                        data = same_server
                    else:
                        data = f"{rel}:1.3.1:backend_only\n".encode("utf-8")
                    zf.writestr(f"{prefix}/{rel}", data)
            zip_bytes = zpath.read_bytes()
            sha = hashlib.sha256(zip_bytes).hexdigest()

        def fetcher(url, **_kwargs):
            if "api.github.com" in url:
                return 200, json.dumps(
                    {
                        "tag_name": "v1.3.1",
                        "assets": [
                            {"name": "agy-pi-flow-v1.3.1.zip", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip"},
                            {"name": "agy-pi-flow-v1.3.1.zip.sha256", "browser_download_url": "https://github.com/lvyuanx/agy-pi-flow/releases/download/v1.3.1/agy-pi-flow-v1.3.1.zip.sha256"},
                        ],
                    }
                ).encode("utf-8"), {}
            if url.endswith(".sha256"):
                return 200, f"{sha}  agy-pi-flow-v1.3.1.zip\n".encode("utf-8"), {}
            return 200, zip_bytes, {}

        res = updater.apply_update(plugin, target_version="1.3.1", fetcher=fetcher, running_version="1.3.0")
        self.assertTrue(res["ok"], res)
        self.assertFalse(res["ui_changed"])
        self.assertFalse(res["mcp_config_changed"])
        self.assertFalse(res["server_entrypoint_changed"])

        # Disk is 1.3.1 while running_version is still 1.3.0 -> restart_required True
        chk_lag = updater.check_for_updates(plugin, force=False, running_version="1.3.0", client_version="1.3.0")
        self.assertTrue(chk_lag["auto_update"])
        self.assertTrue(chk_lag["restart_required"])
        self.assertEqual(chk_lag["installed_version"], "1.3.1")

        # After hot-reload, running_version is 1.3.1 while open iframe is 1.3.0 -> panel_reload_required True, restart_required False
        chk_hot = updater.check_for_updates(plugin, force=False, running_version="1.3.1", client_version="1.3.0")
        self.assertFalse(chk_hot["restart_required"])
        self.assertTrue(chk_hot["panel_reload_required"])
        self.assertEqual(chk_hot["installed_version"], "1.3.1")

        # After reopening panel (client_version 1.3.1) -> clean up-to-date state
        chk_fresh = updater.check_for_updates(plugin, force=False, running_version="1.3.1", client_version="1.3.1")
        self.assertFalse(chk_fresh["restart_required"])
        self.assertFalse(chk_fresh["panel_reload_required"])
        self.assertIsNone(chk_fresh["installed_version"])


if __name__ == "__main__":
    unittest.main()
