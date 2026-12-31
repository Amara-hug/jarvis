"""Bounded parallel execution for local, read-only assistants."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from threading import Event
from time import monotonic
from typing import Callable, Generic, TypeVar

T = TypeVar("T")
_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="jarvis-local")


@dataclass(frozen=True)
class AgentTask(Generic[T]):
    name: str
    run: Callable[[Event], T]


@dataclass(frozen=True)
class AgentResult(Generic[T]):
    data: T | None = None
    error: str = ""


def dispatch(tasks: list[AgentTask], cancel: Event, deadline: float, *,
             follow_up: Callable[[str, AgentResult], AgentTask | None] | None = None
             ) -> dict[str, AgentResult]:
    """Start dependent reads as soon as their input arrives, under the same deadline."""
    stopped = Event()
    pending = {}
    results = {}

    def submit(task):
        if task.name in results or cancel.is_set():
            return
        # Reserve an ordered slot even if the deadline has already passed.
        results[task.name] = AgentResult(error=f"{task.name}查询超时。")
        if monotonic() < deadline:
            pending[_workers.submit(task.run, stopped)] = task.name

    try:
        for task in tasks:
            submit(task)
        while pending and not cancel.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            done, _ = wait(pending, timeout=min(0.05, remaining), return_when=FIRST_COMPLETED)
            for future in done:
                name = pending.pop(future)
                try:
                    results[name] = AgentResult(data=future.result())
                except Exception:
                    # Never return exception strings that may contain private paths or text.
                    results[name] = AgentResult(error=f"{name}暂时无法读取，请稍后重试。")
                if follow_up and not cancel.is_set() and not results[name].error:
                    child = follow_up(name, results[name])
                    if child:
                        submit(child)
        return {} if cancel.is_set() else results
    finally:
        stopped.set()
        for future in pending:
            future.cancel()
