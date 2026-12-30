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
            self.assertEqual(pi_exec._resolve_conversation_id(None, saved), "pi")
            with patch.dict(os.environ, {"ANTIGRAVITY_CONVERSATION_ID": "agy"}):
                self.assertEqual(pi_exec._resolve_conversation_id(None, saved), "agy")
                self.assertEqual(pi_exec._resolve_conversation_id("explicit", saved), "explicit")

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
            registry = self.read_json(pi_exec._cache_root() / "runs.json")[f"{self.repo}::alpha"]
            for document in (state, live, registry, self.read_json(pi_exec.get_last_run_path())):
                self.assertEqual(document["conversation_id"], "conversation")
            self.assertEqual(registry["status"], "ok")
            self.assertEqual(registry["live_state"], str(pi_exec._live_state_path(self.repo, "alpha")))
        self.assertEqual(len(state["rounds"]), 2)
        self.assertTrue(all(row["conversation_id"] == "conversation" for row in state["rounds"]))


if __name__ == "__main__":
    unittest.main()
