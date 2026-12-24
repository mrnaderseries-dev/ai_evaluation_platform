"""The test session factory must be usable from more than one thread.

Why this test exists
--------------------
``tests/release/conftest.py`` builds an in-memory SQLite engine with
``StaticPool``. That pool hands the *same* DBAPI connection to every
``Session``, which is what keeps an in-memory database alive between sessions --
and also what makes the connection unsafe to use concurrently.

Several suites run a worker thread against that factory (the change trigger and
the outbox relay). When two threads use the connection at once, ``sqlite3``
raises ``cannot commit transaction - SQL statements in progress``, and from then
on every commit on that connection fails: the worker never recovers, so the test
that waits for it times out. That is the load-sensitive failure recorded as a
flake in ``FIX_1.md``.

This test reproduces the collision without needing a full-suite run, so the
serialization in the factory cannot be removed unnoticed.
"""

from __future__ import annotations

import threading

from sqlalchemy import func, select

from ai_eval_platform.storage.models import Run

from tests.release.conftest import AGENT_ID

WRITERS = 6
ROWS_PER_WRITER = 10


def test_concurrent_sessions_do_not_collide_on_the_shared_connection(
    session_factory, seeded
):
    errors: list[BaseException] = []

    def write(writer: int) -> None:
        try:
            for row in range(ROWS_PER_WRITER):
                with session_factory() as session:
                    session.add(
                        Run(
                            run_id=f"run-{writer}-{row}",
                            agent_id=AGENT_ID,
                            status="running",
                            started_at=None,
                        )
                    )
        except BaseException as exc:  # noqa: BLE001 - the point is to report it
            errors.append(exc)

    threads = [
        threading.Thread(target=write, args=(writer,), name=f"writer-{writer}")
        for writer in range(WRITERS)
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive(), "a writer thread deadlocked"

    assert errors == [], f"concurrent sessions failed: {errors}"

    with session_factory() as session:
        persisted = session.scalar(select(func.count()).select_from(Run))

    assert persisted == WRITERS * ROWS_PER_WRITER


def test_a_failed_session_does_not_poison_the_shared_connection(
    session_factory, seeded
):
    """After an error, the next session must still be able to commit."""
    import pytest

    with pytest.raises(RuntimeError):
        with session_factory() as session:
            session.add(
                Run(
                    run_id="run-doomed",
                    agent_id=AGENT_ID,
                    status="running",
                    started_at=None,
                )
            )
            raise RuntimeError("simulated failure inside the session")

    with session_factory() as session:
        session.add(
            Run(
                run_id="run-after-failure",
                agent_id=AGENT_ID,
                status="running",
                started_at=None,
            )
        )

    with session_factory() as session:
        assert session.get(Run, "run-after-failure") is not None
        assert session.get(Run, "run-doomed") is None
