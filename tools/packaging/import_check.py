"""Import every packaged module from an installed wheel.

Why the wheel and a separate interpreter
----------------------------------------
Importing from the source tree proves only that the checkout is complete. The
distribution can still be broken in ways ``src`` cannot show: a package
directory without ``__init__.py`` is importable from ``src`` but absent from a
``pkgutil``-driven walk, and a module excluded by the packaging configuration
imports from ``src`` while the wheel simply does not contain it.

This check therefore walks the filesystem under ``src/ai_eval_platform``,
converts every ``.py`` path to a module name, builds the wheel, installs that
wheel into a fresh virtual environment outside the repository, and imports each
module there with ``python -I``. Isolated mode drops the working directory and
``PYTHONPATH`` from ``sys.path``, and the child asserts that the imported
package resolves inside the virtual environment, so nothing can be satisfied by
the checkout.

Modules excluded from the distribution on purpose (the one-off development
scripts in ``ai_eval_platform.scratchpad``) are counted separately instead of
being silently dropped. ``found`` counts what the wheel must contain.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

PACKAGE = "ai_eval_platform"

#: Modules that exist in ``src`` and deliberately do not ship. Each is a
#: one-off development script, and ``pyproject.toml`` excludes the whole
#: ``ai_eval_platform.scratchpad`` package from the distribution. The list is
#: explicit rather than a prefix so a new module cannot join the exclusion by
#: being placed in that directory; it must be added here, with a reason.
EXCLUDED_MODULES: dict[str, str] = {
    "ai_eval_platform.scratchpad": (
        "one-off development package; excluded from the wheel in pyproject.toml"
    ),
    "ai_eval_platform.scratchpad.concat_inv": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.concat_mig": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.concat_report": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.fix_int1": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.fix_int2": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.fix_norm": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.fix_norm2": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.fix_planner1": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.fix_planner1b": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.fix_planner2": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.gen_diff": (
        "one-off development script; not shipped in the wheel"
    ),
    "ai_eval_platform.scratchpad.write_report1": (
        "one-off development script; not shipped in the wheel"
    ),
}

CHILD_SCRIPT = """
import importlib
import json
import sys

import ai_eval_platform

venv_root = sys.argv[2]
package_file = ai_eval_platform.__file__ or ""

if not package_file.lower().startswith(venv_root.lower()):
    print(json.dumps({
        "package_file": package_file,
        "imported": 0,
        "failures": [{
            "module": "ai_eval_platform",
            "error": "imported package did not resolve inside the virtual environment: " + package_file,
        }],
    }))
    raise SystemExit(0)

modules = json.loads(open(sys.argv[1], "r", encoding="utf-8").read())
failures = []
imported = 0

for name in modules:
    try:
        importlib.import_module(name)
        imported += 1
    except BaseException as exc:
        failures.append({"module": name, "error": type(exc).__name__ + ": " + str(exc)})

