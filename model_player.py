"""Player-configured Anthropic Messages driver for an already open game."""
import asyncio
import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx


INITIAL_OUTPUT_TOKENS = 8192
MAX_OUTPUT_TOKENS = 32768


def read_settings(path):
    import win32crypt
    sealed = path.read_bytes()
    _, clear = win32crypt.CryptUnprotectData(sealed, None, None, None, 1)
    fields = clear.decode().split("\n")
    if len(fields) == 4:
        fields.extend(["high", "0"])
    mode, base, model, key, effort, upgrades = fields
    if effort not in ("low", "high", "max") or upgrades not in ("0", "1"):
        raise ValueError("AI: check model settings")
    return mode, base, model, key, effort, upgrades == "1"


def load_provider(folder):
    mode, base, model, key, effort, upgrades = read_settings(folder.parent / "balatro-model.dat")
    url = urlsplit(base)
    local = url.hostname in {"localhost", "127.0.0.1", "::1"}
    if mode != "api" or not model or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("AI: check API address and model ID in settings")
    if url.scheme != "https" and not (url.scheme == "http" and local):
        raise ValueError("AI: use HTTPS, or HTTP on localhost")
    endpoint = base.rstrip("/")
    if url.hostname == "api.deepseek.com" and url.path.rstrip("/") in ("", "/v1", "/chat/completions", "/v1/chat/completions"):
        endpoint = f"{url.scheme}://{url.netloc}/anthropic"
    if endpoint.endswith("/chat/completions"):
        raise ValueError("AI: enter your provider's Anthropic Messages base URL in settings.")
    if not endpoint.endswith("/v1/messages"):
        endpoint += "/messages" if endpoint.endswith("/v1") else "/v1/messages"
    return endpoint, model, key, effort, upgrades


def elapsed_ms(start):
    return round((time.perf_counter() - start) * 1000, 1)


def public_move(row):
    """Recover only structured moves that cannot carry old custom rules or prose."""
    name, args = row["action"], row["arguments"]
    slot = r"(?:hand|joker|shop|pack|booster|consumable|voucher)[1-9]\d*"
    if name in ("play_hand", "discard", "select_hand"):
        cards = args.get("cards")
        if isinstance(cards, list) and all(type(i) is int and 1 <= i <= 999 for i in cards):
            return f"{name}({cards})"
    elif name == "choose":
        target = args.get("target")
        if isinstance(target, str) and re.fullmatch(
            slot + r"|select_blind|skip_blind|cash_out|next_round|reroll|buy|sell|use|open_pack|skip_pack|take|redeem", target
        ):
            return f"choose({target})"
    elif name == "reorder":
        pair = [args.get(k) for k in ("source", "destination")]
        if all(isinstance(k, str) and re.fullmatch(slot, k) for k in pair):
            return f"reorder({pair[0]}, {pair[1]})"


class RunConversation:
    """Build the provider's message history from the same events used for run recovery."""
    def __init__(self, model, host):
        self.model, self.host = model, host
        self.messages = []
        self.system = None
        self.same_provider = True

    def user(self, blocks):
        if self.messages and self.messages[-1]["role"] == "user":
            if self.messages[-1]["content"][-1:] == blocks:
                return
            self.messages[-1]["content"].extend(blocks)
        else:
            self.messages.append({"role": "user", "content": blocks})

    def result(self, text, error=False):
        last = self.messages[-1] if self.messages else {}
        calls = [b for b in last.get("content", []) if b["type"] == "tool_use"] if last.get("role") == "assistant" else []
        if calls:
            self.user([{"type": "tool_result", "tool_use_id": b["id"], "content": text, "is_error": error}
                       for b in calls])
        else:
            self.user([{"type": "text", "text": text}])

    def close_pending(self):
        if self.messages and self.messages[-1]["role"] == "assistant":
            self.result("The takeover was interrupted. The outcome is unconfirmed. Use the fresh table before acting.", True)

    def observe(self, row):
        event = row["event"]
        if event == "run_instructions":
            self.system = row["text"]
        elif event == "session_start":
            self.close_pending()
            self.same_provider = (row.get("model"), row.get("host")) == (self.model, self.host)
        elif event == "game_result":
            self.result(row["table"])
        elif event == "game_interrupted":
            self.result("Game tool interrupted; check the next table. " + row.get("detail", ""), True)
        elif event == "invalid_action":
            self.result("Invalid response. Use exactly one available game tool. No action was executed.", True)
        elif event == "session_end":
            self.close_pending()
        elif event in ("api_message", "api_body"):
            if event == "api_body":
                try:
                    message = json.loads(row["body"])
                    blocks = message["content"]
                except (ValueError, KeyError, TypeError):
                    return
                if row.get("status", 200) >= 400 or message.get("stop_reason") == "max_tokens":
                    return
            else:
                if row.get("stop_reason") == "max_tokens":
                    return
                blocks = row["content"]
            if not isinstance(blocks, list) or not blocks:
                return
            content = []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                kind = block.get("type")
                if kind in ("text", "tool_use"):
                    if kind == "tool_use" and not (block.get("id") and isinstance(block.get("input"), dict)):
                        content.append({"type": "text", "text": "Malformed tool call: " + json.dumps(block, ensure_ascii=False)})
                    else:
                        content.append(block)
                elif kind in ("thinking", "redacted_thinking"):
                    if self.same_provider:
                        content.append(block)
                    elif block.get("thinking"):
                        content.append({"type": "text", "text": "Earlier model's reasoning: " + block["thinking"]})
            if content:
                self.close_pending()
                self.messages.append({"role": "assistant", "content": content})


