# /// script
# requires-python = ">=3.11"
# dependencies = ["PyYAML>=6.0,<7.0", "defusedxml>=0.7.1,<0.8"]
# ///
"""One command for macOS and Windows: uv run demo.py"""
import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("Python 3.11 or newer is needed. Run: uv run demo.py")

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from van_article_publishing_system.web.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(["--data", str(ROOT / ".demo-data"), *sys.argv[1:]]))
