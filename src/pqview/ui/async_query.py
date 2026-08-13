"""Running queries off the UI thread.

Every query the app issues goes through a :class:`QueryRunner`. A runner owns
one background thread and one DuckDB cursor (cursors over a shared database
are DuckDB's supported concurrency model), so several runners can work at once
without blocking each other or the UI.

Jobs carry a *key*. Submitting a job supersedes any earlier job with the same
key: queued ones are dropped, and a running one is interrupted. That is what
keeps the grid responsive while someone drags a slider or types in a filter -
only the newest request survives.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal, Slot

from ..core.engine import Engine, InterruptedQuery

__all__ = ["QueryRunner", "JobHandle"]

_ids = itertools.count(1)


@dataclass
class _Job:
    id: int
    key: str
    fn: Callable[[Engine], Any]


@dataclass
class JobHandle:
    """Returned by :meth:`QueryRunner.submit`; compare against emitted ids."""

    id: int
    key: str


class _Worker(QObject):
    done = Signal(int, str, object)
    failed = Signal(int, str, str)

    def __init__(self, engine: Engine) -> None:
        super().__init__()
        self._engine = engine
        self.cancelled: set[int] = set()
        self.running_id: int | None = None

    @Slot(object)
    def run(self, job: _Job) -> None:
        if job.id in self.cancelled:
            self.cancelled.discard(job.id)
            return

        self.running_id = job.id
        try:
            result = job.fn(self._engine)
        except InterruptedQuery:
            # Superseded on purpose - the caller no longer wants this result.
            self.failed.emit(job.id, job.key, "")
        except Exception as exc:  # noqa: BLE001 - surfaced to the user verbatim
            self.failed.emit(job.id, job.key, str(exc) or exc.__class__.__name__)
        else:
            if job.id in self.cancelled:
                self.cancelled.discard(job.id)
            else:
                self.done.emit(job.id, job.key, result)
        finally:
            self.running_id = None

    def interrupt(self) -> None:
        """Abort the running query. Called from the UI thread by design -
        DuckDB's interrupt flag is the one cross-thread operation it supports."""
        self._engine.interrupt()

    @Slot()
    def shutdown(self) -> None:
        self._engine.close()


class QueryRunner(QObject):
    """Submit callables that take an :class:`Engine` and run on a worker thread."""

    #: ``(job_id, key, result)`` - only ever emitted for jobs still wanted.
    resultReady = Signal(int, str, object)
    #: ``(job_id, key, message)``; an empty message means "superseded, ignore".
    errorRaised = Signal(int, str, str)
    #: True while at least one job is outstanding.
    busyChanged = Signal(bool)

    _dispatch = Signal(object)

    def __init__(self, engine: Engine, name: str = "query", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._engine = engine
        self._outstanding = 0
        self._latest: dict[str, int] = {}

        self._thread = QThread()
        self._thread.setObjectName(f"pqview-{name}")
        # The cursor is created here but only ever *used* on the worker thread,
        # which is how DuckDB expects connections to be handed to threads.
        self._worker = _Worker(engine.child())
        self._worker.moveToThread(self._thread)

        self._dispatch.connect(self._worker.run)
        self._worker.done.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._thread.start()

    # ------------------------------------------------------------- submission

    def submit(self, key: str, fn: Callable[[Engine], Any]) -> JobHandle:
        """Queue ``fn``, superseding any earlier job with the same ``key``."""
        job = _Job(id=next(_ids), key=key, fn=fn)
        previous = self._latest.get(key)
        if previous is not None:
            self._worker.cancelled.add(previous)
            if self._worker.running_id == previous:
                # Already executing: stop it inside DuckDB rather than waiting.
                self._worker.interrupt()
        self._latest[key] = job.id
        self._outstanding += 1
        if self._outstanding == 1:
            self.busyChanged.emit(True)
        self._dispatch.emit(job)
        return JobHandle(job.id, key)

    def cancel(self, handle: JobHandle | None) -> None:
        if handle is None:
            return
        self._worker.cancelled.add(handle.id)
        if self._latest.get(handle.key) == handle.id:
            self._latest.pop(handle.key, None)

    def cancel_key(self, key: str) -> None:
        job_id = self._latest.pop(key, None)
        if job_id is not None:
            self._worker.cancelled.add(job_id)

    @property
    def busy(self) -> bool:
        return self._outstanding > 0

    # --------------------------------------------------------------- plumbing

    def _settle(self) -> None:
        self._outstanding = max(0, self._outstanding - 1)
        if self._outstanding == 0:
            self.busyChanged.emit(False)

    @Slot(int, str, object)
    def _on_done(self, job_id: int, key: str, result: Any) -> None:
        self._settle()
        if self._latest.get(key) == job_id:
            self._latest.pop(key, None)
            self.resultReady.emit(job_id, key, result)

    @Slot(int, str, str)
    def _on_failed(self, job_id: int, key: str, message: str) -> None:
        self._settle()
        if self._latest.get(key) == job_id:
            self._latest.pop(key, None)
        if message:
            self.errorRaised.emit(job_id, key, message)

    def shutdown(self) -> None:
        """Stop the worker thread. Safe to call more than once."""
        if not self._thread.isRunning():
            return
        for job_id in self._latest.values():
            self._worker.cancelled.add(job_id)
        self._worker.interrupt()
        self._thread.quit()
        if not self._thread.wait(3000):
            self._thread.terminate()
            self._thread.wait(1000)
