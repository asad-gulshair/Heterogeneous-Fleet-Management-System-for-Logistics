"""Build the installable Windows package:  python scripts/make_release.py  ->  dist/TusCore-<version>-windows.zip

The zip holds everything a customer needs (backend, console, example layouts, sample floor plan, docs, ROS 2
bridge, results of the reference comparison). Unzip anywhere, double-click install.bat. Windows scripts get CRLF
line endings; nothing personal (data/ folder, .venv, caches, .git) is included.
"""
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", "data", ".venv", "__pycache__", ".pytest_cache", "dist", "node_modules"}
SKIP_FILES = {".DS_Store"}


def version() -> str:
    m = re.search(r'^VERSION = "([^"]+)"', (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else "dev"


def main():
    out = ROOT / "dist" / f"TusCore-{version()}-windows.zip"
    out.parent.mkdir(exist_ok=True)
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(ROOT.rglob("*")):
            rel = p.relative_to(ROOT)
            if p.is_dir() or any(part in SKIP_DIRS for part in rel.parts) or p.name in SKIP_FILES or p.suffix == ".pyc":
                continue
            arc = Path("TusCore") / rel
            if p.suffix.lower() in (".bat", ".ps1", ".cmd"):
                text = p.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
                z.writestr(str(arc), text)
            else:
                z.write(p, str(arc))
            n += 1
    print(f"{out}  ({n} files, {out.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    sys.exit(main())
