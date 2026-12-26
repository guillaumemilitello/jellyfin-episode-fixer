#!/usr/bin/env python3
"""Backward-compatible wrapper around `jellyfin_episode_fixer.cli`.

Allows running directly with `uv run --no-project scripts/sync_jellyfin_thumbnails.py`
without installing the package first.
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from jellyfin_episode_fixer.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
