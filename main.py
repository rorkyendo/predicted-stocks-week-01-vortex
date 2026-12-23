"""Sandbox entrypoint for predicted-stocks-week-01 (Python 3.13, stdlib).

The make.fun sandbox is network-isolated with env_secrets: false; the
only scored artifact is PREDICTED.json, copied byte-for-byte from the
repository root (/bot) to /output/PREDICTED.json. Live trading runs
on our own infrastructure via bot.py; bind.py produced PREDICTED.json.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(bot_dir / "PREDICTED.json",
                        output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