class RunLog:
    def __init__(self, folder, session, key, model=None, host=None, allow_upgrades=False):
        self.folder = folder
        self.session = session
        self.key = key
        self.allow_upgrades = allow_upgrades
        self.started = time.perf_counter()
        self.turn = 0
        self.attempt = 0
        self.directory = folder.parent / "logs" / "model-api"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.pending = self.directory / f"menu-{session}.jsonl"
        self.path = self.pending
        self.file = None
        self.conversation = RunConversation(model, host)
        self.bind_run()

    def bind_run(self):
        try:
            routing = (self.folder / "log-run").read_text("ascii").strip().split()
        except FileNotFoundError:
            return
        if len(routing) not in (2, 5) or routing[0] != self.session or not re.fullmatch(r"\d+-\d+-\d+", routing[1]):
            return
        target = self.directory / f"{routing[1]}.jsonl"
        if target == self.path:
            return
        from_menu = self.path == self.pending
        self.close()
        if from_menu and self.pending.exists():
            # A takeover can start at the menu and then continue an existing save.
            with target.open("ab") as dest, self.pending.open("rb") as src:
                shutil.copyfileobj(src, dest)
            self.pending.unlink()
        self.path = target
        self.conversation = RunConversation(self.conversation.model, self.conversation.host)
        if target.exists():
            sessions = {}
            legacy_cutoffs = set()
            with target.open(encoding="utf-8") as src:
                for line in src:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue  # A forcibly closed helper can leave a partial final record.
                    if row["event"] == "api_stream_line":
                        line = row.get("line", "")
                        if line.startswith("data:") and '"max_tokens"' in line and '"message_delta"' in line:
                            try:
                                delta = json.loads(line[5:])
                            except ValueError:
                                continue
                            if delta.get("delta", {}).get("stop_reason") == "max_tokens":
                                legacy_cutoffs.add((row["session"], row["turn"], row["attempt"]))
                        continue
                    if row["event"] == "api_message" and "stop_reason" not in row and (
                        row["session"], row["turn"], row["attempt"]
                    ) in legacy_cutoffs:
                        row["stop_reason"] = "max_tokens"
                    if row["event"] in ("session_start", "run_instructions", "game_action", "game_result", "game_interrupted", "invalid_action",
                                        "session_end", "api_message", "api_body"):
                        sessions.setdefault(row["session"], []).append(row)
            for rows in sessions.values():
                # Older versions always described upgrades. Free-form reasoning from those
                # sessions can disclose them in any language, even on unrelated turns.
                start = next((r for r in rows if r["event"] == "session_start"), {})
                if not self.allow_upgrades and start.get("allow_joker_upgrades", True):
                    for row in rows:
                        if row["event"] != "game_action":
                            continue
                        move = public_move(row)
                        if move:
                            self.conversation.user([{"type":"text", "text":"Previous move requested: " + move}])
                    continue
                for row in rows:
                    self.conversation.observe(row)
        if not from_menu:
            self.conversation.close_pending()
            self.conversation.same_provider = True
        if len(routing) == 5:
            self.write("run_metadata", seed=routing[2], stake=int(routing[3]), deck=routing[4])

    def close(self):
        if self.file:
            self.file.close()
            self.file = None

    def write(self, event, **fields):
        if event == "session_start":
            fields["allow_joker_upgrades"] = self.allow_upgrades
        record = dict(time=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                      session=self.session, elapsed_ms=elapsed_ms(self.started), turn=self.turn,
                      attempt=self.attempt, event=event, **fields)
        line = json.dumps(record, ensure_ascii=False)
        if self.key and json.dumps(self.key, ensure_ascii=False)[1:-1] in line:
            def redact(value):
                if isinstance(value, str):
                    return value.replace(self.key, "[REDACTED]")
                if isinstance(value, list):
                    return [redact(item) for item in value]
                if isinstance(value, dict):
                    return {redact(k): redact(v) for k, v in value.items()}
                return value
            line = json.dumps(redact(record), ensure_ascii=False)
        if self.file is None:
            self.file = self.path.open("a", encoding="utf-8", buffering=1)
        self.file.write(line + "\n")
        self.conversation.observe(record)


