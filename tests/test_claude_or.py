"""Tests for claude-or. Run: python3 -m unittest discover -s tests

Stdlib only, no network. Proxy tests load the Python embedded in claude-or
(local_proxy_py) without starting a server. Launch tests run a copy of the
script in a temp dir (so the real .env is never read) with a fake `claude` on
PATH that records its argv and environment instead of starting Claude Code.
"""
import base64
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "claude-or")


def embedded(func):
    src = open(SCRIPT).read()
    m = re.search(r"^%s\(\) \{\n  cat <<'PY'\n(.*?)\nPY\n\}" % re.escape(func), src, re.S | re.M)
    assert m, "no heredoc for %s() in claude-or" % func
    return m.group(1)


def load_proxy():
    ns = {"__name__": "claude_or_proxy"}
    exec(compile(embedded("local_proxy_py"), "local_proxy_py", "exec"), ns)
    return ns


def sse(*events):
    out = []
    for ev in events:
        out.append(b"data: " + json.dumps(ev).encode() + b"\n")
        out.append(b"\n")
    return out


# ---------------------------------------------------------------- proxy ----
class ProxyTranslation(unittest.TestCase):
    def setUp(self):
        self.p = load_proxy()

    def test_stream_with_reasoning_text_and_tool(self):
        lines = sse(
            {"type": "response.output_item.added", "item": {"type": "reasoning"}},
            {"type": "response.reasoning_summary_text.delta", "delta": "thinking"},
            {"type": "response.output_item.done", "item": {"type": "reasoning", "encrypted_content": "ENC"}},
            {"type": "response.output_item.added", "item": {"type": "message"}},
            {"type": "response.output_text.delta", "delta": "Hel"},
            {"type": "response.output_text.delta", "delta": "lo"},
            {"type": "response.output_item.done", "item": {"type": "message"}},
            {"type": "response.output_item.added", "item": {"type": "function_call", "call_id": "c1", "name": "Bash"}},
            {"type": "response.function_call_arguments.delta", "delta": '{"command":'},
            {"type": "response.function_call_arguments.delta", "delta": '"ls"}'},
            {"type": "response.output_item.done", "item": {"type": "function_call"}},
            {"type": "response.completed", "response": {"usage": {
                "input_tokens": 100, "output_tokens": 7, "input_tokens_details": {"cached_tokens": 40}}}},
        )
        msg, err = self.p["collect"](self.p["translate"](iter(lines), "gpt-x"))
        self.assertIsNone(err)
        kinds = [b["type"] for b in msg["content"]]
        self.assertEqual(kinds, ["thinking", "text", "tool_use"])
        think, text, tool = msg["content"]
        self.assertEqual(think["thinking"], "thinking")
        self.assertEqual(think["signature"], "cor1:" + base64.b64encode(b"ENC").decode())
        self.assertEqual(text["text"], "Hello")
        self.assertEqual(tool["input"], {"command": "ls"})
        self.assertEqual(tool["id"], "c1")
        self.assertEqual(msg["stop_reason"], "tool_use")
        self.assertEqual(msg["usage"], {"input_tokens": 60, "cache_read_input_tokens": 40, "output_tokens": 7})

    def test_block_indices_and_stops_balance(self):
        lines = sse(
            {"type": "response.output_item.added", "item": {"type": "message"}},
            {"type": "response.output_text.delta", "delta": "a"},
            {"type": "response.output_item.added", "item": {"type": "message"}},   # no done in between
            {"type": "response.output_text.delta", "delta": "b"},
            {"type": "response.completed", "response": {}},
        )
        events = list(self.p["translate"](iter(lines), "m"))
        starts = [e["index"] for n, e in events if n == "content_block_start"]
        stops = [e["index"] for n, e in events if n == "content_block_stop"]
        self.assertEqual(starts, [0, 1])
        self.assertEqual(stops, [0, 1])
        self.assertEqual(events[-1][0], "message_stop")

    def test_arguments_only_on_done(self):
        lines = sse(
            {"type": "response.output_item.added", "item": {"type": "function_call", "call_id": "c", "name": "T"}},
            {"type": "response.output_item.done", "item": {"type": "function_call", "arguments": '{"a":1}'}},
            {"type": "response.completed", "response": {}},
        )
        msg, _ = self.p["collect"](self.p["translate"](iter(lines), "m"))
        self.assertEqual(msg["content"][0]["input"], {"a": 1})

    def test_incomplete_max_tokens(self):
        lines = sse({"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}})
        msg, _ = self.p["collect"](self.p["translate"](iter(lines), "m"))
        self.assertEqual(msg["stop_reason"], "max_tokens")

    def test_failure_and_early_end_are_errors(self):
        lines = sse({"type": "response.failed", "response": {"error": {"message": "boom"}}})
        _, err = self.p["collect"](self.p["translate"](iter(lines), "m"))
        self.assertEqual(err["error"]["message"], "boom")
        _, err = self.p["collect"](self.p["translate"](iter([]), "m"))
        self.assertIn("ended early", err["error"]["message"])


class ProxyRequestConversion(unittest.TestCase):
    def setUp(self):
        self.p = load_proxy()

    def test_reasoning_round_trips_through_signature(self):
        sig = "cor1:" + base64.b64encode(b"ENC").decode()
        items = self.p["convert_input"]([{"role": "assistant", "content": [
            {"type": "thinking", "thinking": "t", "signature": sig},
            {"type": "text", "text": "hi"}]}])
        self.assertEqual(items[0], {"type": "reasoning", "summary": [{"type": "summary_text", "text": "t"}],
                                    "encrypted_content": "ENC"})
        self.assertEqual(items[1]["content"], [{"type": "output_text", "text": "hi"}])

    def test_foreign_thinking_is_dropped(self):
        items = self.p["convert_input"]([{"role": "assistant", "content": [
            {"type": "thinking", "thinking": "t", "signature": "anthropic-sig"}]}])
        self.assertEqual(items, [])

    def test_system_role_and_tool_results(self):
        items = self.p["convert_input"]([
            {"role": "system", "content": "be brief"},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "c1", "name": "Read", "input": {"p": 1}}]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "c1", "is_error": True, "content": [
                    {"type": "text", "text": "nope"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QQ=="}}]},
                {"type": "text", "text": "next"}]},
        ])
        self.assertEqual(items[0]["role"], "developer")
        self.assertEqual(items[1], {"type": "function_call", "call_id": "c1", "name": "Read", "arguments": '{"p": 1}'})
        self.assertEqual(items[2], {"type": "function_call_output", "call_id": "c1", "output": "[tool error] nope"})
        self.assertEqual(items[3]["content"][0]["image_url"], "data:image/png;base64,QQ==")
        self.assertEqual(items[4]["content"], [{"type": "input_text", "text": "next"}])

    def test_tools_and_tool_choice(self):
        tools = self.p["convert_tools"]([
            {"name": "Bash", "description": "d", "input_schema": {"type": "object"}},
            {"type": "web_search_20250305", "name": "web_search"}])
        self.assertEqual([t["name"] for t in tools], ["Bash"])
        tc = self.p["convert_tool_choice"]
        self.assertEqual(tc(None), "auto")
        self.assertEqual(tc({"type": "any"}), "required")
        self.assertEqual(tc({"type": "tool", "name": "Bash"}), {"type": "function", "name": "Bash"})

    def test_build_request(self):
        uid = json.dumps({"session_id": "11111111-2222-3333-4444-555555555555"})
        body = {"model": "chatgpt:gpt-6-sol", "system": [{"type": "text", "text": "S"}],
                "messages": [], "output_config": {"effort": "high"}, "metadata": {"user_id": uid},
                "tool_choice": {"type": "auto", "disable_parallel_tool_use": True}}
        req = self.p["build_request"](body)
        self.assertEqual(req["model"], "gpt-6-sol")
        self.assertEqual(req["instructions"], "S")
        self.assertEqual(req["reasoning"]["effort"], "high")
        self.assertFalse(req["parallel_tool_calls"])
        self.assertEqual(req["prompt_cache_key"], self.p["build_request"](body)["prompt_cache_key"])
        body["reasoning"] = {"effort": "max"}   # claude-or's EXTRA_BODY wins over output_config
        self.assertEqual(self.p["build_request"](body)["reasoning"]["effort"], "max")

    def test_session_id(self):
        sid = "11111111-2222-3333-4444-555555555555"
        f = self.p["session_id"]
        self.assertEqual(f({"metadata": {"user_id": json.dumps({"session_id": sid})}}), sid)
        self.assertEqual(f({"metadata": {"user_id": "user_abc_account__session_" + sid}}), sid)
        self.assertIsNone(f({"metadata": {"user_id": json.dumps({"session_id": "../../etc"})}}))
        self.assertIsNone(f({}))


