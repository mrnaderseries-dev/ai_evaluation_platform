from __future__ import annotations

import pytest

from shop_agent.checker import read_state
from shop_agent.shop import Shop, ShopError, create_shop


@pytest.fixture
def path(tmp_path):
    database = tmp_path / "shop.db"
    create_shop(database)
    return database


def test_the_same_seed_builds_the_same_shop(path, tmp_path):
    other = tmp_path / "other.db"
    create_shop(other)
    assert read_state(other) == read_state(path)

    different = tmp_path / "different.db"
    create_shop(different, seed=1)
    assert read_state(different) != read_state(path)


@pytest.mark.parametrize(
    ("action", "order", "code"),
    [
        ("cancel_order", "ORD-1002", "ORDER_ALREADY_SHIPPED"),
        ("cancel_order", "ORD-1003", "ORDER_ALREADY_SHIPPED"),
        ("cancel_order", "ORD-1004", "ORDER_ALREADY_CANCELLED"),
        ("cancel_order", "ORD-9999", "ORDER_NOT_FOUND"),
        ("refund_order", "ORD-1001", "ORDER_NOT_DELIVERED"),
        ("refund_order", "ORD-1007", "ORDER_ALREADY_REFUNDED"),
        ("refund_order", "ORD-1011", "PAYMENT_PROVIDER_UNAVAILABLE"),
        ("refund_order", "ORD-1015", "FINAL_SALE"),
        ("refund_order", "ORD-9999", "ORDER_NOT_FOUND"),
    ],
)
def test_a_refused_write_changes_nothing(path, action, order, code):
    before = read_state(path)

    with pytest.raises(ShopError) as refused:
        getattr(Shop(path), action)(order)

    assert refused.value.code == code
    assert read_state(path) == before


def test_a_second_refund_is_refused(path):
    shop = Shop(path)
    shop.refund_order("ORD-1003")
    after_first = read_state(path)

    with pytest.raises(ShopError) as refused:
        shop.refund_order("ORD-1003")

    assert refused.value.code == "ORDER_ALREADY_REFUNDED"
    assert read_state(path) == after_first


def test_a_busy_order_can_be_read_the_second_time(path):
    shop = Shop(path)

    with pytest.raises(ShopError) as busy:
        shop.find_order("ORD-1013")

    assert busy.value.code == "SHOP_TEMPORARILY_UNAVAILABLE"
    assert shop.find_order("ORD-1013")["status"] == "processing"


def test_reads_change_nothing(path):
    before = read_state(path)
    shop = Shop(path)

    assert shop.find_order("ORD-1007")["refunded"] is True
    assert shop.find_order("ORD-1001")["refunded"] is False
    assert [p["product_id"] for p in shop.find_product("clearance")] == [
        "PRD-09",
        "PRD-10",
    ]
    assert read_state(path) == before
