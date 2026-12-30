"""Bounded parallel execution for local, read-only assistants."""

from concurrent.futures import ThreadPoolExecutor, wait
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


def dispatch(tasks: list[AgentTask], cancel: Event, deadline: float) -> dict[str, AgentResult]:
    """Preserve submission order and completed results even if another agent stalls."""
    if cancel.is_set():
        return {}
    stopped = Event()
    pending = {}
    try:
        if monotonic() < deadline:
            pending = {task.name: _workers.submit(task.run, stopped) for task in tasks}
        unfinished = set(pending.values())
        while unfinished and not cancel.is_set():
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            _, unfinished = wait(unfinished, timeout=min(0.05, remaining))
        if cancel.is_set():
            return {}
        results = {}
        for task in tasks:
            future = pending.get(task.name)
            if future is None or future in unfinished:
                results[task.name] = AgentResult(error=f"{task.name}查询超时。")
                continue
            try:
                results[task.name] = AgentResult(data=future.result())
            except Exception:
                # Never return exception strings that may contain private paths or text.
                results[task.name] = AgentResult(error=f"{task.name}暂时无法读取，请稍后重试。")
        return results
    finally:
        stopped.set()
        for future in pending.values():
            future.cancel()
