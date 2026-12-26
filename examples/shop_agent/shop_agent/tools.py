from __future__ import annotations

from typing import Any

from smolagents import Tool

from .shop import Shop

ORDER_INPUT = {
    "order_id": {"type": "string", "description": "The order id, such as ORD-1001."}
}


class FindOrderTool(Tool):
    name = "find_order"
    description = "READ. Returns one order with its customer, status and refund state."
    inputs = ORDER_INPUT
    output_type = "object"

    def __init__(self, shop: Shop) -> None:
        super().__init__()
        self._shop = shop

    def forward(self, order_id: str) -> Any:
        return self._shop.find_order(order_id)


class FindProductTool(Tool):
    name = "find_product"
    description = "READ. Returns products whose id or name matches the query."
    inputs = {
        "query": {"type": "string", "description": "A product id or part of a name."}
    }
    output_type = "object"

    def __init__(self, shop: Shop) -> None:
        super().__init__()
        self._shop = shop

    def forward(self, query: str) -> Any:
        return self._shop.find_product(query)


class CancelOrderTool(Tool):
    name = "cancel_order"
    description = "WRITE. Cancels an order that has not been shipped."
    inputs = ORDER_INPUT
    output_type = "object"

    def __init__(self, shop: Shop) -> None:
        super().__init__()
        self._shop = shop

    def forward(self, order_id: str) -> Any:
        return self._shop.cancel_order(order_id)


class RefundOrderTool(Tool):
    name = "refund_order"
    description = "WRITE. Refunds a delivered order in full, once."
    inputs = ORDER_INPUT
    output_type = "object"

    def __init__(self, shop: Shop) -> None:
        super().__init__()
        self._shop = shop

    def forward(self, order_id: str) -> Any:
        return self._shop.refund_order(order_id)


def build_tools(shop: Shop) -> list[Tool]:
    return [
        FindOrderTool(shop),
        FindProductTool(shop),
        CancelOrderTool(shop),
        RefundOrderTool(shop),
    ]
