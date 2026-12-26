from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SET = "default"


@dataclass(frozen=True)
class ScriptSet:
    scripts: Path
    cases: Path
    verdicts: Path | None = None
    text_checks: Path | None = None

    def recorded_verdicts(self) -> dict[str, str]:
        if self.verdicts is None:
            return {}

        return json.loads(self.verdicts.read_text(encoding="utf-8"))


SCRIPT_SETS = {
    DEFAULT_SET: ScriptSet(
        ROOT / "scripts.json",
        ROOT / "cases.json",
        text_checks=ROOT / "text_checks.json",
    ),
    "behavior": ScriptSet(
        ROOT / "behavior" / "scripts.json",
        ROOT / "behavior" / "cases.json",
        ROOT / "behavior" / "verdicts.json",
    ),
    "holdout": ScriptSet(
        ROOT / "behavior_holdout" / "scripts.json",
        ROOT / "behavior_holdout" / "cases.json",
        ROOT / "behavior_holdout" / "verdicts.json",
    ),
    "hard": ScriptSet(ROOT / "hard" / "scripts.json", ROOT / "hard" / "cases.json"),
}
