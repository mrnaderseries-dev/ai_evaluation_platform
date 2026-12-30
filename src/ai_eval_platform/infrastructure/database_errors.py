from __future__ import annotations

from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine


def remove_row_values(shown: BaseException | None, original: BaseException) -> None:
    primary = getattr(getattr(original, "diag", None), "message_primary", None)

    if not primary:
        return

    full = str(original)
    original.args = (primary,)

    if shown is not None and shown.args:
        shown.args = (str(shown.args[0]).replace(full, primary), *shown.args[1:])


def _on_error(context: Any) -> None:
    remove_row_values(context.sqlalchemy_exception, context.original_exception)


def quiet_engine(database_url: str, **options: Any) -> Engine:
    engine = create_engine(database_url, hide_parameters=True, **options)
    event.listen(engine, "handle_error", _on_error)
    return engine


__all__ = ["quiet_engine", "remove_row_values"]
