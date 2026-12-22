"""Answers that keep generating when the browser leaves.

Each reply runs as a background task that records its SSE events. Any number of clients can
subscribe: a subscriber first receives everything produced so far, then new events as they
arrive. Closing a subscription does not stop the task; only `stop()` does.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable

logger = logging.getLogger("winops.generation")

# Keep a finished generation around briefly so a client that reconnects just after it ends
# can still replay it.
FINISHED_RETENTION_SECONDS = 60


class Generation:
    def __init__(self, conversation_id: str):
        self.conversation_id = conversation_id
        self.events: list[str] = []
        self.finished = False
        self._cond = asyncio.Condition()
        self.task: asyncio.Task | None = None

    async def emit(self, event: str) -> None:
        async with self._cond:
            self.events.append(event)
            self._cond.notify_all()

    async def finish(self) -> None:
        async with self._cond:
            self.finished = True
            self._cond.notify_all()

    async def subscribe(self) -> AsyncIterator[str]:
        sent = 0
        while True:
            async with self._cond:
                await self._cond.wait_for(lambda: len(self.events) > sent or self.finished)
                pending = self.events[sent:]
                done = self.finished
            for event in pending:
                yield event
            sent += len(pending)
            if done and sent >= len(self.events):
                return


_generations: dict[str, Generation] = {}


def get_generation(conversation_id: str) -> Generation | None:
    return _generations.get(conversation_id)


def is_generating(conversation_id: str | None) -> bool:
    gen = _generations.get(conversation_id) if conversation_id else None
    return bool(gen and not gen.finished)


def start_generation(conversation_id: str, work: Callable[[Generation], Awaitable[None]]) -> Generation:
    """Run `work(gen)` in the background. Raises RuntimeError if one is already running."""
    if is_generating(conversation_id):
        raise RuntimeError("An answer is still being written for this conversation.")

    gen = Generation(conversation_id)
    _generations[conversation_id] = gen

    async def runner() -> None:
        try:
            await work(gen)
        except asyncio.CancelledError:
            pass  # `work` handles its own cancellation (stop); nothing more to do
        except Exception:  # noqa: BLE001
            logger.exception("Generation for conversation %s failed", conversation_id)
        finally:
            await gen.finish()
            loop = asyncio.get_running_loop()
            loop.call_later(FINISHED_RETENTION_SECONDS, _forget, conversation_id, gen)

    gen.task = asyncio.create_task(runner())
    return gen


def _forget(conversation_id: str, gen: Generation) -> None:
    if _generations.get(conversation_id) is gen:
        del _generations[conversation_id]


def stop_generation(conversation_id: str) -> bool:
    """Cancel a running generation. Its partial answer is saved by the work function."""
    gen = _generations.get(conversation_id)
    if not gen or gen.finished or not gen.task:
        return False
    gen.task.cancel()
    return True
