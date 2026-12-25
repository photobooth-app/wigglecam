import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import Generic, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class FrameSelector(Generic[T]):
    """Picks the frame for a photo: the first one that starts after a point in time.

    The camera offers all of its frames from its own thread, the photo is requested from another one.
    """

    MAX_WAIT = 2_000_000_000  # ns, a point in time further ahead is wrong (clocks differ), do not wait for it

    def __init__(self):
        self._lock = threading.Lock()
        self._wanted: tuple[int, Future[T]] | None = None

    def request(self, after: int) -> Future[T]:
        """after and the start of the frames are on the same clock, in nanoseconds"""
        future: Future[T] = Future()
        with self._lock:
            self._wanted = (after, future)

        return future

    def offer(self, start: int, frame_duration: int, take: Callable[[], T]):
        """take is called for the picked frame only and returns what the photo is made of"""
        with self._lock:
            if not self._wanted:
                return

            after, future = self._wanted
            if start <= after <= start + self.MAX_WAIT:
                return  # one of the next frames

            self._wanted = None

        if after > start:
            logger.warning(f"photo requested {(after - start) / 1e9:.1f}s ahead, using the current frame. Check the clocks of the nodes!")
        elif start - after > frame_duration:
            logger.warning(f"the frame for the photo is missed, using one that starts {(start - after) / 1e6:.0f}ms after the requested time")

        if future.set_running_or_notify_cancel():  # otherwise nobody waits for the photo anymore
            future.set_result(take())
