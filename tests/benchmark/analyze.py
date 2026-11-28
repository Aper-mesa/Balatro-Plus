import csv
import json
import os
import re
import statistics
from collections import Counter, defaultdict
from pathlib import Path

root = Path(__file__).resolve().parent


def rows(path):
    with path.open(encoding="utf8") as f:
        for s in f:
            if s.strip():
                yield json.loads(s)


def extract_table(value):
    if isinstance(value, str):
        if value.startswith('{"result"'):
            try:
                return json.loads(value)["result"]
            except ValueError:
                pass
        return value
    if isinstance(value, list):
        return "\n".join(
            extract_table(b.get("text", "")) for b in value if isinstance(b, dict)
        )
    return ""


def audit(p):
    d = json.loads((p / "summary.json").read_text())
    f = p / f"try-{d['attempt']}"
    assert (
        d.get("language") == "zh_CN"
        and "language=zh_CN" in (f / "verified-profile.txt").read_text()
    )
    events = Counter()
    act = Counter()
    target = Counter()
    jokers = []
    opening = None
    last_blind = None
    blind_target = None
    first_thinking_line = None
    thinking_blocks = 0
    saw_deck = False

    def record_thinking(blocks, line):
        nonlocal first_thinking_line, thinking_blocks
        for block in blocks:
            if block.get("type") == "thinking" and block.get("thinking", "").strip():
                thinking_blocks += 1
                first_thinking_line = first_thinking_line or line

    def table(t):
        nonlocal jokers, last_blind, blind_target, opening, saw_deck
        if not isinstance(t, str):
            return
        if "Deck: 红色牌组 | Stake (difficulty 3/8): 绿注" in t:
            saw_deck = True
        m = re.search(r"^joker1=.*", t, re.MULTILINE)
        if m:
            jokers = re.findall(r"joker\d+=([^;/—(]+)", m[0])
        m = re.search(r"^hand1=.+", t, re.MULTILINE)
        if m and not opening:
            opening = re.findall(r"hand\d+=([^;—]+?) —", m[0])
        m = (
            re.search(r"回合\s*\d+\s+(.+?)\s+至少得分\s*([\d,]+)", t)
            if re.search(r"^hand1=", t, re.MULTILINE)
            else None
        )
        if m:
            last_blind = m[1]
            blind_target = int(m[2].replace(",", ""))

    def action(tool, args):
        act[tool] += 1
        if tool == "choose":
            target[args.get("target", "?")] += 1

    inp = out = cache = reason = api_time = game_time = retries = peak = 0
    if d["mode"] == "F8":
        log = next(
            (
                Path(os.environ["APPDATA"])
                / (f / "identity.txt").read_text()
                / "logs/model-api"
            ).glob("*.jsonl")
        )
        for line, r in enumerate(rows(log), 1):
            e = r["event"]
            events[e] += 1
            if e == "run_metadata":
                assert (r["seed"], r["deck"], r["stake"]) == ("R3GREEN8", "b_red", 3)
            if e == "api_request":
                assert (
                    r["body"]["model"] == "deepseek-flash"
                    and r["body"]["output_config"]["effort"] == d["effort"]
                    and r["body"]["thinking"]["type"] == "enabled"
                )
            if e == "api_message":
                record_thinking(r["content"], line)
            if e == "api_body" and r.get("status", 200) == 200:
                record_thinking(json.loads(r["body"]).get("content", []), line)
            if e == "context_usage":
                inp += r["input_tokens"]
                out += r["output_tokens"]
                peak = max(peak, r["context_tokens"])
                cache += r["usage"].get("cache_read_input_tokens", 0)
                tokens = (
                    r["usage"].get("output_tokens_details", {}).get("thinking_tokens")
                )
                reason = (
                    reason + tokens
                    if reason is not None and tokens is not None
                    else None
                )
            if e == "api_complete":
                api_time += r["duration_ms"] / 1000
            if e == "game_result":
                game_time += r["duration_ms"] / 1000
                table(r["table"])
            if e == "game_action":
                action(r["action"], r["arguments"])
        calls = events["api_request"]
        retries = events["api_retry"]
    else:
        log = f / "events.jsonl"
        used = set()
        last = None
        init = None
        for line, r in enumerate(rows(log), 1):
            e = r["type"]
            if e == "assistant":
                record_thinking(r["message"]["content"], line)
                for b in r["message"]["content"]:
                    if b["type"] == "tool_use" and b["id"] not in used:
                        used.add(b["id"])
                        action(b["name"].split("__")[-1], b.get("input", {}))
            if e == "user":
                for b in r.get("message", {}).get("content", []):
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        t = extract_table(b.get("content", ""))
                        table(t)
            if e == "result":
                last = r
            if e == "system" and r.get("subtype") == "init":
                init = r
        assert init and all(
            k.startswith("mcp__balatro-headless__") for k in init["tools"]
        )
        usage = last.get("usage", {}) if last else {}
        cache = usage.get("cache_read_input_tokens", 0)
        inp = (
            usage.get("input_tokens", 0)
            + cache
            + usage.get("cache_creation_input_tokens", 0)
        )
        out = usage.get("output_tokens", 0)
        reason = peak = game_time = retries = None
        api_time = last.get("duration_api_ms", 0) / 1000 if last else None
        calls = sum(1 for w in rows(f / "wire.jsonl"))
    assert saw_deck
    duration_game = (f / "terminal.json").stat().st_mtime - d["started"]
    d.update(
        seconds_to_terminal=round(duration_game, 2),
        api_calls=calls,
        input_tokens=inp,
        output_tokens=out,
        cache_read_tokens=cache,
        thinking_tokens=reason,
        nonempty_thinking_blocks=thinking_blocks,
        first_thinking_line=first_thinking_line,
        peak_context=peak,
        api_seconds=api_time,
        game_seconds=game_time,
        transport_retries=retries,
        actions=dict(act),
        targets=dict(target),
        ending_jokers=[n.strip() for n in jokers],
        last_blind=last_blind,
        last_blind_target=blind_target,
        opening=opening,
        events=str(log),
    )
    return d


