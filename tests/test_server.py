"""Regression tests for the board's event reduction, round merge, and MCP transport."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import server


ROOT = Path(__file__).resolve().parents[1]


def assistant(text, stop="stop", **extra):
    return {"type": "message_end", "message": {
        "role": "assistant", "content": [{"type": "text", "text": text}],
        "stopReason": stop, **extra,
    }}


def tool_start(call_id="a"):
    return {"type": "tool_execution_start", "toolName": "read", "toolCallId": call_id, "args": {"path": "x.py"}}


class BoardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.ai = self.repo / ".ai"
        (self.ai / "sessions").mkdir(parents=True)
        self.log = self.ai / "round.jsonl"
        server._JSONL_CACHE.clear()

    def write_json(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def parse(self, events):
        self.log.write_text("\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8")
        return server._parse_jsonl_cached(self.log)

    def session(self, rounds):
        self.write_json(self.ai / "sessions" / "task.json", {
            "slug": "task", "model": "gpt-6-astra", "provider": "lvyx", "effort": "low", "rounds": rounds,
        })

    def live(self, **fields):
        self.write_json(self.ai / "pi_exec_live_state.json", {
            "slug": "task", "round": 1, "status": "running", "pid": os.getpid(),
            "artifacts": {"jsonl": str(self.log)}, **fields,
        })

    def build(self):
        return server._build_chat_rounds(self.repo, "task")

    def test_ordered_assistant_messages_and_streaming_priority(self):
        events = [assistant("first"), tool_start(), assistant("middle", "toolUse"), assistant("second")]
        parsed = self.parse(events)
        self.assertEqual(parsed["final_markdown"], "second")
        self.assertEqual([(s["kind"], s.get("text")) for s in parsed["steps"]], [
            ("commentary", "first"), ("tool", None), ("commentary", "middle"),
        ])
        parsed = self.parse(events + [
            {"type": "turn_start"},
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "new "}},
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "stream"}},
        ])
        self.assertEqual(parsed["streaming_markdown"], "new stream")
        self.assertEqual([s["text"] for s in parsed["steps"] if s["kind"] == "commentary"], ["first", "middle", "second"])
        self.live()
        state, rounds = self.build()
        self.assertEqual(len(rounds), 1)
        self.assertTrue(state["running"])
        self.assertEqual(rounds[0]["final_markdown"], "new stream")
        self.assertEqual(rounds[0]["streaming_markdown"], "new stream")
        self.assertEqual(rounds[0]["messages_count"], 3)
        self.parse(events + [assistant("third")])
        self.assertEqual(self.build()[1][0]["final_markdown"], "third")

    def test_no_text_truncation_of_prior_assistant_reply(self):
        text = "reply " * 1000
        parsed = self.parse([assistant(text), assistant("latest")])
        self.assertEqual(parsed["steps"][0]["text"], text.strip())

    def test_long_round_keeps_all_assistant_messages(self):
        parsed = self.parse([assistant(f"reply {index}") for index in range(130)])
        self.assertEqual([step["text"] for step in parsed["steps"]], [f"reply {index}" for index in range(129)])
        self.assertEqual(parsed["final_markdown"], "reply 129")

    def test_aborted_empty_message_end_keeps_partial_stream(self):
        parsed = self.parse([
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "partial reply"}},
            assistant("", "aborted"),
            {"type": "agent_end"},
        ])
        self.assertEqual(parsed["final_markdown"], "partial reply")

    def test_terminal_session_wins_over_stale_live_and_rounds_are_sorted(self):
        self.parse([assistant("done")])
        self.session([
            {"round": 2, "status": "ok"},
            {"round": 1, "status": "running"},
            {"round": 1, "status": "ok", "duration_sec": 12, "files_changed": ["x.py"]},
        ])
        self.live()
        state, rounds = self.build()
        self.assertEqual([r["round"] for r in rounds], [1, 2])
        self.assertFalse(rounds[0]["running"])
        self.assertEqual(rounds[0]["status"], "ok")
        self.assertEqual(rounds[0]["files_changed"], ["x.py"])
        self.assertEqual(rounds[0]["final_markdown"], "done")
        self.assertEqual(state["round"], 2)

    def test_live_overlays_nonterminal_session_and_keeps_metadata(self):
        self.parse([assistant("live")])
        self.session([{"round": 1, "status": "running", "files_changed": ["old.py"]}])
        self.live()
        state, rounds = self.build()
        self.assertEqual(len(rounds), 1)
        self.assertTrue(rounds[0]["running"])
        self.assertEqual(rounds[0]["files_changed"], ["old.py"])
        self.assertEqual(rounds[0]["model"], "gpt-6-astra")
        self.assertEqual(state["status"], "running")

    def test_terminal_rounds_close_unfinished_tools_without_mutating_cache(self):
        cached = self.parse([tool_start()])
        for status in ("ok", "error", "aborted", "timeout", "budget_exceeded", "fallback", "model_mismatch", "interrupted"):
            for source in ("session", "live"):
                with self.subTest(status=status, source=source):
                    self.session([{"round": 1, "status": status, "artifacts": {"jsonl": str(self.log)}}] if source == "session" else [])
                    self.live(status=status)
                    state, rounds = self.build()
                    step = rounds[0]["steps"][0]
                    self.assertFalse(step["running"])
                    self.assertEqual(step["status"], "error" if status == "error" else "interrupted")
                    self.assertIsNone(state["active_tool"])
        self.assertTrue(cached["steps"][0]["running"])

    def test_agent_end_closes_tools_and_preserves_finished_results(self):
        parsed = self.parse([
            tool_start("done"),
            {"type": "tool_execution_end", "toolCallId": "done", "result": {"content": "ok"}},
            tool_start("pending"), {"type": "agent_end"},
        ])
        self.assertEqual([s["status"] for s in parsed["steps"]], ["ok", "interrupted"])
        self.assertTrue(all(not s["running"] for s in parsed["steps"]))
        parsed = self.parse([tool_start(), {"type": "error", "message": "failed"}, {"type": "agent_end"}])
        self.assertEqual(parsed["steps"][0]["status"], "error")

    def test_errors_retries_and_compaction_are_distinct(self):
        parsed = self.parse([
            assistant("", "error", errorMessage="network failed"),
            {"type": "auto_retry_start", "attempt": 1, "errorMessage": "retry network"},
            {"type": "auto_retry_end", "success": True},
            {"type": "auto_compaction_start"},
            {"type": "auto_compaction_end"},
            {"type": "compaction", "summary": "compressed"},
            {"type": "error", "message": "ordinary error"},
        ])
        self.assertEqual([s["kind"] for s in parsed["steps"]], ["error", "retry_warn", "retry_warn", "compaction", "compaction", "compaction", "error"])
        self.assertEqual(parsed["error_message"], "ordinary error")
        parsed = self.parse([assistant("", "error")])
        self.assertEqual(parsed["steps"][0]["kind"], "error")
        self.assertTrue(parsed["error_message"])
        parsed = self.parse([{"type": "auto_retry_end", "success": False, "finalError": "exhausted"}])
        self.assertEqual(parsed["error_message"], "exhausted")
        parsed = self.parse([{"type": "error", "message": "failed"}, {"type": "auto_retry_end", "success": True}])
        self.assertIsNone(parsed["error_message"])

    def test_cache_write_totals_and_process_message_counts(self):
        parsed = self.parse([
            {"type": "message_update", "assistantMessageEvent": {"type": "thinking_end", "content": "thinking"}},
            assistant("comment", "toolUse", usage={"cacheWrite": 7, "input": 3, "cost": {"total": 0.1}}),
            tool_start(),
            assistant("final", usage={"cacheWrite": 11, "output": 4, "cost": {"total": 0.2}}),
        ])
        self.assertEqual(parsed["usage"]["cacheWrite"], 18)
        self.assertEqual(parsed["usage"]["cost"]["total"], 0.3)
        for source in ("session", "live"):
            with self.subTest(source=source):
                self.session([{"round": 1, "status": "ok", "usage": {"input": 99}, "artifacts": {"jsonl": str(self.log)}}] if source == "session" else [])
                self.live(usage={"input": 99})
                state, rounds = self.build()
                self.assertEqual(rounds[0]["usage"]["cacheWrite"], 18)
                self.assertEqual(state["usage"]["cacheWrite"], 18)
                self.assertEqual(rounds[0]["messages_count"], 2)
        self.parse([tool_start()])
        self.assertEqual(self.build()[1][0]["messages_count"], 0)

    def test_dead_process_tools_are_interrupted(self):
        self.parse([tool_start()])
        self.live()
        with patch.object(server, "_pid_alive", return_value=False):
            state, rounds = self.build()
        self.assertEqual(state["status"], "interrupted")
        self.assertFalse(rounds[0]["steps"][0]["running"])

    def test_missing_malformed_and_partial_logs(self):
        self.assertEqual(server._parse_jsonl_cached(self.log)["usage"]["cacheWrite"], 0)
        self.log.write_text('not-json\n[]\n' + json.dumps(assistant("complete")) + '\n{"type":', encoding="utf-8")
        self.assertEqual(server._parse_jsonl_cached(self.log)["final_markdown"], "complete")

    def test_unrelated_live_task_does_not_replace_session(self):
        self.session([{"round": 1, "status": "ok"}])
        self.live(slug="other")
        state, rounds = self.build()
        self.assertEqual(len(rounds), 1)
        self.assertEqual(state["slug"], "task")
        self.assertFalse(state["running"])


    def test_thinking_stream_preview_detail_and_stable_identity(self):
        events = [{"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "contentIndex": 0, "delta": "a" * 3500}}]
        first = self.parse(events)["steps"][0]
        events.append({"type": "message_update", "assistantMessageEvent": {"type": "thinking_delta", "contentIndex": 0, "delta": "b" * 2500}})
        parsed = self.parse(events)
        self.assertEqual(parsed["steps"][0]["id"], first["id"])
        self.assertEqual(len(parsed["steps"][0]["text"]), 6000)
        self.live()
        preview = self.build()[1][0]["steps"][0]
        self.assertTrue(preview["running"])
        self.assertTrue(preview["truncated"])
        self.assertEqual(len(preview["text"]), 4000)
        detail = server.tool_get_tool_detail({"repo": str(self.repo), "slug": "task", "round": 1, "call_id": first["id"]})["structuredContent"]["step"]
        self.assertEqual(len(detail["text"]), 6000)
        events.append({"type": "message_update", "assistantMessageEvent": {"type": "thinking_end", "contentIndex": 0, "content": "complete " * 1000}})
        parsed = self.parse(events)
        self.assertEqual(len(parsed["steps"]), 1)
        self.assertFalse(parsed["steps"][0]["running"])
        self.assertEqual(parsed["steps"][0]["id"], first["id"])
        self.assertEqual(len(parsed["steps"][0]["text"]), 9000)

    def test_structured_edit_diff_and_read_write_bash_metadata(self):
        parsed = self.parse([
            {"type": "tool_execution_start", "toolName": "edit", "toolCallId": "edit", "args": {"path": "a.py", "edits": [{"oldText": "same\nold", "newText": "same\nnew\nextra"}]}},
            {"type": "tool_execution_start", "toolName": "read", "toolCallId": "read", "args": {"path": "a.py", "offset": 4, "limit": 7}},
            {"type": "tool_execution_start", "toolName": "write", "toolCallId": "write", "args": {"path": "b.py", "content": "print(1)"}},
            {"type": "tool_execution_start", "toolName": "bash", "toolCallId": "bash", "args": {"command": "false"}},
            {"type": "tool_execution_end", "toolCallId": "bash", "isError": True, "result": {"content": "failed", "details": {"exitCode": 1}}},
        ])
        meta = parsed["steps"][0]["tool_meta"]
        self.assertEqual((meta["path"], meta["added"], meta["deleted"]), ("a.py", 2, 1))
        self.assertEqual(meta["diff"], [{"kind": "context", "text": "same"}, {"kind": "remove", "text": "old"}, {"kind": "add", "text": "new"}, {"kind": "add", "text": "extra"}])
        self.assertEqual(parsed["steps"][1]["tool_meta"], {"path": "a.py", "start_line": 4, "end_line": 10})
        self.assertEqual(parsed["steps"][2]["tool_meta"]["code"], "print(1)")
        self.assertEqual(parsed["steps"][3]["tool_meta"], {"command": "false", "exit_code": 1})
        self.assertEqual(json.loads(parsed["steps"][3]["args_full"]), {"command": "false"})

    def test_poll_bounds_full_detail_and_image_data_only_on_demand(self):
        args = {"path": "x.py", "content": "source" * 1000}
        image_data = "YWJj" * 10000
        self.parse([
            {"type": "tool_execution_start", "toolName": "write", "toolCallId": "big", "args": args},
            {"type": "tool_execution_end", "toolCallId": "big", "result": {"content": [{"type": "text", "text": "output" * 1000}, {"type": "image", "mimeType": "image/png", "data": image_data, "alt": "screenshot"}]}},
        ])
        self.live(status="ok")
        preview = self.build()[1][0]["steps"][0]
        self.assertTrue(preview["args_truncated"])
        self.assertTrue(preview["output_truncated"])
        self.assertEqual(len(preview["args_full"]), 1200)
        self.assertEqual(len(preview["output_preview"]), 1600)
        self.assertNotIn("data", preview["tool_meta"]["images"][0])
        self.assertNotIn(image_data, json.dumps(self.build()))
        detail = server.tool_get_tool_detail({"repo": str(self.repo), "slug": "task", "round": 1, "call_id": "big"})["structuredContent"]["step"]
        self.assertEqual(json.loads(detail["args_full"]), args)
        self.assertEqual(len(detail["output_preview"]), 6000)
        self.assertEqual(detail["tool_meta"]["images"][0]["data"], image_data)
        self.assertNotIn("data", self.build()[1][0]["steps"][0]["tool_meta"]["images"][0])

    def test_latest_steps_limit_and_older_step_lookup(self):
        self.parse([tool_start(str(index)) for index in range(135)])
        self.live(status="aborted")
        record = self.build()[1][0]
        self.assertEqual((record["steps_total"], record["steps_omitted"], len(record["steps"])), (135, 15, 120))
        self.assertEqual(record["steps"][0]["id"], "15")
        args = {"repo": str(self.repo), "slug": "task", "round": 1, "call_id": "0"}
        self.assertEqual(server.tool_get_tool_detail(args)["structuredContent"]["step"]["status"], "interrupted")
        earlier = server.tool_get_tool_detail({**args, "call_id": "__earlier__"})["structuredContent"]["steps"]
        self.assertEqual(len(earlier), 15)
        with self.assertRaises(ValueError):
            server.tool_get_tool_detail({**args, "slug": "../task"})
        with self.assertRaises(ValueError):
            server.tool_get_tool_detail({**args, "round": 2})
        with self.assertRaises(ValueError):
            server.tool_get_tool_detail({**args, "slug": "unrelated"})

    def test_detail_rejects_artifacts_outside_ai_directory(self):
        outside = self.repo / "outside.jsonl"
        outside.write_text(json.dumps(tool_start("secret")), encoding="utf-8")
        self.live(artifacts={"jsonl": str(outside)})
        with self.assertRaises(ValueError):
            server.tool_get_tool_detail({"repo": str(self.repo), "slug": "task", "round": 1, "call_id": "secret"})
        link = self.ai / "outside-link.jsonl"
        link.symlink_to(outside)
        self.live(artifacts={"jsonl": str(link)})
        with self.assertRaises(ValueError):
            server.tool_get_tool_detail({"repo": str(self.repo), "slug": "task", "round": 1, "call_id": "secret"})

    def test_structured_preview_cannot_bypass_text_and_image_limits(self):
        self.parse([
            {"type": "tool_execution_start", "toolName": "edit", "toolCallId": "huge", "args": {"path": "x.py", "oldText": "old" * 5000, "newText": "new" * 5000}},
            {"type": "tool_execution_end", "toolCallId": "huge", "result": {"content": [{"type": "image", "mimeType": "image/png", "description": "description" * 1000, "data": "AAAA" * 1000} for _ in range(30)]}},
        ])
        self.live()
        preview = self.build()[1][0]["steps"][0]
        self.assertLessEqual(sum(len(line["text"]) for line in preview["tool_meta"]["diff"]), 4000)
        self.assertTrue(preview["args_truncated"])
        self.assertTrue(preview["output_truncated"])
        self.assertEqual(len(preview["tool_meta"]["images"]), 20)
        self.assertTrue(all(len(image["description"]) <= 240 and "data" not in image for image in preview["tool_meta"]["images"]))

    def test_written_files_only_success_existing_and_in_repository(self):
        for name in ("success.py", "failed.py", "pending.py", "fallback.py"):
            (self.repo / name).write_text("content", encoding="utf-8")
        events = []
        for index, name in enumerate(("success.py", "failed.py", "pending.py", "deleted.py")):
            events.append({"type": "tool_execution_start", "toolName": "write", "toolCallId": name, "args": {"path": name, "content": "x"}})
            if name != "pending.py":
                events.append({"type": "tool_execution_end", "toolCallId": name, "isError": name == "failed.py", "result": {"content": "done"}})
        self.parse(events)
        self.live(status="aborted", files_changed=["fallback.py"])
        self.assertEqual(self.build()[1][0]["written_files"], ["success.py"])
        self.parse([tool_start()])
        self.assertEqual(self.build()[1][0]["written_files"], ["fallback.py"])
        self.parse([{"type": "tool_execution_start", "toolName": "edit", "toolCallId": "failed", "args": {"path": "failed.py"}}, {"type": "tool_execution_end", "toolCallId": "failed", "isError": True}])
        self.assertEqual(self.build()[1][0]["written_files"], [])
        self.assertEqual(server._written_files(self.repo, [], [str(ROOT / "server.py"), "missing.py"]), [])

    def test_multi_edit_and_apply_patch_written_paths(self):
        for name in ("a.py", "b.py", "removed.py"):
            (self.repo / name).touch()
        events = [
            {"type": "tool_execution_start", "toolName": "multi_edit", "toolCallId": "m", "args": {"edits": [{"path": "a.py", "oldText": "x", "newText": "y"}]}},
            {"type": "tool_execution_end", "toolCallId": "m"},
            {"type": "tool_execution_start", "toolName": "apply_patch", "toolCallId": "p", "args": {"patch": "*** Add File: b.py\n+x\n*** Delete File: removed.py"}},
            {"type": "tool_execution_end", "toolCallId": "p"},
        ]
        self.parse(events)
        self.live(status="ok")
        self.assertEqual(self.build()[1][0]["written_files"], ["a.py", "b.py"])

    def test_context_uses_latest_request_usage_and_configured_capacity(self):
        model_dir = self.repo / "models"
        model_dir.mkdir()
        self.write_json(model_dir / "models.json", {"providers": {"lvyx": {"models": [{"id": "gpt-6-astra", "contextWindow": 1000}]}}})
        self.parse([assistant("first", usage={"input": 800, "cacheRead": 100, "cacheWrite": 50}), assistant("second", usage={"input": 100, "cacheRead": 30, "cacheWrite": 20})])
        self.session([{"round": 1, "status": "ok", "observed_model": "drifted-model", "artifacts": {"jsonl": str(self.log)}}])
        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(model_dir)}):
            context = self.build()[0]["context"]
        self.assertEqual(context, {"used": 150, "capacity": 1000, "percent": 15.0})
        with patch.object(server.Path, "home", return_value=self.repo), patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(self.repo / "missing")}):
            self.assertEqual(self.build()[0]["context"], {"used": 150, "capacity": None, "percent": None})
        self.parse([tool_start()])
        self.assertIsNone(self.build()[0]["context"])

    def test_task_and_repository_totals_include_live_without_duplicates(self):
        self.parse([assistant("done", usage={"input": 10, "output": 5, "cacheRead": 2, "cacheWrite": 3, "totalTokens": 20, "cost": {"total": 0.1}})])
        self.session([{"round": 1, "status": "running", "artifacts": {"jsonl": str(self.log)}}])
        self.live()
        self.write_json(self.ai / "sessions" / "other.json", {"slug": "other", "rounds": [{"round": 1, "status": "ok", "usage": {"input": 7, "output": 4, "cacheRead": 1, "cacheWrite": 8, "totalTokens": 20, "cost": {"total": 0.2}}}]})
        payload = server._build_monitor_payload(repo_arg=str(self.repo), slug_arg="task", auto_follow=False)
        self.assertEqual(payload["task_usage"], {"input": 10, "output": 5, "cacheRead": 2, "cacheWrite": 3, "totalTokens": 20, "cost": 0.1})
        self.assertEqual(payload["repo_usage"], {"input": 17, "output": 9, "cacheRead": 3, "cacheWrite": 11, "totalTokens": 40, "cost": 0.3})
        self.assertEqual(payload["tasks_summary"]["tasks_count"], 2)

    def test_speed_tracking_live_stale_and_completed_fallback(self):
        # 1. Fresh live speed stays in live mode
        self.parse([assistant("streaming", usage={"input": 10, "output": 120})])
        self.live(speed={"tokens_per_sec": 30.5, "mode": "live", "gen_duration_sec": 3.2, "updated_epoch": server.time.time()})
        payload = server._build_monitor_payload(repo_arg=str(self.repo), slug_arg="task", auto_follow=False)
        self.assertEqual(payload["speed"], {"tokens_per_sec": 30.5, "mode": "live", "gen_duration_sec": 3.2})
        self.assertEqual(payload["state"]["speed"], payload["speed"])

        # 2. Stale live speed (>6s old) downgrades to avg mode
        self.live(speed={"tokens_per_sec": 30.5, "mode": "live", "gen_duration_sec": 3.2, "updated_epoch": server.time.time() - 12.0})
        stale_payload = server._build_monitor_payload(repo_arg=str(self.repo), slug_arg="task", auto_follow=False)
        self.assertEqual(stale_payload["speed"]["mode"], "avg")
        self.assertEqual(stale_payload["speed"]["tokens_per_sec"], 30.5)

        # 3. Historical completed round without speed falls back to output / duration_sec
        self.session([{"round": 1, "status": "ok", "duration_sec": 4.0, "usage": {"input": 50, "output": 122}}])
        (self.ai / "pi_exec_live_state.json").unlink()
        hist_payload = server._build_monitor_payload(repo_arg=str(self.repo), slug_arg="task", auto_follow=False)
        self.assertEqual(hist_payload["speed"], {"tokens_per_sec": 30.5, "mode": "avg", "gen_duration_sec": 4.0})


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.repo = root / "one"
        self.other = root / "two"
        self.cache = root / "cache"
        for repo in (self.repo, self.other):
            (repo / ".ai" / "live").mkdir(parents=True)
            (repo / ".ai" / "sessions").mkdir()
        self.cache.mkdir()
        self.addCleanup(patch.stopall)
        patch.object(server, "_cache_root", return_value=self.cache).start()
        self.now = server.time.time()
        self.registry = {}
        server._JSONL_CACHE.clear()

    def write(self, path, data):
        path.write_text(json.dumps(data), encoding="utf-8")

    def live(self, repo, slug, **fields):
        state = {"repo": str(repo), "slug": slug, "status": "running", "pid": os.getpid(),
            "round": 1, "updated_at": self.now, **fields}
        self.write(repo / ".ai" / "live" / f"{slug}.json", state)
        return state

    def register(self, repo, slug, **fields):
        state = self.live(repo, slug, **fields)
        self.registry[f"{repo}::{slug}"] = state
        self.write(self.cache / "runs.json", self.registry)
        return state

    def payload(self, **args):
        return server._build_monitor_payload(repo_arg=args.pop("repo", None),
            slug_arg=args.pop("slug", None), auto_follow=args.pop("auto_follow", True), **args)

    def test_same_repo_live_tasks_are_isolated_and_round_one_is_listed(self):
        self.live(self.repo, "a", usage={"output": 10, "totalTokens": 10})
        self.live(self.repo, "b", round=2, usage={"output": 20, "totalTokens": 20})
        self.write(self.repo / ".ai" / "pi_exec_live_state.json", {"slug": "a", "round": 9, "status": "error"})
        for slug, expected_round, tokens in (("a", 1, 10), ("b", 2, 20)):
            state, rounds = server._build_chat_rounds(self.repo, slug)
            self.assertEqual(state["slug"], slug)
            self.assertEqual(state["round"], expected_round)
            self.assertTrue(state["running"])
            self.assertEqual(rounds[0]["usage"]["totalTokens"], tokens)
        summary = server._collect_tasks(self.repo)
        self.assertEqual({task["slug"] for task in summary["tasks"]}, {"a", "b"})
        self.assertTrue(all(task["last_status"] == "running" for task in summary["tasks"]))
        self.assertEqual(summary["grand_tokens"], 30)

    def test_live_and_session_same_slug_do_not_duplicate_tasks(self):
        self.live(self.repo, "a", round=2)
        self.write(self.repo / ".ai" / "sessions" / "a.json", {"slug": "a", "rounds": [{"round": 1, "status": "ok"}]})
        summary = server._collect_tasks(self.repo)
        self.assertEqual(summary["tasks_count"], 1)
        self.assertEqual(summary["tasks"][0]["rounds_count"], 2)
        self.assertEqual(summary["tasks"][0]["last_status"], "running")

    def test_unpinned_repo_selects_newest_living_running_task(self):
        self.live(self.repo, "alive", updated_at=self.now - 10)
        self.live(self.repo, "done", status="ok", updated_at=self.now)
        self.live(self.repo, "dead", pid=123456789, updated_at=self.now + 10)
        self.assertEqual(server._build_chat_rounds(self.repo, None)[0]["slug"], "alive")
        self.live(self.repo, "alive", status="ok", updated_at=self.now - 10)
        state, _ = server._build_chat_rounds(self.repo, None)
        self.assertEqual(state["slug"], "dead")
        self.assertEqual(state["status"], "interrupted")

    def test_explicit_pair_without_conversation_beats_last_run(self):
        self.register(self.repo, "a", conversation_id="first")
        other = self.register(self.other, "b", conversation_id="second", updated_at=self.now + 20)
        self.write(self.cache / "last_run.json", other)
        payload = self.payload(repo=str(self.repo), slug="a", auto_follow=False)
        self.assertEqual((payload["repo"], payload["slug"]), (str(self.repo), "a"))
        self.assertTrue(payload["pinned_repo"])
        self.assertTrue(payload["pinned_slug"])
        self.assertFalse(payload["switched_repo"])
        self.assertEqual({row["repo"] for row in payload["active_runs"]}, {str(self.repo), str(self.other)})

    def test_conversation_isolation_blocks_other_conversations_in_same_repo(self):
        self.register(self.repo, "task-a", conversation_id="conv-a", updated_at=self.now)
        self.register(self.repo, "shared", conversation_id="conv-a", updated_at=self.now + 5)
        self.write(self.repo / ".ai" / "sessions" / "task-a.json", {
            "slug": "task-a", "conversation_id": "conv-a", "rounds": [{"round": 1, "status": "ok"}],
        })
        self.write(self.repo / ".ai" / "sessions" / "shared.json", {
            "slug": "shared", "conversation_id": "conv-a", "rounds": [{"round": 1, "status": "ok"}],
        })
        self.write(self.cache / "last_run.json", {"repo": str(self.repo), "slug": "shared", "conversation_id": "conv-a"})

        # New conversation in the SAME repo (even with colliding slug) sees zero data from conv-a
        for call_args in (
            {"repo": str(self.repo), "conversation_id": "conv-b"},
            {"repo": str(self.repo), "slug": "shared", "conversation_id": "conv-b"},
        ):
            payload = server.tool_open_pi_board(call_args)["structuredContent"]
            self.assertFalse(payload["unbound"])
            self.assertFalse(payload["has_data"])
            self.assertTrue(payload["pinned_conversation"])
            self.assertEqual(payload["conversation_id"], "conv-b")
            self.assertIsNone(payload["state"])
            self.assertEqual(payload["rounds"], [])
            self.assertEqual(payload["tasks_summary"]["tasks"], [])
            self.assertEqual(payload["active_runs"], [])

        # Once conv-b runs its own task in the same repo, it sees ONLY conv-b tasks
        self.register(self.repo, "task-b", conversation_id="conv-b", updated_at=self.now + 10)
        payload_b = server.tool_open_pi_board({"repo": str(self.repo), "slug": "task-b", "conversation_id": "conv-b"})["structuredContent"]
        self.assertTrue(payload_b["has_data"])
        self.assertEqual(payload_b["slug"], "task-b")
        self.assertEqual([t["slug"] for t in payload_b["tasks_summary"]["tasks"]], ["task-b"])
        self.assertEqual([r["slug"] for r in payload_b["active_runs"]], ["task-b"])

        # Even if evicted from runs.json, repo-local session fallback still isolates by conversation_id
        self.write(self.repo / ".ai" / "sessions" / "task-b.json", {
            "slug": "task-b", "conversation_id": "conv-b", "rounds": [{"round": 1, "status": "ok"}],
        })
        (self.cache / "runs.json").unlink()
        evicted_b = server.tool_open_pi_board({"repo": str(self.repo), "conversation_id": "conv-b"})["structuredContent"]
        self.assertTrue(evicted_b["has_data"])
        self.assertEqual(evicted_b["slug"], "task-b")
        self.assertEqual([t["slug"] for t in evicted_b["tasks_summary"]["tasks"]], ["task-b"])

    def test_history_and_tool_detail_are_conversation_scoped(self):
        ai = self.repo / '.ai'
        ai.mkdir(exist_ok=True)
        private = ai / 'private.md'
        private.write_text('private history')
        events = ai / 'visible.jsonl'
        events.write_text(json.dumps(dict(type='tool_execution_start', toolCallId='call', toolName='read', args={})) + '\n')
        self.write(ai / 'sessions' / 'shared.json', dict(slug='shared', conversation_id='current', rounds=[
            dict(round=1, conversation_id='other', brief_file=str(private),
                 artifacts=dict(last_md=str(private), jsonl=str(private))),
            dict(round=2, conversation_id=None, brief_file=str(private), artifacts=dict(jsonl=str(private))),
            dict(round=3, conversation_id='', brief_file=str(private), artifacts=dict(last_md=str(private))),
            dict(round=4, status='ok', artifacts=dict(jsonl=str(events))),
            dict(round=5, conversation_id='current', status='ok', artifacts=dict(jsonl=str(events))),
        ]))
        args = dict(repo=str(self.repo), slug='shared', conversation_id='current')
        safe = server._core._safe_ai_file
        def guard(repo, path):
            self.assertNotEqual(path, str(private))
            return safe(repo, path)
        with patch.object(server._core, '_safe_ai_file', side_effect=guard):
            poll = server.tool_open_pi_board(args)['structuredContent']
            self.assertEqual([r['round'] for r in poll['rounds']], [4, 5])
            self.assertNotIn('private history', json.dumps(poll))
            for number in (4, 5):
                result = server._core.tool_get_tool_detail(dict(args, round=number, call_id='call'))
                self.assertEqual(result['structuredContent']['step']['id'], 'call')
            for params in [*(dict(args, round=n) for n in (1, 2, 3)), dict(args, round=4, conversation_id='other')]:
                with self.assertRaisesRegex(ValueError, 'Step not found'):
                    server._core.tool_get_tool_detail(dict(params, call_id='call'))

    def test_empty_open_and_unfollowed_poll_stay_unbound_without_leaking_last_run(self):
        running = self.register(self.other, "running-other", conversation_id="conv-other", updated_at=self.now)
        self.write(self.cache / "last_run.json", running)
        opened = server.tool_open_pi_board({})["structuredContent"]
        self.assertTrue(opened["unbound"])
        self.assertFalse(opened["has_data"])
        self.assertIsNone(opened["repo"])
        self.assertIsNone(opened["slug"])
        self.assertIsNone(opened["state"])
        self.assertEqual(opened["rounds"], [])
        self.assertEqual(opened["active_runs"], [])
        self.assertIs(type(opened['unbound_running_count']), int)
        self.assertEqual(opened['unbound_running_count'], 1)
        for private in ('running-other', 'conv-other', str(self.other)):
            self.assertNotIn(private, json.dumps(opened))

        polled = server.tool_poll_pi_progress({"auto_follow_latest": False})["structuredContent"]
        self.assertTrue(polled["unbound"])
        self.assertFalse(polled["has_data"])
        self.assertIsNone(polled["repo"])
        self.assertEqual(polled["active_runs"], [])
        self.assertEqual(polled['unbound_running_count'], 1)

        global_follow = server.tool_poll_pi_progress({"auto_follow_latest": True})["structuredContent"]
        self.assertFalse(global_follow["unbound"])
        self.assertEqual((global_follow["repo"], global_follow["slug"]), (str(self.other), "running-other"))

    def test_conversation_binding_prefers_running_then_latest_and_respects_constraints(self):
        self.register(self.repo, "old", conversation_id="chat", updated_at=self.now - 20)
        self.register(self.repo, "new", conversation_id="chat", updated_at=self.now - 10)
        self.register(self.other, "done", conversation_id="chat", status="ok", updated_at=self.now)
        payload = self.payload(conversation_id="chat")
        self.assertEqual((payload["repo"], payload["slug"]), (str(self.repo), "new"))
        self.assertTrue(payload["pinned_conversation"])
        self.assertEqual(payload["conversation_id"], "chat")
        constrained = self.payload(repo=str(self.other), conversation_id="chat")
        self.assertEqual(constrained["slug"], "done")
        self.assertTrue(constrained["pinned_repo"])
        by_slug = self.payload(slug="old", conversation_id="chat")
        self.assertEqual(by_slug["slug"], "old")

    def test_unknown_conversation_never_falls_back_to_last_run(self):
        latest = self.register(self.other, "other", conversation_id="known")
        self.write(self.cache / "last_run.json", latest)
        payload = self.payload(conversation_id="missing")
        self.assertFalse(payload["has_data"])
        self.assertIsNone(payload["repo"])
        self.assertEqual(payload["rounds"], [])
        self.assertTrue(payload["pinned_conversation"])
        constrained = self.payload(repo=str(self.repo), conversation_id="known")
        self.assertFalse(constrained["has_data"])
        self.assertEqual(constrained["repo"], str(self.repo))

    def test_repo_only_is_pinned_and_selects_running_slug_inside_repo(self):
        self.register(self.repo, "a", updated_at=self.now - 10)
        self.register(self.repo, "b", updated_at=self.now - 5)
        latest = self.register(self.other, "other", updated_at=self.now)
        self.write(self.cache / "last_run.json", latest)
        payload = self.payload(repo=str(self.repo), auto_follow=False)
        self.assertEqual((payload["repo"], payload["slug"]), (str(self.repo), "b"))
        self.assertTrue(payload["pinned_repo"])
        self.assertFalse(payload["pinned_slug"])

    def test_follow_switches_repo_without_pin_and_explicit_lock_stays(self):
        self.register(self.repo, "a", updated_at=self.now - 10)
        self.register(self.other, "b", updated_at=self.now)
        following = self.payload(repo=str(self.repo), slug="a", auto_follow=True)
        self.assertEqual((following["repo"], following["slug"]), (str(self.other), "b"))
        self.assertTrue(following["switched_repo"])
        self.assertFalse(following["pinned_repo"])
        self.assertFalse(following["pinned_slug"])
        same = self.payload(repo=str(self.other), slug="b", auto_follow=True)
        self.assertFalse(same["switched_repo"])
        locked = self.payload(repo=str(self.repo), slug="a", auto_follow=False)
        self.assertEqual((locked["repo"], locked["slug"]), (str(self.repo), "a"))
        self.assertTrue(locked["pinned_repo"])
        self.assertTrue(locked["pinned_slug"])
        self.assertFalse(locked["switched_repo"])

    def test_follow_falls_back_to_requested_repo_when_last_run_missing_or_invalid(self):
        self.live(self.repo, "a")
        for last_run in (None, {"repo": str(self.cache / "missing"), "slug": "wrong"}, {"repo": 123}):
            if last_run is not None:
                self.write(self.cache / "last_run.json", last_run)
            payload = self.payload(repo=str(self.repo), slug="a", auto_follow=True)
            self.assertEqual((payload["repo"], payload["slug"]), (str(self.repo), "a"))
            self.assertFalse(payload["switched_repo"])
            self.assertFalse(payload["pinned_repo"])
        self.live(self.other, "b")
        self.write(self.cache / "last_run.json", {"repo": str(self.other), "slug": "b"})
        payload = self.payload(repo=str(self.repo), slug="a", auto_follow=True)
        self.assertEqual((payload["repo"], payload["slug"]), (str(self.other), "b"))
        self.assertTrue(payload["switched_repo"])

    def test_follow_order_is_stable_across_streaming_live_updates(self):
        self.register(self.repo, "a", updated_at=self.now - 10)
        self.register(self.other, "b", updated_at=self.now)
        for index in range(3):
            self.live(self.repo, "a", updated_at=self.now + index + 1)
            payload = self.payload(auto_follow=True)
            self.assertEqual((payload["repo"], payload["slug"]), (str(self.other), "b"))

    def test_auto_follow_prefers_live_registry_then_legacy_last_run(self):
        self.register(self.repo, "alive", updated_at=self.now - 10)
        last = self.register(self.other, "dead", pid=123456789, updated_at=self.now)
        self.write(self.cache / "last_run.json", last)
        payload = self.payload()
        self.assertEqual((payload["repo"], payload["slug"]), (str(self.repo), "alive"))
        self.assertFalse(payload["pinned_repo"])
        self.assertFalse(payload["pinned_slug"])
        (self.cache / "runs.json").unlink()
        fallback = self.payload()
        self.assertEqual((fallback["repo"], fallback["slug"]), (str(self.other), "dead"))

    def test_registry_uses_authoritative_live_status_pid_and_recent_activity(self):
        self.register(self.repo, "stale", updated_at=self.now - 90000)
        self.live(self.repo, "stale", status="ok", updated_at=self.now - 90000)
        self.register(self.repo, "old-running", updated_at=self.now - 90000)
        self.register(self.other, "dead", pid=123456789)
        self.register(self.other, "recent", status="ok")
        rows = {row["slug"]: row for row in server._collect_active_runs()}
        self.assertEqual(set(rows), {"old-running", "dead", "recent"})
        self.assertTrue(rows["old-running"]["running"])
        self.assertFalse(rows["dead"]["running"])
        self.assertEqual(rows["dead"]["status"], "interrupted")

    def test_legacy_live_and_session_fallback_only_match_selected_slug(self):
        self.write(self.repo / ".ai" / "pi_exec_live_state.json", {"slug": "legacy", "round": 2,
            "status": "running", "pid": os.getpid()})
        self.write(self.repo / ".ai" / "pi_exec_session.json", {"slug": "legacy", "rounds": [{"round": 1, "status": "ok"}]})
        state, rounds = server._build_chat_rounds(self.repo, "legacy")
        self.assertTrue(state["running"])
        self.assertEqual([row["round"] for row in rounds], [1, 2])
        self.assertEqual(server._build_chat_rounds(self.repo, "missing"), (None, []))
        self.assertEqual(server._collect_tasks(self.repo)["tasks_count"], 1)
        (self.repo / ".ai" / "pi_exec_live_state.json").unlink()
        self.assertEqual(server._build_chat_rounds(self.repo, None)[0]["slug"], "legacy")

    def test_corrupt_registry_and_live_files_are_safe_and_do_not_leak_legacy(self):
        (self.cache / "runs.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(server._collect_active_runs(), [])
        self.write(self.repo / ".ai" / "pi_exec_live_state.json", {"slug": "a", "round": 99, "status": "ok"})
        (self.repo / ".ai" / "live" / "a.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(server._build_chat_rounds(self.repo, "a"), (None, []))
        self.assertEqual(server._build_chat_rounds(self.repo, "../escape"), (None, []))

    def test_open_and_poll_accept_conversation_and_publish_schema(self):
        self.register(self.repo, "a", conversation_id="chat")
        for tool in (server.tool_open_pi_board, server.tool_poll_pi_progress):
            payload = tool({"conversation_id": "chat"})["structuredContent"]
            self.assertEqual((payload["repo"], payload["slug"]), (str(self.repo), "a"))
            self.assertTrue(payload["pinned_conversation"])
        for spec in server.TOOLS_SPEC:
            if spec["name"] in ("open_pi_board", "poll_pi_progress"):
                self.assertEqual(spec["inputSchema"]["properties"]["conversation_id"]["type"], "string")


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {"AGY_PI_FLOW_CONFIG": str(self.root / "config.json"),
            "HOME": str(self.root), "XDG_CACHE_HOME": str(self.root / "cache")})
        env.start()
        self.addCleanup(env.stop)
        self.core = server._get_pi_exec()
        self.catalog = [{"provider": "demo", "provider_name": "Demo account", "model": "reasoner",
            "full_id": "demo/reasoner", "thinking": True},
            {"provider": "demo", "provider_name": "Demo account", "model": "plain",
            "full_id": "demo/plain", "thinking": False}]
        mocked = patch.object(self.core, "fetch_available_models", return_value=(self.catalog, "test", None))
        mocked.start()
        self.addCleanup(mocked.stop)
        for key in ("PI_EXEC_DEFAULT_MODEL", "PI_EXEC_DEFAULT_EFFORT"):
            os.environ.pop(key, None)

    def test_get_save_reset_and_invalid_settings(self):
        initial = server.tool_get_pi_config({})["structuredContent"]
        self.assertIn("providers", initial)
        self.assertIn("effective", initial)
        saved = server.tool_save_pi_config({"scope": "global", "provider": "demo", "model": "reasoner", "effort": "high"})
        self.assertNotIn("isError", saved)
        self.assertEqual(saved["structuredContent"]["effective"]["source"], "global")
        repo = str(self.root / "repo")
        saved = server.tool_save_pi_config({"scope": "repo", "repo": repo, "provider": "demo", "model": "plain", "effort": "off"})
        self.assertEqual(saved["structuredContent"]["effective"]["source"], "repo")
        invalid = server.tool_save_pi_config({"scope": "repo", "repo": repo, "provider": "demo", "model": "missing"})
        self.assertTrue(invalid["isError"])
        self.assertFalse(invalid["structuredContent"]["ok"])
        self.assertTrue(invalid["structuredContent"]["error"])
        reset = server.tool_save_pi_config({"scope": "repo", "repo": repo, "action": "reset"})
        self.assertEqual(reset["structuredContent"]["effective"]["source"], "global")
        self.assertTrue(server.tool_save_pi_config({"scope": "all", "action": "reset"})["isError"])
        self.assertTrue(server.tool_save_pi_config({"scope": "repo"})["isError"])

    def test_reset_skips_catalog_fetch_before_update(self):
        events = []
        with patch.object(self.core, "fetch_available_models", side_effect=lambda: events.append("fetch")), \
                patch.object(self.core, "update_plugin_config", side_effect=lambda **kw: events.append(("update", kw["catalog"])) or {"ok": True}), \
                patch.object(self.core, "build_config_snapshot", side_effect=lambda **kw: events.append("snapshot") or {"ok": True}):
            result = server.tool_save_pi_config({"scope": "global", "action": "reset"})
        self.assertNotIn("isError", result)
        self.assertEqual(events, [("update", []), "snapshot"])

    def test_poll_config_never_discovers_models_or_launches_process(self):
        self.core.update_plugin_config(scope="global", action="set", catalog=self.catalog,
            provider="demo", model="reasoner", effort="low")
        with patch.object(self.core, "fetch_available_models", side_effect=AssertionError("poll discovered models")), \
                patch("subprocess.run", side_effect=AssertionError("poll launched a process")), \
                patch("subprocess.Popen", side_effect=AssertionError("poll launched a process")):
            for repo in (None, str(self.root)):
                payload = server.tool_poll_pi_progress({"repo": repo, "auto_follow_latest": False})["structuredContent"]
                self.assertEqual(payload["exec_config"]["full_id"], "demo/reasoner")
                self.assertEqual(payload["exec_config"]["source"], "global")

    def test_agent_management_returns_complete_snapshot(self):
        def manage(action, **fields):
            result = server.TOOL_HANDLERS['manage_pi_agent'](dict(action=action, repo=str(self.root), **fields))
            self.assertNotIn('isError', result, result.get('content'))
            snapshot = result['structuredContent']
            self.assertEqual(snapshot['repo'], str(self.root.resolve()))
            self.assertIn('effective', snapshot)
            self.assertIn('deleted_builtins', snapshot)
            return {row['id']: row for row in snapshot['agents']}

        initial = server.tool_get_pi_config({})['structuredContent']
        self.assertEqual([a['id'] for a in initial['agents']], ['planner', 'worker', 'reviewer'])
        self.assertEqual(initial['deleted_builtins'], [])
        row = manage('create', id='qa', payload=dict(name='QA', description='Test verification expert',
                     model_mode='pinned', provider='demo', model='reasoner', effort='高'))['qa']
        self.assertEqual(row['resolved']['full_id'], 'demo/reasoner')
        self.assertTrue(row['resolved']['available'])
        self.assertEqual(manage('update', id='qa', payload={'color': 'cyan'})['qa']['color'], 'cyan')
        self.assertFalse(manage('toggle', id='qa', enabled=False)['qa']['enabled'])
        clone = manage('duplicate', source_id='qa', new_id='qa2', new_name='QA2')['qa2']
        self.assertEqual(clone['name'], 'QA2')
        self.assertNotIn('qa', manage('delete', id='qa'))
        row = manage('update', id='worker', payload={'name': 'Coder'})['worker']
        self.assertEqual(row['customized_fields'], ['name'])
        self.assertEqual(manage('reset', id='worker')['worker']['customized_fields'], [])
        self.assertNotIn('planner', manage('delete', id='planner'))
        self.assertEqual(server.tool_get_pi_config({})['structuredContent']['deleted_builtins'],
                         [{'id': 'planner', 'name': '规划师'}])
        self.assertIn('planner', manage('restore_builtins'))
        self.assertIn('qa2', manage('reset', reset_all=True))
        self.catalog.pop(0)
        stale = next(a for a in server.tool_get_pi_config({})['structuredContent']['agents'] if a['id'] == 'qa2')
        self.assertTrue(stale['resolved']['stale_config'])
        self.assertFalse(stale['resolved']['available'])
        self.assertTrue(stale['resolved']['warning'])

    def test_agent_editor_blank_budget_removes_overrides_but_cli_merges(self):
        core = self.core
        core.update_agent('planner', {'budget': {'max_cost': 2, 'timeout': 50}})
        row = core.update_agent('planner', {'budget': {'idle_timeout': 20}})['agent']
        self.assertEqual(row['budget']['max_cost'], 2)
        result = server.tool_manage_pi_agent({'action': 'update', 'id': 'planner', 'payload': {'budget': {}}})
        planner = result['structuredContent']['agents'][0]
        self.assertEqual(planner['budget'], core.BUILTIN_AGENTS['planner']['budget'])
        self.assertNotIn('budget', planner['customized_fields'])
        core.create_agent({'id': 'qa', 'name': 'QA', 'budget': {'timeout': 30, 'max_turns': 12}})
        result = server.tool_manage_pi_agent({'action': 'update', 'id': 'qa', 'payload': {'budget': {'max_turns': 0}}})
        self.assertEqual(result['structuredContent']['agents'][-1]['budget'], {'max_turns': 0})

    def test_manage_agent_preserves_revision_conflict_and_latest_snapshot(self):
        def update(payload, expected):
            return server.tool_manage_pi_agent(dict(action='update', id='worker', payload=payload,
                                                   expected_updated_at=expected))
        first = update({'name': 'First'}, None)['structuredContent']
        worker = next(a for a in first['agents'] if a['id'] == 'worker')
        self.assertTrue(worker['updated_at'])
        rejected = update({'name': 'Stale'}, None)
        self.assertTrue(rejected['isError'])
        self.assertTrue(rejected['structuredContent']['conflict'])
        self.assertEqual(rejected['structuredContent']['agent']['name'], 'First')
        accepted = update({'color': 'slate'}, worker['updated_at'])['structuredContent']
        worker = next(a for a in accepted['agents'] if a['id'] == 'worker')
        self.assertEqual((worker['name'], worker['color']), ('First', 'slate'))

    def test_reject_invalid_agent_operations_without_writes(self):
        for args in [None, {}, dict(action=[]), dict(action='unknown'), dict(action='delete'),
                     dict(action='restore_builtins', id='planner'), dict(action='reset', reset_all=1),
                     dict(action='reset', id='worker', reset_all=True), dict(action='reset'),
                     dict(action='toggle', id='worker', enabled='false'), dict(action='toggle', id='worker'),
                     dict(action='create', id='x', payload={'id': 'y', 'name': 'Test'}),
                     dict(action='create', payload={'id': 'all', 'name': 'Test'}),
                     dict(action='update', id='worker', payload=[]), dict(action='update', id='worker', payload={}),
                     dict(action='update', id='worker', payload={'id': 'y'}),
                     dict(action='update', id='worker', payload={'sandbox': 'unsafe'}),
                     dict(action='update', id='worker', payload={'builtin': False}),
                     dict(action='duplicate', source_id='worker'), dict(action='delete', id='worker', repo=123)]:
            with self.subTest(args=args):
                result = server.tool_manage_pi_agent(args)
                self.assertTrue(result['isError'])
                self.assertFalse(result['structuredContent']['ok'])
                self.assertIn('智能体', result['structuredContent']['error'])
                self.assertFalse((self.root / 'config.json').exists())

    def test_pipeline_poll_is_scoped_sorted_lightweight_and_deduplicated(self):
        def write(slug, stage, role, *, live=False, chat='chat', pipeline='p', created='2026-01-01', status='ok'):
            doc = dict(slug=slug, conversation_id=chat, created_at=created, updated_at=created,
                       pipeline=dict(id=pipeline, stage=stage),
                       agent=dict(id=role, name=role.title(), color='cyan', builtin=True, routing_mode='pipeline',
                                  routing_reason='high risk', sandbox='audit', instructions_file='PRIVATE'))
            if live:
                doc.update(round=1, status=status, pid=os.getpid())
            else:
                doc.update(rounds=[dict(round=1, status=status, error_message='audit diff')])
            path = self.root / '.ai' / ('live' if live else 'sessions') / (slug + '.json')
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(json.dumps(doc))

        write('z', 'plan', 'planner')
        write('a', 'work', 'worker', live=True, status='running', created='2026-02-01')
        write('b', 'work', 'worker')
        write('check', 'review', 'reviewer', status='mutation_violation')
        write('check', 'review', 'reviewer', live=True, status='running')
        write('other', 'work', 'worker', chat='other')
        write('unbound', 'work', 'worker', chat=None)
        write('different', 'work', 'worker', pipeline='else')
        write('older', 'plan', 'planner', created='2025-01-01')
        path = self.root / '.ai/sessions/older.json'
        older = json.loads(path.read_text())
        older.pop('rounds')
        path.write_text(json.dumps(dict(older, round=1, status='ok')))
        with patch.object(self.core, 'fetch_available_models', side_effect=AssertionError('model discovery')), \
             patch('subprocess.Popen', side_effect=AssertionError('poll spawned process')):
            for slug in ('check', 'a'):
                result = server.tool_poll_pi_progress(dict(repo=str(self.root), slug=slug,
                                                       conversation_id='chat', auto_follow_latest=False))['structuredContent']
                self.assertEqual(result['exec_config']['agents_summary'], dict(total=3, enabled=3, auto_selectable=3, builtin_deleted_count=0))
                stages = result['pipeline_stages']
                self.assertEqual([s['slug'] for s in stages], ['older', 'z', 'b', 'a', 'check'])
                self.assertTrue(stages[3]['running'])
                self.assertEqual(stages[-1]['status'], 'mutation_violation')
                self.assertEqual(stages[0]['agent_name'], 'Planner')
                self.assertNotIn('PRIVATE', json.dumps(result))
                for item in (result['state'], result['rounds'][0]):
                    self.assertEqual(item['pipeline']['id'], 'p')
                    self.assertEqual(item['agent']['routing_reason'], 'high risk')
                    self.assertTrue(item['agent']['forbid_mutations'])
                    self.assertEqual(item['agent']['mutation_violation'], slug == 'check')
                    self.assertEqual(item['mutation_violation'], slug == 'check')

        unbound = server.tool_poll_pi_progress(dict(repo=str(self.root), slug='unbound',
                                                   auto_follow_latest=False))['structuredContent']
        self.assertEqual([stage['slug'] for stage in unbound['pipeline_stages']], ['unbound'])

    def test_poll_normalizes_diff_stats_and_keeps_independent_mutation_flags(self):
        sessions = self.root / '.ai' / 'sessions'
        sessions.mkdir(parents=True)
        invalid_stats = dict(total_files=True, total_added='9', total_deleted=4, files=[None,
                             dict(path='a.py', added='2', deleted=1), dict(path='b.py', added=-1, deleted=1.5)])
        (sessions / 'qa.json').write_text(json.dumps(dict(slug='qa', rounds=[
            dict(round=1, status='ok', mutation_check_skipped=True),
            dict(round=2, status='timeout', mutation_violation=True, diff_stat=invalid_stats),
        ])))
        result = server.tool_poll_pi_progress(dict(repo=str(self.root), slug='qa',
                                                  auto_follow_latest=False))['structuredContent']
        self.assertTrue(result['rounds'][0]['mutation_check_skipped'])
        self.assertFalse(result['rounds'][0]['mutation_violation'])
        for item in (result['state'], result['rounds'][-1]):
            self.assertTrue(item['mutation_violation'])
            self.assertFalse(item['mutation_check_skipped'])
            stats = item['diff_stat']
            self.assertEqual((stats['total_files'], stats['total_added'], stats['total_deleted']), (None, None, 4))
            self.assertEqual([(r['added'], r['deleted']) for r in stats['files']], [(None, 1), (None, None)])

    def test_agent_registry_hot_reload_same_size(self):
        folder = self.root / 'skills/pi-exec/scripts'
        folder.mkdir(parents=True)
        path = folder / 'pi_exec.py'
        path.write_bytes((ROOT / 'skills/pi-exec/scripts/pi_exec.py').read_bytes())
        with patch.object(server._core, 'PLUGIN_ROOT', self.root), patch.object(server._core, '_PI_EXEC_CACHE', None), patch.dict(sys.modules):
            old = server._get_pi_exec()
            stamp = path.stat()
            path.write_bytes(path.read_bytes().replace(b'BUILTIN_AGENTS_VERSION = 1', b'BUILTIN_AGENTS_VERSION = 2'))
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1))
            new = server._get_pi_exec()
            self.assertIsNot(new, old)
            self.assertEqual(old.BUILTIN_AGENTS_VERSION, 1)
            self.assertEqual(new.BUILTIN_AGENTS_VERSION, 2)
            self.assertIs(new, server._get_pi_exec())

    def test_dynamic_loader_reloads_same_size_same_second_source(self):
        script = self.root / "skills/pi-exec/scripts/pi_exec.py"
        script.parent.mkdir(parents=True)
        script.write_text("VALUE = 1\n", encoding="utf-8")
        with patch.object(server._core, "PLUGIN_ROOT", self.root), patch.object(server._core, "_PI_EXEC_CACHE", None), patch.dict(sys.modules):
            first = server._get_pi_exec()
            self.assertIs(first, server._get_pi_exec())
            stat = script.stat()
            script.write_text("VALUE = 2\n", encoding="utf-8")
            os.utime(script, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1))
            second = server._get_pi_exec()
            self.assertIsNot(first, second)
            self.assertEqual(second.VALUE, 2)


class MCPStdioTests(unittest.TestCase):
    def test_initialize_list_and_read_built_board(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": server.APP_URI}},
        ]
        env = {key: value for key, value in os.environ.items() if key not in ("AGY_PI_FLOW_HTML", "PI_EXEC_MONITOR_HTML")}
        proc = subprocess.run([sys.executable, str(ROOT / "server.py")],
            input="\n".join(json.dumps(req) for req in requests) + "\n", text=True,
            capture_output=True, timeout=10, cwd=ROOT, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, "")
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1, 2, 3])
        self.assertTrue(all("error" not in reply for reply in replies))
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "agy-pi-flow")
        tools = replies[1]["result"]["tools"]
        self.assertEqual(len(tools), 10)
        self.assertEqual(
            {tool["name"] for tool in tools if tool.get("_meta", {}).get("ui", {}).get("visibility") == ["app"]},
            {"poll_pi_progress", "list_pi_tasks", "clean_pi_logs", "get_tool_detail", "check_plugin_update", "install_plugin_update", "get_pi_config", "save_pi_config", "manage_pi_agent"},
        )
        resource = replies[2]["result"]["contents"][0]
        self.assertEqual(resource["uri"], server.APP_URI)
        self.assertEqual(resource["text"], (ROOT / "ui/dist/board.html").read_text(encoding="utf-8"))
        self.assertIn("<!doctype html", resource["text"].lower())
        self.assertNotIn("UI not built", resource["text"])
        self.assertTrue(replies[0]["result"]["capabilities"]["tools"]["listChanged"])
        self.assertTrue(replies[0]["result"]["capabilities"]["resources"]["listChanged"])

    def _make_isolated_plugin(self, dest: Path, version: str, html: str) -> Path:
        import shutil
        import updater as updater_mod

        dest.mkdir(parents=True, exist_ok=True)
        for rel in updater_mod.MANAGED_PLUGIN_FILES:
            dst = dest / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if rel == "plugin.json":
                dst.write_text(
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
            elif rel == "ui/dist/board.html":
                dst.write_text(html, encoding="utf-8")
            elif (ROOT / rel).is_file():
                shutil.copy2(ROOT / rel, dst)
            else:
                dst.write_text(f"{rel}:{version}\n", encoding="utf-8")
        return dest

    def _send_rpc(self, proc: subprocess.Popen, req: dict) -> tuple[dict, list[dict]]:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(req) + "\n")
        proc.stdin.flush()
        notifications: list[dict] = []
        while True:
            line = proc.stdout.readline()
            self.assertTrue(line, "server closed stdout unexpectedly")
            msg = json.loads(line)
            if "id" in msg and msg["id"] == req["id"]:
                return msg, notifications
            notifications.append(msg)

    def test_live_hot_reload_and_in_place_install_without_process_restart(self):
        import hashlib
        import http.server
        import threading
        import zipfile
        import updater as updater_mod

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            plugin = self._make_isolated_plugin(base / "plugin", "1.0.0", "<!doctype html><html>v1.0.0</html>")
            cache_home = base / "cache"
            bin_dir = base / "bin"

            def build_zip(ver: str, html: str) -> tuple[bytes, str]:
                zpath = base / f"agy-pi-flow-v{ver}.zip"
                prefix = f"agy-pi-flow-v{ver}"
                with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for rel in updater_mod.MANAGED_PLUGIN_FILES:
                        if rel == "plugin.json":
                            data = json.dumps(
                                {
                                    "name": "agy-pi-flow",
                                    "displayName": "Agy Pi Flow",
                                    "version": ver,
                                    "repository": "https://github.com/lvyuanx/agy-pi-flow",
                                }
                            ).encode("utf-8")
                        elif rel == "ui/dist/board.html":
                            data = html.encode("utf-8")
                        else:
                            data = (plugin / rel).read_bytes()
                        zf.writestr(f"{prefix}/{rel}", data)
                raw = zpath.read_bytes()
                return raw, hashlib.sha256(raw).hexdigest()

            z110, sha110 = build_zip("1.1.0", "<!doctype html><html>v1.0.0</html>")  # UI unchanged
            z120, sha120 = build_zip("1.2.0", "<!doctype html><html>v1.2.0-new-ui</html>")  # UI changed
            state = {"release": "1.1.0"}

            class Handler(http.server.BaseHTTPRequestHandler):
                def log_message(self, _fmt, *_args):
                    return

                def do_GET(self):
                    ver = state["release"]
                    port = self.server.server_port
                    if self.path == "/latest":
                        payload = json.dumps(
                            {
                                "tag_name": f"v{ver}",
                                "html_url": f"https://github.com/lvyuanx/agy-pi-flow/releases/tag/v{ver}",
                                "assets": [
                                    {
                                        "name": f"agy-pi-flow-v{ver}.zip",
                                        "browser_download_url": f"http://127.0.0.1:{port}/dl/v{ver}.zip",
                                    },
                                    {
                                        "name": f"agy-pi-flow-v{ver}.zip.sha256",
                                        "browser_download_url": f"http://127.0.0.1:{port}/dl/v{ver}.zip.sha256",
                                    },
                                ],
                            }
                        ).encode("utf-8")
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(payload)
                    elif self.path == "/dl/v1.1.0.zip":
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(z110)
                    elif self.path == "/dl/v1.1.0.zip.sha256":
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(f"{sha110}  agy-pi-flow-v1.1.0.zip\n".encode("utf-8"))
                    elif self.path == "/dl/v1.2.0.zip":
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(z120)
                    elif self.path == "/dl/v1.2.0.zip.sha256":
                        self.send_response(200)
                        self.end_headers()
                        self.wfile.write(f"{sha120}  agy-pi-flow-v1.2.0.zip\n".encode("utf-8"))
                    else:
                        self.send_response(404)
                        self.end_headers()

            httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            port = httpd.server_port
            th = threading.Thread(target=httpd.serve_forever, daemon=True)
            th.start()
            self.addCleanup(httpd.shutdown)
            self.addCleanup(httpd.server_close)

            env = {
                **{k: v for k, v in os.environ.items() if k not in ("AGY_PI_FLOW_HTML", "PI_EXEC_MONITOR_HTML")},
                "XDG_CACHE_HOME": str(cache_home),
                "PI_EXEC_BIN_DIR": str(bin_dir),
                "AGY_PI_FLOW_ALLOW_LOCALHOST_UPDATE": "1",
                "AGY_PI_FLOW_RELEASE_API_URL": f"http://127.0.0.1:{port}/latest",
            }
            proc = subprocess.Popen(
                [sys.executable, str(plugin / "server.py")],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=plugin,
                env=env,
            )
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                self.addCleanup(stream.close)
            self.addCleanup(lambda: (proc.terminate(), proc.wait(timeout=5)) if proc.poll() is None else None)

            # 1. Initialize at v1.0.0
            r_init, _ = self._send_rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
            self.assertEqual(r_init["result"]["serverInfo"]["version"], "1.0.0")

            # 2. Check update -> sees v1.1.0 with auto_update=True by default
            r_chk, _ = self._send_rpc(
                proc,
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "check_plugin_update", "arguments": {"force": True, "client_version": "1.0.0"}}},
            )
            sc = r_chk["result"]["structuredContent"]
            self.assertTrue(sc["ok"] and sc["has_update"] and sc["auto_update"])
            self.assertEqual(sc["latest_version"], "1.1.0")

            # 3. Install v1.1.0 (UI unchanged) -> hot-reloads in-place, zero restart, zero panel reload!
            r_ins1, _ = self._send_rpc(
                proc,
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "install_plugin_update", "arguments": {"version": "1.1.0", "auto": True}}},
            )
            sc1 = r_ins1["result"]["structuredContent"]
            self.assertTrue(sc1["ok"] and sc1["hot_reloaded"])
            self.assertFalse(sc1["restart_required"])
            self.assertFalse(sc1["panel_reload_required"])
            self.assertEqual(sc1["reload_scope"], "none")
            self.assertEqual(sc1["current_version"], "1.1.0")

            # 4. Install v1.2.0 (UI changed) -> hot-reloads in-place, no client restart, panel_reload_required=True!
            state["release"] = "1.2.0"
            r_ins2, _ = self._send_rpc(
                proc,
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "install_plugin_update", "arguments": {"version": "1.2.0", "auto": True}}},
            )
            sc2 = r_ins2["result"]["structuredContent"]
            self.assertTrue(sc2["ok"] and sc2["hot_reloaded"])
            self.assertFalse(sc2["restart_required"])
            self.assertTrue(sc2["panel_reload_required"])
            self.assertEqual(sc2["reload_scope"], "panel")
            self.assertEqual(sc2["current_version"], "1.2.0")

            # 5. resources/read immediately serves new v1.2.0 HTML from the SAME running process
            r_res, notes = self._send_rpc(
                proc,
                {"jsonrpc": "2.0", "id": 5, "method": "resources/read", "params": {"uri": server.APP_URI}},
            )
            self.assertIn("v1.2.0-new-ui", r_res["result"]["contents"][0]["text"])
            self.assertTrue(any(n.get("method") == "notifications/resources/updated" for n in notes))

            # 6. Crash isolation: corrupt board_core.py syntax -> server survives and still answers ping
            (plugin / "board_core.py").write_text("def broken(:\n", encoding="utf-8")
            r_ping, _ = self._send_rpc(proc, {"jsonrpc": "2.0", "id": 6, "method": "ping"})
            self.assertEqual(r_ping["result"], {})

            proc.stdin.close()
            proc.wait(timeout=5)
            self.assertEqual(proc.returncode, 0)


if __name__ == "__main__":
    unittest.main()