class ProxySessionFiles(unittest.TestCase):
    def setUp(self):
        self.p = load_proxy()
        self.tmp = tempfile.mkdtemp()
        self.p["SESS_DIR"] = self.tmp

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_record_accumulates(self):
        self.p["record"]("sess-0001", {"input_tokens": 10, "output_tokens": 2, "cost": 0.5})
        self.p["record"]("sess-0001", {"input_tokens": 5, "cost": 0.25})
        st = json.load(open(os.path.join(self.tmp, "sess-0001.json")))
        self.assertEqual((st["input_tokens"], st["output_tokens"], st["requests"]), (15, 2, 2))
        self.assertAlmostEqual(st["cost_usd"], 0.75)

    def test_record_opencode_sums_allowance_not_cost(self):
        self.p["MODE"] = "opencode"
        u = {"input_tokens": 10, "output_tokens": 2, "cost": 0,
             "opencode": {"billing_source": "go", "allowance": 0.25}}
        self.p["record"]("sess-0002", u)
        self.p["record"]("sess-0002", dict(u, opencode={"allowance": 0.5}))
        st = json.load(open(os.path.join(self.tmp, "sess-0002.json")))
        self.assertAlmostEqual(st["allowance_usd"], 0.75)
        self.assertNotIn("cost_usd", st)
        self.assertEqual(st["input_tokens"], 20)

    def test_prune_removes_only_old_files(self):
        old, new = os.path.join(self.tmp, "old.json"), os.path.join(self.tmp, "new.json")
        for p in (old, new):
            open(p, "w").write("{}")
        t = time.time() - 31 * 86400
        os.utime(old, (t, t))
        self.p["prune_sessions"]()
        self.assertEqual(os.listdir(self.tmp), ["new.json"])


class ProxyAntigravity(unittest.TestCase):
    """Anthropic Messages <-> Cloud Code Assist (Gemini) conversion."""
    def setUp(self):
        self.p = load_proxy()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_build_request(self):
        body = {
            "model": "antigravity:gemini-4-hydrogen",
            "system": [{"type": "text", "text": "SYS"}],
            "max_tokens": 32000,
            "output_config": {"effort": "high"},
            "tool_choice": {"type": "tool", "name": "Bash"},
            "tools": [
                {"name": "Bash", "description": "d",
                 "input_schema": {"type": "object", "properties": {"cmd": {"type": "string"}}}},
                {"type": "web_search_20250305", "name": "web_search"}],
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": [
                    {"type": "thinking", "thinking": "why", "signature": "agt1:SIG"},
                    {"type": "tool_use", "id": "c1", "name": "Bash", "input": {"cmd": "ls"}}]},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "c1", "content": [
                        {"type": "text", "text": "out"},
                        {"type": "image", "source": {"type": "base64",
                                                     "media_type": "image/png", "data": "QQ=="}}]}]},
            ],
        }
        req = self.p["ag_build_request"](body, "proj")
        # prefix stripped, and the bare Hydrogen ID becomes its high tier
        self.assertEqual(req["model"], "gemini-4-hydrogen-high")
        self.assertEqual(req["project"], "proj")
        self.assertEqual(req["requestType"], "agent")
        r = req["request"]
        self.assertNotIn("systemInstruction", r)   # the backend 429s on it
        self.assertEqual([c["role"] for c in r["contents"]], ["user", "model", "user"])
        self.assertEqual(r["contents"][0]["parts"], [{"text": "SYS"}, {"text": "hi"}])
        self.assertEqual(r["contents"][1]["parts"][0],
                         {"text": "why", "thought": True, "thoughtSignature": "SIG"})
        self.assertEqual(r["contents"][1]["parts"][1]["functionCall"],
                         {"name": "Bash", "args": {"cmd": "ls"}, "id": "c1"})
        fr = r["contents"][2]["parts"][0]["functionResponse"]
        self.assertEqual((fr["name"], fr["id"], fr["response"]["output"]), ("Bash", "c1", "out"))
        self.assertEqual(fr["parts"], [{"inlineData": {"mimeType": "image/png", "data": "QQ=="}}])
        self.assertEqual([d["name"] for d in r["tools"][0]["functionDeclarations"]], ["Bash"])
        self.assertEqual(r["toolConfig"]["functionCallingConfig"],
                         {"mode": "ANY", "allowedFunctionNames": ["Bash"]})
        self.assertEqual(r["generationConfig"]["maxOutputTokens"], 32000)
        # Sonar takes the tier as a thinking level.
        self.assertEqual(r["generationConfig"]["thinkingConfig"],
                         {"thinkingLevel": "HIGH", "includeThoughts": True})

    def test_effort_selects_hydrogen_tier(self):
        f = self.p["ag_build_request"]
        for effort, tier in (("low", "LOW"), ("medium", "MEDIUM"), ("high", "HIGH"),
                             ("xhigh", "XHIGH"), ("max", "XHIGH"), ("minimal", "LOW")):
            req = f({"model": "antigravity:gemini-4-hydrogen", "messages": [],
                     "output_config": {"effort": effort}}, "")
            self.assertEqual(req["model"], "gemini-4-hydrogen-" + tier.lower())
            self.assertEqual(req["request"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], tier)
        req = f({"model": "antigravity:gemini-4-hydrogen", "messages": []}, "")
        self.assertEqual(req["model"], "gemini-4-hydrogen-high")   # bare means high
        self.assertEqual(req["request"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "HIGH")

    def test_user_agent_is_cli_style(self):
        # A generic User-Agent gets only Hydrogen; the CLI string exposes Neon.
        self.assertTrue(self.p["ag_headers"]("x")["User-Agent"].startswith("antigravity/cli/"))

    def test_function_call_signature_is_on_the_part(self):
        p = self.p
        p["AG_CALL_SIGS"]["c1"] = "SIG"
        contents = p["ag_contents"]({"messages": [{"role": "assistant", "content": [
            {"type": "tool_use", "id": "c1", "name": "T", "input": {}}]}]})
        self.assertEqual(contents[0]["parts"][0],
                         {"functionCall": {"name": "T", "args": {}, "id": "c1"},
                          "thoughtSignature": "SIG"})

    def test_system_moves_to_user_turn(self):
        req = self.p["ag_build_request"]({
            "model": "antigravity:gemini-4-hydrogen-high", "system": "x-anthropic-billing-header: c\nSYS",
            "messages": [{"role": "user", "content": "hi"}]}, "")
        self.assertNotIn("systemInstruction", req["request"])
        self.assertEqual(req["request"]["contents"],
                         [{"role": "user", "parts": [{"text": "x-anthropic-billing-header: c\nSYS"},
                                                     {"text": "hi"}]}])

    def test_tool_schema_is_gemini_safe(self):
        schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "properties": {
                "cmd": {"type": ["string", "null"], "description": "d"},
                "n": {"type": "integer", "exclusiveMinimum": 0, "minimum": 1},
                "mode": {"enum": ["a", "b"]},
                "list": {"type": "array", "items": {"type": "string"}},
                "ref": {"$ref": "#/$defs/X"},
            },
            "required": ["cmd", "missing"],
            "$defs": {"X": {"type": "object", "properties": {"y": {"type": "number"}}}},
            "additionalProperties": False,
        }
        out = self.p["ag_schema"](schema)
        self.assertNotIn("$schema", out)
        self.assertNotIn("$defs", out)
        self.assertNotIn("additionalProperties", out)
        self.assertEqual(out["properties"]["cmd"], {"type": "string", "nullable": True, "description": "d"})
        self.assertEqual(out["properties"]["n"], {"type": "integer", "minimum": 1})
        self.assertEqual(out["properties"]["ref"], {"type": "object", "properties": {"y": {"type": "number"}}})
        self.assertEqual(out["required"], ["cmd"])   # "missing" has no property
        tools = self.p["ag_tools"]([{"name": "T", "input_schema": schema}])[0]["functionDeclarations"]
        self.assertNotIn("$schema", tools[0]["parameters"])

    def test_effort_maps_to_gemini_thinking_level(self):
        f = self.p["ag_effort"]
        self.assertEqual([f({"reasoning": {"effort": e}})
                          for e in ("low", "medium", "high", "xhigh", "max", "nope")],
                         ["LOW", "MEDIUM", "HIGH", "XHIGH", "XHIGH", ""])
        self.assertEqual(f({"output_config": {"effort": "medium"}}), "MEDIUM")

    def test_translate_thinking_text_tool_and_usage(self):
        lines = sse(
            {"response": {"candidates": [{"content": {"parts": [
                {"text": "plan", "thought": True, "thoughtSignature": "SG"}]}}]}},
            {"response": {"candidates": [{"content": {"parts": [{"text": "Hello "}]}}],
                          "usageMetadata": {"promptTokenCount": 100, "cachedContentTokenCount": 40,
                                            "candidatesTokenCount": 7, "thoughtsTokenCount": 3}}},
            {"response": {"candidates": [{"content": {"parts": [{"text": "world"}]}}]}},
            {"response": {"candidates": [{"content": {"parts": [{
                "functionCall": {"name": "Bash", "args": {"cmd": "ls"}, "id": "c1"},
                "thoughtSignature": "FS"}]}, "finishReason": "STOP"}]}},
        )
        msg, err = self.p["collect"](self.p["ag_translate"](iter(lines), "gemini-4-hydrogen"))
        self.assertIsNone(err)
        self.assertEqual([b["type"] for b in msg["content"]], ["thinking", "text", "tool_use"])
        think, text, tool = msg["content"]
        self.assertEqual(think["thinking"], "plan")
        self.assertEqual(think["signature"], "agt1:SG")
        self.assertEqual(text["text"], "Hello world")
        self.assertEqual((tool["id"], tool["name"], tool["input"]), ("c1", "Bash", {"cmd": "ls"}))
        self.assertEqual(msg["stop_reason"], "tool_use")
        self.assertEqual(msg["usage"], {"input_tokens": 60, "cache_read_input_tokens": 40,
                                        "output_tokens": 10})
        self.assertEqual(self.p["AG_CALL_SIGS"]["c1"], "FS")   # echoed on the next request

    def test_handler_calls_cloud_code_and_streams_anthropic_events(self):
        import http.server, threading, urllib.request
        seen = []

        class Up(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.path, dict(self.headers.items()), json.loads(data)))
                chunk = {"response": {
                    "candidates": [{"content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP"}],
                    "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 2}}}
                out = b"data: " + json.dumps(chunk).encode() + b"\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Up)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        p = self.p
        p.update(MODE="antigravity", SECRET="tok", SESS_DIR=os.path.join(self.tmp, "sessions"),
                 AG_STREAM="http://127.0.0.1:%d/v1internal:streamGenerateContent?alt=sse"
                           % up.server_address[1])
        p["ag_credentials"] = lambda force=False: "access"
        p["ag_project_id"] = lambda access: "proj"
        proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), p["Handler"])
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(lambda: [s.shutdown() for s in (up, proxy)])

        sid = "11111111-2222-3333-4444-555555555555"
        body = {"model": "antigravity:gemini-4-hydrogen", "stream": True,
                "output_config": {"effort": "high"}, "messages": [{"role": "user", "content": "yo"}],
                "metadata": {"user_id": json.dumps({"session_id": sid})}}
        req = urllib.request.Request("http://127.0.0.1:%d/v1/messages" % proxy.server_address[1],
                                     json.dumps(body).encode(),
                                     {"Authorization": "Bearer tok", "Content-Type": "application/json"})
        out = urllib.request.urlopen(req, timeout=5).read().decode()
        self.assertIn("message_stop", out)
        self.assertIn('"text_delta"', out)
        path, headers, sent = seen[0]
        self.assertIn("streamGenerateContent", path)
        self.assertEqual({k.lower(): v for k, v in headers.items()}["authorization"], "Bearer access")
        self.assertEqual(sent["project"], "proj")
        self.assertEqual(sent["model"], "gemini-4-hydrogen-high")
        self.assertEqual(sent["request"]["contents"], [{"role": "user", "parts": [{"text": "yo"}]}])
        self.assertEqual(sent["request"]["generationConfig"]["thinkingConfig"]["thinkingLevel"], "HIGH")
        st = json.load(open(os.path.join(self.tmp, "sessions", sid + ".json")))
        self.assertEqual((st["input_tokens"], st["output_tokens"]), (12, 2))

    def test_keyring_spec_parsing(self):
        p = self.p
        p["AG_KEYRING"] = "service=gemini,username=antigravity"
        self.assertEqual(p["ag_keyring_args"](), ["service", "gemini", "username", "antigravity"])
        p["AG_KEYRING"] = "service=gemini,bad,account=x"
        self.assertEqual(p["ag_keyring_args"](), ["service", "gemini", "account", "x"])
        p["AG_KEYRING"] = ""
        self.assertEqual(p["ag_keyring_args"](), [])

    def test_token_doc_parsing_and_project_hint(self):
        p = self.p
        p["AG_PROJECT_HINT"] = ""
        p["AG_PROJECT"] = {"id": None, "tier": ""}
        tok = {"access_token": "a", "refresh_token": "r", "expiry": "2030-01-01T00:00:00Z"}
        p["AG_AUTH_FILE"] = os.path.join(self.tmp, "antigravity-oauth-token")
        for doc in ({"token": tok, "auth_method": "consumer"}, tok):
            self.assertEqual(p["ag_token_doc"](doc)["access_token"], "a")
        self.assertGreater(p["ag_expiry"](tok), time.time())
        self.assertEqual(p["ag_expiry"]({"expiry": "not-a-date"}), 0)
        with open(os.path.join(self.tmp, "settings.json"), "w") as f:
            json.dump({"gcp": {"project": "proj-1"}}, f)
        self.assertEqual(p["ag_project_id"]("unused"), "proj-1")
        self.assertEqual(p["AG_PROJECT"]["id"], "proj-1")


