import time
from typing import Any, List, Tuple

import pytest
from src.core.bus.local_bus import LocalBus


def wait_for_condition(cond, timeout=1.0, interval=0.01):
    """Utility to spin-wait for a condition in tests."""
    start = time.time()
    while time.time() - start < timeout:
        if cond():
            return True
        time.sleep(interval)
    return False


def test_single_subscriber_receives_messages():
    bus = LocalBus()
    received: List[Tuple[str, Any]] = []

    def handler(topic: str, msg: Any) -> None:
        received.append((topic, msg))

    sub = bus.subscribe("data.", handler)

    bus.publish("data.signal1", 123)
    bus.publish("meta.info", "ignore")

    assert wait_for_condition(lambda: len(received) == 1)
    assert received[0] == ("data.signal1", 123)

    sub.unsubscribe()
    bus.close()


def test_prefix_matching():
    bus = LocalBus()
    received: List[Tuple[str, Any]] = []

    def handler(topic: str, msg: Any) -> None:
        received.append((topic, msg))

    sub = bus.subscribe("data.", handler)

    bus.publish("data.a", 1)
    bus.publish("data.b", 2)
    bus.publish("other.c", 3)

    assert wait_for_condition(lambda: len(received) == 2)
    topics = [t for t, _ in received]
    assert "data.a" in topics
    assert "data.b" in topics
    assert all(not t.startswith("other") for t in topics)

    sub.unsubscribe()
    bus.close()


def test_multiple_subscribers_both_receive():
    bus = LocalBus()
    received1: List[Any] = []
    received2: List[Any] = []

    def h1(topic: str, msg: Any) -> None:
        received1.append((topic, msg))

    def h2(topic: str, msg: Any) -> None:
        received2.append((topic, msg))

    sub1 = bus.subscribe("data.", h1)
    sub2 = bus.subscribe("data.signal", h2)

    bus.publish("data.signal1", "x")
    bus.publish("data.signal2", "y")

    assert wait_for_condition(lambda: len(received1) == 2)
    assert wait_for_condition(lambda: len(received2) == 2)

    topics1 = [t for t, _ in received1]
    topics2 = [t for t, _ in received2]

    assert topics1 == ["data.signal1", "data.signal2"]
    assert topics2 == ["data.signal1", "data.signal2"]

    sub1.unsubscribe()
    sub2.unsubscribe()
    bus.close()


def test_unsubscribe_stops_further_messages():
    bus = LocalBus()
    received: List[Any] = []

    def handler(topic: str, msg: Any) -> None:
        received.append((topic, msg))

    sub = bus.subscribe("data.", handler)

    bus.publish("data.a", 1)
    assert wait_for_condition(lambda: len(received) == 1)

    sub.unsubscribe()
    bus.publish("data.b", 2)

    time.sleep(0.1)
    assert len(received) == 1  # no new messages

    bus.close()


def test_close_stops_all_subscribers_and_blocks_new_publish():
    bus = LocalBus()
    received: List[Any] = []

    def handler(topic: str, msg: Any) -> None:
        received.append((topic, msg))

    sub = bus.subscribe("data.", handler)

    bus.publish("data.a", 1)
    assert wait_for_condition(lambda: len(received) == 1)

    # Close bus
    bus.close()

    # Subsequent unsubscribe should be a no-op
    sub.unsubscribe()

    # publish after close should raise
    with pytest.raises(RuntimeError):
        bus.publish("data.b", 2)

    # subscribe after close should raise
    with pytest.raises(RuntimeError):
        bus.subscribe("data.", handler)


def test_handler_exception_does_not_kill_subscription_thread():
    bus = LocalBus()
    received: List[Tuple[str, Any]] = []
    state = {"fail": True}

    def handler(topic: str, msg: Any) -> None:
        if state["fail"]:
            state["fail"] = False
            raise RuntimeError("boom")
        received.append((topic, msg))

    sub = bus.subscribe("data.", handler)

    # First publish triggers an exception in handler.
    bus.publish("data.a", 1)
    # Second publish should still be delivered.
    bus.publish("data.b", 2)

    assert wait_for_condition(lambda: received == [("data.b", 2)])

    sub.unsubscribe()
    bus.close()
