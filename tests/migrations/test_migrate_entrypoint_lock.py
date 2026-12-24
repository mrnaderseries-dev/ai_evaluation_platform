"""The migrate script's wait for the advisory lock.

Two processes upgrading the same database must not race, and a lock that never
frees must not hang the operator forever. The deadline is configuration, so an
invalid value is rejected before any database work starts.
"""

from __future__ import annotations

import pytest

from ai_eval_platform.entrypoints import migrate
from ai_eval_platform.migrations.runner import MigrationLockError

VARIABLE = "MIGRATION_LOCK_WAIT_SECONDS"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class ContendedRunner:
    def __init__(self, releases_after: int | None, result: object = "applied") -> None:
        self.calls = 0
        self.releases_after = releases_after
        self.result = result

    def upgrade(self):
        self.calls += 1

        if self.releases_after is None or self.calls <= self.releases_after:
            raise MigrationLockError("Another process is applying migrations.")

        return self.result


def test_the_lock_wait_defaults_to_300_seconds():
    assert migrate._lock_wait_seconds({}) == 300.0


def test_the_lock_wait_is_read_from_the_environment():
    assert migrate._lock_wait_seconds({VARIABLE: "45"}) == 45.0


@pytest.mark.parametrize("value", ["", " ", "soon", "0", "-1", "nan", "inf"])
def test_an_invalid_lock_wait_names_the_variable_only(value):
    with pytest.raises(ValueError) as excinfo:
        migrate._lock_wait_seconds({VARIABLE: value})

    assert VARIABLE in str(excinfo.value)


def test_an_invalid_lock_wait_exits_2_before_reading_the_database(
    monkeypatch, capsys
):
    monkeypatch.setenv(VARIABLE, "soon")
    monkeypatch.delenv("DATABASE_URL", raising=False)

    assert migrate.main([]) == 2

    stderr = capsys.readouterr().err
    assert VARIABLE in stderr
    assert "soon" not in stderr


def test_a_lock_released_within_the_deadline_is_waited_for():
    clock = FakeClock()
    runner = ContendedRunner(releases_after=2)

    result = migrate._upgrade_when_lock_is_free(
        runner,
        wait_s=10.0,
        retry_s=2.0,
        clock=clock,
        sleep=clock.sleep,
    )

    assert result == "applied"
    assert runner.calls == 3
    assert clock.sleeps == [2.0, 2.0]
    assert clock.now == 4.0


def test_a_lock_held_past_the_deadline_raises_and_leaves_an_exit_code_1(capsys):
    clock = FakeClock()
    runner = ContendedRunner(releases_after=None)

    with pytest.raises(MigrationLockError):
        migrate._upgrade_when_lock_is_free(
            runner,
            wait_s=5.0,
            retry_s=2.0,
            clock=clock,
            sleep=clock.sleep,
        )

    assert runner.calls == 4
    assert clock.sleeps == [2.0, 2.0, 2.0]
    assert clock.now >= 5.0
    assert "waiting for it to finish" in capsys.readouterr().err