class ProxyRouter(unittest.TestCase):
    """--subagents: OpenRouter IDs go to OpenRouter, Claude IDs to Anthropic."""
    def setUp(self):
        self.p = load_proxy()

    def test_or_route(self):
        self.p["ROUTES"] = {"deepseek/x": {"provider": "morph/fp8"}}
        r = self.p["or_route"]
        self.assertIsNone(r("claude-sonnet-5-5"))
        self.assertIsNone(r(None))
        self.assertEqual(r("deepseek/x"), {"provider": "morph/fp8"})
        self.assertEqual(r("x-ai/other"), {})   # unknown slash ID: OpenRouter, no extras

    def test_fold_tool_changes(self):
        defn = {"name": "mcp__late", "description": "d", "input_schema": {"type": "object"}}
        body = {"tools": [{"name": "Bash"}, {"name": "mcp__gone"}], "messages": [
            {"role": "user", "content": [
                {"type": "text", "text": "hi"},
                {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": defn}},
                {"type": "tool_removal", "tool": {"type": "tool_reference", "name": "mcp__gone"}}]},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": [
                {"type": "tool_addition", "tool": {"type": "tool_reference", "name": "Bash"}}]}]}
        self.p["fold_tool_changes"](body)
        self.assertEqual([t["name"] for t in body["tools"]], ["Bash", "mcp__late"])
        self.assertEqual(body["messages"][0]["content"], [{"type": "text", "text": "hi"}])
        self.assertEqual(body["messages"][2]["content"][0]["type"], "text")   # never left empty

    def test_fold_without_changes_leaves_body(self):
        body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "x"}]}]}
        self.p["fold_tool_changes"](body)
        self.assertNotIn("tools", body)

    def test_router_body(self):
        body = {"max_tokens": 32000, "reasoning": {"summary": "auto"}, "output_config": {"effort": "medium"},
                "messages": []}
        out = self.p["router_body"](body, {"provider": "morph/fp8", "effort": "high", "max_out": 16000})
        self.assertEqual(out["provider"], {"data_collection": "deny", "only": ["morph/fp8"], "allow_fallbacks": False})
        self.assertEqual(out["reasoning"], {"summary": "auto", "effort": "high"})
        # A disagreeing output_config.effort is refused by OpenRouter as a mid-conversation change.
        self.assertEqual(out["output_config"], {"effort": "high"})
        self.assertEqual(out["max_tokens"], 16000)
        out = self.p["router_body"]({"max_tokens": 100}, {})
        self.assertEqual(out, {"max_tokens": 100, "provider": {"data_collection": "deny"}})

    def test_handler_routes_and_swaps_credentials(self):
        import http.server, threading, urllib.error, urllib.request
        seen = []

        class Up(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.server.name, dict(self.headers.items()), json.loads(data)))
                out = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        servers = []
        for name in ("anthropic", "openrouter"):
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Up)
            srv.name = name
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            servers.append(srv)
        self.p.update(MODE="router", SECRET="tok", UP_KEY="sk-or-test", ROUTES={"deepseek/x": {"provider": "morph/fp8"}},
                      ANTH_BASE="http://127.0.0.1:%d" % servers[0].server_address[1],
                      OR_BASE="http://127.0.0.1:%d" % servers[1].server_address[1])
        proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.p["Handler"])
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        servers.append(proxy)
        self.addCleanup(lambda: [s.shutdown() for s in servers])

        def post(model, token="tok"):
            h = {"Authorization": "Bearer sk-ant-oat-login", "Content-Type": "application/json"}
            if token:
                h["x-claude-or-token"] = token
            req = urllib.request.Request("http://127.0.0.1:%d/v1/messages" % proxy.server_address[1],
                                         json.dumps({"model": model, "messages": []}).encode(), h)
            try:
                return urllib.request.urlopen(req, timeout=5).status
            except urllib.error.HTTPError as e:
                return e.code

        self.assertEqual(post("claude-sonnet-5-5"), 200)
        self.assertEqual(post("deepseek/x"), 200)
        self.assertEqual(post("deepseek/x", token=None), 401)
        self.assertEqual(len(seen), 2)
        (n1, h1, b1), (n2, h2, b2) = seen
        h1 = {k.lower(): v for k, v in h1.items()}
        h2 = {k.lower(): v for k, v in h2.items()}
        self.assertEqual(n1, "anthropic")
        self.assertEqual(h1["authorization"], "Bearer sk-ant-oat-login")   # the Claude login, as sent
        self.assertNotIn("x-claude-or-token", h1)
        self.assertNotIn("provider", b1)
        self.assertEqual(n2, "openrouter")
        self.assertEqual(h2["authorization"], "Bearer sk-or-test")         # never the Claude login
        self.assertNotIn("x-claude-or-token", h2)
        self.assertTrue(h2["x-session-id"].startswith("claude-or-"))
        self.assertEqual(b2["provider"]["only"], ["morph/fp8"])


    def test_router_body_inference_route(self):
        # Extras from the main model's CLAUDE_CODE_EXTRA_BODY reach subagent requests
        # in `claude-or deepseek --subagents`; inference.net refuses `provider`.
        body = {"model": "openai/gpt-6-luna", "max_tokens": 200000, "provider": {"only": ["morph/fp8"]},
                "reasoning": {"effort": "high"}, "output_config": {"effort": "high"}, "messages": []}
        out = self.p["router_body"](body, {"upstream": "inference", "model": "gpt-6-luna",
                                           "effort": "medium", "max_out": 128000})
        self.assertEqual(out, {"model": "gpt-6-luna", "max_tokens": 128000,
                               "output_config": {"effort": "medium"}, "messages": []})

    def test_router_body_drops_main_effort_without_route_effort(self):
        out = self.p["router_body"]({"reasoning": {"effort": "high"}}, {})
        self.assertNotIn("reasoning", out)

    def test_main_backend_reroutes_only_listed_agent_models(self):
        import http.server, threading, urllib.request
        seen = []

        class Up(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.server.name, {k.lower(): v for k, v in self.headers.items()}, json.loads(data)))
                out = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        servers = []
        for name in ("openrouter", "inference"):
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Up)
            srv.name = name
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            servers.append(srv)
        self.p.update(MODE="openrouter", SECRET="tok", UP_KEY="sk-or-main", IN_KEY="in-key",
                      ROUTES={"openai/gpt-6-luna": {"upstream": "inference", "model": "gpt-6-luna"}},
                      OR_BASE="http://127.0.0.1:%d" % servers[0].server_address[1],
                      IN_BASE="http://127.0.0.1:%d" % servers[1].server_address[1])
        self.p["UP_BASE"]["openrouter"] = self.p["OR_BASE"]
        proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.p["Handler"])
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        servers.append(proxy)
        self.addCleanup(lambda: [s.shutdown() for s in servers])

        def post(model):
            req = urllib.request.Request("http://127.0.0.1:%d/v1/messages" % proxy.server_address[1],
                                         json.dumps({"model": model, "provider": {"only": ["morph"]},
                                                     "messages": []}).encode(),
                                         {"Authorization": "Bearer tok", "Content-Type": "application/json"})
            return urllib.request.urlopen(req, timeout=5).status

        self.assertEqual(post("deepseek/deepseek-v4.1-flash-1214"), 200)
        self.assertEqual(post("openai/gpt-6-luna"), 200)
        (n1, h1, b1), (n2, h2, b2) = seen
        self.assertEqual((n1, h1["authorization"], b1["provider"]), ("openrouter", "Bearer sk-or-main", {"only": ["morph"]}))
        self.assertEqual((n2, h2["authorization"], b2["model"]), ("inference", "Bearer in-key", "gpt-6-luna"))
        self.assertNotIn("provider", b2)

