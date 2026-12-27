"""Both tools find the agent's address among other lines, within one total deadline."""

from __future__ import annotations

import sys
import time
from contextlib import contextmanager

import pytest

from tools.full_run import setup
from tools.signal_measurement import platform_run

ADDRESS = "http://127.0.0.1:1/invoke"
FIRST = "import time\nprint('instructions v1 sha256=abc', flush=True)\nprint('', flush=True)\n"
LISTENING = f"print('shop agent listening on {ADDRESS}', flush=True)\n"
STAY = "time.sleep(60)\n"
CHATTY = "import time\nwhile True:\n    print('still loading', flush=True)\n    time.sleep(0.05)\n"
SECONDS = 3


class NoServer:
    def url(self, _name):
        return "sqlite://"


@contextmanager
def full_run(source, folder, monkeypatch):
    package = folder / "shop_agent"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "server.py").write_text(source, encoding="utf-8")
    monkeypatch.setattr(setup, "SHOP_AGENT", folder)
    stack = setup.Stack("fake", NoServer(), folder / "out", sys.executable)
    try:
        yield stack.start_agent()[1]
    finally:
        stack.close()


@contextmanager
def signal_measurement(source, folder, _monkeypatch):
    with platform_run.agent_process([sys.executable, "-u", "-c", source], folder, folder / "agent.log") as url:
        yield url


TOOLS = [
    pytest.param(full_run, setup, "START_SECONDS", setup.FullRunError, id="full_run"),
    pytest.param(
        signal_measurement, platform_run, "START_TIMEOUT_SECONDS", platform_run.AgentStartError, id="signal_measurement"
    ),
]


@pytest.mark.parametrize(("start", "module", "limit", "error"), TOOLS)
@pytest.mark.parametrize("before", ["import time\n", FIRST], ids=["address first", "other lines first"])
def test_the_address_is_found(start, module, limit, error, before, tmp_path, monkeypatch):
    with start(before + LISTENING + STAY, tmp_path, monkeypatch) as url:
        assert url == ADDRESS


@pytest.mark.parametrize(("start", "module", "limit", "error"), TOOLS)
def test_an_agent_that_prints_and_exits_is_the_present_error(start, module, limit, error, tmp_path, monkeypatch):
    with pytest.raises(error, match="did not report its address"):
        with start(FIRST, tmp_path, monkeypatch):
            pass


@pytest.mark.parametrize(("start", "module", "limit", "error"), TOOLS)
@pytest.mark.parametrize("source", [FIRST + STAY, "import time\n" + STAY, CHATTY], ids=["stops", "silent", "chatty"])
def test_one_deadline_covers_all_lines(start, module, limit, error, source, tmp_path, monkeypatch):
    monkeypatch.setattr(module, limit, SECONDS)
    started = time.monotonic()
    with pytest.raises(error, match="did not (report its address|start in time)"):
        with start(source, tmp_path, monkeypatch):
            pass
    assert SECONDS * 0.9 <= time.monotonic() - started < 30
