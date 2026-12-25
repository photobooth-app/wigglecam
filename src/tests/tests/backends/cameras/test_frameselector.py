import logging

import pytest

from wigglecam.backends.cameras.frameselector import FrameSelector

DURATION = 125_000_000


def test_first_frame_after_the_point_in_time_is_used():
    selector: FrameSelector[str] = FrameSelector()
    selector.offer(0, DURATION, lambda: pytest.fail("no photo requested"))

    future = selector.request(after=DURATION)
    selector.offer(DURATION, DURATION, lambda: pytest.fail("too early"))
    assert not future.done()

    selector.offer(2 * DURATION, DURATION, lambda: "frame")
    selector.offer(3 * DURATION, DURATION, lambda: pytest.fail("used twice"))
    assert future.result(timeout=0) == "frame"


@pytest.mark.parametrize(
    ("after", "message"),
    [
        (10_000_000_000 + 2 * FrameSelector.MAX_WAIT, "ahead"),  # the clocks differ, do not wait for hours
        (10_000_000_000 - 2 * DURATION, "missed"),
    ],
)
def test_wrong_point_in_time_uses_the_current_frame(after: int, message: str, caplog: pytest.LogCaptureFixture):
    selector: FrameSelector[str] = FrameSelector()
    future = selector.request(after)

    with caplog.at_level(logging.WARNING):
        selector.offer(10_000_000_000, DURATION, lambda: "frame")

    assert future.result(timeout=0) == "frame"
    assert message in caplog.text


def test_nothing_is_taken_if_nobody_waits_anymore():
    selector: FrameSelector[str] = FrameSelector()
    selector.request(after=0).cancel()

    selector.offer(DURATION, DURATION, lambda: pytest.fail("would never be released"))
