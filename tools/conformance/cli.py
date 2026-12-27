from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .models import InputReadError, load_profile, read_events_lines
from .report import evaluate_conformance, render_json_report, render_markdown_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m tools.conformance")
    parser.add_argument("--events", required=True, type=Path)
    parser.add_argument("--profile", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        profile = load_profile(args.profile)
        lines = read_events_lines(args.events)
    except InputReadError as exc:
        print(f"conformance input error: {exc}", file=sys.stderr)
        return 3

    try:
        report = evaluate_conformance(lines, profile)
    except Exception as exc:
        print(f"conformance internal error: {type(exc).__name__}", file=sys.stderr)
        return 4

    try:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "report.json").write_text(render_json_report(report), encoding="utf-8")
        (args.out / "report.md").write_text(render_markdown_report(report), encoding="utf-8")
    except OSError as exc:
        print(f"conformance output error: {exc}", file=sys.stderr)
        return 3

    return int(report["exit_code"])
