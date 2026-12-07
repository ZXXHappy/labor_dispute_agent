"""Bound the synchronous SDK/ORM work admitted from the async request loop."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial


class BlockingIO:
    def __init__(self, capacity: int = 8):
        self.executor = ThreadPoolExecutor(max_workers=capacity, thread_name_prefix="labor-blocking")
        self.slots = asyncio.Semaphore(capacity)
        self.pending: set[asyncio.Future] = set()
        self.closed = False

    async def run(self, function, *args, **kwargs):
        await self.slots.acquire()
        if self.closed:
            self.slots.release()
            raise RuntimeError("Blocking pool is closed")
        try:
            operation = partial(function, *args, **kwargs)
            future = asyncio.get_running_loop().run_in_executor(self.executor, copy_context().run, operation)
        except BaseException:
            self.slots.release()
            raise
        self.pending.add(future)

        def finished(result):
            self.pending.discard(result)
            self.slots.release()
            if not result.cancelled():
                result.exception()  # Observe failures even after a request was cancelled.

        future.add_done_callback(finished)
        # Cancellation must not release capacity while an SDK/Session is still running.
        return await asyncio.shield(future)

    async def aclose(self):
        self.closed = True
        await self.drain()
        self.executor.shutdown(wait=True)

    async def drain(self):
        if self.pending:
            await asyncio.gather(*(asyncio.shield(future) for future in self.pending), return_exceptions=True)
