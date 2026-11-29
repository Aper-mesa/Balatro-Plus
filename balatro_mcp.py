"""Player-side stdio MCP server for live and headless Balatro Plus games."""
import argparse
import asyncio
import base64
import json
import os
import re
import secrets
import subprocess
import sys
import time
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

QUICK_START = (
    "Start with get_state. A blind is cleared when its accumulated score reaches the target "
    "before hands run out. choose('select_blind') selects a blind. play_hand([1,3,5]) and "
    "discard([2,4]) use numbered hand slots. A play uses 1-5 cards; the played cards form a "
    "poker pattern whose base Chips x Mult start the score. Each play costs a hand; each "
    "discard costs a discard and draws replacements. Each unused hand normally pays $1 at "
    "cash-out. The run ends at the ante 8 victory; Endless requires the player's choice. "
    "Stake is the run difficulty; Ante is progression. At blind selection the table lists "
    "Small, Big and Boss targets, tags and Boss effects. When listed, choose('view_deck') "
    "shows the full deck and deck effect, or remaining cards during a hand (greyed cards are "
    "outside the draw pile). choose('run_info') shows current poker hand levels, Chips x Mult "
    "and play counts, with tabs for blinds, vouchers and applicable stakes. "
    "choose('sort_hand_value') or choose('sort_hand_suit') sorts the hand by rank or suit; "
    "the returned table renumbers the slots. Scoring cards and Jokers trigger left to right "
    "in their respective rows. reorder('hand3','hand1') or reorder('joker2','joker1') changes "
    "that order; play_hand slot list order has no effect. Selling a Joker pays its displayed "
    "sell value and frees a slot. Choose the owned Joker, then its sell button. Eternal Jokers "
    "cannot be sold. Selling a Negative Joker also removes the extra slot it grants. For a "
    "targeted Tarot, choose the pack card and set hand targets with select_hand([slots]) in "
    "either order, then choose the enabled use button. Each state includes public card "
    "effects. The rules tool gives scoring, poker patterns, economy and examples."
)
server = FastMCP("Balatro Plus", instructions="Call get_state first for instructions and the current table. Each move returns a fresh table.")
bridge_dir: Path | None = None
lock = asyncio.Lock()
decision_lock = asyncio.Lock()
last_table: str | None = None
introduced = False
headless = None
model_session: str | None = None
Target = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$", max_length=32)]
Slot = Annotated[int, Field(ge=1, le=999, strict=True)]
Hand = Annotated[list[Slot], Field(min_length=1, max_length=5)]


@server.prompt()
def play() -> str:
    """Start playing the current table with the Balatro tools."""
    return "Read the current table with get_state and play according to the player's instructions."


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
    raise ValueError("Start a game and press F8. For a custom save folder set --bridge-dir.")


def read_session(folder: Path) -> str:
    try:
        tag = (folder / "session").read_text("ascii").strip()
    except FileNotFoundError:
        tag = ""
    if not re.fullmatch(r"\d+-\d+-\d+", tag):
        raise ValueError("Game control is off. Start a game and press F8.")
    return tag


class TableRenderPaused(ValueError):
    pass


async def exchange(command: str) -> tuple[str, bytes]:
    async with lock:
        if headless is not None:
            return await headless.exchange(command)
        folder = find_bridge()
        session = read_session(folder)
        if model_session is not None and session != model_session:
            raise ValueError("The player ended this session.")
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
                if status in ("minimized", "render_paused"):
                    raise TableRenderPaused("Game rendering paused. Restore the window for a fresh table.")
                reasons = {"no_discards": "No discards left this round.",
                           "awaiting_player": "Ante 8 won. Only the player can choose Endless.",
                           "unavailable": "That target or action is unavailable.",
                           "selection_changed": "Selection did not match the request. No hand was submitted."}
                raise ValueError(reasons.get(status, "The view changed or the game is busy.") + " Read a fresh state.")
            await asyncio.sleep(0.05)
        raise ValueError("Game timed out. Check the window and F8 status, then read the table again.")


