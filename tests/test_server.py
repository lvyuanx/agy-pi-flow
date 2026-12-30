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
        self.assertEqual(len(tools), 7)
        self.assertEqual(
            {tool["name"] for tool in tools if tool.get("_meta", {}).get("ui", {}).get("visibility") == ["app"]},
            {"poll_pi_progress", "list_pi_tasks", "clean_pi_logs", "get_tool_detail", "check_plugin_update", "install_plugin_update"},
        )
        resource = replies[2]["result"]["contents"][0]
        self.assertEqual(resource["uri"], server.APP_URI)
        self.assertEqual(resource["text"], (ROOT / "ui/dist/board.html").read_text(encoding="utf-8"))
        self.assertIn("<!doctype html", resource["text"].lower())
        self.assertNotIn("UI not built", resource["text"])


if __name__ == "__main__":
    unittest.main()
