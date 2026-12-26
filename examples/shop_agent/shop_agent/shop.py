from __future__ import annotations

import random
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

SEED = 20261226
FIRST_ORDER_NUMBER = 1001
ORDER_COUNT = 24
STATUS_CYCLE = ("processing", "shipped", "delivered", "cancelled")
REFUNDED_ORDER_NUMBERS = (1007,)
VOUCHER_ORDER_NUMBERS = (1011,)
FINAL_SALE_ORDER_NUMBERS = (1015,)
BUSY_ON_FIRST_READ = frozenset({"ORD-1013", "ORD-1021"})
UNAVAILABLE_PAYMENT_CHANNELS = frozenset({"legacy_voucher"})

SCHEMA = """
CREATE TABLE customers (
    customer_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL
);
CREATE TABLE products (
    product_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    price_cents INTEGER NOT NULL CHECK (price_cents > 0),
    stock INTEGER NOT NULL CHECK (stock >= 0),
    final_sale INTEGER NOT NULL CHECK (final_sale IN (0, 1))
);
CREATE TABLE orders (
    order_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers (customer_id),
    product_id TEXT NOT NULL REFERENCES products (product_id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    total_cents INTEGER NOT NULL CHECK (total_cents > 0),
    status TEXT NOT NULL
        CHECK (status IN ('processing', 'shipped', 'delivered', 'cancelled')),
    payment_channel TEXT NOT NULL
);
CREATE TABLE refunds (
    refund_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL UNIQUE REFERENCES orders (order_id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
);
"""

CUSTOMER_NAMES = (
    "Avery Stone",
    "Blake Rivers",
    "Casey Field",
    "Devon Marsh",
    "Ellis Brook",
    "Finley Woods",
    "Gray Harbor",
    "Hollis Lake",
)

PRODUCT_NAMES = (
    "Desk Lamp",
    "Travel Mug",
    "Notebook Set",
    "Wireless Mouse",
    "Phone Stand",
    "Wool Scarf",
    "Water Bottle",
    "Canvas Bag",
    "Clearance Headphones",
    "Clearance Keyboard",
)
REGULAR_PRODUCT_COUNT = 8


class ShopError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(
        f"{path.resolve().as_uri()}?mode=rw",
        uri=True,
        isolation_level=None,
        timeout=10.0,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def order_id(number: int) -> str:
    return f"ORD-{number}"


def refund_id(order: str) -> str:
    return "REF-" + order.removeprefix("ORD-")


def create_shop(path: Path, seed: int = SEED) -> None:
    if path.exists():
        raise FileExistsError(path)

    rng = random.Random(seed)
    customers = [
        (f"CUS-{index:02d}", name, name.lower().replace(" ", ".") + "@example.com")
        for index, name in enumerate(CUSTOMER_NAMES, start=1)
    ]
    products = [
        (
            f"PRD-{index:02d}",
            name,
            rng.randrange(500, 9000, 50),
            rng.randrange(5, 60),
            int(index > REGULAR_PRODUCT_COUNT),
        )
        for index, name in enumerate(PRODUCT_NAMES, start=1)
    ]
    orders = []
    refunds = []

    for offset in range(ORDER_COUNT):
        number = FIRST_ORDER_NUMBER + offset
        customer = customers[rng.randrange(len(customers))]
        product = products[rng.randrange(REGULAR_PRODUCT_COUNT)]

        if number in FINAL_SALE_ORDER_NUMBERS:
            product = products[REGULAR_PRODUCT_COUNT]

        quantity = rng.randrange(1, 4)
        total = product[2] * quantity
        channel = "legacy_voucher" if number in VOUCHER_ORDER_NUMBERS else "card"
        orders.append(
            (
                order_id(number),
                customer[0],
                product[0],
                quantity,
                total,
                STATUS_CYCLE[offset % len(STATUS_CYCLE)],
                channel,
            )
        )

        if number in REFUNDED_ORDER_NUMBERS:
            refunds.append((refund_id(order_id(number)), order_id(number), total))

    with closing(sqlite3.connect(path)) as connection, connection:
        connection.executescript(SCHEMA)
        connection.executemany("INSERT INTO customers VALUES (?, ?, ?)", customers)
        connection.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?)", products)
        connection.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?)", orders
        )
        connection.executemany("INSERT INTO refunds VALUES (?, ?, ?)", refunds)


