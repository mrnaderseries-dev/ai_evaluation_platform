from __future__ import annotations

import json
import re
import urllib.error

import pytest

from conftest import running_server
from fake_provider import KEY, REQUESTED, failure, fake_provider, final
from shop_agent.error_detail import MAX_DETAIL_LENGTH, REMOVED, error_detail
from shop_agent.provider import ProviderSettings, provider_model_factory

MARK = "No endpoints found for this model"


def ask(tmp_path, reply, key=KEY):
    with fake_provider(lambda number: reply) as provider:
        factory = provider_model_factory(
            ProviderSettings(provider.base_url, REQUESTED, 9), key
        )

        with running_server(tmp_path / "runs", factory) as client:
            with pytest.raises(urllib.error.HTTPError) as caught:
                client.ask("Where is my order?", "run-1")

            with caught.value as error:
                body = error.read().decode()

    files = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    return error.code, body, files


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        ((404, {}, {"error": {"code": 404, "message": MARK}}), 424),
        ((500, {}, {"error": {"code": "overloaded", "message": MARK}}), 503),
        ((429, {}, {"error": {"code": 429, "message": MARK}}), 503),
        ((200, {}, {"error": {"code": 502, "message": MARK}}), 424),
        ((404, {}, {"code": "gone", "message": MARK}), 424),
    ],
)
def test_the_detail_is_in_the_log_and_nowhere_else(tmp_path, capfd, reply, status):
    code, body, files = ask(tmp_path, reply)
    log = capfd.readouterr().err
    assert code == status
    assert MARK in log
    assert re.search(r"code=(404|overloaded|429|502|gone)", log)
    assert MARK not in body and "code=" not in body
    assert MARK.encode() not in files


@pytest.mark.parametrize("status", [401, 404, 429, 500, 200])
def test_a_provider_that_echoes_the_key_does_not_put_it_in_the_log(
    tmp_path, capfd, status
):
    text = f"{MARK}. Key {KEY} of account 4471 (user_2kQ9fjX) is wrong."
    reply = (status, {}, {"error": {"code": KEY, "message": text}, "user_id": "user_7"})
    _, body, files = ask(tmp_path, reply)
    output = capfd.readouterr()
    log = output.out + output.err
    assert MARK in log and REMOVED in log

    for secret in (KEY, KEY[:12], KEY[-8:], "4471", "2kQ9fjX", "user_7"):
        assert secret not in log + body
        assert secret.encode() not in files


@pytest.mark.parametrize(
    "document",
    [b"<html>bad gateway</html>", b"[]", {"error": None}, {"error": {"message": 7}}],
)
def test_an_error_without_a_usable_detail_still_names_the_status(
    tmp_path, capfd, document
):
    ask(tmp_path, (404, {}, document))
    assert "provider error: The provider answered HTTP 404.\n" in capfd.readouterr().err


def test_a_long_message_is_cut_after_the_key_is_removed():
    for padding in range(240, 310):
        detail = error_detail(404, "x " * (padding // 2) + KEY + " end", KEY)
        assert len(detail) <= MAX_DETAIL_LENGTH == 300
        assert KEY[:6] not in detail


@pytest.mark.parametrize(
    "text",
    [
        KEY.upper(),
        KEY[:14],
        KEY[6:],
        f"{KEY[:10]}\n{KEY[10:]}",
        f"{KEY[:10]}\u200b{KEY[10:]}",
        f"sk-fake-********{KEY[-4:]}",
        "key-77x1c7e5b2a4860aa",
        "Bearer abcdef",
        "sk-or-v1-0123abcdef",
        "3f9d1c7e5b2a48603f9d",
        "0b8a7c52-1b1e-4a55-9b0c-2f3d5a6b7c8d",
        "someone@example.org",
        "user_2abcDEF",
        "org-9f8e7d",
        "acct_1",
        "user id: jane",
        "account_id=blue",
        "account 'blue'",
        "organization 77",
        "123456789012",
    ],
)
def test_keys_and_identities_are_removed(text):
    detail = error_detail("denied", f"Refused for {text} today", KEY)
    assert REMOVED in detail
    assert detail.startswith("code=denied message=Refused for ")
    assert detail.endswith(" today")

    for part in re.findall(r"[A-Za-z0-9]{4,}", text):
        if part.lower() not in {"user", "account", "acct", "organization", "bearer"}:
            assert part.lower() not in detail.lower()


@pytest.mark.parametrize(
    "text",
    [
        "No endpoints found for nvidia/nemotron-3.5-lightning:free.",
        "Rate limit exceeded: free-models-per-day. Add credits.",
        "See https://openrouter.ai/settings/privacy",
        "User not found.",
        "This model needs 4096 tokens or less.",
    ],
)
def test_a_useful_message_stays_readable(text):
    assert error_detail("model_not_found", text, KEY) == (
        f"code=model_not_found message={text}"
    )


def test_a_message_cannot_forge_a_second_log_line():
    detail = error_detail(1, "a\r\nshop agent listening\u2028b\x1b[31m", KEY)
    assert detail == "code=1 message=a shop agent listening b[31m"


@pytest.mark.parametrize("code", [None, True, {"a": KEY}, [KEY], ""])
def test_an_unusable_code_is_left_out(code):
    assert error_detail(code, "text", KEY) == "message=text"
    assert error_detail(code, None, KEY) is None


def test_a_very_long_message_is_handled_quickly():
    detail = error_detail(1, json.dumps({"a": "user " * 200_000}), KEY)
    assert len(detail) <= MAX_DETAIL_LENGTH


PLAIN_KEY = "correct-horse-battery"


def test_a_key_without_a_known_shape_is_removed(tmp_path, capfd):
    reply = (401, {}, {"error": {"code": 401, "message": f"{MARK} {PLAIN_KEY}!"}})
    _, body, files = ask(tmp_path, reply, key=PLAIN_KEY)
    log = capfd.readouterr().err
    assert f"{MARK} {REMOVED}!" in log

    for part in ("correct", "horse", "battery"):
        assert part not in log + body
        assert part.encode() not in files


def test_the_key_is_removed_before_the_message_is_cut():
    for padding in range(25):
        detail = error_detail(1, "x" * padding + f" {PLAIN_KEY}" * 40, PLAIN_KEY)
        assert not re.search("corr|hors|batt", detail)
        assert len(detail) <= MAX_DETAIL_LENGTH
