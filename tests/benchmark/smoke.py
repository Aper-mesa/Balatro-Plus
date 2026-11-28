import base64
import json
import os
import re
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import batch as b

b.fixture()
t = b.root / "template"
t.mkdir(exist_ok=True)
if not all((t / (n + ".jkr")).exists() for n in ("profile", "meta")):
    subprocess.run(
        [str(b.runtime / "BenchGame.exe")],
        cwd=b.runtime,
        env={
            **os.environ,
            "BP_OUT": str(t),
            "BP_EXPORT": "1",
            "BP_IDENTITY": "bp-export-" + uuid.uuid4().hex,
        },
        check=True,
        timeout=90,
    )
f = b.root / ("smoke-" + uuid.uuid4().hex)
f.mkdir()
ident, _ = b.make_save(f)
p = subprocess.run(
    [str(b.runtime / "BenchGame.exe")],
    cwd=b.runtime,
    input=b"abc state\nabd abc choose select_blind\nabe state\n",
    capture_output=True,
    env={
        **os.environ,
        "BALATRO_HEADLESS": "1",
        "BALATRO_RUN_SEED": b.seed,
        "BALATRO_RUN_STAKE": "3",
        "BALATRO_AI_JOKER_UPGRADES": "0",
        "BP_OUT": str(f),
        "BP_IDENTITY": ident,
    },
    timeout=60,
    check=True,
)
tables = [
    base64.b64decode(s.split()[3]).decode()
    for s in p.stdout.splitlines()
    if s.startswith((b"BP1 abc state ", b"BP1 abe state "))
]


def verify(tables):
    assert len(tables) >= 2
    assert "Deck: 红色牌组 | Stake (difficulty 3/8): 绿注" in tables[0]
    assert all(blind in tables[0] for blind in ("小盲注", "大盲注"))
    assert re.search(r"hand1=(黑桃|红桃|梅花|方片)([2-9AJQK]|10)", tables[1])
    assert all(b.seed not in t for t in tables)


verify(tables)
print((f / "verified-profile.txt").read_text(), "\nHeadless Chinese table passed.")


# Inspect the actual F8 request at a local Messages endpoint; no provider key needed.
class LocalPlayer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        latest = data["messages"][-1]["content"]
        table = (
            latest
            if isinstance(latest, str)
            else latest[-1].get("content", latest[-1].get("text", ""))
        )
        self.server.tables.append(table)
        tool, args = (
            ("choose", {"target": "select_blind"})
            if len(self.server.tables) == 1
            else ("play_hand", {"cards": [1]})
        )
        block = {
            "type": "tool_use",
            "id": uuid.uuid4().hex,
            "name": tool,
            "input": args,
        }
        body = json.dumps({"content": [block], "stop_reason": "tool_use"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


with ThreadingHTTPServer(("127.0.0.1", 0), LocalPlayer) as server:
    server.tables = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    gui_dir = f / "F8"
    gui_dir.mkdir()
    try:
        assert (
            b.gui(
                gui_dir, "low", "", f"http://127.0.0.1:{server.server_port}", timeout=90
            )["outcome"]
            == "lost"
        )
        verify(server.tables)
    finally:
        server.shutdown()
print("F8 Chinese table and tool round trip passed.")