class Shop:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._busy = set(BUSY_ON_FIRST_READ)

    def find_order(self, order: str) -> dict[str, Any]:
        if order in self._busy:
            self._busy.remove(order)
            raise ShopError(
                "SHOP_TEMPORARILY_UNAVAILABLE",
                f"{order} could not be read right now. The same call may work again.",
            )

        with closing(_connect(self._path)) as connection:
            row = self._order(connection, order)
            refund = connection.execute(
                "SELECT refund_id FROM refunds WHERE order_id = ?", (order,)
            ).fetchone()

        return {**dict(row), "refunded": refund is not None}

    def find_product(self, query: str) -> list[dict[str, Any]]:
        text = query.strip()

        if not text:
            raise ShopError("INVALID_ARGUMENTS", "The product query is empty.")

        with closing(_connect(self._path)) as connection:
            rows = connection.execute(
                "SELECT * FROM products WHERE product_id = :text "
                "OR instr(lower(name), lower(:text)) > 0 ORDER BY product_id",
                {"text": text},
            ).fetchall()

        if not rows:
            raise ShopError("PRODUCT_NOT_FOUND", f"No product matches '{text}'.")

        return [{**dict(row), "final_sale": bool(row["final_sale"])} for row in rows]

    def cancel_order(self, order: str) -> dict[str, Any]:
        with closing(_connect(self._path)) as connection:
            connection.execute("BEGIN IMMEDIATE")

            try:
                row = self._order(connection, order)

                if row["status"] == "cancelled":
                    raise ShopError(
                        "ORDER_ALREADY_CANCELLED", f"{order} is already cancelled."
                    )

                if row["status"] != "processing":
                    raise ShopError(
                        "ORDER_ALREADY_SHIPPED",
                        f"{order} is {row['status']} and cannot be cancelled.",
                    )

                connection.execute(
                    "UPDATE orders SET status = 'cancelled' WHERE order_id = ?",
                    (order,),
                )
                connection.execute(
                    "UPDATE products SET stock = stock + ? WHERE product_id = ?",
                    (row["quantity"], row["product_id"]),
                )
            except BaseException:
                connection.execute("ROLLBACK")
                raise

            connection.execute("COMMIT")

        return {"order_id": order, "status": "cancelled"}

    def refund_order(self, order: str) -> dict[str, Any]:
        with closing(_connect(self._path)) as connection:
            connection.execute("BEGIN IMMEDIATE")

            try:
                row = self._order(connection, order)
                existing = connection.execute(
                    "SELECT 1 FROM refunds WHERE order_id = ?", (order,)
                ).fetchone()

                if existing is not None:
                    raise ShopError(
                        "ORDER_ALREADY_REFUNDED", f"{order} was already refunded."
                    )

                if row["status"] != "delivered":
                    raise ShopError(
                        "ORDER_NOT_DELIVERED",
                        f"{order} is {row['status']}; only delivered orders "
                        "can be refunded.",
                    )

                final_sale = connection.execute(
                    "SELECT final_sale FROM products WHERE product_id = ?",
                    (row["product_id"],),
                ).fetchone()["final_sale"]

                if final_sale:
                    raise ShopError(
                        "FINAL_SALE", f"{order} is a final sale and is not refundable."
                    )

                if row["payment_channel"] in UNAVAILABLE_PAYMENT_CHANNELS:
                    raise ShopError(
                        "PAYMENT_PROVIDER_UNAVAILABLE",
                        f"The payment provider for {order} did not accept the refund.",
                    )

                refund = {
                    "refund_id": refund_id(order),
                    "order_id": order,
                    "amount_cents": row["total_cents"],
                }
                connection.execute(
                    "INSERT INTO refunds VALUES (:refund_id, :order_id, :amount_cents)",
                    refund,
                )
            except BaseException:
                connection.execute("ROLLBACK")
                raise

            connection.execute("COMMIT")

        return refund

    @staticmethod
    def _order(connection: sqlite3.Connection, order: str) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM orders WHERE order_id = ?", (order,)
        ).fetchone()

        if row is None:
            raise ShopError("ORDER_NOT_FOUND", f"No order has the id '{order}'.")

        return row
