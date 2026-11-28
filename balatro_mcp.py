"""Player-side stdio MCP server for the Balatro Plus game window."""
import argparse
import asyncio
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

QUICK_START = (
    "Start with get_state. Reach each blind's target before hands run out. Select a blind with "
    "choose('select_blind'). Use play_hand([1,3,5]) or discard([2,4]) with numbered hand slots. "
    "A play uses 1-5 cards; the best poker pattern scores chips times mult. Cash out, shop, "
    "then choose next_round. Each decision returns the updated table. Win in fewer plays: each unused hand normally pays $1 at cash-out. "
    "Prefer higher-scoring hands that clear the target earlier. Each state includes public card effects. Call rules for scoring, poker patterns, economy and examples."
)
server = FastMCP("Balatro Plus", instructions=QUICK_START)
bridge_dir: Path | None = None
lock = asyncio.Lock()
decision_lock = asyncio.Lock()
last_table: str | None = None
introduced = False
Target = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$", max_length=32)]
Hand = Annotated[list[Annotated[int, Field(ge=1, le=999, strict=True)]], Field(min_length=1, max_length=5)]


def find_bridge() -> Path:
    if bridge_dir:
        return bridge_dir
    if sys.platform == "win32":
        root = Path(os.environ["APPDATA"])
    elif sys.platform == "darwin":
        root = Path.home() / "Library/Application Support"
    else:
        root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    for parent in (root, root / "LOVE", root / "love"):
        for game in ("Balatro", "Balatro-Plus", "BalatroPlus"):
            candidate = parent / game / "balatro-ai"
            if (candidate / "session").is_file():
                return candidate
    raise ValueError("Start an game and press F8. For a custom save folder set --bridge-dir.")


def read_session(folder: Path) -> str:
    try:
        tag = (folder / "session").read_text("ascii").strip()
    except FileNotFoundError:
        tag = ""
    if not re.fullmatch(r"\d+-\d+-\d+", tag):
        raise ValueError("Game control is off. Start an game and press F8.")
    return tag


async def exchange(command: str) -> tuple[str, bytes]:
    async with lock:
        folder = find_bridge()
        session = read_session(folder)
        req = uuid.uuid4().hex
        timeout = 45 if command == "state" else 15
        expires = int(time.time()) + timeout
        tmp = folder / (req + ".tmp")
        try:
            tmp.write_text(f"{session} {req} {expires} {command}\n", encoding="ascii", newline="\n")
            tmp.replace(folder / "request")
        finally:
            tmp.unlink(missing_ok=True)
        prefix = f"{session} {req} "
        deadline = time.monotonic() + timeout + 1
        while time.monotonic() < deadline:
            if read_session(folder) != session:
                raise ValueError("The player ended this session.")
            try:
                reply = (folder / "reply").read_bytes().decode("utf-8")
            except FileNotFoundError:
                reply = ""
            except UnicodeDecodeError:
                reply = ""
            if reply.startswith(prefix) and reply.endswith("\n"):
                status = reply[len(prefix):-1]
                if status.startswith("state ") and command == "state":
                    length, _, body = status[6:].partition("\n")
                    data = body.encode()
                    if length.isdigit() and len(data) == int(length):
                        return req, data
                    await asyncio.sleep(0.05)
                    continue
                if status == "ok":
                    return req, b""
                reasons = {"minimized": "Restore the game window to observe or play.",
                           "unavailable": "That target or action is unavailable.",
                           "selection_changed": "Selection did not match the request. No hand was submitted."}
                raise ValueError(reasons.get(status, "The view changed or the game is busy.") + " Read a fresh state.")
            await asyncio.sleep(0.05)
        raise ValueError("Game timed out. Check the window and F8 status, then read the table again.")


