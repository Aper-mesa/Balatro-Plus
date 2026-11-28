"""Build a test copy from the checked-out revision and the player's licensed game."""

import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

root = Path(__file__).resolve().parent
repo, official = (Path(arg).resolve(strict=True) for arg in sys.argv[1:3])


def git(*args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


revision = git("rev-parse", "HEAD").decode().strip()
if git("status", "--porcelain", "--untracked-files=no").strip():
    raise SystemExit("Check out the benchmark revision in a clean worktree")
runtime = root / "runtime"
runtime.mkdir(exist_ok=True)
exe = runtime / "Balatro.exe"
if exe.resolve() == official:
    raise SystemExit("Use an independent benchmark directory")
paths = git("ls-files", "-z").decode().split("\0")
files = {
    p
    for p in paths
    if p
    and (
        p == "version.jkr"
        or p.endswith(".lua")
        and ("/" not in p or p.startswith(("engine/", "functions/")))
    )
}
with zipfile.ZipFile(official) as source:
    if not source.read("version.jkr").startswith(b"1.0.1o"):
        raise SystemExit("Expected a Balatro 1.0.1o fused executable")
    offset = min(item.header_offset for item in source.infolist())
    with official.open("rb") as loader:
        exe.write_bytes(loader.read(offset))
    with zipfile.ZipFile(exe, "a", compression=zipfile.ZIP_DEFLATED) as target:
        for entry in source.namelist():
            if entry.startswith(("resources/", "localization/")) and not entry.endswith(
                "/"
            ):
                target.writestr(entry, source.read(entry))
        for name in sorted(files):
            target.writestr(name, git("show", revision + ":" + name))
for dll in official.parent.glob("*.dll"):
    shutil.copy2(dll, runtime / dll.name)
(runtime / "steam_appid.txt").write_text("2379780\n", encoding="ascii")
subprocess.run(
    [sys.executable, "-I", str(repo / "build_mcp.py"), "--dist-dir", str(runtime)],
    cwd=repo,
    check=True,
)


def sha256(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


(root / "build.json").write_text(
    json.dumps(
        {
            "revision": revision,
            "base_sha256": sha256(official),
            "game_sha256": sha256(exe),
            "adapter_sha256": sha256(runtime / "balatro_mcp.exe"),
        },
        indent=2,
    ),
    encoding="utf8",
)
