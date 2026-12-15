"""In-memory SSE event bus for real-time alert streaming."""
import asyncio

_subscribers: set[asyncio.Queue] = set()
_lock = asyncio.Lock()


async def subscribe() -> asyncio.Queue:
    q = asyncio.Queue(maxsize=100)
    async with _lock:
        _subscribers.add(q)
    return q


async def unsubscribe(q: asyncio.Queue) -> None:
    async with _lock:
        _subscribers.discard(q)


async def publish(message: dict) -> int:
    async with _lock:
        subs = list(_subscribers)
    delivered = 0
    for q in subs:
        try:
            q.put_nowait(message)
            delivered += 1
        except asyncio.QueueFull:
            pass
    return delivered


def subscriber_count() -> int:
    return len(_subscribers)