class HeadlessGame:
    def __init__(self, game: Path, seed: str | None, report: Path | None, allow_upgrades=False, stake=1, resume=False):
        self.game = game.resolve()
        self.allow_upgrades = allow_upgrades
        self.stake = stake
        self.resume = resume
        self.session = uuid.uuid4().hex
        self.seed = seed or "".join(secrets.choice("123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ") for _ in range(8))
        self.report = report or self.game.parent / "results" / (self.session + ".json")
        self.approval = self.report.with_name(self.report.name + ".endless")
        self.proc = None
        self.cached = None
        self.outcomes = []
        self.terminal = None

    def close(self):
        if self.proc is not None:
            try:
                self.proc.stdin.close()
            except OSError:
                pass  # The child may already have closed its pipe.
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc.stdout.close()

    def packet(self, req, command):
        if self.proc is None:
            self.proc = subprocess.Popen(
                [str(self.game)], cwd=self.game.parent,
                env={**os.environ, "BALATRO_HEADLESS": "1", "BALATRO_RUN_SEED": self.seed,
                     "BALATRO_RUN_STAKE": str(self.stake),
                     "BALATRO_AI_JOKER_UPGRADES": "1" if self.allow_upgrades else "0",
                     "BALATRO_RESUME": "1" if self.resume else "0"},
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        if self.proc.poll() is not None:
            raise RuntimeError(f"Headless game exited (code {self.proc.returncode}). Check the MCP server log.")
        try:
            self.proc.stdin.write(f"{req} {command}\n".encode("ascii"))
            self.proc.stdin.flush()
        except OSError as exc:
            raise RuntimeError("Headless game closed its input pipe. Check the MCP server log.") from exc
        prefix = f"BP1 {req} ".encode()
        for line in self.proc.stdout:
            if line.startswith(prefix):
                status, _, encoded = line[len(prefix):].rstrip(b"\r\n").partition(b" ")
                return status.decode("ascii"), base64.b64decode(encoded, validate=True)
        raise RuntimeError(f"Headless game exited before replying (code {self.proc.wait()}). Check the MCP server log.")

    def save_result(self, outcome):
        record = {"session": self.session, "seed": self.seed, "stake": self.stake, "deck": "Red Deck",
                  "results": self.outcomes + [outcome]}
        self.report.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.report.with_name(self.report.name + "." + self.session + ".tmp")
        tmp.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.report)
        self.outcomes.append(outcome)

    async def exchange(self, command):
        if self.terminal == "won" and command == "state" and self.approval.is_file():
            if self.approval.read_text("ascii").strip() == self.session:
                self.approval.unlink()
                self.cached, self.terminal, command = None, None, "endless"
        if self.terminal or (command == "state" and self.cached):
            return self.cached
        self.cached = None
        req = uuid.uuid4().hex
        try:
            status, data = await asyncio.wait_for(asyncio.to_thread(self.packet, req, command), timeout=45)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if self.proc is not None:
                self.proc.kill()
            raise
        if status in ("won", "lost", "abandoned"):
            stats = json.loads(data)
            self.save_result({"outcome": status, **stats})
            title = {"won": "Won ante 8. Only the player can authorize Endless. Stop here.",
                     "lost": "Game over", "abandoned": "Run abandoned"}[status]
            data = (title + " | Ante {ante} | Round {round} | Score {score} | Hands played {hands_played}"
                    " | Cards discarded {cards_discarded} | Money ${money}".format(**stats)).encode()
            self.terminal = status
        elif status == "no_discards":
            raise ValueError("No discards left this round.")
        elif status not in ("state", "ok"):
            raise ValueError("That action is unavailable on the current table.")
        if status != "ok":
            self.cached = (req, data)
        return req, data


@server.tool()
def rules() -> str:
    """Basic Balatro rules, scoring, and how to use these tools. Available before starting a run."""
    return QUICK_START + """

A run ends at the Boss Blind of ante 8. Each ante has Small, Big and Boss blinds.
Small/Big may be skipped for the shown tag; the Boss has a special restriction shown on the table.
Scores accumulate across hands in a blind. Each play costs a hand. Discarding 1-5 cards costs one
discard and draws replacements. A play also refills the hand while the blind continues.

Scoring starts from the poker hand's base Chips and Mult. Scoring cards add face-value chips
(J/Q/K = 10, Ace = 11); usually only cards forming the pattern score. Enhancements, seals,
held cards and Jokers modify scoring. In the scoring-card phase, cards trigger left to right:
a Mult Card (+4 Mult) to the left of a Glass Card (x2 Mult) is included in the Mult that Glass
multiplies. In the main Joker phase, Jokers trigger left to right: a +Mult Joker to the left of
an xMult Joker is multiplied by it, while one to the right is added after the multiplication.
Other effects depend on position or on which card triggers first. The reorder tool changes the
left-to-right order; the returned table renumbers the slots.
Level-1 bases below are Chips x Mult. Planets raise hand levels.
High Card 5x1 (highest); Pair 10x2 (two equal); Two Pair 20x2; Three of a Kind 30x3;
Straight 30x4 (five consecutive, Ace low or high without wrapping); Flush 35x4 (same suit);
Full House 40x4 (triple + pair); Four of a Kind 60x7; Straight Flush 100x8. Card effects can alter rules.

Economy: after a blind is cleared, cash_out is available. With four hands available, a one-play win normally earns $3 in unused-hand money; a four-play win earns $0. Deck and challenge modifiers can change or remove this payout; interest normally pays $1
per $5 held, capped at $5. Shops sell passive Jokers, one-use consumables, permanent vouchers,
and booster packs with limited picks.

Examples: hand1=Ace of Hearts and hand4=Ace of Spades -> play_hand([1,4]).
In an Arcana pack, choose('pack1') highlights a Tarot. If it affects selected playing cards,
set its hand targets with select_hand([1,4]), then choose the enabled use button. You may select
the hand targets before or after the Tarot. Choosing the same Tarot again deselects it.
The effect text gives the target count: Death needs exactly two and copies the right card onto the left.
Cards such as Judgement have other requirements (a free Joker slot) and need no hand targets.
choose('shop1') selects a visible offer; choose('buy') if its button appears. Only names listed in the current table are usable; face-down cards are unknown.
Controls are named in every state. F8 is reserved for the player."""


