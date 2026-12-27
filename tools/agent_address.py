from __future__ import annotations

import queue
import time

LISTENING = " listening on "


def wait_for_address(lines: queue.Queue[bytes], seconds: float) -> str | None:
    end = time.monotonic() + seconds

    while True:
        line = lines.get(timeout=max(0.0, end - time.monotonic()))

        if not line:
            return None

        text = line.decode("utf-8", errors="replace").strip()

        if LISTENING in text:
            return text.split(LISTENING, 1)[1]

        if time.monotonic() >= end:
            raise queue.Empty