class StreamUnsupported(Exception):
    pass


class OutputTruncated(Exception):
    pass


def log_usage(log, reason, usage, budget):
    # Anthropic reports uncached input, cache reads and writes separately.
    prompt = usage.get("input_tokens")
    if prompt is not None:
        prompt += (usage.get("cache_read_input_tokens") or 0) + (usage.get("cache_creation_input_tokens") or 0)
    output = usage.get("output_tokens")
    log.write("context_usage", stop_reason=reason, max_tokens=budget, input_tokens=prompt,
              output_tokens=output, context_tokens=prompt + output if prompt is not None and output is not None else None,
              usage=usage)


class TemporaryAPIError(Exception):
    def __init__(self, reason, retry_after=None):
        super().__init__(reason)
        self.retry_after = retry_after


def retry_delay(attempt, retry_after):
    delay = 2 ** (attempt - 1)
    if retry_after:
        try:
            seconds = int(retry_after)
        except ValueError:
            try:
                seconds = parsedate_to_datetime(retry_after).timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                return delay
        delay = max(delay, seconds)
    return delay


async def provider_reply(client, endpoint, payload, log):
    started = time.perf_counter()
    # Earlier turns are already recorded verbatim in this file; avoid quadratic log growth.
    messages = payload.get("messages", [])
    request_record = {k:v for k,v in payload.items() if k != "system"}
    log.write("api_request", body={**request_record, "messages": messages[-1:]}, message_count=len(messages),
              system_from="run_instructions" if "system" in payload else None)
    async with client.stream("POST", endpoint, json=payload) as response:
        log.write("api_headers", status=response.status_code, duration_ms=elapsed_ms(started))
        if response.is_error or "text/event-stream" not in response.headers.get("content-type", "").lower():
            await response.aread()
            log.write("api_body", body=response.text, duration_ms=elapsed_ms(started), status=response.status_code)
            if response.is_error:
                if response.status_code in (400, 413) and any(term in response.text.lower() for term in
                        ("context length", "context_length", "context window", "prompt is too long", "too many input tokens")):
                    raise ValueError("AI: model context limit reached. Select a larger-context model and resume with F8.")
                if response.status_code in (408, 429, 500, 502, 503, 504, 529):
                    raise TemporaryAPIError(f"HTTP {response.status_code}", response.headers.get("retry-after"))
                if payload.get("stream") and response.status_code in (400, 422) and "stream" in response.text.lower():
                    raise StreamUnsupported
                raise ValueError(f"AI: API HTTP {response.status_code}. Check address, model, key and quota.")
            try:
                message = response.json()
                blocks = message["content"]
            except (ValueError, KeyError, TypeError, IndexError):
                return None
            reason = message.get("stop_reason")
            log_usage(log, reason, message.get("usage") or {}, payload.get("max_tokens"))
            if reason == "max_tokens":
                raise OutputTruncated
            return blocks

        blocks, partial_inputs = {}, {}
        first_output_ms = first_answer_ms = None
        reason, usage = None, {}
        data = []
        try:
            async for line in response.aiter_lines():
                if line:
                    if line.startswith("data:"):
                        data.append(line[5:].removeprefix(" "))
                    continue
                if not data:
                    continue
                value = "\n".join(data)
                data.clear()
                chunk = json.loads(value)
                kind = chunk["type"]
                if kind == "error":
                    error_type = chunk.get("error", {}).get("type", "unknown")
                    if error_type in ("overloaded_error", "rate_limit_error", "api_error", "timeout_error"):
                        raise TemporaryAPIError(error_type)
                    raise ValueError("AI: provider returned a stream error. See logs/model-api.")
                if kind == "message_stop":
                    break
                idx = chunk.get("index")
                if kind == "message_start":
                    usage.update(chunk["message"].get("usage") or {})
                elif kind == "message_delta":
                    usage.update(chunk.get("usage") or {})
                    reason = chunk["delta"].get("stop_reason") or reason
                elif kind == "content_block_start":
                    block = blocks[idx] = chunk["content_block"]
                    if block["type"] == "tool_use" and first_answer_ms is None:
                        first_answer_ms = elapsed_ms(started)
                elif kind == "content_block_delta":
                    delta = chunk["delta"]
                    block = blocks[idx]
                    for field in ("text", "thinking", "signature"):
                        if field in delta:
                            block[field] = block.get(field, "") + delta[field]
                    if "partial_json" in delta:
                        partial_inputs.setdefault(idx, []).append(delta["partial_json"])
                    if delta.get("text") and first_answer_ms is None:
                        first_answer_ms = elapsed_ms(started)
                    if (delta.get("text") or delta.get("thinking") or delta.get("partial_json")) and first_output_ms is None:
                        first_output_ms = elapsed_ms(started)
            else:
                raise TemporaryAPIError("incomplete API stream")
        except BaseException as exc:
            if blocks or data:
                log.write("api_partial", reason=type(exc).__name__, content=[blocks[i] for i in sorted(blocks)],
                          partial_tool_json={i: "".join(parts) for i, parts in partial_inputs.items()}, usage=usage)
            raise
        for idx, parts in partial_inputs.items():
            raw = "".join(parts)
            if raw:
                try:
                    blocks[idx]["input"] = json.loads(raw)
                except ValueError:
                    blocks[idx]["input"] = raw  # Invalid action, retained for diagnostics.
        answer = [blocks[i] for i in sorted(blocks)]
        log.write("api_message", content=answer, stop_reason=reason,
                  first_output_ms=first_output_ms, first_answer_ms=first_answer_ms)
        log_usage(log, reason, usage, payload.get("max_tokens"))
        if reason == "max_tokens":
            raise OutputTruncated
        return answer


