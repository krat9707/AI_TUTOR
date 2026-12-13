"""Bound the work admitted to a web process's generation threads."""

from contextlib import asynccontextmanager

from anyio import CapacityLimiter, Semaphore, WouldBlock, move_on_after


class TutorBusy(Exception):
    """A generation request could not start within the admission budget."""


class TutorCapacity:
    def __init__(self, concurrency: int, queue_size: int, wait_seconds: float):
        if not (concurrency >= 1 and 0 <= queue_size <= 1024 and 0 < wait_seconds <= 60):
            raise ValueError("Invalid generation capacity configuration")
        self.concurrency = concurrency
        self._slots = Semaphore(concurrency, max_value=concurrency)
        # A separate thread limiter preserves the ordinary HTTP thread pool for other routes.
        self.threads = CapacityLimiter(concurrency)
        self.queue_size = queue_size
        self.wait_seconds = wait_seconds
        self.waiting = 0

    @property
    def active(self):
        return self.concurrency - self._slots.value

    @asynccontextmanager
    async def reserve(self):
        try:
            self._slots.acquire_nowait()
        except WouldBlock:
            # This counter belongs to the ASGI event loop. Check and increment without yielding.
            if self.waiting >= self.queue_size:
                raise TutorBusy from None
            self.waiting += 1
            try:
                with move_on_after(self.wait_seconds) as deadline:
                    await self._slots.acquire()
                if deadline.cancelled_caught:
                    raise TutorBusy
            finally:
                self.waiting -= 1
        try:
            yield
        finally:
            self._slots.release()