def dur(x):
    n = round(x)
    return f"{n // 60}:{n % 60:02d}"


data = [audit(p.parent) for p in sorted(root.glob("*/summary.json"))]
data.sort(
    key=lambda d: (
        ("F8", "CC").index(d["mode"]),
        ("low", "high", "max").index(d["effort"]),
        d["rep"],
    )
)
(root / "verified-results.json").write_text(
    json.dumps(data, indent=2, ensure_ascii=False), encoding="utf8"
)
if len(data) == 18:
    fields = [
        "mode",
        "effort",
        "rep",
        "language",
        "outcome",
        "ante",
        "round",
        "hands_played",
        "cards_discarded",
        "score",
        "money",
        "seconds_to_terminal",
        "seconds",
        "api_calls",
        "input_tokens",
        "cache_read_tokens",
        "output_tokens",
        "thinking_tokens",
        "nonempty_thinking_blocks",
        "first_thinking_line",
        "peak_context",
        "attempt",
        "last_blind",
        "last_blind_target",
        "events",
    ]
    with (root / "results.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(data)
groups = defaultdict(list)
for d in data:
    groups[(d["mode"], d["effort"])].append(d)
for key, ds in groups.items():
    print(
        key,
        "wins",
        sum(d["outcome"] == "won" for d in ds),
        "antes",
        [d["ante"] for d in ds],
        "rounds",
        [d["round"] for d in ds],
        "time",
        [dur(d["seconds_to_terminal"]) for d in ds],
        "median",
        dur(statistics.median(d["seconds_to_terminal"] for d in ds)),
        "out per run",
        round(statistics.mean(d["output_tokens"] for d in ds)),
        "calls",
        [d["api_calls"] for d in ds],
    )
