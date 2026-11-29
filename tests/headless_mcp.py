"""Run with python tests/headless_mcp.py PATH/TO/Balatro.exe [--packaged] (requires mcp)."""
import asyncio
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def play(command, seed, report, shop, tarot_first=None, upgrades=False):
    args = [*command[1:], "--headless", "--seed", seed, "--result", str(report)]
    args.append("--allow-joker-upgrades" if upgrades else "--no-allow-joker-upgrades")
    params = StdioServerParameters(command=command[0], args=args, env=dict(os.environ), cwd=report.parent)
    async with stdio_client(params) as (reader, writer), ClientSession(reader, writer) as session:
        init = await session.initialize()
        assert "get_state" in init.instructions
        assert "upgrade" not in init.instructions.lower()

        async def call(name, **kwargs):
            reply = await session.call_tool(name, kwargs)
            assert not reply.isError, reply.content
            text = reply.content[0].text
            assert seed not in text
            return text

        assert "upgrade" not in (await call("rules")).lower()
        initial = await call("get_state")
        assert ("upgrade_mode" in initial) == upgrades
        assert "Deck: Red Deck | Stake (difficulty 1/8): White Stake" in initial
        hand_info = await call("choose", target="run_info")
        assert re.search(r"Flush\s+35\s+X\s+4\b", hand_info), hand_info
        await call("choose", target="back")
        options = await call("choose", target="options")
        assert "settings=" in options and "sl=" not in options
        assert "unavailable" in (await call("choose", target="sl"))
        await call("choose", target="settings")
        speed = await call("choose", target="option_cycle2")
        assert "Game Speed < 2 >" in speed
        speed = await call("choose", target="option_cycle2")
        assert "Game Speed < 4 >" in speed
        await call("choose", target="options")
        await call("choose", target="back")
        first = await call("choose", target="select_blind")
        assert first.count(" of ") >= 8 and await call("get_state") == first
        assert "reorder(source,destination) within a row: hand1,hand2" in first
        assert not report.exists()
        if tarot_first is not None:
            for slots in ([1, 2], [5, 6, 7, 8], [2, 3, 4, 5, 6]):
                await call("play_hand", cards=slots)
            await call("choose", target="cash_out")
            await call("choose", target="booster2")
            opened = await call("choose", target="open_pack")
            assert "pack3=Death" in opened and "select_hand" in opened
            if tarot_first:
                preview = await call("choose", target="pack3")
                assert "needs 2 hand target(s); selected: 0" in preview and "Use is unavailable for pack3" in preview
                one = await call("choose", target="hand2")
                assert "selected: 1" in one and "Use is unavailable for pack3" in one
                cleared = await call("select_hand", cards=[])
                assert "selected: 0" in cleared
            selected = await call("select_hand", cards=[1, 2])
            if not tarot_first:
                selected = await call("choose", target="pack3")
            assert "selected: 2" in selected and "Ready: choose('use') to use pack3." in selected, selected
            after = await call("choose", target="use")
            # ARC4 opens a Mega pack. Death transforms the cards and consumes one of two picks.
            pattern = r"hand[12]=([^;]+?) —"
            left, right = re.findall(pattern, opened)
            assert left != right and re.findall(pattern, after) == [right, right], after
            assert "pack3=Death" not in after and "skip_pack=" in after
            return
        if shop:
            assert "Cash Out:  $6" in await call("play_hand", cards=[3,4,5,6,7])
            stock = await call("choose", target="cash_out")
            await call("choose", target="shop1")
            purchase = await call("choose", target="buy")
            assert "joker1=Jolly Joker" in purchase and "$7 Ante" in purchase
            assert "(rarity: Common)" in purchase and "Jokers with a sell button: joker1." in purchase
            if upgrades:
                assert "upgrade_mode=" in purchase and "confirm_upgrade" in purchase
                await call("choose", target="upgrade_mode")
                preview = await call("choose", target="joker1")
                assert "back=" in preview and "upgrade" in preview.lower()
                return
            assert "upgrade" not in purchase.lower()
            assert "unavailable" in (await call("choose", target="upgrade_mode"))
            await call("choose", target="booster1")
            pack = await call("choose", target="open_pack")
            assert "pack1=Dusk" in pack and "Retrigger" in pack and "pack2=Constellation" in pack
            assert "next_round=" not in pack and "shop1=" not in pack and "booster1=" not in pack
            await call("choose", target="pack1")
            owned = await call("choose", target="take")
            assert "joker2=" in owned and "within a row: joker1,joker2" in owned
            selling = await call("choose", target="joker1")
            assert "sell=" in selling and "(joker1)" in selling
            assert "joker2=" not in await call("choose", target="sell")
            return first, stock
        for _ in range(4):
            empty = await call("discard", cards=[1])
        assert "No discards left" in empty
        rejected = await call("discard", cards=[2])
        assert rejected.startswith("No discards left") and "[selected]" not in rejected
        for _ in range(4):
            result = await call("play_hand", cards=[1])
        assert "Game over" in result
        record = json.loads(report.read_text())
        assert record["seed"] == seed and record["results"][0]["hands_played"] == 4
        assert record["results"][0]["outcome"] == "lost" and record["results"][0]["cards_discarded"] == 4
        assert result == await call("choose", target="back")
        return first


async def main():
    game = Path(sys.argv[1]).resolve()
    command = ([str(game.with_name("balatro_mcp.exe"))] if "--packaged" in sys.argv[2:] else
               [sys.executable, str(Path(__file__).resolve().parents[1] / "balatro_mcp.py"), "--game", str(game)])
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "result.json"
        first, stock = await play(command, "BENCH123", report, True)
        assert (first, stock) == await play(command, "BENCH123", report, True)
        await play(command, "BENCH123", report, True, upgrades=True)
        assert first != await play(command, "TEST456", report, False)
        unauthorized = subprocess.run([*command, "--continue-endless", str(report)], capture_output=True)
        assert unauthorized.returncode != 0
        for tarot_first in (True, False):
            await play(command, "ARC4", Path(tmp) / "tarot.json", False, tarot_first)
    print("Headless MCP replay, settings, shop, booster, loss and result checks passed.")


if __name__ == "__main__":
    asyncio.run(main())
