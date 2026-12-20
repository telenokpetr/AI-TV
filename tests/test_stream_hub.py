import asyncio

from iptv_manager.stream_hub import StreamHub


async def test_hub_broadcasts_and_tracks_progress_without_clients():
    hub = StreamHub()
    await hub.publish("my", b"1234")
    assert hub.progress("my").bytes_sent == 4

    queue = await hub.subscribe("my")
    await hub.publish("my", b"5678")

    assert await asyncio.wait_for(queue.get(), 1) == b"5678"
    assert hub.progress("my").bytes_sent == 8
    await hub.unsubscribe("my", queue)


async def test_subscribers_are_bounded_and_slow_client_drops_oldest_chunk():
    hub = StreamHub(queue_size=2)
    queue = await hub.subscribe("kids")

    await hub.publish("kids", b"one")
    await hub.publish("kids", b"two")
    await hub.publish("kids", b"three")

    assert queue.qsize() == 2
    assert await queue.get() == b"two"
    assert await queue.get() == b"three"
    await hub.unsubscribe("kids", queue)


async def test_channels_have_independent_progress_and_subscribers():
    hub = StreamHub()
    my = await hub.subscribe("my")
    relax = await hub.subscribe("relax")

    await hub.publish("my", b"12345")

    assert await my.get() == b"12345"
    assert relax.empty()
    assert hub.progress("my").bytes_sent == 5
    assert hub.progress("relax").bytes_sent == 0
    await hub.unsubscribe("my", my)
    await hub.unsubscribe("relax", relax)
