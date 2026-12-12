"""Prototype: per-thread quiet period before drafting. No Messenger connection."""
import asyncio
from collections.abc import Awaitable, Callable

WAIT_SECONDS = 20


class ReplyDebounce:
    def __init__(self, allow: set[str], draft: Callable[[str, list[str]], Awaitable[None]]):
        self._allow = frozenset(allow)
        self._draft = draft
        self._pending: dict[str, tuple[asyncio.TimerHandle, list[str]]] = {}
        self._seen: set[tuple[str, str]] = set()
        self._running: set[asyncio.Task] = set()

    def incoming(self, thread: str, event_id: str, text: str) -> bool:
        event = (thread, event_id)
        if thread not in self._allow or not event_id or event in self._seen or not text.strip():
            return False
        self._seen.add(event)
        pending = self._pending.pop(thread, None)
        batch: list[str] = []
        if pending is not None:
            pending[0].cancel()
            batch = pending[1]
        batch.append(text)
        loop = asyncio.get_running_loop()
        self._pending[thread] = (loop.call_later(WAIT_SECONDS, self._start, thread), batch)
        return True

    def _start(self, thread: str) -> None:
        _, batch = self._pending.pop(thread)
        task = asyncio.create_task(self._draft(thread, batch))
        self._running.add(task)
        task.add_done_callback(self._running.discard)
