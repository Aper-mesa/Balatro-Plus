import io
import json
import os
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from concurrent import futures
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import win32crypt

root = Path(__file__).resolve().parent
runtime = root / "runtime"
seed = "R3GREEN8"


def provider_key():
    if os.environ.get("DEEPSEEK_API_KEY"):
        return os.environ["DEEPSEEK_API_KEY"]
    settings = Path.home() / ".claude/settings.json"
    sources = [os.environ]
    if settings.is_file():
        sources.append(
            json.loads(settings.read_text(encoding="utf-8-sig")).get("env", {})
        )
    for source in sources:
        url = urlsplit(source.get("ANTHROPIC_BASE_URL", ""))
        if (url.scheme, url.hostname) == ("https", "api.deepseek.com"):
            token = source.get("ANTHROPIC_AUTH_TOKEN") or source.get(
                "ANTHROPIC_API_KEY"
            )
            if token:
                return token
    raise SystemExit("Configure a DeepSeek credential on this machine first.")


cli = Path(
    os.environ.get("BALATRO_BENCH_CLAUDE")
    or shutil.which("claude.exe")
    or Path(os.environ["APPDATA"])
    / "npm/node_modules/@anthropic-ai/claude-code/bin/claude.exe"
)
quiet = subprocess.CREATE_NO_WINDOW
lock = threading.Lock()


def write(p, d):
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf8")


def emit(s):
    with lock:
        print(s, flush=True)


