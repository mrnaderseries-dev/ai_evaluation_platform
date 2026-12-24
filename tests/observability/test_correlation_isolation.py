"""Correlation-id isolation across requests, threads and async tasks."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from ai_eval_platform.api.main import create_app
from ai_eval_platform.observability.logging import (
    correlation_scope,
    get_correlation_id,
    log_event,
    reset_logging,
    setup_logging,
)


@pytest.fixture
def log_buffer():
    reset_logging()
    buffer = io.StringIO()
    setup_logging("correlation", stream=buffer, log_format="json")
    try:
        yield buffer
    finally:
        reset_logging()


def _records(buffer: io.StringIO) -> list[dict]:
    return [
        json.loads(line)
        for line in buffer.getvalue().splitlines()
        if line.strip()
    ]


def test_correlation_id_is_cleared_after_the_scope():
    assert get_correlation_id() is None

    with correlation_scope("req-1"):
        assert get_correlation_id() == "req-1"

    assert get_correlation_id() is None


def test_fifty_threads_do_not_mix_correlation_ids(log_buffer):
    logger = logging.getLogger("correlation.threads")

    def work(index: int) -> None:
        with correlation_scope(f"thread-{index}"):
            for _ in range(5):
                log_event(logger, logging.INFO, "work item", outcome="ok")

    with ThreadPoolExecutor(max_workers=20) as pool:
        list(pool.map(work, range(50)))

    records = _records(log_buffer)
    counts: dict[str, int] = {}

    for record in records:
        counts[record["correlation_id"]] = counts.get(record["correlation_id"], 0) + 1

    assert len(counts) == 50
    assert all(count == 5 for count in counts.values())
    assert all(f"thread-{index}" in counts for index in range(50))


def test_async_tasks_do_not_mix_correlation_ids(log_buffer):
    logger = logging.getLogger("correlation.async")

    async def work(index: int) -> None:
        with correlation_scope(f"task-{index}"):
            await asyncio.sleep(0)
            log_event(logger, logging.INFO, "async item", outcome="ok")
            await asyncio.sleep(0)

    async def run_all() -> None:
        await asyncio.gather(*(work(index) for index in range(50)))

    asyncio.run(run_all())

    ids = [record["correlation_id"] for record in _records(log_buffer)]

    assert len(ids) == 50
    assert len(set(ids)) == 50


def test_fifty_concurrent_http_requests_echo_their_own_request_id():
    async def run() -> list[tuple[str, str]]:
        transport = httpx.ASGITransport(app=create_app())

        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            async def one(index: int) -> tuple[str, str]:
                request_id = f"req-{index}-{'a' * 8}"
                response = await client.get(
                    "/health/live",
                    headers={"X-Request-ID": request_id},
                )
                return request_id, response.headers.get("X-Request-ID", "")

            return await asyncio.gather(*(one(index) for index in range(50)))

    results = asyncio.run(run())

    assert len(results) == 50
    assert all(request_id == echoed for request_id, echoed in results)
    assert len({request_id for request_id, _ in results}) == 50
