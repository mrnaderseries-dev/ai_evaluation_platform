from __future__ import annotations

import json
from math import isfinite
from pathlib import Path
from typing import Any, NoReturn


class JsonFileError(ValueError):
    pass


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    names = [name for name, _value in pairs]
    repeated = sorted({name for name in names if names.count(name) > 1})

    if repeated:
        raise JsonFileError(f"the file names {', '.join(map(repr, repeated))} twice")
    return dict(pairs)


def _constant(name: str) -> NoReturn:
    raise JsonFileError(f"the file holds {name}, which is not JSON")


def _storable(value: Any, path: str) -> None:
    if isinstance(value, str):
        if "\x00" in value or any("\ud800" <= letter <= "\udfff" for letter in value):
            raise JsonFileError(f"{path} holds a character that cannot be stored")
    elif isinstance(value, float):
        if not isfinite(value):
            raise JsonFileError(f"{path} holds a number that is too large")
    elif isinstance(value, dict):
        for name, item in value.items():
            _storable(name, f"a name in {path}")
            _storable(item, f"{path}.{name}" if path else name)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _storable(item, f"{path}[{index}]")


def read_json_object(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(
            path.read_text(encoding="utf-8-sig"),
            object_pairs_hook=_unique,
            parse_constant=_constant,
        )
    except OSError as error:
        raise JsonFileError(f"{path} cannot be read: {type(error).__name__}") from None
    except JsonFileError:
        raise
    except (ValueError, RecursionError) as error:
        raise JsonFileError(f"{path} is not valid JSON: {type(error).__name__}") from None

    if not isinstance(document, dict):
        raise JsonFileError("the file must hold one JSON object")

    _storable(document, "")
    return document


__all__ = ["JsonFileError", "read_json_object"]
