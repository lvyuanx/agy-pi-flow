"""Runner isolation, registry locking, and conversation binding regressions."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "skills/pi-exec/scripts/pi_exec.py"
spec = importlib.util.spec_from_file_location("pi_exec", SCRIPT)
pi_exec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pi_exec)


class PiExecRoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        env = patch.dict(os.environ, {
            "XDG_CACHE_HOME": str(self.root / "cache"),
            "ANTIGRAVITY_CONVERSATION_ID": "", "PI_EXEC_CONVERSATION_ID": "",
        })
        env.start()
        self.addCleanup(env.stop)

    def read_json(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def emitter(self, slug):
        return pi_exec.ProgressEmitter(
            t0=time.monotonic(), repo=self.repo, emit_stderr=False,
            progress_log_path=self.repo / ".ai" / f"{slug}.progress.log",
            live_log_path=pi_exec._live_log_path(self.repo, slug),
            live_state_path=pi_exec._live_state_path(self.repo, slug),
            initial_state={"repo": str(self.repo), "slug": slug, "round": 1,
                           "conversation_id": f"conversation-{slug}", "pid": os.getpid(),
                           "status": "running", "command": "start", "started_at": "2026-01-01"},
        )

    def test_slug_states_and_logs_stay_isolated_with_legacy_mirrors(self):
        first, second = self.emitter("alpha"), self.emitter("beta")
        first.emit("only-alpha")
        second.emit("only-beta")
        first.finalize_state({"status": "ok"})
        alpha = self.read_json(pi_exec._live_state_path(self.repo, "alpha"))
        beta = self.read_json(pi_exec._live_state_path(self.repo, "beta"))
        self.assertEqual((alpha["slug"], alpha["status"]), ("alpha", "ok"))
        self.assertEqual((beta["slug"], beta["status"]), ("beta", "running"))
        self.assertEqual(self.read_json(pi_exec._live_state_path(self.repo)), alpha)
        self.assertNotIn("only-beta", pi_exec._live_log_path(self.repo, "alpha").read_text())
        self.assertNotIn("only-alpha", pi_exec._live_log_path(self.repo, "beta").read_text())
        self.assertIn("only-alpha", pi_exec._live_log_path(self.repo).read_text())
        runs = self.read_json(pi_exec._cache_root() / "runs.json")
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[f"{self.repo}::alpha"]["conversation_id"], "conversation-alpha")
        self.assertEqual(runs[f"{self.repo}::beta"]["status"], "running")
        self.assertEqual(self.read_json(pi_exec.get_last_run_path())["pid"], os.getpid())
        self.assertEqual(list(self.root.rglob("*.tmp")), [])

    def test_global_registry_is_published_only_at_lifecycle_events(self):
        with patch.object(pi_exec, "_update_run_registry", wraps=pi_exec._update_run_registry) as registry, \
             patch.object(pi_exec, "_write_last_run", wraps=pi_exec._write_last_run) as last:
            emitter = self.emitter("alpha")
            self.assertEqual((registry.call_count, last.call_count), (1, 1))
            paths = [pi_exec._cache_root() / "runs.json", pi_exec.get_last_run_path()]
            snapshot = [path.read_bytes() for path in paths]
            for index in range(3):
                emitter._last_speed_flush = 0
                emitter._record_stream_delta("streaming output")
                emitter.handle_event({"type": "turn_start"})
            self.assertEqual([path.read_bytes() for path in paths], snapshot)
            self.assertEqual((registry.call_count, last.call_count), (1, 1))
            self.assertEqual(self.read_json(emitter.live_state_path)["current_turn"], 3)
            self.assertIn("speed", self.read_json(emitter.live_state_path))
            emitter.handle_event({"type": "session", "id": "session-alpha"})
            self.assertEqual((registry.call_count, last.call_count), (2, 2))
            self.assertEqual(self.read_json(paths[1])["session_id"], "session-alpha")
            emitter.handle_event({"type": "session", "id": "session-alpha"})
            self.assertEqual((registry.call_count, last.call_count), (2, 2))
            emitter.finalize_state({"status": "ok", "exit_code": 0})
            self.assertEqual((registry.call_count, last.call_count), (3, 3))
            self.assertEqual(self.read_json(paths[1])["status"], "ok")
            self.assertEqual(self.read_json(paths[0])[f"{self.repo}::alpha"]["status"], "ok")

    def test_tail_slug_prefers_live_before_session_or_legacy_logs(self):
        emitter = self.emitter("alpha")
        emitter.emit("active")
        self.assertEqual(pi_exec._resolve_tail_target(self.repo, "alpha"), emitter.live_log_path)
        self.assertEqual(pi_exec._resolve_tail_target(self.repo, None), pi_exec._live_log_path(self.repo))
        emitter.live_log_path.unlink()
        fallback = self.repo / ".ai/pi_task_alpha_r1.progress.log"
        fallback.write_text("old")
        self.assertEqual(pi_exec._resolve_tail_target(self.repo, "alpha"), fallback)
        self.assertIsNone(pi_exec._resolve_tail_target(self.repo, "missing"))

    def test_atomic_json_temporary_name_contains_pid(self):
        target = self.root / "state.json"
        replaces = []
        original = Path.replace

        def track(path, destination):
            replaces.append(path.name)
            return original(path, destination)

        with patch.object(Path, "replace", track):
            pi_exec._atomic_write_json(target, {"ok": True})
        self.assertEqual(replaces, [f"state.json.{os.getpid()}.tmp"])
        self.assertEqual(self.read_json(target), {"ok": True})

    def test_registry_keeps_all_live_runs_and_latest_thirty_ended(self):
        for index in range(35):
            for status in ("ok", "running"):
                pi_exec._update_run_registry({
                    "repo": str(self.repo), "slug": f"{status}-{index}", "status": status,
                    "pid": os.getpid(), "updated_at": f"2026-01-01T00:00:{index:02d}Z",
                })
        runs = self.read_json(pi_exec._cache_root() / "runs.json")
        self.assertEqual(len(runs), 65)
        self.assertEqual(sum(row["status"] == "running" for row in runs.values()), 35)
        self.assertNotIn(f"{self.repo}::ok-0", runs)
        self.assertIn(f"{self.repo}::ok-34", runs)

    @unittest.skipIf(pi_exec.fcntl is None, "POSIX flock unavailable")
    def test_multiprocess_registry_updates_do_not_lose_other_slugs(self):
        code = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location('pi_exec', sys.argv[1])
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
for revision in range(6):
    m._update_run_registry({'repo': sys.argv[2], 'slug': sys.argv[3], 'pid': os.getpid(),
                           'status': 'running', 'round': revision + 1, 'updated_at': str(revision)})
"""
        processes = [subprocess.Popen([sys.executable, "-c", code, str(SCRIPT), str(self.repo), f"slug-{i}"],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE) for i in range(12)]
        for process in processes:
            try:
                out, err = process.communicate(timeout=20)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
            self.assertEqual(process.returncode, 0, (out, err))
        runs = self.read_json(pi_exec._cache_root() / "runs.json")
        self.assertEqual(len(runs), 12)
        self.assertTrue(all(row["round"] == 6 for row in runs.values()))
        self.assertEqual(list(pi_exec._cache_root().glob("*.tmp")), [])

    def test_registry_recovers_bad_data_and_works_without_fcntl(self):
        path = pi_exec._cache_root() / "runs.json"
        path.parent.mkdir(parents=True)
        path.write_text("{invalid")
        with patch.object(pi_exec, "fcntl", None):
            pi_exec._update_run_registry({"repo": str(self.repo), "slug": "alpha", "status": "ok"})
        self.assertIn(f"{self.repo}::alpha", self.read_json(path))
        self.assertFalse(pi_exec._pid_alive(-1))
        self.assertFalse(pi_exec._pid_alive("invalid"))

    def test_conversation_option_and_environment_precedence(self):
        for command in ("start", "resume"):
            args = pi_exec.build_parser().parse_args([
                command, "--repo", str(self.repo), "--brief-file", "brief.md", "--conversation-id", "explicit",
            ])
            self.assertEqual(args.conversation_id, "explicit")
        saved = {"conversation_id": "saved"}
        self.assertEqual(pi_exec._resolve_conversation_id(None, saved), "saved")
        with patch.dict(os.environ, {"PI_EXEC_CONVERSATION_ID": "pi"}):
            self.assertEqual(pi_exec._resolve_conversation_id(None), "pi")
            with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "agy"}):
                self.assertEqual(pi_exec._resolve_conversation_id(None), "agy")
                self.assertEqual(pi_exec._resolve_conversation_id("explicit"), "explicit")
                self.assertEqual(pi_exec._resolve_conversation_id(None, saved), "saved")

    def test_execute_round_persists_conversation_on_start_and_resume(self):
        brief = self.repo / "brief.md"
        brief.write_text("test brief")

        def run_stub(**kwargs):
            kwargs["jsonl_path"].write_text(json.dumps({"type": "message_end", "message": {
                "role": "assistant", "provider": "test", "model": "model", "thinkingLevel": "low",
                "stopReason": "stop", "content": [{"type": "text", "text": "done"}],
            }}) + "\n")
            return 0, False, None, None, ""

        state = None
        for command in ("start", "resume"):
            with patch.object(pi_exec, "run_pi_subprocess", side_effect=run_stub), \
                 patch.object(pi_exec, "snapshot_git_state", return_value=(False, {})), \
                 patch.object(pi_exec, "emit_json"):
                result = pi_exec._execute_round(
                    command=command, repo=self.repo, brief_file=brief, slug="alpha",
                    locked_provider="test", locked_model="model", locked_effort="low",
                    sandbox="workspace-write", tools_arg=None, approve=False, no_mcp=False,
                    session_dir=None, session_id_arg="session", use_continue=False,
                    timeout_sec=30, idle_timeout_sec=10, max_turns=10, max_cost=0,
                    emit_stderr_progress=False, existing_state=state,
                    conversation_id="conversation" if command == "start" else None,
                )
            self.assertEqual(result, 0)
            state = self.read_json(pi_exec._slug_session_file_path(self.repo, "alpha"))
            live = self.read_json(pi_exec._live_state_path(self.repo, "alpha"))
            registry = self.read_json(pi_exec._cache_root() / "runs.json")[f"{self.repo.resolve()}::alpha"]
            for document in (state, live, registry, self.read_json(pi_exec.get_last_run_path())):
                self.assertEqual(document["conversation_id"], "conversation")
            self.assertEqual(registry["status"], "ok")
            self.assertEqual(registry["live_state"], str(pi_exec._live_state_path(self.repo.resolve(), "alpha")))
        self.assertEqual(len(state["rounds"]), 2)
        self.assertTrue(all(row["conversation_id"] == "conversation" for row in state["rounds"]))


class PiConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.agent = self.root / "agent"
        self.agent.mkdir()
        self.config = self.root / "config.json"
        env = patch.dict(os.environ, {"AGY_PI_FLOW_CONFIG": str(self.config),
            "PI_CODING_AGENT_DIR": str(self.agent), "XDG_CACHE_HOME": str(self.root / "cache"),
            "PI_EXEC_DEFAULT_MODEL": "", "PI_EXEC_DEFAULT_EFFORT": ""})
        env.start()
        self.addCleanup(env.stop)
        self.catalog = [{"provider": "demo", "provider_name": "Demo account", "model": name,
            "full_id": "demo/" + name, "thinking": name != "plain"}
            for name in ("gpt-6-astra", "native", "global", "repo", "env", "explicit", "plain")]
        self.settings = self.agent / "settings.json"
        self.settings.write_text(json.dumps({"defaultProvider": "demo", "defaultModel": "native"}))
        self.native_before = self.settings.read_bytes()

    def save(self, scope="global", **kw):
        return pi_exec.update_plugin_config(scope=scope, action="set", catalog=self.catalog, **kw)

    def resolved(self, repo=None):
        model, effort, error, source = pi_exec.resolve_default_model_and_effort_detailed(self.catalog, repo)
        self.assertIsNone(error)
        return model["model"], effort, source

    def cli(self, *args, rc=0):
        pi_exec._write_models_cache(pi_exec.get_models_json_path(), self.catalog)
        process = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=10)
        self.assertEqual(process.returncode, rc, process.stderr + process.stdout)
        return json.loads(process.stdout)

    def test_six_precedence_levels_and_explicit_effort(self):
        self.assertEqual(self.resolved(), ("native", "low", "pi_settings"))
        self.assertTrue(self.save(model="demo/global:medium")["ok"])
        self.assertEqual(self.resolved(), ("global", "medium", "global"))
        repo = str(self.root / "repo")
        self.save("repo", repo=repo, model="demo/repo", effort="高度")
        self.assertEqual(self.resolved(repo), ("repo", "high", "repo"))
        with patch.dict(os.environ, {"PI_EXEC_DEFAULT_MODEL": "demo/env", "PI_EXEC_DEFAULT_EFFORT": "max"}):
            self.assertEqual(self.resolved(repo), ("env", "max", "env"))
            parsed, rc = pi_exec.parse_raw_args("demo/explicit:medium", self.catalog, repo)
            self.assertEqual((rc, parsed["model"], parsed["effort"]), (0, "explicit", "medium"))
        with patch.dict(os.environ, {"PI_EXEC_DEFAULT_EFFORT": "invalid"}):
            parsed, rc = pi_exec.parse_raw_args("low", self.catalog, repo)
            self.assertEqual((rc, parsed["effort"]), (0, "low"))
            entry, effort, error = pi_exec._resolve_model_args(None, None, "medium", self.catalog, repo)
            self.assertIsNone(error)
            self.assertEqual((entry["model"], effort), ("repo", "medium"))
        pi_exec.update_plugin_config(scope="all", action="reset", catalog=[])
        self.settings.unlink()
        self.assertEqual(self.resolved(), ("gpt-6-astra", "low", "catalog_fallback"))
        model, effort, error = pi_exec.resolve_default_model_and_effort([self.catalog[-1]])
        self.assertEqual((model["model"], effort, error), ("plain", "off", None))

    def test_stale_config_blocks_parse_but_explicit_model_can_override(self):
        self.save(model="demo/global")
        self.catalog = [m for m in self.catalog if m["model"] != "global"]
        result = self.cli("parse", "--raw", "", rc=2)
        self.assertTrue(result["stale_config"])
        self.assertEqual(result["config_source"], "global")
        self.assertIn("available_models", result)
        self.assertIn("valid_efforts", result)
        self.assertEqual(self.cli("parse", "--raw", "demo/explicit:low")["model"], "explicit")
        self.save("repo", repo=str(self.root), model="demo/repo")
        self.catalog = [m for m in self.catalog if m["model"] != "repo"]
        result = self.cli("parse", "--repo", str(self.root), "--raw", "low", rc=2)
        self.assertTrue(result["stale_config"])
        self.assertEqual(result["config_source"], "repo")

    def test_cli_show_set_reset_repo_and_aliases(self):
        self.assertTrue(self.cli("config", "set", "--model", "demo/global:medium")["ok"])
        repo = str(self.root / "repo")
        self.cli("config", "set", "--repo", repo, "--model", "demo/repo", "--effort", "高度")
        snap = self.cli("config", "show", "--repo", repo, "--json")
        self.assertEqual((snap["effective"]["source"], snap["effective"]["effort"]), ("repo", "high"))
        self.assertEqual(self.cli("parse", "--repo", repo, "--raw", "")["model"], "repo")
        self.assertEqual(self.cli("models", "--repo", repo)["default_source"], "repo")
        self.cli("config", "reset", "--repo", repo)
        self.assertEqual(self.cli("config", "show", "--repo", repo)["effective"]["source"], "global")
        self.cli("config", "reset", "--all")
        self.assertEqual(self.cli("config", "show")["effective"]["source"], "pi_settings")
        self.cli("config", "reset", "--all", "--repo", repo, rc=2)
        self.assertEqual(self.settings.read_bytes(), self.native_before)

    def test_corrupt_recovery_atomic_lock_and_validation(self):
        self.config.write_text("{broken")
        self.assertTrue(pi_exec.load_plugin_config()['config_corrupted'])
        self.assertTrue(pi_exec.get_effective_config_fast()['config_corrupted'])
        result = self.save(model='demo/plain')
        self.assertFalse(result['ok'])
        self.assertTrue(result['config_corrupted'])
        self.assertEqual(self.config.read_text(), '{broken')
        self.cli('config', 'reset', '--all')
        self.assertFalse(pi_exec.load_plugin_config().get('config_corrupted'))
        with patch.object(pi_exec.fcntl, "flock", wraps=pi_exec.fcntl.flock) as lock:
            self.assertTrue(self.save(model="demo/plain")["ok"])
            self.assertEqual(lock.call_count, 2)
        self.assertEqual(pi_exec.load_plugin_config()["default"]["effort"], "off")
        before = self.config.read_bytes()
        self.assertFalse(self.save(model="demo/plain", effort="high")["ok"])
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        self.assertTrue((self.root / "config.lock").exists())
        with patch.dict(os.environ, {"AGY_PI_FLOW_CONFIG": str(self.settings)}):
            self.assertFalse(self.save(model="demo/global")["ok"])
        self.assertEqual(self.settings.read_bytes(), self.native_before)

    def test_provider_metadata_and_cache_invalidation_without_auth_reads(self):
        models = self.agent / "models.json"
        models.write_text(json.dumps({"providers": {"demo": {"name": "Friendly", "apiKey": "SECRET",
            "models": [{"id": "native", "reasoning": True, "apiKey": "NESTED", "thinkingLevelMap": {"minimal": "low"}}]}}}))
        entries, metadata = pi_exec._load_models_json_metadata()
        self.assertNotIn("SECRET", json.dumps(entries))
        self.assertNotIn("apiKey", json.dumps(metadata, default=str) if not metadata else json.dumps(list(metadata.values())))
        summary = pi_exec.summarize_providers(entries)[0]
        self.assertEqual((summary["label"], summary["thinking_count"], summary["is_pi_default"]), ("Friendly", 1, True))
        for filename in ("models.json", "auth.json", "settings.json"):
            pi_exec._write_models_cache(models, entries)
            self.assertIsNotNone(pi_exec._read_models_cache(models))
            target = self.agent / filename
            target.write_text("changed file signature")
            self.assertIsNone(pi_exec._read_models_cache(models))
        original = Path.read_text
        def guarded(path, *args, **kwargs):
            self.assertNotEqual(path.name, "auth.json", "auth contents must never be read")
            return original(path, *args, **kwargs)
        with patch.object(Path, "read_text", guarded):
            pi_exec._write_models_cache(models, entries)
            self.assertIsNotNone(pi_exec._read_models_cache(models))

    def test_v1_migration_preserves_both_config_sections(self):
        selection = dict(provider='demo', model='repo', effort='max')
        v1 = dict(version=1, default=selection, repos={str(self.root): selection})
        self.config.write_text(json.dumps(v1))
        self.assertEqual(len(self.cli('config', 'show')['agents']), 3)
        self.assertEqual(json.loads(self.config.read_text()), v1)
        self.cli('agents', 'delete', 'planner')
        config = pi_exec.load_plugin_config()
        self.assertEqual(config['version'], 2)
        for key in ('default', 'repos'):
            self.assertEqual(config[key], v1[key])
        self.save(model='demo/explicit')
        self.cli('config', 'reset', '--all')
        self.assertEqual(pi_exec.load_plugin_config()['agents'], config['agents'])
        self.assertEqual(self.cli('config', 'show')['deleted_builtins'], [dict(id='planner', name='规划师')])
        self.assertTrue(self.config.with_suffix('.lock').exists())

    def test_agent_cli_lifecycle(self):
        guide = self.root / '角色 指南.md'
        guide.write_text('测试角色')
        row = self.cli('agents', 'add', '--id', 'ci', '--name', 'CI', '--instructions-file', str(guide),
                       '--model', 'demo/repo', '--effort', '高', '--disabled', '--no-auto-select',
                       '--no-mcp', '--timeout', '55', '--max-turns', '2')['agent']
        self.assertEqual(row['developer_instructions'], '测试角色')
        self.assertFalse(row['enabled'])
        self.assertTrue(row['no_mcp'])
        self.assertEqual(row['budget'], dict(timeout=55, max_turns=2))
        self.assertEqual(len(self.cli('agents', 'list', '--enabled')['agents']), 3)
        self.cli('agents', 'enable', 'ci')
        self.cli('agents', 'edit', 'ci', '--inherit-model', '--auto-select', '--color', 'rose')
        self.assertEqual(self.cli('agents', 'show', 'ci')['agent']['resolved']['model'], 'native')
        self.cli('agents', 'duplicate', 'ci', '--id', 'ci2')
        self.cli('agents', 'disable', 'ci2')
        self.assertEqual(len(self.cli('agents', 'list', '--compact', '--enabled')['agents']), 4)
        self.cli('agents', 'delete', 'ci2')
        self.cli('agents', 'show', 'ci2', rc=2)
        self.cli('agents', 'reset', 'ci', rc=2)
        self.cli('agents', 'reset', 'worker', '--all', rc=2)
        self.cli('agents', 'reset', 'worker')
        self.cli('agents', 'reset', '--all')
        self.cli('agents', 'reset', '--restore-builtins')

    def test_agent_parse_file_disambiguation_and_aliases(self):
        row = self.cli('parse', '--raw', '/pi-exec @planner demo/repo:低 修复')
        self.assertEqual((row['explicit_agent'], row['model'], row['effort'], row['plan']), ('planner', 'repo', 'low', '修复'))
        self.assertEqual(self.cli('parse', '--raw', '@worker 高 修复')['effort'], 'high')
        self.assertEqual(self.cli('parse', '--raw', '@reviewer')['effort'], 'high')
        self.assertIn('worker', self.cli('parse', '--raw', '@missing', rc=2)['available_agents'])
        (self.root / 'worker').touch()
        for text in ('@worker 修复', '@dir/file', '@notes.md', '@./plan'):
            result, rc = pi_exec.parse_raw_args(text, self.catalog, self.root)
            self.assertEqual(rc, 0, result)
            self.assertIsNone(result['explicit_agent'])
            self.assertEqual(result['plan'], text)

    def test_candidates_availability_privacy_fallback(self):
        core = pi_exec
        core.toggle_agent('planner', False)
        core.update_agent('worker', {'auto_select': False})
        core.update_agent('reviewer', dict(model_mode='pinned', provider='demo', model='repo'), self.catalog)
        catalog = self.catalog[:2]
        row, rc = pi_exec.parse_raw_args('修复', catalog)
        self.assertEqual(rc, 0)
        self.assertNotIn('developer_instructions', json.dumps(row))
        self.assertEqual(row['routing_fallback'], 'direct')
        candidate, = row['routing_candidates']
        self.assertFalse(candidate['available'])
        self.assertTrue(candidate['stale_config'])
        for text, flag in [('@planner', 'agent_disabled'), ('@reviewer demo/native', 'stale_config')]:
            result, rc = pi_exec.parse_raw_args(text, catalog)
            self.assertEqual(rc, 2)
            self.assertTrue(result[flag])
        self.assertEqual(pi_exec.get_effective_config_fast()['agents_summary']['auto_selectable'], 1)

    def test_sandbox_allowlists(self):
        for sandbox in ('read-only', 'audit'):
            for bad in ['write', 'multi_edit', 'notebook_edit', 'apply_patch', 'edit', '+bash', 'powershell', ' ']:
                self.assertIsNotNone(pi_exec._resolve_tools_arg(sandbox, bad)[1])
        self.assertIsNotNone(pi_exec._resolve_tools_arg('read-only', 'bash')[1])
        self.assertEqual(pi_exec._resolve_tools_arg('audit', None), (pi_exec.AUDIT_TOOLS, None))
        self.assertEqual(pi_exec._resolve_tools_arg('workspace-write', '+bash'), ('+bash', None))

    def run_agent(self, command, *args, rc=0, changed=False, head=False, budget=None, timeout=False,
                  git=True, session_id='s', observed_model='native', observed_effort='high', observed_session=None,
                  snapshots=None, head_pair=None, tool_write=None):
        brief = self.root / '任务.md'
        brief.write_text('brief')
        def stub(**kw):
            self.invocation = kw
            stream = {'type': 'message_end', 'message': {'role': 'assistant', 'provider': 'demo',
                      'model': observed_model, 'thinkingLevel': observed_effort, 'stopReason': 'stop', 'content': []}}
            events = ([{'type': 'session', 'id': observed_session}] if observed_session else []) + [stream]
            if tool_write is not None:
                events.append(dict(type='tool_execution_start', toolName='edit', toolCallId='edit-1', args={'path': 'tool.py'}))
                if tool_write != 'pending':
                    events.append(dict(type='tool_execution_end', toolCallId='edit-1', isError=tool_write == 'failed'))
            kw['jsonl_path'].write_text(''.join(json.dumps(event) + '\n' for event in events))
            return 0, timeout, 'test timeout' if timeout else None, budget, ''
        after = {'code.py': ('M', 'new')} if changed else {}
        with patch.object(pi_exec, 'run_pi_subprocess', side_effect=stub), \
             patch.object(pi_exec, 'check_pi_cli', return_value=(True, 'test')), \
             patch.object(pi_exec, 'fetch_available_models', return_value=(self.catalog, '', None)) as fetch, \
             patch.object(pi_exec, 'snapshot_git_state', side_effect=snapshots or [(git, {}), (git, after)]), \
             patch.object(pi_exec, 'get_git_head', side_effect=head_pair or ['a', 'b' if head else 'a']), \
             patch.object(pi_exec, 'emit_json') as emit:
            actual = pi_exec.main([command, '--repo', str(self.root), '--slug', 'review', '--brief-file', str(brief),
                                   *(['--session-id', session_id] if session_id else []), '--quiet', *args])
            result = emit.call_args.args[0]
            self.assertEqual(actual, rc, result)
            if command == 'resume':
                fetch.assert_not_called()
            return result

    def test_snapshot_and_pipeline_resume_lock(self):
        pi_exec.update_agent('reviewer', {'no_mcp': True, 'developer_instructions': '中文审查指南'})
        row = self.run_agent('start', '--agent', 'reviewer', '--pipeline-id', 'job', '--stage', 'review',
                             '--routing-mode', 'pipeline', '--routing-reason', 'test', '--max-turns', '0')
        self.assertEqual(self.invocation['timeout_sec'], 600)
        self.assertEqual(self.invocation['max_turns'], 0)
        self.assertIn('--no-mcp', self.invocation['cmd'])
        snapshot = Path(row['agent']['instructions_file'])
        self.assertEqual(snapshot.read_text(), '中文审查指南')
        self.assertEqual(snapshot.name, f"review.instructions.{row['agent']['instructions_sha256'][:12]}.md")
        self.assertEqual(row['files_changed'], [])
        repo = self.root.resolve()
        registry = json.loads((pi_exec._cache_root() / 'runs.json').read_text())[f'{repo}::review']
        for doc in (registry, json.loads(pi_exec._slug_session_file_path(repo, 'review').read_text()),
                    json.loads(pi_exec._live_state_path(repo, 'review').read_text())):
            self.assertEqual(doc['agent'], row['agent'])
            self.assertEqual(doc['pipeline'], dict(id='job', stage='review'))
        pi_exec.delete_agent('reviewer')
        for flag, value in [('--agent', 'worker'), ('--sandbox', 'workspace-write'), ('--stage', 'build')]:
            self.assertEqual(self.run_agent('resume', flag, value, rc=2)['status'], 'lock_conflict')
        resumed = self.run_agent('resume', '--agent', 'reviewer')
        self.assertEqual(resumed['agent'], row['agent'])
        cmd = self.invocation['cmd']
        self.assertEqual(cmd[cmd.index('--append-system-prompt') + 1], str(snapshot))
        self.assertNotIn('中文审查指南', cmd)
        snapshot.write_text('unexpected')
        self.assertEqual(self.run_agent('resume', rc=2)['status'], 'lock_conflict')

    def test_mutation_and_fault_priority(self):
        for role in ('planner', 'reviewer'):
            row = self.run_agent('start', '--agent', role, rc=7, changed=True)
            self.assertTrue(row['mutation_violation'])
            self.assertIn('code.py', row['error_message'])
            self.assertIn('mutation_violation', Path(row['artifacts']['marker']).read_text())
        self.assertEqual(self.run_agent('start', '--agent', 'reviewer', rc=7, head=True)['status'], 'mutation_violation')
        for code, status, flags in [(6, 'budget_exceeded', dict(budget='turns')),
                                    (124, 'timeout', dict(timeout=True))]:
            row = self.run_agent('start', '--agent', 'reviewer', rc=code, changed=True, **flags)
            self.assertEqual(row['status'], status)
            state = json.loads(Path(row['artifacts']['slug_session_file']).read_text())
            live = json.loads(Path(row['artifacts']['live_state']).read_text())
            for doc in (row, state, state['rounds'][-1], live):
                self.assertTrue(doc['mutation_violation'])
                self.assertTrue(doc['agent']['mutation_violation'])
                self.assertFalse(doc['mutation_check_skipped'])
        non_git = self.run_agent('start', '--agent', 'reviewer', git=False)
        self.assertTrue(non_git['mutation_check_skipped'])
        self.assertFalse(non_git['mutation_violation'])
        self.assertFalse(self.run_agent('start', '--agent', 'worker', '--effort', 'high', changed=True)['mutation_violation'])

    def test_partial_git_snapshots_do_not_invent_mutations(self):
        for before, after in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(before=before, after=after):
                complete = before and after
                row = self.run_agent('start', '--agent', 'reviewer', rc=7 if complete else 0,
                                     snapshots=[(before, {'before.py': ('M', 'old')} if before else {}),
                                                (after, {'after.py': ('M', 'new')} if after else {})])
                self.assertEqual(row['mutation_check_skipped'], not complete)
                self.assertEqual(row['mutation_violation'], complete)
                self.assertEqual(row['files_changed'], ['after.py', 'before.py'] if complete else [])
        row = self.run_agent('start', '--agent', 'reviewer', snapshots=[(False, {}), (True, {})], head_pair=[None, 'a'])
        self.assertFalse(row['head_changed'])
        self.assertFalse(row['mutation_violation'])
        with patch.object(pi_exec, 'get_committed_files_between', return_value=['commit.py']):
            row = self.run_agent('start', '--agent', 'reviewer', rc=7, head=True, snapshots=[(False, {}), (True, {})])
        self.assertTrue(row['head_changed'] and row['mutation_violation'] and row['mutation_check_skipped'])
        self.assertEqual(row['files_changed'], ['commit.py'])
    def test_incomplete_audit_only_confirms_completed_successful_tool_writes(self):
        for outcome in ('success', 'failed', 'pending'):
            with self.subTest(outcome=outcome):
                row = self.run_agent('start', '--agent', 'reviewer', rc=124, timeout=True, git=False, tool_write=outcome)
                self.assertEqual(row['status'], 'timeout')
                self.assertTrue(row['mutation_check_skipped'])
                self.assertEqual(row['mutation_violation'], outcome == 'success')
                self.assertEqual(row['agent']['mutation_violation'], outcome == 'success')
                self.assertEqual(row['tool_touched_paths'], [] if outcome == 'failed' else ['tool.py'])

    def test_legacy_tool_events_need_successful_end_to_confirm_write(self):
        start = dict(type='tool_execution_start', toolName='write', args={'path': 'legacy.py'})
        for ending in (None, False, True):
            with self.subTest(ending=ending):
                events = [start]
                if ending is not None:
                    events.append(dict(type='tool_execution_end', toolName='write', isError=ending))
                parsed = pi_exec.parse_jsonl_stream('\n'.join(map(json.dumps, events)))
                self.assertEqual(parsed['tool_touched_paths'], ['legacy.py'])
                self.assertEqual(parsed['confirmed_tool_touched_paths'], ['legacy.py'] if ending is False else [])

    def test_bound_resume_rejects_missing_id_and_override_of_default_directory(self):
        for identity in (dict(agent={'id': 'reviewer'}), dict(pipeline={'id': 'job', 'stage': 'review'})):
            with self.subTest(identity=identity):
                path = pi_exec._slug_session_file_path(self.root.resolve(), 'review')
                path.parent.mkdir(parents=True, exist_ok=True)
                with patch.object(pi_exec, '_execute_round', side_effect=AssertionError('must not execute')):
                    path.write_text(json.dumps(dict(identity, session_id=None, session_dir=None)))
                    self.assertEqual(self.run_agent('resume', '--last', session_id=None, rc=2)['status'], 'lock_conflict')
                    self.assertIn('run start', self.run_agent('resume', session_id='untrusted', rc=2)['error'])
                    path.write_text(json.dumps(dict(identity, session_id='locked', session_dir=None)))
                    self.assertEqual(self.run_agent('resume', '--session-dir', '/tmp', session_id='locked', rc=2)['status'], 'lock_conflict')

    def test_resume_session_identity_lock(self):
        session_dir = self.root / 'sessions'
        self.run_agent('start', '--agent', 'reviewer', '--session-dir', str(session_dir),
                       '--conversation-id', 'original')
        for flags in [('--last',), ('--conversation-id', 'other'), ('--session-dir', str(self.root))]:
            self.assertEqual(self.run_agent('resume', *flags, session_id=None, rc=2)['status'], 'lock_conflict')
        self.assertEqual(self.run_agent('resume', session_id='different', rc=2)['status'], 'lock_conflict')
        self.assertEqual(self.run_agent('resume', '--last', rc=2)['status'], 'lock_conflict')
        drift = self.run_agent('resume', observed_session='different', rc=2)
        self.assertEqual((drift['status'], drift['session_id']), ('lock_conflict', 's'))
        with patch.dict(os.environ, ANTIGRAVITY_CONVERSATION_ID='other', PI_EXEC_CONVERSATION_ID='also-other'):
            self.assertEqual(self.run_agent('resume', session_id=None)['conversation_id'], 'original')
        self.assertIn(str(session_dir.resolve()), self.invocation['cmd'])

    def test_start_rejects_permission_escalation(self):
        for args in [('--agent', 'reviewer', '--sandbox', 'workspace-write'),
                     ('--agent', 'planner', '--sandbox', 'audit'),
                     ('--agent', 'worker', '--stage', 'plan'), ('--stage', 'review')]:
            self.assertEqual(self.run_agent('start', *args, rc=2)['status'], 'permission_conflict')
        result = self.run_agent('start', '--agent', 'reviewer', '--sandbox', 'read-only', '--stage', 'plan')
        self.assertEqual(result['sandbox'], 'read-only')

    def test_auto_candidate_matches_start_with_explicit_overrides(self):
        for raw, flags, model, effort in [
            ('demo/plain 修复', ('--model', 'demo/plain'), 'plain', 'off'),
            ('max 修复', ('--effort', 'max'), 'native', 'max'),
        ]:
            result, rc = pi_exec.parse_raw_args(raw, self.catalog, self.root)
            self.assertEqual(rc, 0, result)
            self.assertNotIn('developer_instructions', json.dumps(result))
            for candidate in result['routing_candidates']:
                row = self.run_agent('start', '--agent', candidate['id'], *flags,
                                     observed_model=model, observed_effort=effort)
                self.assertEqual(candidate['resolved_model'], f"{row['locked']['provider']}/{row['locked']['model']}")
                self.assertEqual(candidate['resolved_effort'], row['locked']['effort'])
                self.assertTrue(candidate['available'])
                self.assertFalse(candidate['stale_config'])
                self.assertEqual(candidate['effort_adjusted'], model == 'plain')
                self.assertEqual(bool(candidate['warning']), model == 'plain')

    def test_same_slug_lock_is_cross_process_and_released(self):
        child_code = '''
import runpy, sys
from pathlib import Path
mod = runpy.run_path(sys.argv[1])
repo = Path(sys.argv[2])
def locked(**kwargs):
    print('locked', flush=True)
    sys.stdin.readline()
    return 0
mod['_execute_round'].__globals__['_execute_locked_round'] = locked
sys.exit(mod['_execute_round'](repo=repo, slug='review', brief_file=repo / 'brief.md'))
'''
        command = [sys.executable, '-c', child_code, str(SCRIPT), str(self.root)]
        # Keep the first process in the actual locked execution wrapper until stdin closes.
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
            try:
                self.assertEqual(proc.stdout.readline().strip(), 'locked')
                self.assertEqual(self.run_agent('start', '--agent', 'reviewer', rc=2)['status'], 'slug_busy')
                self.assertFalse((self.root / '.ai' / 'sessions').exists())
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=5), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertTrue(self.run_agent('start', '--agent', 'reviewer')['ok'])

    def test_instruction_history_keeps_old_digest_and_reads_legacy_snapshot(self):
        pi_exec.update_agent('reviewer', {'developer_instructions': 'first guide'})
        first = self.run_agent('start', '--agent', 'reviewer')
        pi_exec.update_agent('reviewer', {'developer_instructions': 'second guide'})
        second = self.run_agent('start', '--agent', 'reviewer')
        first_path = Path(first['agent']['instructions_file'])
        self.assertNotEqual(first_path, Path(second['agent']['instructions_file']))
        self.assertEqual(first_path.read_text(), 'first guide')
        session = Path(second['artifacts']['slug_session_file'])
        state = json.loads(session.read_text())
        legacy = session.with_suffix('.instructions.md')
        legacy.write_text('second guide')
        state['agent']['instructions_file'] = str(legacy)
        session.write_text(json.dumps(state))
        self.assertEqual(self.run_agent('resume')['agent']['instructions_file'], str(legacy))

    def test_overlong_agent_selector(self):
        result, rc = pi_exec.parse_raw_args('@' + 'x' * 500 + ' 修复', self.catalog, self.root)
        self.assertEqual(rc, 2)
        self.assertIn('Invalid', result['error'])

    def test_fast_summary_never_uses_catalog_or_subprocess(self):
        self.save(model="demo/global:medium")
        with patch.object(pi_exec, "fetch_available_models", side_effect=AssertionError), patch.object(subprocess, "run", side_effect=AssertionError):
            fast = pi_exec.get_effective_config_fast()
        self.assertEqual((fast["full_id"], fast["effort"], fast["source"]), ("demo/global", "medium", "global"))


if __name__ == "__main__":
    unittest.main()