async def refresh_table() -> str:
    global last_table, introduced
    while True:
        try:
            last_table, data = await exchange("state")
            break
        except TableRenderPaused:
            if not model_session:
                raise
            # Only retry observation. An action may have completed just before drawing paused.
            await asyncio.sleep(1)
    result = data.decode()
    if not introduced and not model_session:
        introduced = True
        result = QUICK_START + "\n\n" + result
    return result


@server.tool()
async def get_state() -> str:
    """Return the human-visible table, hand slots, resources and named buttons."""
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
    """Click a named button or card. Select an owned Joker then its sell button to sell it. Select a pack card, toggle hand targets if needed, then choose its enabled use button."""
    return await decision("choose", target)


@server.tool()
async def reorder(source: Target, destination: Target) -> str:
    """Move a card to another slot in its row. Left-to-right order is the scoring order."""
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
    return await decision(op, ",".join(map(str, cards)) or "-")


@server.tool()
async def select_hand(cards: Annotated[list[Slot], Field(max_length=5)]) -> str:
    """Set exactly which hand slots are highlighted. For targeted Tarots use before or after choosing the pack card, then choose use. [] clears targets. Does not play or discard."""
    return await submit_hand("select", cards)


@server.tool()
async def play_hand(cards: Hand) -> str:
    """Play these 1-based hand slots together, e.g. [1,4]. Cards score in table order; reorder changes that order."""
    return await submit_hand("play", cards)


@server.tool()
async def discard(cards: Hand) -> str:
    """Spend one discard to replace these 1-based hand slots together. Returns the next table."""
    return await submit_hand("discard", cards)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge-dir", type=Path, help="balatro-ai directory inside the LOVE save folder")
    parser.add_argument("--headless", action="store_true", help="launch a text-only game on first observation")
    parser.add_argument("--allow-joker-upgrades", action=argparse.BooleanOptionalAction, default=None,
                        help="override the player's Joker upgrade setting for a headless run")
    parser.add_argument("--model-session", help=argparse.SUPPRESS)
    parser.add_argument("--parent-pid", type=int, help=argparse.SUPPRESS)
    adapter = Path(sys.executable if getattr(sys, "frozen", False) else __file__)
    parser.add_argument("--game", type=Path, default=adapter.with_name("Balatro.exe"), help="headless game executable")
    parser.add_argument("--seed", type=str.upper, help="player-selected seed, 1-8 letters or digits")
    parser.add_argument("--stake", type=int, choices=range(1, 9), help="headless stake difficulty (1 white, 2 red, 3 green, through 8 gold)")
    parser.add_argument("--result", type=Path, help="end-of-run JSON path (default: results/<session>.json beside the game)")
    parser.add_argument("--resume", action="store_true", help="resume the headless run from the saved checkpoint instead of starting over")
    parser.add_argument("--continue-endless", type=Path, metavar="RESULT", help="authorize the winning session recorded in RESULT")
    args = parser.parse_args()
    if args.continue_endless:
        path = args.continue_endless
        record = json.loads(path.read_text(encoding="utf-8"))
        if record["results"][-1]["outcome"] != "won":
            parser.error("The result is not an ante 8 victory.")
        path.with_name(path.name + ".endless").write_text(record["session"], encoding="ascii")
        sys.exit(0)
    if args.seed and not re.fullmatch("[A-Z0-9]{1,8}", args.seed):
        parser.error("Use 1-8 letters or digits for --seed.")
    if (args.seed or args.stake or args.result or args.resume or args.allow_joker_upgrades is not None) and not args.headless:
        parser.error("Seed, result, resume and Joker upgrade overrides require --headless.")
    bridge_dir = args.bridge_dir
    if args.model_session:
        if args.headless or not bridge_dir or not args.parent_pid or not re.fullmatch(r"\d+-\d+-\d+", args.model_session):
            parser.error("Invalid game session.")
        from model_player import run
        model_session = args.model_session
        asyncio.run(run(bridge_dir, model_session, args.parent_pid, server, rules()))
        sys.exit(0)
    if args.headless:
        allowed = args.allow_joker_upgrades
        if allowed is None and sys.platform == "win32":
            from model_player import read_settings
            config = Path(os.environ["APPDATA"]) / "Balatro" / "balatro-model.dat"
            if config.exists():
                allowed = read_settings(config)[-1]
        headless = HeadlessGame(args.game, args.seed, args.result, allowed, args.stake or 1, args.resume)
    try:
        # FastMCP wraps and closes its stdout buffer. Keep the original stream
        # available for the bundled interpreter's final flush.
        with os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8") as output, redirect_stdout(output):
            server.run(transport="stdio")
    finally:
        if headless:
            headless.close()
