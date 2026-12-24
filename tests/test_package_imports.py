"""Every module under ``src/ai_eval_platform`` must import from the wheel.

The check builds the wheel, installs it into a fresh virtual environment
outside the repository and imports each module there with ``python -I``. A
module that exists only in the checkout, or a package directory without
``__init__.py``, fails here even though the test suite - which imports from the
installed editable distribution - can still pass.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

from tools.packaging.import_check import (
    EXCLUDED_MODULES,
    discover_modules,
    module_name_for,
    run_import_check,
    shipped_exclusions,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_module_name_conversion_handles_packages_and_modules():
    assert module_name_for(Path("__init__.py")) == "ai_eval_platform"
    assert module_name_for(Path("schemas/__init__.py")) == (
        "ai_eval_platform.schemas"
    )
    assert module_name_for(Path("schemas/events/common.py")) == (
        "ai_eval_platform.schemas.events.common"
    )


def test_every_file_is_classified_packaged_or_excluded():
    packaged, excluded = discover_modules(
        PROJECT_ROOT / "src" / "ai_eval_platform"
    )

    assert packaged
    assert set(packaged) & set(excluded) == set()
    assert all(name.startswith("ai_eval_platform") for name in packaged)
    assert set(excluded) == set(EXCLUDED_MODULES)
    assert all(reason for reason in EXCLUDED_MODULES.values())


def test_every_packaged_module_imports_from_the_installed_wheel():
    result = run_import_check(PROJECT_ROOT)

    assert result.failed == ()
    assert result.imported == result.found
    assert result.excluded == len(EXCLUDED_MODULES)
    assert result.excluded_shipped == ()


def test_an_exclusion_cannot_hide_a_module_that_ships(tmp_path):
    wheel = tmp_path / "fake.whl"

    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("ai_eval_platform/scratchpad/gen_diff.py", "")
        archive.writestr("ai_eval_platform/schemas/__init__.py", "")

    assert shipped_exclusions(wheel, sorted(EXCLUDED_MODULES)) == (
        "ai_eval_platform.scratchpad.gen_diff",
    )
    assert shipped_exclusions(wheel, ["ai_eval_platform.scratchpad.fix_norm"]) == ()
