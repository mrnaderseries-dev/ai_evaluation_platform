from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for candidate in (ROOT / "src", ROOT):
    path = str(candidate)
    if path not in sys.path:
        sys.path.insert(0, path)