async def request_action(client, endpoint, payload, log):
    # Only repeat a provider request. Game actions happen after a complete, validated reply.
    failures = 0
    while True:
        log.attempt += 1
        try:
            return await provider_reply(client, endpoint, payload, log)
        except OutputTruncated:
            budget = payload["max_tokens"]
            if budget >= MAX_OUTPUT_TOKENS:
                raise ValueError(f"AI: output reached {budget} tokens. No move made. Adjust thinking effort and resume.")
            payload["max_tokens"] = min(2 * budget, MAX_OUTPUT_TOKENS)
            log.write("output_retry", previous_max_tokens=budget, next_max_tokens=payload["max_tokens"])
        except (httpx.TransportError, TemporaryAPIError) as exc:
            failures += 1
            reason = str(exc) if isinstance(exc, TemporaryAPIError) else type(exc).__name__
            delay = retry_delay(failures, getattr(exc, "retry_after", None))
            log.write("api_failure", reason=reason, detail=str(exc))
            if failures == 4 or delay > 60:
                raise ValueError(f"AI: API {reason} after {failures} failed attempt(s). See logs/model-api.") from exc
            log.write("api_retry", delay_seconds=delay)
            await asyncio.sleep(delay)


async def play(folder, session, server, rules):
    endpoint, model, key, effort, upgrades = load_provider(folder)
    host = urlsplit(endpoint).hostname
    log = RunLog(folder, session, key, model, host, upgrades)
    log.write("session_start", model=model, host=host, thinking_effort=effort)
    try:
        await play_table(server, rules, endpoint, model, key, log, effort)
    except asyncio.CancelledError:
        log.write("session_end", reason="game disconnected")
        raise
    except Exception as exc:
        log.write("session_end", reason=type(exc).__name__, detail=str(exc))
        raise
    finally:
        log.close()


