"""Run with the adapter's Python environment: python tests/model_api_log.py."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from model_player import RunConversation, RunLog, play_table, request_action
import balatro_mcp as bridge


class ModelLogTest(unittest.IsolatedAsyncioTestCase):
    def test_seed_is_local_metadata_only(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)/"bridge"
            folder.mkdir()
            for session in ("1-2-3", "1-2-4"):
                (folder/"log-run").write_text(f"{session} 1-2-5 PRIV8ATE 3 b_red")
                log = RunLog(folder, session, "")
                log.write("session_start")
                log.write("game_result", table="Red Deck, Green Stake")
                self.assertNotIn("PRIV8ATE", json.dumps(log.conversation.messages))
                log.close()
            metadata = [r for r in map(json.loads, log.path.read_text().splitlines()) if r["event"] == "run_metadata"]
            self.assertEqual([(r["seed"],r["stake"],r["deck"]) for r in metadata], [("PRIV8ATE",3,"b_red")]*2)

    async def test_capped_replies_log_usage_and_retry_without_replaying_partial_tools(self):
        for streaming in (False, True):
            with self.subTest(streaming=streaming), tempfile.TemporaryDirectory() as temp:
                folder = Path(temp) / "bridge"
                folder.mkdir()
                session = "1-2-3"
                (folder/"log-run").write_text(f"{session} 1-2-4")
                log = RunLog(folder, session, "")
                log.write("session_start")
                log.write("game_result", table="current shop")
                observed = []
                def respond(request):
                    data = json.loads(request.content)
                    observed.append(data)
                    capped = len(observed) == 1
                    reason = "max_tokens" if capped else "tool_use"
                    block = {"type":"tool_use", "name":"choose", "id":"partial" if capped else "valid",
                             "input":{"target":"next_round"}}
                    before = {"input_tokens":12, "cache_creation_input_tokens":5, "cache_read_input_tokens":41}
                    after = {"output_tokens": data["max_tokens"] if capped else 8}
                    if streaming:
                        events = [{"type":"message_start","message":{"usage":{**before,"output_tokens":0}}},
                                  {"type":"content_block_start","index":0,"content_block":block},
                                  {"type":"message_delta","delta":{"stop_reason":reason},"usage":after},
                                  {"type":"message_stop"}]
                        return httpx.Response(200, headers={"Content-Type":"text/event-stream"},
                            text="".join("data: "+json.dumps(e)+"\n\n" for e in events))
                    return httpx.Response(200, json={"content":[block], "stop_reason":reason,"usage":{**before, **after}})
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                    reply = await request_action(client, "https://test.local", {"messages":log.conversation.messages,
                                                 "max_tokens":8192}, log)
                self.assertEqual(reply[0]["id"], "valid")
                self.assertEqual([r["max_tokens"] for r in observed], [8192,16384])
                self.assertEqual(observed[0]["messages"], observed[1]["messages"])
                log.close()
                recovered = RunLog(folder, session, "").conversation.messages
                self.assertNotIn("partial", json.dumps(recovered))
                self.assertIn("valid", json.dumps(recovered))
                usage = [r for r in map(json.loads, log.path.read_text().splitlines()) if r["event"] == "context_usage"]
                self.assertEqual([r["context_tokens"] for r in usage], [8250,66])

    def test_hiding_upgrades_on_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "bridge"
            folder.mkdir()
            (folder/"log-run").write_text("1-2-3 1-2-4")
            log = RunLog(folder, "1-2-3", "", allow_upgrades=True)
            log.write("session_start")
            log.write("game_result", table="secret feature description")
            log.write("game_action", action="play_hand", arguments={"cards":[2,3]})
            log.write("api_message", content=[{"type":"thinking","thinking":"secret feature strategy"}])
            log.close()
            (folder/"log-run").write_text("2-2-3 1-2-4")
            restricted = RunLog(folder, "2-2-3", "")
            replay = json.dumps(restricted.conversation.messages)
            self.assertIn("play_hand", replay)
            self.assertNotIn("secret feature", replay)

    async def test_output_limit_stops_at_ceiling(self):
        with tempfile.TemporaryDirectory() as temp:
            log = RunLog(Path(temp)/"bridge", "1-2-3", "")
            def respond(request):
                return httpx.Response(200, json={"content":[{"type":"text","text":"partial"}],
                                                 "stop_reason":"max_tokens"})
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                with self.assertRaisesRegex(ValueError, "32768"):
                    await request_action(client, "https://test.local", {"max_tokens":8192}, log)
            log.close()
            self.assertEqual(log.attempt, 3)
            self.assertEqual(log.conversation.messages, [])
            rows = list(map(json.loads, log.path.read_text().splitlines()))
            self.assertTrue(all(r["context_tokens"] is None for r in rows if r["event"] == "context_usage"))

    def test_interrupted_legacy_tool_call_is_closed_on_resume(self):
        history = RunConversation("flash", "localhost")
        history.observe({"event":"session_start", "model":"flash", "host":"localhost"})
        history.observe({"event":"game_result", "table":"first table"})
        history.observe({"event":"api_message", "content":[
            {"type":"tool_use", "id":"pending", "name":"play_hand", "input":{"cards":[1,2]}}]})
        # No tool result made it to disk before the game closed.
        history.observe({"event":"session_start", "model":"flash", "host":"localhost"})
        history.observe({"event":"game_result", "table":"fresh table"})
        result, current = history.messages[-1]["content"]
        self.assertTrue(result["is_error"])
        self.assertEqual(result["tool_use_id"], "pending")
        self.assertIn("unconfirmed", result["content"])
        self.assertEqual(current["text"], "fresh table")

    async def test_messages_on_wire_across_turns_takeovers_and_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "bridge"
            folder.mkdir()
            requests, actions = [], []
            state = "first table"
            tool = SimpleNamespace(name="choose", description="Choose", inputSchema={"type":"object"})
            async def call(name, args):
                if name == "get_state":
                    return [SimpleNamespace(text=state)]
                actions.append(args)
                return [SimpleNamespace(text="updated table")]
            server = SimpleNamespace(list_tools=AsyncMock(return_value=[tool]), call_tool=call)
            def respond(request):
                body = json.loads(request.content)
                self.assertEqual(body["system"].count("Play the current Balatro run"), 1)
                self.assertNotIn("Play the current Balatro run", json.dumps(body["messages"]))
                requests.append(body["messages"])
                if len(requests) in (2, 3, 4):
                    return httpx.Response(401)
                return httpx.Response(200, json={"content":[
                    {"type":"thinking", "thinking":"Keep funds for the next shop", "signature":"test-signature"},
                    {"type":"text","text":"Save for next ante."},
                    {"type":"tool_use","id":"move_1","name":"choose","input":{"target":"cash_out"}}]})
            client_type = httpx.AsyncClient
            def client(**kwargs):
                return client_type(transport=httpx.MockTransport(respond), **kwargs)
            with patch("model_player.httpx.AsyncClient", side_effect=client):
                for session, run in [("1-1-1","1-1-9"), ("1-1-2","1-1-9"), ("1-1-3","1-2-9")]:
                    (folder/"log-run").write_text(f"{session} {run}")
                    log = RunLog(folder, session, "", "flash", "localhost")
                    log.write("session_start", model="flash", host="localhost")
                    try:
                        with self.assertRaisesRegex(ValueError, "HTTP 401"):
                            await play_table(server, "rules", "http://localhost/v1/messages", "flash", "", log)
                    finally:
                        log.close()
                    state = "table after human played"
            self.assertEqual([len(m) for m in requests], [1, 3, 3, 1])
            self.assertEqual(requests[1][1], requests[2][1])
            self.assertEqual(requests[1][1]["content"][0]["signature"], "test-signature")
            self.assertEqual(requests[1][1]["content"][1]["text"], "Save for next ante.")
            result = requests[2][-1]["content"]
            self.assertEqual(result[0], {"type":"tool_result","tool_use_id":"move_1","is_error":False,"content":"updated table"})
            self.assertEqual(result[1]["text"], state)
            self.assertEqual(actions, [{"target":"cash_out"}])

    async def test_render_pause_after_move_retries_only_observation(self):
        replies = [("played", b""), bridge.TableRenderPaused("paused"), ("new", b"cash_out")]
        with patch.object(bridge, "exchange", new_callable=AsyncMock, side_effect=replies) as exchange, \
             patch.object(bridge, "model_session", "integrated"), patch.object(bridge, "last_table", "old"), \
             patch.object(bridge, "introduced", True), patch.object(asyncio, "sleep", new_callable=AsyncMock):
            self.assertEqual(await bridge.decision("play", "1,2"), "cash_out")
            self.assertEqual([c.args[0] for c in exchange.await_args_list], ["old play 1,2", "state", "state"])

    async def test_resume_and_retry_before_dispatch(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / "balatro-ai"
            folder.mkdir()
            key = 'test-"private'
            session = "1-2-3"
            log = RunLog(folder, session, key)
            log.write("menu")
            routing = folder / "log-run"
            routing.write_text(f"{session} 4-5-6")
            log.bind_run()
            arguments = {"target": "select_blind"}
            chunks = [
                {"type":"content_block_start", "index":0, "content_block":{"type":"thinking","thinking":""}},
                {"type":"content_block_delta", "index":0, "delta":{"thinking":"thinking"}},
                {"type":"content_block_start", "index":1, "content_block":{"type":"tool_use","name":"choose","input":{}}},
                {"type":"content_block_delta", "index":1, "delta":{"partial_json":'{"target":'}},
                {"type":"content_block_delta", "index":1, "delta":{"partial_json":'"select_blind"}'}},
            ]
            stream = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks)
            responses = [
                httpx.RemoteProtocolError("peer disconnected"),
                httpx.Response(429, headers={"Retry-After": "3"}, text=key),
                httpx.Response(200, headers={"content-type": "text/event-stream"},
                               text=stream),
                httpx.Response(200, headers={"content-type": "text/event-stream"},
                               text=stream + 'data: {"type":"message_stop"}\n\n'),
            ]

            def respond(request):
                next_reply = responses.pop(0)
                if isinstance(next_reply, Exception):
                    raise next_reply
                return next_reply

            with patch.object(asyncio, "sleep", new_callable=AsyncMock) as sleep:
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                    reply = await request_action(client, "https://example.test", {}, log)
                    self.assertEqual(reply[1]["input"], arguments)
                self.assertEqual([c.args[0] for c in sleep.await_args_list], [1, 3, 4])
            log.close()
            routing.write_text("7-8-9 4-5-6")
            resumed = RunLog(folder, "7-8-9", key)
            resumed.write("resume")
            resumed.close()
            self.assertEqual(list(log.directory.iterdir()), [log.path])
            rows = [json.loads(line) for line in log.path.read_text(encoding="utf8").splitlines()]
            self.assertEqual(rows[0]["event"], "menu")
            self.assertEqual(rows[-1]["session"], "7-8-9")
            self.assertEqual(next(r["body"] for r in rows if r["event"] == "api_body"), "[REDACTED]")
            message = next(r for r in rows if r["event"] == "api_message")
            self.assertEqual((message["attempt"], message["content"][0]["thinking"]), (4, "thinking"))
            self.assertFalse(any(r["event"] == "api_stream_line" for r in rows))
            self.assertEqual(sum(r["event"] == "api_partial" for r in rows), 1)


if __name__ == "__main__":
    unittest.main()