print(json.dumps({
    "package_file": package_file,
    "imported": imported,
    "failures": failures,
}))
"""


class ImportCheckError(RuntimeError):
    """Building, installing or running the check failed."""


@dataclass(frozen=True)
class ImportCheckResult:
    found: int
    imported: int
    excluded: int
    failed: tuple[tuple[str, str], ...]
    package_file: str
    modules: tuple[str, ...]
    excluded_shipped: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return (
            not self.failed
            and self.found == self.imported
            and not self.excluded_shipped
        )


def module_name_for(relative_path: Path) -> str:
    """``schemas/events/common.py`` -> ``ai_eval_platform.schemas.events.common``."""
    parts = list(relative_path.with_suffix("").parts)

    if parts and parts[-1] == "__init__":
        parts.pop()

    return ".".join([PACKAGE, *parts])


def is_excluded(module_name: str) -> bool:
    return module_name in EXCLUDED_MODULES


def discover_modules(package_dir: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Every module under ``package_dir``, split into packaged and excluded."""
    packaged: list[str] = []
    excluded: list[str] = []

    for path in sorted(package_dir.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue

        name = module_name_for(path.relative_to(package_dir))

        if is_excluded(name):
            excluded.append(name)
        else:
            packaged.append(name)

    return tuple(packaged), tuple(excluded)


def _module_paths(module_name: str) -> tuple[str, ...]:
    """The wheel member paths ``module_name`` could occupy."""
    parts = module_name.split(".")[1:]
    base = "/".join([PACKAGE, *parts])
    return (f"{base}.py", f"{base}/__init__.py")


def shipped_exclusions(wheel_path: Path, excluded: Sequence[str]) -> tuple[str, ...]:
    """Excluded modules the built wheel contains anyway; empty is correct."""
    with zipfile.ZipFile(wheel_path) as archive:
        members = set(archive.namelist())

    return tuple(
        sorted(
            name
            for name in excluded
            if any(candidate in members for candidate in _module_paths(name))
        )
    )


def _run(command: Sequence[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        list(command),
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=600,
    )

    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()[-2000:]
        raise ImportCheckError(
            f"command failed with exit {completed.returncode}: "
            f"{' '.join(command[:4])} ...\n{detail}"
        )

    return completed


def run_import_check(project_root: Path | None = None) -> ImportCheckResult:
    root = (project_root or Path(__file__).resolve().parents[2]).resolve()
    package_dir = root / "src" / PACKAGE

    if not package_dir.is_dir():
        raise ImportCheckError(f"{package_dir} does not exist")

    modules, excluded = discover_modules(package_dir)
    workspace = Path(tempfile.mkdtemp(prefix="ai-eval-import-check-")).resolve()

    if workspace.is_relative_to(root):
        shutil.rmtree(workspace, ignore_errors=True)
        raise ImportCheckError(
            "the temporary environment must be outside the repository"
        )

    try:
        wheel_dir = workspace / "wheel"
        wheel_dir.mkdir()

        _run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--disable-pip-version-check",
                "--wheel-dir",
                str(wheel_dir),
                str(root),
            ],
            cwd=workspace,
        )

        wheels = sorted(wheel_dir.glob("*.whl"))

        if len(wheels) != 1:
            raise ImportCheckError(
                f"expected exactly one wheel, found {[w.name for w in wheels]}"
            )

        venv_dir = workspace / "venv"
        _run(
            [sys.executable, "-m", "venv", "--system-site-packages", str(venv_dir)],
            cwd=workspace,
        )

        venv_python = (
            venv_dir / "Scripts" / "python.exe"
            if os.name == "nt"
            else venv_dir / "bin" / "python"
        )

        _run(
            [
                str(venv_python),
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--no-index",
                "--force-reinstall",
                "--disable-pip-version-check",
                str(wheels[0]),
            ],
            cwd=workspace,
        )

        module_list = workspace / "modules.json"
        module_list.write_text(json.dumps(list(modules)), encoding="utf-8")

        completed = _run(
            [
                str(venv_python),
                "-I",
                "-c",
                CHILD_SCRIPT,
                str(module_list),
                str(venv_dir),
            ],
            cwd=workspace,
        )

        try:
            payload = json.loads(completed.stdout.strip().splitlines()[-1])
        except (IndexError, json.JSONDecodeError) as exc:
            raise ImportCheckError(
                f"the isolated import process produced no result: {completed.stdout[-1000:]}"
            ) from exc

        failures = tuple(
            (item["module"], item["error"]) for item in payload.get("failures", [])
        )

        return ImportCheckResult(
            found=len(modules),
            imported=int(payload.get("imported", 0)),
            excluded=len(excluded),
            failed=failures,
            package_file=str(payload.get("package_file", "")),
            modules=modules,
            excluded_shipped=shipped_exclusions(wheels[0], excluded),
        )
    finally:
        shutil.rmtree(workspace, ignore_errors=True)


def report(result: ImportCheckResult) -> int:
    print(f"modules found in src: {result.found}")
    print(f"modules imported from the wheel: {result.imported}")
    print(f"import failures: {len(result.failed)}")
    print(f"development scripts excluded from the wheel: {result.excluded}")

    for module in sorted(EXCLUDED_MODULES):
        print(f"  excluded {module}: {EXCLUDED_MODULES[module]}")

    print(f"package resolved at: {result.package_file}")

    for module, error in result.failed:
        print(f"FAILED {module}: {error}")

    for module in result.excluded_shipped:
        print(
            f"FAILED {module}: listed as excluded but present in the built wheel"
        )

    if result.ok:
        print("RESULT: OK")
        return 0

    print("RESULT: FAILED")
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.packaging.import_check",
        description=(
            "Build the wheel, install it into a clean external virtual "
            "environment and import every module found under src."
        ),
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=None,
        help="Repository root (default: inferred from this file).",
    )
    arguments = parser.parse_args(argv)

    try:
        result = run_import_check(arguments.project_root)
    except ImportCheckError as exc:
        print(f"import check could not run: {exc}", file=sys.stderr)
        return 2

    return report(result)


if __name__ == "__main__":
    raise SystemExit(main())
