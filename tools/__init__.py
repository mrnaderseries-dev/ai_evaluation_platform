"""Repository-local tooling.

Not part of the installed ``ai_eval_platform`` package: these are CI gates and
infrastructure helpers that run from a checkout. ``pyproject.toml`` puts the
repository root on ``sys.path`` for pytest, so ``python -m tools.ci.<name>``
works without installing anything.
"""