@server.tool()
def rules() -> str:
    """Basic Balatro rules, scoring, and how to use these tools. Available before starting a run."""
    return QUICK_START + """

Goal: normally beat the Boss Blind of ante 8. Each ante has Small, Big and Boss blinds.
Small/Big may be skipped for the shown tag; the Boss has a special restriction shown on the table.
Scores accumulate across hands in a blind. Each play costs a hand. Discarding 1-5 cards costs one
discard and draws replacements. A play also refills the hand while the blind continues.

Scoring: start with the poker hand's base Chips and Mult. Scoring cards add face-value chips
(J/Q/K = 10, Ace = 11). Usually only cards forming the pattern score. Enhancements, seals,
held cards and jokers modify scoring; order matters, especially adding Mult before multiplying it.
Level-1 bases below are Chips x Mult. Planets raise hand levels.
High Card 5x1 (highest); Pair 10x2 (two equal); Two Pair 20x2; Three of a Kind 30x3;
Straight 30x4 (five consecutive, Ace low or high without wrapping); Flush 35x4 (same suit);
Full House 40x4 (triple + pair); Four of a Kind 60x7; Straight Flush 100x8. Card effects can alter rules.

Economy: cash out after a win. With four hands available, a one-play win normally earns $3 in unused-hand money; a four-play win earns $0. Deck and challenge modifiers can change or remove this payout; interest normally pays $1
per $5 held, capped at $5. Shops sell passive Jokers, one-use consumables, permanent vouchers,
and booster packs with limited picks. Read the item effects in the table before buying. Balatro Plus also offers paid Joker upgrades.

Examples: hand1=Ace of Hearts and hand4=Ace of Spades -> play_hand([1,4]).
choose('shop1') selects a visible offer; choose('buy') if its button appears. Only use names listed in the current table; face-down is unknown.
Controls are named in every state. F8 is reserved for the player."""


async def refresh_table() -> str:
    global last_table, introduced
    last_table, data = await exchange("state")
    result = data.decode()
    if not introduced:
        introduced = True
        result = QUICK_START + "\n\n" + result
    return result


@server.tool()
async def get_state() -> str:
    """Read the human-visible table, hand slots, resources and named buttons. Start here."""
    async with decision_lock:
        return await refresh_table()


async def decision(op: str, arg: str) -> str:
    global last_table
    expected = last_table
    async with decision_lock:
        if expected is None or expected != last_table:
            return "No action taken. Current table:\n" + await refresh_table()
        last_table = None
        try:
            await exchange(f"{expected} {op} {arg}")
        except ValueError as exc:
            return f"{exc}\n" + await refresh_table()
        return await refresh_table()


@server.tool()
async def choose(target: Target) -> str:
    """Click one named button or card from the current table, e.g. select_blind, shop1, buy, cash_out."""
    return await decision("choose", target)


@server.tool()
async def reorder(source: Target, destination: Target) -> str:
    """Drag a hand card, Joker or consumable onto another slot in its row, e.g. joker1 onto joker3."""
    return await decision("reorder", f"{source},{destination}")


@server.tool()
async def set_value(target: Target, value: Annotated[int, Field(strict=True)]) -> str:
    """Set a named slider to a value in the range shown in the current table."""
    return await decision("adjust", f"{target},{value}")


@server.tool()
async def enter_text(target: Target, value: Annotated[str, Field(max_length=32, pattern=r"^[ -~]*$")]) -> str:
    """Replace the contents of a visible named text field and confirm using the game's input rules."""
    return await decision("write", f"{target},{value.encode('ascii').hex()}")


async def submit_hand(op: str, cards: list[int]) -> str:
    if len(set(cards)) != len(cards):
        raise ValueError("Each hand slot can appear once.")
    return await decision(op, ",".join(map(str, cards)))


@server.tool()
async def play_hand(cards: Hand) -> str:
    """Play exactly these 1-based hand slots together, e.g. [1,4] for a pair. Returns the next table."""
    return await submit_hand("play", cards)


@server.tool()
async def discard(cards: Hand) -> str:
    """Spend one discard to replace these 1-based hand slots together. Returns the next table."""
    return await submit_hand("discard", cards)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge-dir", type=Path, help="balatro-ai directory inside the LÖVE save folder")
    bridge_dir = parser.parse_args().bridge_dir
    server.run(transport="stdio")
