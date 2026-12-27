"""One complete local evaluation of the shop agent, and the same run broken on purpose.

Run: ``python -m tools.full_run.run --agent-python PATH [--output DIR] [--only NAME ...] [--parallel N]``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from .scenarios import SCENARIOS, Report, run_scenario
from .setup import REPOSITORY, SHOP_AGENT, FullRunError, Stack, migrate, postgres

TEMPLATE = "migrated"


def _agent_python(given: Path | None) -> Path:
    folder, name = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")
    path = given or SHOP_AGENT / ".venv" / folder / name
    if not path.is_file():
        raise FullRunError(f"No Python for the shop agent at {path}; give --agent-python.")
    return path.absolute()


def _output(given: Path | None) -> Path:
    path = (given or Path(tempfile.mkdtemp(prefix="full-run-"))).resolve()
    if path == REPOSITORY or REPOSITORY in path.parents:
        raise FullRunError("The output folder must be outside the repository.")
    path.mkdir(parents=True, exist_ok=True)
    if any(path.iterdir()):
        raise FullRunError(f"The output folder {path} is not empty.")
    return path


def _print(report: Report) -> None:
    print(f"\n{'OK' if not report.problems else 'PROBLEM'} {report.scenario}: {report.title}")
    for label, state in report.states.items():
        print(f"  [{label}]")
        for name, value in state.items():
            print(f"    {name}: {json.dumps(value, ensure_ascii=False)}")
    for name, value in report.notes.items():
        print(f"  {name}: {json.dumps(value, ensure_ascii=False)}")
    for problem in report.problems:
        print(f"  PROBLEM: {problem}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.full_run.run")
    parser.add_argument("--agent-python", type=Path, help="Python that has the shop agent's requirements")
    parser.add_argument("--output", type=Path, help="new or empty folder outside the repository")
    parser.add_argument("--only", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument("--parallel", type=int, choices=range(1, 5), default=1, help="scenarios at the same time")
    arguments = parser.parse_args(argv)
    started = time.monotonic()

    try:
        python = _agent_python(arguments.agent_python)
        output = _output(arguments.output)
        print(f"output: {output}", flush=True)
        with postgres() as server:
            server.create(TEMPLATE)
            migrate(server.url(TEMPLATE), output)
            for name in arguments.only:
                server.create(name, TEMPLATE)
            with ThreadPoolExecutor(arguments.parallel) as pool:
                reports = list(
                    pool.map(lambda name: run_scenario(name, Stack(name, server, output, python)), arguments.only)
                )
    except FullRunError as error:
        print(f"full run: {error}", file=sys.stderr)
        return 1

    for report in reports:
        _print(report)
    (output / "report.json").write_text(
        json.dumps([asdict(report) for report in reports], indent=2, ensure_ascii=False), encoding="utf-8"
    )
    failed = [report.scenario for report in reports if report.problems]
    print(f"\n{len(reports) - len(failed)} of {len(reports)} scenarios as expected, {time.monotonic() - started:.0f} s")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
