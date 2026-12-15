"""Tests for the in-memory SSE bus."""
import asyncio

import pytest

from pipeline import sse_bus


def _reset():
    sse_bus._subscribers.clear()


async def _sub_count():
    return sse_bus.subscriber_count()


def test_subscribe_returns_queue():
    _reset()
    async def _run():
        q = await sse_bus.subscribe()
        assert isinstance(q, asyncio.Queue)
        assert sse_bus.subscriber_count() == 1
        await sse_bus.unsubscribe(q)
        assert sse_bus.subscriber_count() == 0
    asyncio.run(_run())


def test_publish_delivers_to_two_subscribers():
    _reset()
    async def _run():
        q1 = await sse_bus.subscribe()
        q2 = await sse_bus.subscribe()
        delivered = await sse_bus.publish({"event_id": "e1"})
        assert delivered == 2
        msg1 = await asyncio.wait_for(q1.get(), timeout=1.0)
        msg2 = await asyncio.wait_for(q2.get(), timeout=1.0)
        assert msg1 == {"event_id": "e1"}
        assert msg2 == {"event_id": "e1"}
        await sse_bus.unsubscribe(q1)
        await sse_bus.unsubscribe(q2)
    asyncio.run(_run())


def test_publish_returns_delivered_count():
    _reset()
    async def _run():
        q1 = await sse_bus.subscribe()
        d1 = await sse_bus.publish({"x": 1})
        assert d1 == 1
        await sse_bus.unsubscribe(q1)
        d0 = await sse_bus.publish({"x": 1})
        assert d0 == 0
    asyncio.run(_run())


def test_unsubscribe_removes_from_subscribers():
    _reset()
    async def _run():
        q = await sse_bus.subscribe()
        assert sse_bus.subscriber_count() == 1
        await sse_bus.unsubscribe(q)
        assert sse_bus.subscriber_count() == 0
    asyncio.run(_run())


def test_publish_drops_on_full_queue():
    _reset()
    async def _run():
        q = await sse_bus.subscribe()
        # Fill to maxsize (100)
        for i in range(100):
            q.put_nowait({"i": i})
        # Next publish should not raise (queue full is swallowed)
        delivered = await sse_bus.publish({"overflow": True})
        # delivered should be 0 because queue is full
        assert delivered == 0
        await sse_bus.unsubscribe(q)
    asyncio.run(_run())
