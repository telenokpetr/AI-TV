import asyncio
import time
from collections import defaultdict
from dataclasses import dataclass


@dataclass(frozen=True)
class StreamProgress:
    bytes_sent: int
    last_progress: float


class StreamHub:
    def __init__(self, queue_size: int = 32):
        if queue_size < 1:
            raise ValueError("queue_size must be positive")
        self.queue_size = queue_size
        self._subscribers = defaultdict(set)
        self._progress = defaultdict(lambda: StreamProgress(0, time.monotonic()))

    async def publish(self, channel: str, data: bytes):
        previous = self._progress[channel]
        self._progress[channel] = StreamProgress(
            previous.bytes_sent + len(data), time.monotonic()
        )
        for queue in tuple(self._subscribers[channel]):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(data)

    async def subscribe(self, channel: str) -> asyncio.Queue:
        queue = asyncio.Queue(maxsize=self.queue_size)
        self._subscribers[channel].add(queue)
        return queue

    async def unsubscribe(self, channel: str, queue: asyncio.Queue):
        self._subscribers[channel].discard(queue)

    def progress(self, channel: str) -> StreamProgress:
        return self._progress[channel]
