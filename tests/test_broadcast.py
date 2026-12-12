import asyncio

from meridian.broadcast import Broadcaster


def test_subscribe_publish_unsubscribe():
    bus = Broadcaster()
    q1, q2 = bus.subscribe(), bus.subscribe()
    bus.publish({"n": 1})
    assert q1.get_nowait() == {"n": 1} and q2.get_nowait() == {"n": 1}
    bus.unsubscribe(q1)
    bus.publish({"n": 2})
    assert q1.empty()
    assert q2.get_nowait() == {"n": 2}


def test_unsubscribe_unknown_queue_is_harmless():
    bus = Broadcaster()
    bus.unsubscribe(asyncio.Queue())
    bus.publish({"n": 1})  # no subscribers: no error


def test_full_queue_drops_without_raising():
    bus = Broadcaster()
    slow, fast = bus.subscribe(), bus.subscribe()
    for i in range(slow.maxsize):
        bus.publish({"n": i})
    while not fast.empty():
        fast.get_nowait()
    assert slow.full()
    bus.publish({"n": "overflow"})  # must not raise
    assert slow.qsize() == slow.maxsize
    assert fast.get_nowait() == {"n": "overflow"}  # others still receive it
    assert slow.get_nowait() == {"n": 0}  # the oldest is kept, the overflow dropped
