"""Optional background generation worker.

Disabled by default so tests and API-only processes never start an infinite
loop. Enable with ``TELA_GENERATION_WORKER=1`` (see ``generation/README.md``);
``TELA_GENERATION_WORKER_INTERVAL`` sets the idle poll interval in seconds.
"""
from __future__ import annotations

import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .runtime import GenerationRuntime


class GenerationWorker:
    def __init__(self, runtime: "GenerationRuntime", *, interval: float = 0.1) -> None:
        self.runtime = runtime
        self.interval = max(float(interval), 0.0)
        self.processed = 0
        self.errors = 0
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="tela-generation-worker", daemon=True
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                outcome = self.runtime.run_once()
                if outcome is not None:
                    self.processed += 1
                    continue
            except Exception:  # noqa: BLE001 - the loop must survive a bad job
                self.errors += 1
            self._stop.wait(self.interval)
