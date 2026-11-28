"""Build the Windows stdio MCP adapter beside Balatro.exe."""
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, default=root / "dist/BalatroPlus-AI")
    output = parser.parse_args().dist_dir.resolve()
    with tempfile.TemporaryDirectory(prefix="balatro-mcp-build-") as tmp:
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--onefile", "--console", "--noconfirm",
            "--copy-metadata", "mcp", "--collect-data", "mcp",
            "--distpath", str(output), "--workpath", tmp, "--specpath", tmp,
            str(root / "balatro_mcp.py"),
        ], cwd=tmp, check=True)
    shutil.copyfile(root / "claude-mcp.json", output / ".mcp.json")