async def play_table(server, rules, endpoint, model, key, log, effort="high"):
    tools = await server.list_tools()
    actions = {t.name for t in tools}
    # This driver already reads the table initially and after every move.
    descriptions = [{"name":t.name, "description":t.description, "input_schema":t.inputSchema}
                    for t in tools if t.name != "get_state"]
    actions.discard("get_state")
    instructions = (rules.removeprefix("Start with get_state. ") + "\nPlay the current Balatro run through the listed game actions. Continue the current run until "
              "defeat or ante 8 victory. Start a new run only from the initial main menu. "
              'You have the conversation and tool results from this run. Carry your strategy forward. '
              'The driver supplies a fresh table on takeover and after moves. Use the latest table for current slots and controls. '
              'When cash_out is available, use choose("cash_out") to collect the reward and advance. '
              'The player watches the board; ordinary assistant text is not displayed. '
              'Plan internally, then respond directly with a tool call. Omit commentary, explanations and summaries. '
              'Call exactly one game tool per decision, using the named targets in the current table. '
              'Wait for the updated table before choosing another action.')

    async def call(name, args):
        started = time.perf_counter()
        log.write("game_action", action=name, arguments=args)
        try:
            content = await server.call_tool(name, args)
        except BaseException as exc:
            log.write("game_interrupted", duration_ms=elapsed_ms(started), reason=type(exc).__name__, detail=str(exc))
            raise
        if isinstance(content, tuple):
            content = content[0]
        log.bind_run()
        log.write("game_result", duration_ms=elapsed_ms(started), table=content[0].text)
        return content[0].text

    state = await call("get_state", {})
    errors = 0
    headers = {"anthropic-version": "2023-06-01"}
    if key:
        headers["x-api-key"] = key
    local = urlsplit(endpoint).hostname in {"localhost", "127.0.0.1", "::1"}
    streaming = True
    async with httpx.AsyncClient(timeout=120, headers=headers, trust_env=not local) as client:
        while True:
            if state.startswith("Won ante 8"):
                await asyncio.sleep(1)
                state = await call("get_state", {})
                continue
            log.turn += 1
            log.attempt = 0
            started = time.perf_counter()
            if log.conversation.system != instructions:
                log.write("run_instructions", text=instructions)
            payload = {
                "model": model, "max_tokens": INITIAL_OUTPUT_TOKENS, "system": instructions, "tools": descriptions,
                "thinking": {"type": "adaptive"}, "output_config": {"effort": effort},
                "messages": log.conversation.messages,
            }
            if urlsplit(endpoint).hostname == "api.deepseek.com":
                payload["thinking"] = {"type": "enabled"}
            elif re.match(r"^claude-(3-|(?:opus|sonnet|haiku)-4(?:-0|-1|-5|-20|$))", model):
                # Legacy Claude models use an explicit reasoning budget.
                payload["thinking"] = {"type": "enabled", "budget_tokens": {"low":1024, "high":4096, "max":7168}[effort]}
                del payload["output_config"]
            if streaming:
                payload["stream"] = True
            try:
                blocks = await request_action(client, endpoint, payload, log)
            except StreamUnsupported:
                del payload["stream"]
                streaming = False
                blocks = await request_action(client, endpoint, payload, log)
            log.write("api_complete", duration_ms=elapsed_ms(started))
            try:
                tool, = [b for b in blocks if b["type"] == "tool_use"]
                name, args = tool["name"], tool["input"]
                if not tool.get("id") or name not in actions or not isinstance(args, dict):
                    raise ValueError
            except (KeyError, IndexError, TypeError, AttributeError, ValueError):
                errors += 1
                log.write("invalid_action", invalid_replies=errors)
                if errors >= 3:
                    raise ValueError("AI: model did not return a valid game action")
                continue
            try:
                result = await call(name, args)
            except Exception:
                errors += 1
                if errors >= 3:
                    raise ValueError("AI: game action failed. Check the table and press F8 to retry.")
                state = await call("get_state", {})
                continue
            if name != "rules":
                state = result
            errors = 0


async def run(folder: Path, session: str, parent_pid: int, server, rules):
    import win32api
    import win32event
    from pywintypes import error as WindowsError

    def connected():
        try:
            return (folder/"session").read_text("ascii").strip() == session
        except OSError:
            return False

    try:
        parent = win32api.OpenProcess(0x100000, False, parent_pid)  # SYNCHRONIZE
    except WindowsError:
        return
    task = None
    try:
        for _ in range(100):
            if connected():
                break
            await asyncio.sleep(.05)
        else:
            return
        task = asyncio.create_task(play(folder, session, server, rules))
        while connected() and win32event.WaitForSingleObject(parent, 0) == win32event.WAIT_TIMEOUT:
            done, _ = await asyncio.wait({task}, timeout=.2)
            if done:
                await task
                return
    except Exception as exc:
        # Neither provider output nor credentials belong in the on-screen status.
        from mcp.server.fastmcp.exceptions import ToolError
        if isinstance(exc, ValueError) and str(exc).startswith("AI: "):
            msg = str(exc)
        elif isinstance(exc, ToolError):
            msg = "AI: game tool failed. See logs/model-api."
        else:
            msg = "AI: model session stopped. See logs/model-api."
        if connected():
            tmp = folder / (session+".status.tmp")
            tmp.write_text(session+" "+msg, encoding="utf-8")
            os.replace(tmp, folder/"model-status")
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        parent.Close()
