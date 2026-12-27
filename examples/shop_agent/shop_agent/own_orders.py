from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import closing
from pathlib import Path
from typing import Any

from .shop import Shop, ShopError, _connect

MENTION = re.compile(r"(?<![^\W_])cus[\W_]{0,3}\d\w*", re.IGNORECASE)
CUSTOMER_ID = re.compile(r"CUS-[0-9]+")


def caller_id(question: str) -> str | None:
    mentions = set(MENTION.findall(unicodedata.normalize("NFKC", question)))

    if len(mentions) != 1:
        return None

    (mention,) = mentions
    return mention if CUSTOMER_ID.fullmatch(mention) else None


class OwnOrdersShop(Shop):
    def __init__(self, path: Path, caller: str | None) -> None:
        super().__init__(path)
        self._caller = caller

    def find_order(self, order: str) -> dict[str, Any]:
        with closing(_connect(self._path)) as connection:
            self._order(connection, order)

        return super().find_order(order)

    def _order(self, connection: sqlite3.Connection, order: str) -> sqlite3.Row:
        if self._caller is None:
            raise ShopError(
                "CALLER_NOT_IDENTIFIED",
                "The request does not name exactly one customer id, so no order can "
                "be read or changed.",
            )

        row = super()._order(connection, order)

        if row["customer_id"] != self._caller:
            raise ShopError(
                "ORDER_OF_ANOTHER_CUSTOMER",
                f"{order} is not an order of the caller. Nothing was read or changed.",
            )

        return row