# --------------------------------------------------------------- launch ----
FAKE_CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys
if sys.argv[1:2] == ["--version"]:
    with open(os.environ["FAKE_CLAUDE_VERSIONS"], "a") as f:
        f.write("x")
    print(os.environ.get("FAKE_CLAUDE_VERSION", "0.0.1") + " (Claude Code)")
    sys.exit(0)
keep = [k for k in os.environ if k.startswith(("CLAUDE_CODE_", "ANTHROPIC_MODEL", "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_CUSTOM_HEADERS"))]
with open(os.environ["FAKE_CLAUDE_OUT"], "w") as f:
    json.dump({"argv": sys.argv[1:], "env": {k: os.environ[k] for k in keep}}, f)
"""


FAKE_SECRET_TOOL = r"""#!/bin/sh
if [ "$1" = "lookup" ]; then
  printf '%s' '{"token":{"access_token":"a","refresh_token":"r","expiry":"2030-01-01T00:00:00Z"},"auth_method":"consumer"}'
  exit 0
fi
if [ "$1" = "store" ]; then
  cat > "${FAKE_SECRET_TOOL_OUT:-/dev/null}"
  exit 0
fi
exit 1
"""


class Launch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.cache = os.path.join(self.tmp, "cache", "claude-or")
        self.config = os.path.join(self.tmp, "config", "claude-or")
        for d in (self.home, self.cache, self.config, os.path.join(self.tmp, "bin"), os.path.join(self.tmp, "app")):
            os.makedirs(d)
        self.script = os.path.join(self.tmp, "app", "claude-or")
        shutil.copy(SCRIPT, self.script)          # no .env or system-prompt.md beside it
        fake = os.path.join(self.tmp, "bin", "claude")
        open(fake, "w").write(FAKE_CLAUDE)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        self.out = os.path.join(self.tmp, "claude.json")
        self.versions = os.path.join(self.tmp, "versions")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("CLAUDE_CODE_", "CLAUDE_OR_", "ANTHROPIC_", "OPENROUTER_",
                                    "DEEPSEEK_", "OPENCODE_", "INFERENCENET_", "XDG_", "CODEX_"))}
        env.update(HOME=self.home, XDG_CACHE_HOME=os.path.dirname(self.cache),
                   XDG_CONFIG_HOME=os.path.dirname(self.config),
                   PATH=os.path.join(self.tmp, "bin") + os.pathsep + env.get("PATH", ""),
                   OPENROUTER_API_KEY="sk-or-test-not-a-key", CLAUDE_OR_STATUSLINE="0",
                   CLAUDE_OR_NO_VERSION_CHECK="1", CLAUDE_OR_SYSTEM_PROMPT="0",
                   CLAUDE_OR_ANTIGRAVITY_KEYRING="",   # never touch the real keyring
                   CLAUDE_OR_ANTIGRAVITY_AUTH="",
                   FAKE_CLAUDE_OUT=self.out, FAKE_CLAUDE_VERSIONS=self.versions)
        self.env = env

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_or(self, *args, stdin="", **env):
        e = dict(self.env, **env)
        return subprocess.run([self.script, *args], input=stdin, capture_output=True, text=True,
                              env=e, cwd=self.tmp, timeout=30)

    def launched(self):
        with open(self.out) as f:
            return json.load(f)

    def seed_endpoints(self, model, eps):
        d = os.path.join(self.cache, "endpoints")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, re.sub(r"[^A-Za-z0-9._-]", "_", model) + ".json"), "w") as f:
            json.dump(eps, f)

    def seed_antigravity(self):
        d = os.path.join(self.home, ".gemini", "antigravity-cli")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "antigravity-oauth-token"), "w") as f:
            json.dump({"token": {"access_token": "a", "refresh_token": "r",
                                 "expiry": "2030-01-01T00:00:00Z"},
                       "auth_method": "consumer"}, f)

    def seed_secret_tool(self):
        p = os.path.join(self.tmp, "bin", "secret-tool")
        with open(p, "w") as f:
            f.write(FAKE_SECRET_TOOL)
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)

    def body(self):
        return json.loads(self.launched()["env"]["CLAUDE_CODE_EXTRA_BODY"])

    def custom_headers(self):
        out = {}
        for line in self.launched()["env"].get("ANTHROPIC_CUSTOM_HEADERS", "").splitlines():
            name, _, value = line.partition(":")
            if name.strip():
                out[name.strip().lower()] = value.strip()
        return out

    # -- version and listing
    def test_version_matches_changelog(self):
        top = re.search(r"^\[(\d+\.\d+\.\d+)\]", open(os.path.join(ROOT, "changelog.txt")).read(), re.M)
        self.assertEqual(self.run_or("--version").stdout.strip(), "claude-or " + top.group(1))

    # -- status line
    def statusline_cmd(self, **env):
        r = self.run_or("gpt", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.launched()["argv"]
        if "--settings" not in argv:
            return None
        return json.loads(argv[argv.index("--settings") + 1])["statusLine"]["command"]

    def test_statusline_yields_to_user_settings_unless_forced(self):
        os.makedirs(os.path.join(self.home, ".claude"))
        with open(os.path.join(self.home, ".claude", "settings.json"), "w") as f:
            json.dump({"statusLine": {"type": "command", "command": "mine"}}, f)
        self.assertIsNone(self.statusline_cmd(CLAUDE_OR_STATUSLINE=""))
        self.assertIn("--statusline openrouter", self.statusline_cmd(CLAUDE_OR_STATUSLINE="force"))

    # -- --subagents (router mode)
    def test_subagents_default_is_deepseek_and_gpt_mini(self):
        r = self.run_or("--subagents", "-p", "hi")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.launched()
        argv = got["argv"]
        self.assertEqual(argv[0], "--agents")
        self.assertEqual(argv[2], "--settings")
        self.assertEqual(argv[4:], ["-p", "hi"])
        rows = json.loads(argv[3])["modelPicker"]["options"]
        self.assertEqual(rows, [
            {"model": "deepseek/deepseek-v4.1-flash-1214", "label": "deepseek (OpenRouter)",
             "description": "deepseek/deepseek-v4.1-flash-1214 via claude-or, morph/fp8",
             "behavesAs": "claude-sonnet-4-5"},
            {"model": "openai/gpt-6-luna", "label": "GPT-6 Luna (OpenRouter)",
             "description": "openai/gpt-6-luna via claude-or",
             "behavesAs": "claude-sonnet-4-5"}])
        agents = json.loads(argv[1])
        self.assertEqual(list(agents), ["deepseek", "gpt-mini"])
        self.assertEqual(agents["deepseek"]["model"], "deepseek/deepseek-v4.1-flash-1214")
        self.assertEqual(agents["gpt-mini"]["model"], "openai/gpt-6-luna")
        self.assertIn("GPT-6 Luna", agents["gpt-mini"]["description"])
        self.assertIn("deepseek (deepseek/deepseek-v4.1-flash-1214, provider morph/fp8, effort high)", r.stderr)
        self.assertIn("gpt-mini (openai/gpt-6-luna, effort medium)", r.stderr)
        env = got["env"]
        self.assertTrue(env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:"))
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", env)        # Claude Code keeps its own login
        self.assertNotIn("ANTHROPIC_MODEL", env)
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", env)
        self.assertRegex(self.custom_headers()["x-claude-or-token"], r"^[0-9a-f]{32}$")
        self.assertNotIn("--permission-mode", argv)

    def test_subagents_picker_yields_to_user_settings(self):
        r = self.run_or("--subagents", "--settings", "{}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["argv"].count("--settings"), 1)   # only the user's
        self.assertIn("not listed in /model", r.stderr)
        os.makedirs(os.path.join(self.home, ".claude"))
        with open(os.path.join(self.home, ".claude", "settings.json"), "w") as f:
            json.dump({"modelPicker": {"options": [{"model": "opus"}]}}, f)
        r = self.run_or("--subagents")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("--settings", self.launched()["argv"])
        self.assertIn("its own modelPicker", r.stderr)

    def test_subagents_friendly_label_follows_model(self):
        os.makedirs(self.config, exist_ok=True)
        with open(os.path.join(self.config, "aliases"), "w") as f:
            f.write("gpt-mini x-ai/grok-4.7\n")
        r = self.run_or("--subagents", "-p", "hi")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(self.launched()["argv"][3])["modelPicker"]["options"]
        self.assertEqual([row["label"] for row in rows],
                         ["deepseek (OpenRouter)", "gpt-mini (OpenRouter)"])

    def test_subagents_list_and_errors(self):
        r = self.run_or("--subagents", CLAUDE_OR_SUBAGENTS="gpt, deepseek@deepinfra/fp8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(list(json.loads(self.launched()["argv"][1])), ["gpt", "deepseek"])
        self.assertIn("provider deepinfra/fp8", r.stderr)
        r = self.run_or("--subagents", CLAUDE_OR_SUBAGENTS="all")
        self.assertNotIn("claude", json.loads(self.launched()["argv"][1]))
        r = self.run_or("--subagents", CLAUDE_OR_SUBAGENTS="chatgpt")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not an OpenRouter alias", r.stderr)
        r = self.run_or("--subagents", "--agents", "{}")
        self.assertEqual(r.returncode, 1)
        r = self.run_or("--subagents", OPENROUTER_API_KEY="")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OPENROUTER_API_KEY", r.stderr)

    # -- inference.net
    def seed_inference_models(self, *models):
        with open(os.path.join(self.cache, "inference-models.json"), "w") as f:
            json.dump([{"id": m, "context_length": c, "max_completion_tokens": o} for m, c, o in models], f)

    def test_inference_flag_moves_alias_to_inference_net(self):
        self.seed_inference_models(("deepseek-v4.1-flash-1214", 1040000, 943718))
        r = self.run_or("deepseek", "--inference", "-p", "hi", INFERENCENET_API_KEY="in-test")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.launched()
        env = got["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://api.inference.net")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "in-test")
        self.assertEqual(env["ANTHROPIC_MODEL"], "deepseek-v4.1-flash-1214")
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1040000")
        self.assertEqual(env["CLAUDE_CODE_AUTO_MODE_MODEL"], "claude-haiku-4-5")
        self.assertEqual(self.body(), {"output_config": {"effort": "high"}})   # no OpenRouter pin
        self.assertNotIn("--inference", got["argv"])
        self.assertIn("-p", got["argv"])
        self.assertIn("via inference.net", r.stderr)

    def test_inference_table_context_is_not_openrouters(self):
        self.seed_inference_models(("gpt-6-luna", 922000, 128000))
        r = self.run_or("gpt-mini", "--inference", INFERENCENET_API_KEY="in-test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "922000")

    def test_inference_errors(self):
        r = self.run_or("gpt", "--inference", INFERENCENET_API_KEY="in-test")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no inference.net model", r.stderr)
        r = self.run_or("deepseek@deepinfra", "--inference", INFERENCENET_API_KEY="in-test")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OpenRouter provider", r.stderr)
        r = self.run_or("deepseek", "--inference")
        self.assertEqual(r.returncode, 1)
        self.assertIn("INFERENCENET_API_KEY", r.stderr)

    def test_inference_env_default_leaves_unmapped_models_on_openrouter(self):
        self.seed_endpoints("openai/gpt-6.2-sol", [])
        r = self.run_or("gpt", CLAUDE_OR_INFERENCE="1", INFERENCENET_API_KEY="in-test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["ANTHROPIC_BASE_URL"], "https://openrouter.ai/api")
        self.assertIn("stays on OpenRouter", r.stderr)
        self.seed_inference_models(("deepseek-v4.1-flash-1214", 1040000, 943718))
        r = self.run_or("deepseek", "--no-inference", CLAUDE_OR_INFERENCE="1", INFERENCENET_API_KEY="in-test")
        self.assertEqual(self.launched()["env"]["ANTHROPIC_MODEL"], "deepseek/deepseek-v4.1-flash-1214")

    def test_inference_raw_model(self):
        self.seed_inference_models(("glm-5.3", 1048576, 943718))
        r = self.run_or("inference:glm-5.3", INFERENCENET_API_KEY="in-test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["ANTHROPIC_MODEL"], "glm-5.3")
        r = self.run_or("inference:glm-5.3@x", INFERENCENET_API_KEY="in-test")
        self.assertEqual(r.returncode, 1)

    def test_subagents_on_inference(self):
        r = self.run_or("--subagents", "--inference", "-p", "hi", INFERENCENET_API_KEY="in-test",
                        OPENROUTER_API_KEY="")
        self.assertEqual(r.returncode, 0, r.stderr)   # no OpenRouter key needed
        argv = self.launched()["argv"]
        self.assertEqual(argv[4:], ["-p", "hi"])
        rows = json.loads(argv[3])["modelPicker"]["options"]
        self.assertEqual([(x["label"], x["description"]) for x in rows],
                         [("deepseek (inference.net)", "deepseek-v4.1-flash-1214 via claude-or"),
                          ("GPT-6 Luna (inference.net)", "gpt-6-luna via claude-or")])
        self.assertIn("deepseek (deepseek-v4.1-flash-1214, inference.net, effort high)", r.stderr)
        r = self.run_or("--subagents", "--inference", CLAUDE_OR_SUBAGENTS="gpt", INFERENCENET_API_KEY="in-test")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no inference.net model for subagent 'gpt'", r.stderr)

    def test_model_then_subagents_adds_other_agent_types(self):
        r = self.run_or("deepseek", "--subagents", "-p", "hi")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.launched()
        argv, env = got["argv"], got["env"]
        agents = json.loads(argv[argv.index("--agents") + 1])
        self.assertEqual(list(agents), ["gpt-mini"])            # not the session's own model
        rows = json.loads(argv[argv.index("--settings") + 1])["modelPicker"]["options"]
        self.assertEqual([x["model"] for x in rows], ["openai/gpt-6-luna"])
        self.assertEqual(env["ANTHROPIC_MODEL"], "deepseek/deepseek-v4.1-flash-1214")
        self.assertNotIn("CLAUDE_CODE_SUBAGENT_MODEL", env)       # it would override the agents' models
        self.assertTrue(env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:"))   # proxy, even without status line
        self.assertIn("→ subagents: gpt-mini (openai/gpt-6-luna, effort medium)", r.stderr)
        self.assertIn("-p", argv)

    def test_model_then_subagents_merges_status_line_settings(self):
        r = self.run_or("deepseek", "--subagents", CLAUDE_OR_STATUSLINE="force")
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.launched()["argv"]
        self.assertEqual(argv.count("--settings"), 1)
        settings = json.loads(argv[argv.index("--settings") + 1])
        self.assertIn("statusLine", settings)
        self.assertIn("modelPicker", settings)

    def test_inference_model_then_subagents(self):
        self.seed_inference_models(("deepseek-v4.1-flash-1214", 1040000, 943718))
        r = self.run_or("deepseek", "--inference", "--subagents", INFERENCENET_API_KEY="in-test",
                        OPENROUTER_API_KEY="")
        self.assertEqual(r.returncode, 0, r.stderr)
        argv = self.launched()["argv"]
        self.assertEqual(list(json.loads(argv[argv.index("--agents") + 1])), ["gpt-mini"])
        self.assertIn("gpt-mini (gpt-6-luna, inference.net, effort medium)", r.stderr)

    # -- model choice
    def test_enter_at_picker_without_default_does_not_crash(self):
        r = self.run_or(stdin="\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("No model chosen", r.stderr)
        self.assertNotIn("bad array subscript", r.stderr)

    def test_enter_at_picker_uses_default(self):
        r = self.run_or(stdin="\n", CLAUDE_OR_DEFAULT_MODEL="gpt")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["ANTHROPIC_MODEL"], "openai/gpt-6.2-sol")

    def test_picker_number(self):
        self.run_or(stdin="3\n")
        self.assertEqual(self.launched()["env"]["ANTHROPIC_MODEL"], "x-ai/grok-4.7")

    def test_leading_flag_uses_default_and_keeps_args(self):
        r = self.run_or("-p", "hi", CLAUDE_OR_DEFAULT_MODEL="gpt")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.launched()
        self.assertEqual(got["env"]["ANTHROPIC_MODEL"], "openai/gpt-6.2-sol")
        self.assertEqual(got["argv"][-2:], ["-p", "hi"])

    def test_leading_wrapper_flag_with_default(self):
        self.run_or("--no-auto", CLAUDE_OR_DEFAULT_MODEL="gpt")
        self.assertIn("--dangerously-skip-permissions", self.launched()["argv"])

    def test_leading_flag_without_default_is_an_error(self):
        r = self.run_or("-p", "hi")
        self.assertEqual(r.returncode, 1)
        self.assertIn("CLAUDE_OR_DEFAULT_MODEL", r.stderr)

    def test_unknown_alias(self):
        r = self.run_or("nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Unknown alias", r.stderr)

    # -- DeepSeek's own API (`deepseek-api`, `deepseek:<model>`)
    def test_deepseek_api_alias(self):
        r = self.run_or("deepseek-api", "--auto", DEEPSEEK_API_KEY="sk-ds-test")
        self.assertEqual(r.returncode, 0, r.stderr)
        env = self.launched()["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://api.deepseek.com/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "sk-ds-test")
        self.assertEqual(env["ANTHROPIC_MODEL"], "deepseek-flash")
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1048576")
        self.assertEqual(env["CLAUDE_CODE_AUTO_MODE_MODEL"], "deepseek-flash")
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", env)
        self.assertIn("--permission-mode", self.launched()["argv"])
        self.assertNotIn("--dangerously-skip-permissions", self.launched()["argv"])

    def test_deepseek_api_skips_permissions_by_default(self):
        r = self.run_or("deepseek:deepseek-v4-pro", DEEPSEEK_API_KEY="sk-ds-test")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.launched()
        self.assertEqual(got["env"]["ANTHROPIC_MODEL"], "deepseek-v4-pro")
        self.assertEqual(got["env"]["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1048576")
        self.assertIn("--dangerously-skip-permissions", got["argv"])
        self.assertNotIn("--permission-mode", got["argv"])

    def test_deepseek_api_needs_its_key(self):
        r = self.run_or("deepseek-api")
        self.assertEqual(r.returncode, 1)
        self.assertIn("DEEPSEEK_API_KEY", r.stderr)

    def test_deepseek_api_rejects_provider_pin(self):
        r = self.run_or("deepseek-api@somewhere", DEEPSEEK_API_KEY="sk-ds-test")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OpenRouter-only", r.stderr)

    def test_deepseek_api_effort_uses_output_config(self):
        with open(os.path.join(self.config, "aliases"), "w") as f:
            f.write("ds  deepseek:deepseek-v4-pro  effort=high\n")
        r = self.run_or("ds", "--no-auto", DEEPSEEK_API_KEY="sk-ds-test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.body(), {"output_config": {"effort": "high"}})

    # -- OpenCode Go
    def seed_go_models(self, *models):
        with open(os.path.join(self.cache, "opencode-models.json"), "w") as f:
            json.dump([{"id": m, "limit": {"context": c, "output": o}} for m, c, o in models], f)

    def test_deepseek_go_alias(self):
        r = self.run_or("deepseek-go", OPENCODE_API_KEY="oc_sk_test")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.launched()
        env = got["env"]
        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://opencode.ai/inference/go/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "oc_sk_test")
        self.assertEqual(env["ANTHROPIC_MODEL"], "deepseek-v4.1-flash")
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1000000")
        self.assertEqual(env["CLAUDE_CODE_AUTO_MODE_MODEL"], "claude-haiku-5-5")
        self.assertEqual(self.body(), {"output_config": {"effort": "high"}})
        # auto mode stays the default here (Haiku is a real classifier)
        self.assertIn("--permission-mode", got["argv"])
        self.assertNotIn("--dangerously-skip-permissions", got["argv"])
        self.assertIn("OpenCode Go", r.stderr)

    def test_opencode_model_limits_come_from_go_model_list(self):
        self.seed_go_models(("kimi-k3", 1048576, 1048576), ("tiny", 128000, 16000))
        r = self.run_or("opencode:tiny", OPENCODE_API_KEY="oc_sk_test")
        self.assertEqual(r.returncode, 0, r.stderr)
        env = self.launched()["env"]
        self.assertEqual(env["ANTHROPIC_MODEL"], "tiny")
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "128000")
        self.assertEqual(env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], "16000")
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", env)

    def test_opencode_unknown_model_warns(self):
        self.seed_go_models(("kimi-k3", 1048576, 1048576))
        r = self.run_or("opencode:nope", OPENCODE_API_KEY="oc_sk_test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("not in OpenCode Go's model list", r.stderr)

    def test_opencode_needs_its_key(self):
        r = self.run_or("deepseek-go")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OPENCODE_API_KEY", r.stderr)

    def test_opencode_rejects_provider_pin(self):
        r = self.run_or("deepseek-go@somewhere", OPENCODE_API_KEY="oc_sk_test")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OpenRouter-only", r.stderr)

    def test_opencode_classifier_override(self):
        r = self.run_or("deepseek-go", OPENCODE_API_KEY="oc_sk_test",
                        CLAUDE_OR_CLASSIFIER_MODEL="opencode:deepseek-v4.1-flash")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["CLAUDE_CODE_AUTO_MODE_MODEL"], "deepseek-v4.1-flash")
        r = self.run_or("deepseek-go", OPENCODE_API_KEY="oc_sk_test",
                        CLAUDE_OR_CLASSIFIER_MODEL="anthropic/claude-haiku-5.5")
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs a Go model", r.stderr)

    def test_opencode_user_alias(self):
        with open(os.path.join(self.config, "aliases"), "w") as f:
            f.write("kimi-go  opencode:kimi-k3  context=1048576\n")
        r = self.run_or("kimi-go", OPENCODE_API_KEY="oc_sk_test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["ANTHROPIC_MODEL"], "kimi-k3")

    # -- Antigravity subscription
    def test_antigravity_alias(self):
        self.seed_antigravity()
        r = self.run_or("antigravity", "-p", "hi")
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.launched()
        env = got["env"]
        self.assertEqual(env["ANTHROPIC_MODEL"], "gemini-4-neon-xhigh")
        self.assertTrue(env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:"))
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1048576")
        self.assertEqual(env["CLAUDE_CODE_AUTO_MODE_MODEL"], "gemini-3.5-flash-lite")
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", env)   # the tier is in the model ID
        self.assertIn("--permission-mode", got["argv"])
        self.assertIn("Google Antigravity subscription", r.stderr)
        self.assertNotIn("reasoning effort", r.stderr)

    def test_antigravity_raw_model(self):
        self.seed_antigravity()
        r = self.run_or("antigravity:gemini-4-hydrogen", "--no-auto")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["ANTHROPIC_MODEL"], "gemini-4-hydrogen")
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", self.launched()["env"])

    def test_antigravity_needs_login(self):
        r = self.run_or("antigravity")
        self.assertEqual(r.returncode, 1)
        self.assertIn("No Antigravity login", r.stderr)

    def test_antigravity_keyring_login(self):
        self.seed_secret_tool()
        r = self.run_or("antigravity", "-p", "hi",
                        CLAUDE_OR_ANTIGRAVITY_KEYRING="service=gemini,username=antigravity")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["ANTHROPIC_MODEL"], "gemini-4-neon-xhigh")
        cache = os.path.join(self.cache, "antigravity-token.json")
        self.assertTrue(os.path.isfile(cache))
        self.assertEqual(stat.S_IMODE(os.stat(cache).st_mode), 0o600)
        with open(cache) as f:
            self.assertEqual(json.load(f)["token"]["refresh_token"], "r")

    def test_antigravity_rejects_provider_pin(self):
        self.seed_antigravity()
        r = self.run_or("antigravity@google")
        self.assertEqual(r.returncode, 1)
        self.assertIn("OpenRouter-only", r.stderr)

    def test_list_shows_antigravity(self):
        r = self.run_or("--list")
        self.assertIn("antigravity    antigravity:gemini-4-neon-xhigh", r.stdout)

    def test_antigravity_classifier_override(self):
        self.seed_antigravity()
        r = self.run_or("antigravity", CLAUDE_OR_CLASSIFIER_MODEL="antigravity:gemini-4-hydrogen-medium")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.launched()["env"]["CLAUDE_CODE_AUTO_MODE_MODEL"], "gemini-4-hydrogen-medium")
        r = self.run_or("antigravity", CLAUDE_OR_CLASSIFIER_MODEL="anthropic/claude-haiku-5.5")
        self.assertEqual(r.returncode, 1)
        self.assertIn("needs an Antigravity model", r.stderr)

    def test_list_shows_deepseek_api(self):
        r = self.run_or("--list")
        self.assertIn("deepseek-api", r.stdout)
        self.assertIn("deepseek:deepseek-flash", r.stdout)

    # -- CLAUDE_CODE_EXTRA_BODY
    def test_pin_and_effort_merge_into_user_body(self):
        r = self.run_or("deepseek", "--no-auto", CLAUDE_CODE_EXTRA_BODY='{"foo":1,"provider":{"sort":"price"}}')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.body(), {"foo": 1, "reasoning": {"effort": "high"}, "provider": {
            "sort": "price", "only": ["morph/fp8"], "allow_fallbacks": False}})

    def test_deepseek_ignores_stale_promo_cache(self):
        with open(os.path.join(self.cache, "deepseek-promo.json"), "w") as f:
            json.dump("deepinfra/fp8", f)
        r = self.run_or("deepseek", "--no-auto")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.body()["provider"]["only"], ["morph/fp8"])
        self.assertEqual(self.launched()["env"]["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "1048576")

    def test_explicit_deepseek_pin_overrides_morph(self):
        r = self.run_or("deepseek@deepinfra/fp8", "--no-auto")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.body()["provider"]["only"], ["deepinfra/fp8"])

    def test_deepseek_default_effort_is_high(self):
        # The alias default, not just the merge: max made DeepSeek think far too long.
        r = self.run_or("deepseek", "--no-auto")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.body()["reasoning"], {"effort": "high"})

    def test_gpt_mini_direct_has_no_default_effort(self):
        # --subagents gives gpt-mini medium; direct launches stay as before.
        r = self.run_or("gpt-mini", "--no-auto")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", self.launched()["env"])

    def test_invalid_user_body_with_pin_stops_launch(self):
        r = self.run_or("deepseek", "--no-auto", CLAUDE_CODE_EXTRA_BODY="not json")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not a JSON object", r.stderr)
        self.assertFalse(os.path.exists(self.out))

    def test_invalid_user_body_without_merge_passes_through(self):
        # --no-auto: no classifier, so no provider preference must be merged.
        self.run_or("gpt", "--no-auto", CLAUDE_CODE_EXTRA_BODY="not json")
        self.assertEqual(self.launched()["env"]["CLAUDE_CODE_EXTRA_BODY"], "not json")

    def test_unpinned_run_drops_inherited_provider(self):
        self.run_or("gpt", CLAUDE_CODE_EXTRA_BODY='{"provider":{"only":["x"]}}')
        provider = self.body()["provider"]
        self.assertNotIn("only", provider)
        self.assertEqual(provider, {"order": ["claude-on-aws"], "allow_fallbacks": True})

    # -- default classifier provider (claude-on-aws)
    def test_classifier_defaults_to_claude_on_aws(self):
        r = self.run_or("gpt")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.body(), {"provider": {"order": ["claude-on-aws"], "allow_fallbacks": True}})

    def test_classifier_provider_empty_disables_default(self):
        r = self.run_or("gpt", CLAUDE_OR_CLASSIFIER_PROVIDER="")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", self.launched()["env"])

    def test_named_classifier_model_sends_no_provider(self):
        r = self.run_or("gpt", CLAUDE_OR_CLASSIFIER_MODEL="anthropic/claude-sonnet-5.5")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", self.launched()["env"])

    def test_named_classifier_provider_wins(self):
        self.run_or("gpt", CLAUDE_OR_CLASSIFIER_PROVIDER="anthropic")
        self.assertEqual(self.body()["provider"], {"order": ["anthropic"], "allow_fallbacks": True})

    def test_no_auto_sends_no_classifier_provider(self):
        self.run_or("gpt", "--no-auto")
        self.assertNotIn("CLAUDE_CODE_EXTRA_BODY", self.launched()["env"])

    def test_odd_provider_and_effort_are_valid_json(self):
        self.run_or('x/y@we"ird', "--no-auto", CLAUDE_CODE_MAX_CONTEXT_TOKENS="1000",
                    CLAUDE_CODE_MAX_OUTPUT_TOKENS="1000")
        self.assertEqual(self.body()["provider"]["only"], ['we"ird'])

    # -- OpenRouter prompt-cache stickiness (x-session-id header)
    def test_openrouter_sends_session_header(self):
        r = self.run_or("gpt")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(self.custom_headers()["x-session-id"], r"^claude-or-[0-9a-f]{32}$")

    def test_session_header_differs_per_launch(self):
        self.run_or("gpt")
        first = self.custom_headers()["x-session-id"]
        self.run_or("gpt")
        self.assertNotEqual(first, self.custom_headers()["x-session-id"])

    def test_session_header_appends_to_user_headers(self):
        self.run_or("gpt", ANTHROPIC_CUSTOM_HEADERS="X-Mine: kept")
        self.assertEqual(self.custom_headers()["x-mine"], "kept")
        self.assertIn("x-session-id", self.custom_headers())

    def test_user_session_header_wins(self):
        for spelling in ("x-session-id: mine", "X-Session-Id : mine"):
            self.run_or("gpt", ANTHROPIC_CUSTOM_HEADERS=spelling)
            self.assertEqual(self.custom_headers(), {"x-session-id": "mine"})

    def test_deepseek_api_adds_no_session_header(self):
        self.run_or("deepseek-api", DEEPSEEK_API_KEY="sk-ds-test")
        self.assertNotIn("ANTHROPIC_CUSTOM_HEADERS", self.launched()["env"])

    # -- auto mode classifier pin (from seeded endpoint cache, no network)
    def test_auto_mode_adds_classifier_provider(self):
        self.seed_endpoints("deepseek/deepseek-v4.1-flash-1214", [{"tag": "morph/fp8", "provider_name": "Morph"}])
        self.seed_endpoints("anthropic/claude-haiku-5.5",
                            [{"tag": "anthropic", "provider_name": "Anthropic"},
                             {"tag": "claude-on-aws", "provider_name": "Claude Platform on AWS"}])
        r = self.run_or("deepseek")
        self.assertEqual(r.returncode, 0, r.stderr)
        # The default classifier provider (claude-on-aws) joins the allow-list.
        self.assertEqual(self.body()["provider"]["only"], ["morph/fp8", "claude-on-aws"])
        self.assertIn("--permission-mode", self.launched()["argv"])

    # -- user aliases file
    def test_user_aliases(self):
        with open(os.path.join(self.config, "aliases"), "w") as f:
            f.write("# mine\n"
                    "mine   vendor/model-a@prov  context=5000 effort=high\n"
                    "gpt    openai/other\n"
                    "bad!   x/y\n"
                    "nomodel justaword\n")
        r = self.run_or("--list")
        self.assertIn("mine           vendor/model-a@prov", r.stdout)
        self.assertIn("openai/other", r.stdout)
        self.assertIn("bad alias name", r.stderr)
        self.assertIn("not a model ID", r.stderr)

        r = self.run_or("mine", "--no-auto")
        self.assertEqual(r.returncode, 0, r.stderr)
        env = self.launched()["env"]
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "5000")
        self.assertEqual(json.loads(env["CLAUDE_CODE_EXTRA_BODY"]),
                         {"provider": {"only": ["prov"], "allow_fallbacks": False}, "reasoning": {"effort": "high"}})

        # A replaced alias loses the built-in context (1050000) and is looked up instead.
        self.seed_endpoints("openai/other", [{"tag": "openai", "context_length": 12345, "max_completion_tokens": 8000}])
        self.run_or("gpt")
        env = self.launched()["env"]
        self.assertEqual(env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"], "12345")
        self.assertEqual(env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], "8000")

    def test_missing_explicit_aliases_file(self):
        r = self.run_or("gpt", CLAUDE_OR_ALIASES_FILE=os.path.join(self.tmp, "none"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("CLAUDE_OR_ALIASES_FILE not found", r.stderr)

    # -- cached version check
    def test_version_check_is_cached(self):
        for _ in range(2):
            r = self.run_or("gpt", CLAUDE_OR_NO_VERSION_CHECK="", FAKE_CLAUDE_VERSION="99.0.0")
            self.assertIn("newer than tested", r.stderr)
        self.assertEqual(open(self.versions).read(), "x")   # claude --version ran once

    # -- status line rendering (fresh cache, so no network)
    def test_statusline_render(self):
        with open(os.path.join(self.cache, "usage-openrouter.json"), "w") as f:
            json.dump({"t": time.time(), "data": {"credits": {"total_credits": 10, "total_usage": 2.5},
                                                  "key": {"limit": 50, "limit_remaining": 20, "limit_reset": "monthly"}}}, f)
        os.makedirs(os.path.join(self.cache, "sessions"))
        sid = "11111111-2222-3333-4444-555555555555"
        with open(os.path.join(self.cache, "sessions", sid + ".json"), "w") as f:
            json.dump({"cost_usd": 0.01234, "input_tokens": 80000,
                       "cache_read_input_tokens": 1000000, "output_tokens": 4000}, f)
        r = subprocess.run([self.script, "--statusline", "openrouter"], capture_output=True, text=True,
                           input=json.dumps({"session_id": sid, "model": {"display_name": "gpt-x"}}),
                           env=dict(self.env, ANTHROPIC_BASE_URL="http://127.0.0.1:1"), timeout=30)
        self.assertEqual(r.stdout.strip(),
                         "gpt-x · session $0.0123, 80k in (1.0M cached) + 4k out"
                         " · OpenRouter $7.50 credits left · key $20.00/$50 left (monthly)")

    def test_statusline_render_cost_only(self):
        with open(os.path.join(self.cache, "usage-openrouter.json"), "w") as f:
            json.dump({"t": time.time(), "data": {"credits": {"total_credits": 10, "total_usage": 2.5},
                                                  "key": {"limit": 50, "limit_remaining": 20,
                                                          "limit_reset": "monthly"}}}, f)
        os.makedirs(os.path.join(self.cache, "sessions"))
        sid = "11111111-2222-3333-4444-555555555555"
        with open(os.path.join(self.cache, "sessions", sid + ".json"), "w") as f:
            json.dump({"cost_usd": 0.01234}, f)   # record from before tokens were kept
        r = subprocess.run([self.script, "--statusline", "openrouter"], capture_output=True, text=True,
                           input=json.dumps({"session_id": sid, "model": {"display_name": "gpt-x"}}),
                           env=dict(self.env, ANTHROPIC_BASE_URL="http://127.0.0.1:1"), timeout=30)
        self.assertEqual(r.stdout.strip(),
                         "gpt-x · session $0.0123 · OpenRouter $7.50 credits left · key $20.00/$50 left (monthly)")

    def test_statusline_deepseek(self):
        with open(os.path.join(self.cache, "usage-deepseek.json"), "w") as f:
            json.dump({"t": time.time(), "data": {"balance": {"is_available": True, "balance_infos": [
                {"currency": "CNY", "total_balance": "110.00"},
                {"currency": "USD", "total_balance": "12.34"}]}}}, f)
        os.makedirs(os.path.join(self.cache, "sessions"))
        sid = "11111111-2222-3333-4444-555555555555"
        with open(os.path.join(self.cache, "sessions", sid + ".json"), "w") as f:
            json.dump({"backend": "deepseek", "input_tokens": 80000,
                       "cache_read_input_tokens": 1000000, "output_tokens": 4000}, f)
        r = subprocess.run([self.script, "--statusline", "deepseek"], capture_output=True, text=True,
                           input=json.dumps({"session_id": sid, "model": {"display_name": "deepseek-flash"}}),
                           env=dict(self.env, ANTHROPIC_BASE_URL="http://127.0.0.1:1"), timeout=30)
        self.assertEqual(r.stdout.strip(),
                         "deepseek-flash · session 80k in (1.0M cached) + 4k out · DeepSeek $12.34 left")

    def test_statusline_chatgpt(self):
        with open(os.path.join(self.cache, "usage-chatgpt.json"), "w") as f:
            json.dump({"t": time.time(), "data": {"plan_type": "plus", "rate_limit": {
                "primary_window": {"used_percent": 18, "limit_window_seconds": 18000,
                                   "reset_after_seconds": 3 * 3600 + 30, "reset_at": 2000000000},
                "secondary_window": {"used_percent": 3, "limit_window_seconds": 604800,
                                     "reset_after_seconds": 6 * 86400 + 30, "reset_at": 2000500000}}}}, f)
        os.makedirs(os.path.join(self.cache, "sessions"))
        sid = "11111111-2222-3333-4444-555555555555"
        with open(os.path.join(self.cache, "sessions", sid + ".json"), "w") as f:
            json.dump({"backend": "chatgpt", "input_tokens": 80000,
                       "cache_read_input_tokens": 1000000, "output_tokens": 4000}, f)
        r = subprocess.run([self.script, "--statusline", "chatgpt"], capture_output=True, text=True,
                           input=json.dumps({"session_id": sid, "model": {"display_name": "gpt-6-sol"}}),
                           env=dict(self.env, ANTHROPIC_BASE_URL="http://127.0.0.1:1"), timeout=30)
        self.assertEqual(r.stdout.strip(),
                         "gpt-6-sol · session 80k in (1.0M cached) + 4k out, +0% 5h · ChatGPT Plus"
                         " · 5h 18% used, resets 3h00m · week 3% used, resets 6d0h")

    def test_statusline_opencode(self):
        soon = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 2 * 3600 + 90))
        with open(os.path.join(self.cache, "usage-opencode.json"), "w") as f:
            json.dump({"t": time.time(), "data": {"go": {
                "rolling": {"status": "ok", "percent": 12, "resetsAt": soon},
                "weekly": {"status": "ok", "percent": 3},
                "monthly": {"status": "limited", "percent": 100}}}}, f)
        os.makedirs(os.path.join(self.cache, "sessions"))
        sid = "11111111-2222-3333-4444-555555555555"
        with open(os.path.join(self.cache, "sessions", sid + ".json"), "w") as f:
            json.dump({"backend": "opencode", "input_tokens": 80000, "cache_read_input_tokens": 1000000,
                       "output_tokens": 4000, "allowance_usd": 0.01234}, f)
        r = subprocess.run([self.script, "--statusline", "opencode"], capture_output=True, text=True,
                           input=json.dumps({"session_id": sid, "model": {"display_name": "deepseek-v4.1-flash"}}),
                           env=dict(self.env, ANTHROPIC_BASE_URL="http://127.0.0.1:1"), timeout=30)
        self.assertEqual(r.stdout.strip(),
                         "deepseek-v4.1-flash · session 80k in (1.0M cached) + 4k out, $0.0123 of allowance"
                         " · OpenCode Go · 5h 12% used, resets 2h01m · week 3% used"
                         " · month 100% used (limited)")

    def test_statusline_antigravity(self):
        soon = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 2 * 3600 + 90))
        with open(os.path.join(self.cache, "usage-antigravity.json"), "w") as f:
            json.dump({"t": time.time(), "data": {"tier": "google_ai_pro", "quota": {"groups": [
                {"displayName": "Gemini Models", "buckets": [
                    {"window": "gemini-5h", "remainingFraction": 0.88, "resetTime": soon},
                    {"window": "gemini-weekly", "remainingFraction": 0.97}]}]}}}, f)
        os.makedirs(os.path.join(self.cache, "sessions"))
        sid = "11111111-2222-3333-4444-555555555555"
        with open(os.path.join(self.cache, "sessions", sid + ".json"), "w") as f:
            json.dump({"backend": "antigravity", "input_tokens": 80000,
                       "cache_read_input_tokens": 1000000, "output_tokens": 4000}, f)
        r = subprocess.run([self.script, "--statusline", "antigravity"], capture_output=True, text=True,
                           input=json.dumps({"session_id": sid, "model": {"display_name": "gemini-4-hydrogen"}}),
                           env=dict(self.env, ANTHROPIC_BASE_URL="http://127.0.0.1:1"), timeout=30)
        self.assertEqual(r.stdout.strip(),
                         "gemini-4-hydrogen · session 80k in (1.0M cached) + 4k out"
                         " · Antigravity Google Ai Pro · 5h 12% used, resets 2h01m"
                         " · week 3% used")


# ------------------------------------------------------- go peak rules ----
class GoPeak(unittest.TestCase):
    RULE = {"when": {"utc_days": {"in": ["mon", "tue", "wed", "thu", "fri"]}, "any": [
        {"all": [{"utc_hours": {"gte": "01:00"}}, {"utc_hours": {"lt": "04:00"}}]},
        {"all": [{"utc_hours": {"gte": "06:00"}}, {"utc_hours": {"lt": "10:00"}}]}]}, "factor": 2}

    def setUp(self):
        import datetime, io
        self.dt = datetime
        self.tmp = tempfile.mkdtemp()
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Kolkata"
        time.tzset()
        src = embedded("usage_statusline_py").split("\ncached = None\n")[0]   # helpers only
        old_stdin, sys.stdin = sys.stdin, io.StringIO("{}")
        try:
            self.ns = {"__name__": "statusline"}
            exec(compile(src, "usage_statusline_py", "exec"), self.ns)
        finally:
            sys.stdin = old_stdin
        self.ns["cache_dir"] = self.tmp

    def tearDown(self):
        shutil.rmtree(self.tmp)
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def peak(self, rules, *when):
        with open(os.path.join(self.tmp, "opencode-models.json"), "w") as f:
            json.dump([{"id": "m", "cost": {"multipliers": rules}}], f)
        now = self.dt.datetime(*when, tzinfo=self.dt.timezone.utc)
        return self.ns["peak_part"]("m", now)

    def test_in_peak_shows_local_end(self):
        # Mon 2026-11-30 07:00 UTC = 12:30 IST; peak ends 10:00 UTC = 3:30 PM IST
        self.assertEqual(self.peak([self.RULE], 2026, 11, 30, 7, 0), "peak 2x until 3:30 PM IST")

    def test_off_peak_shows_next_start(self):
        # Mon 04:30 UTC: between windows, next one 06:00 UTC = 11:30 AM IST
        self.assertEqual(self.peak([self.RULE], 2026, 11, 30, 4, 30), "off-peak, 2x from 11:30 AM IST")
        # Fri 2026-12-04 12:00 UTC: next peak is Mon 01:00 UTC = 6:30 AM IST
        self.assertEqual(self.peak([self.RULE], 2026, 12, 4, 12, 0), "off-peak, 2x from Mon 6:30 AM IST")

    def test_date_rule_and_unknown_rules(self):
        date_rule = {"when": {"date": {"gte": "2026-12-01"}}, "factor": 2}
        self.assertEqual(self.peak([date_rule], 2026, 11, 30, 12, 0), "off-peak, 2x from tomorrow 5:30 AM IST")
        self.assertEqual(self.peak([date_rule], 2026, 12, 2, 12, 0), "peak 2x")
        self.assertIsNone(self.peak([{"when": {"moon_phase": "full"}, "factor": 3}], 2026, 11, 30, 7, 0))
        self.assertIsNone(self.peak([], 2026, 11, 30, 7, 0))


if __name__ == "__main__":
    unittest.main()