def append(p, row):
    with lock, p.open("a", encoding="utf8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


lua = r"""
function love.load()
    G:start_up()
    if os.getenv('BP_EXPORT') then bench_export();love.event.quit();return end
    bench_verify()
    G.FPS_CAP=60
    G.SETTINGS.tutorial_complete=true
    G.FUNCS.change_gamespeed({to_val=16})
    G:main_menu()
    G:delete_run()
    G:start_run({seed=os.getenv('BP_SEED'),stake=3})
    assert(G.GAME.selected_back.effect.center.key=='b_red' and G.GAME.stake==3 and G.SETTINGS.GAMESPEED==16)
    local orig=love.update
    local started,done
    local function report(filename,s)
        local f=assert(io.open(os.getenv('BP_OUT')..'/'..filename, 'w'));f:write(s);f:close()
    end
    love.update=function(dt)
        orig(dt)
        if done then return end
        if started then
            if BALATRO_AI.at_win() or G.STATE==G.STATES.GAME_OVER then
                local s=BALATRO_AI.run_stats()
                report('terminal.json',string.format('{"outcome":"%s","ante":%d,"round":%d,"score":"%s","hands_played":%d,"cards_discarded":%d,"money":%d}',BALATRO_AI.at_win() and 'won' or 'lost',s.ante,s.round,tostring(s.score),s.hands,s.discarded,s.money))
                done=true;love.event.quit()
            elseif not BALATRO_AI.active then
                report('failure.txt','takeover stopped before terminal');done=true;love.event.quit()
            end
        elseif G.STATE==G.STATES.BLIND_SELECT and not G.screenwipe and G.blind_select then
            love.keypressed('f8','f8',false);started=true
        end
    end
end
"""
profile_lua = r"""
G.SETTINGS.language = 'zh_CN'
function bench_export()
    local meta={unlocked={},discovered={},alerted={}}
    for _,pool in ipairs({G.P_CENTERS,G.P_BLINDS,G.P_TAGS,G.P_SEALS}) do
        for k,v in pairs(pool) do
            if not v.demo and not v.wip then
                meta.unlocked[k],meta.discovered[k],meta.alerted[k]=true,true,true
            end
        end
    end
    local p=G.PROFILES[G.SETTINGS.profile]
    p.all_unlocked=true;p.challenges_unlocked=#G.CHALLENGES;p.stake=8
    for name,data in pairs({profile=p,meta=meta}) do
        local f=assert(io.open(os.getenv('BP_OUT')..'/'..name..'.jkr','wb'))
        f:write(love.data.compress('string','deflate',STR_PACK(data),1));f:close()
    end
end
function bench_verify()
    assert(G.LANG.key=='zh_CN', 'Benchmark requires Simplified Chinese')
    assert(G.PROFILES[G.SETTINGS.profile].all_unlocked and #G.P_LOCKED==0)
    local counts={}
    for _,set in ipairs({'Joker','Back','Voucher','Tarot','Planet','Spectral','Booster'}) do
        local n=0
        for _,c in ipairs(G.P_CENTER_POOLS[set]) do
            if not c.wip and not c.demo then assert(c.discovered and c.unlocked~=false,c.key);n=n+1 end
        end
        counts[#counts+1]=set..'='..n
    end
    for _,pool in ipairs({G.P_BLINDS,G.P_TAGS,G.P_SEALS}) do
        for k,c in pairs(pool) do if not c.wip and not c.demo then assert(c.discovered,k) end end
    end
    local f=assert(io.open(os.getenv('BP_OUT')..'/verified-profile.txt','w'))
    f:write(table.concat(counts,' ')..' locked=0 language='..G.LANG.key);f:close()
end
"""


def make_save(folder, ident=None, fresh=True):
    ident = ident or "bp-full-" + uuid.uuid4().hex
    save = Path(os.environ["APPDATA"]) / ident
    if fresh or not (save / "1").exists():
        shutil.copytree(root / "template", save / "1", dirs_exist_ok=True)
    (folder / "identity.txt").write_text(ident)
    return ident, save


def fixture():
    exe = runtime / "Balatro.exe"
    with zipfile.ZipFile(exe) as z:
        prefix = exe.read_bytes()[: min(i.header_offset for i in z.infolist())]
        mem = io.BytesIO()
        with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as out:
            for n in z.namelist():
                data = z.read(n)
                if n == "main.lua":
                    s = data.decode()
                    s = (
                        s[: s.index("function love.load()")]
                        + profile_lua
                        + lua
                        + s[s.index("function love.quit()") :]
                    )
                    s += "\nfunction love.errorhandler(msg) local f=io.open(os.getenv('BP_OUT')..'/failure.txt','w');f:write(msg,debug.traceback());f:close();return function() return 1 end end\nlove.errhand=love.errorhandler\n"
                    data = s.encode()
                if n == "conf.lua":
                    data = data.replace(
                        b"function love.conf(t)",
                        b"function love.conf(t)\n t.identity=os.getenv('BP_IDENTITY')",
                    ).replace(b'"BalatroPlus-Headless"', b"os.getenv('BP_IDENTITY')")
                if n == "engine/headless.lua":
                    data = data.replace(
                        b"get_compressed, compress_and_save, remove_save = noop, noop, noop",
                        b"local read_save=get_compressed\n"
                        b"    get_compressed=function(p) if p=='1/profile.jkr' or p=='1/meta.jkr' or p=='1/save.jkr' then return read_save(p) end end\n"
                        b"    compress_and_save,remove_save=noop,noop",
                    )
                    data = data.replace(
                        b"G:start_up()",
                        b"G:start_up()\n"
                        b"    bench_verify()\n"
                        b"    G.F_NO_SAVING = false\n"
                        b"    if G.SAVE_MANAGER and G.SAVE_MANAGER.thread then G.SAVE_MANAGER.thread:start(2) end",
                    )
                    data = data.replace(
                        b"G:start_run({seed = seed, stake = stake})",
                        b"local benchmark_resume = os.getenv('BALATRO_RESUME') == '1'\n"
                        b"    if benchmark_resume then\n"
                        b"        local saved = get_compressed(G.SETTINGS.profile..'/save.jkr')\n"
                        b"        if saved then G:start_run({savetext = STR_UNPACK(saved)}) else G:start_run({seed = seed, stake = stake}) end\n"
                        b"    else\n"
                        b"        G:start_run({seed = seed, stake = stake})\n"
                        b"    end",
                    )
                out.writestr(n, data)
    (runtime / "BenchGame.exe").write_bytes(prefix + mem.getvalue())


def gui(
    folder, effort, api_key, endpoint="https://api.deepseek.com/anthropic", timeout=7200
):
    ident, save = make_save(folder)
    tokenfile = save / "balatro-model.dat"
    tokenfile.write_bytes(
        win32crypt.CryptProtectData(
            f"api\n{endpoint}\ndeepseek-flash\n{api_key}\n{effort}\n0".encode(),
            None,
            None,
            None,
            None,
            1,
        )
    )
    env = {**os.environ, "BP_OUT": str(folder), "BP_IDENTITY": ident, "BP_SEED": seed}
    try:
        subprocess.run(
            [str(runtime / "BenchGame.exe")],
            cwd=runtime,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=quiet,
            timeout=timeout,
            check=False,  # The game's terminal record determines the outcome.
        )
    finally:
        tokenfile.unlink(missing_ok=True)
    if not (folder / "terminal.json").exists():
        raise RuntimeError(
            (folder / "failure.txt").read_text(encoding="utf8")
            if (folder / "failure.txt").exists()
            else "no GUI terminal state"
        )
    return json.loads((folder / "terminal.json").read_text())


def claude(folder, effort, ident=None, resume=False):
    ident, _ = make_save(folder, ident=ident, fresh=not resume)
    config = {
        "mcpServers": {
            "balatro-headless": {
                "command": str(runtime / "balatro_mcp.exe"),
                "args": [
                    "--headless",
                    "--game",
                    str(runtime / "BenchGame.exe"),
                    "--stake",
                    "3",
                    "--no-allow-joker-upgrades",
                    "--seed",
                    seed,
                    "--result",
                    str(folder / "terminal.json"),
                ],
                "env": {"BP_IDENTITY": ident, "BP_OUT": str(folder)},
                "alwaysLoad": True,
            }
        }
    }
    if resume:
        config["mcpServers"]["balatro-headless"]["args"].append("--resume")
    write(folder / "mcp.json", config)
    local_token = uuid.uuid4().hex

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            if (
                self.headers.get("Authorization") != "Bearer " + local_token
                and self.headers.get("x-api-key") != local_token
            ):
                self.send_error(401)
                return
            body = self.rfile.read(int(self.headers["content-length"]))
            d = json.loads(body)
            if (
                self.path.split("?")[0] != "/anthropic/v1/messages"
                or d.get("model") != "deepseek-flash"
                or seed.encode() in body
            ):
                self.send_error(400, "Invalid benchmark request")
                return
            append(
                folder / "wire.jsonl",
                {
                    "time": time.time(),
                    "model": d["model"],
                    "effort": d.get("output_config", {}).get("effort"),
                    "thinking": d.get("thinking", {}).get("type"),
                    "messages": len(d["messages"]),
                },
            )
            headers = {
                k: v
                for k, v in self.headers.items()
                if k.lower()
                not in (
                    "host",
                    "connection",
                    "x-api-key",
                    "authorization",
                    "content-length",
                    "accept-encoding",
                    "proxy-connection",
                )
            }
            headers["x-api-key"] = key
            try:
                with (
                    httpx.Client(timeout=180) as client,
                    client.stream(
                        "POST",
                        "https://api.deepseek.com" + self.path,
                        headers=headers,
                        content=body,
                    ) as r,
                ):
                    self.send_response(r.status_code)
                    self.send_header(
                        "Content-Type",
                        r.headers.get("content-type", "application/json"),
                    )
                    self.end_headers()
                    for part in r.iter_bytes():
                        self.wfile.write(part)
                        self.wfile.flush()
            except (OSError, httpx.HTTPError):
                self.close_connection = True

    server = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {
        **os.environ,
        "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}/anthropic",
        "ANTHROPIC_AUTH_TOKEN": local_token,
        "CLAUDE_CONFIG_DIR": str(folder / "config"),
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "MCP_CONNECTION_NONBLOCKING": "0",
        "ENABLE_TOOL_SEARCH": "false",
        "CLAUDE_CODE_MAX_RETRIES": "2",
    }
    env.pop("ANTHROPIC_API_KEY", None)
    env.pop("DEEPSEEK_API_KEY", None)
    system_prompt = (
        "You are playing Balatro. Call mcp__balatro-headless__get_state for the "
        "table and rules. Use only your Balatro tools. Continue until ante 8 victory "
        "or game over."
    )
    if resume:
        system_prompt += (
            " This run was resumed from a checkpoint; get_state returns the resumed table."
        )
    cmd = [
        str(cli),
        "--bare",
        "--setting-sources=",
        "--strict-mcp-config",
        "--mcp-config",
        str(folder / "mcp.json"),
        "--tools=",
        "--allowedTools",
        "mcp__balatro-headless__*",
        "--model",
        "deepseek-flash[1m]",
        "--effort",
        effort,
        "--system-prompt",
        system_prompt,
        "-p",
        "--no-session-persistence",
        "--verbose",
        "--output-format",
        "stream-json",
        "--",
        "Play this run to beat the ante 8 Boss. Continue until victory or defeat.",
    ]
    try:
        with (
            (folder / "events.jsonl").open("wb") as out,
            (folder / "stderr.txt").open("wb") as err,
        ):
            subprocess.run(
                cmd,
                env=env,
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                creationflags=quiet,
                timeout=7200,
                check=False,  # Claude may exit after the game has written its result.
            )
    finally:
        server.shutdown()
        server.server_close()
    if not (folder / "terminal.json").exists():
        raise RuntimeError("Claude Code ended before a terminal game result")
    wire = [json.loads(s) for s in (folder / "wire.jsonl").read_text().splitlines()]
    if not wire or any(
        r["effort"] != effort or r["thinking"] not in ("adaptive", "enabled")
        for r in wire
    ):
        raise RuntimeError("inconsistent reasoning effort on wire")
    return json.loads((folder / "terminal.json").read_text())["results"][-1]


def group(mode, effort, rep):
    target = root / f"{mode}-{effort}-{rep}"
    if (target / "summary.json").exists():
        return
    target.mkdir(exist_ok=True)
    for attempt in range(1, 4):
        f = target / f"try-{attempt}"
        if f.exists():
            continue
        f.mkdir()
        ident = None
        ident_path = target / "identity.txt"
        if ident_path.exists():
            ident = ident_path.read_text(encoding="utf-8").strip() or None
        save_path = Path(os.environ["APPDATA"]) / ident / "1/save.jkr" if ident else None
        resume = bool(save_path and save_path.exists())
        before = time.time()
        try:
            data = (
                gui(f, effort, key)
                if mode == "F8"
                else claude(f, effort, ident=ident, resume=resume)
            )
            if data["outcome"] not in ("lost", "won"):
                raise ValueError("unfinished game")
            profile = (f / "verified-profile.txt").read_text()
            if "Joker=150" not in profile or "locked=0 language=zh_CN" not in profile:
                raise ValueError("unverified profile or language")
            write(
                target / "summary.json",
                dict(
                    mode=mode,
                    effort=effort,
                    rep=rep,
                    attempt=attempt,
                    resumed=resume,
                    language="zh_CN",
                    seconds=time.time() - before,
                    started=before,
                    **data,
                ),
            )
            emit(
                f"{target.name} {data['outcome']} ante {data['ante']} ({round(time.time() - before)} s)"
            )
            break
        except Exception as e:  # noqa: BLE001 -- isolate technical failures to this sample.
            write(f / "error.json", {"error": str(e), "duration": time.time() - before})
            emit(f"{target.name} attempt {attempt}: {str(e)[:160]}")
            if mode != "F8":
                try:
                    attempt_ident = (f / "identity.txt").read_text(
                        encoding="utf-8"
                    ).strip()
                except FileNotFoundError:
                    attempt_ident = None
                if attempt_ident:
                    ident_path.write_text(attempt_ident, encoding="utf-8")
            if attempt == 1:
                time.sleep(8)


if __name__ == "__main__":
    key = provider_key()
    if not cli.is_file():
        raise SystemExit("Set BALATRO_BENCH_CLAUDE to the actual claude.exe")
    fixture()
    template = root / "template"
    template.mkdir(exist_ok=True)
    if not (template / "meta.jkr").exists():
        subprocess.run(
            [str(runtime / "BenchGame.exe")],
            cwd=runtime,
            env={
                **os.environ,
                "BP_OUT": str(template),
                "BP_IDENTITY": "bp-export-" + uuid.uuid4().hex,
                "BP_EXPORT": "1",
            },
            timeout=90,
            check=True,
        )
    assert all((template / (n + ".jkr")).is_file() for n in ("meta", "profile"))
    with futures.ThreadPoolExecutor(max_workers=18) as pool:
        pending = [
            pool.submit(group, m, e, r)
            for r in (1, 2, 3)
            for m in ("F8", "CC")
            for e in ("low", "high", "max")
        ]
        for f in futures.as_completed(pending):
            f.result()
    completed = len(list(root.glob("*/summary.json")))
    print("COMPLETE", completed, flush=True)
    if completed != 18:
        raise SystemExit("Incomplete matrix: inspect try-*/error.json before retrying.")
