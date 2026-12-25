import logging

import pynng

from ....dto import TriggerMessage
from .base import TriggerInput

logger = logging.getLogger(__name__)


class PynngTriggerInput(TriggerInput):
    def __init__(self, address: str):
        super().__init__()

        self.__sub = pynng.Sub0()
        self.__sub.subscribe(b"")
        self.__sub.listen(address=address)

    async def receive_trigger(self) -> TriggerMessage:
        """Encapsulates arecv and decodes the message."""
        while True:
            msg = await self.__sub.arecv()
            try:
                return TriggerMessage.from_bytes(msg)
            except Exception as exc:
                logger.warning(f"unknown trigger received, ignored. Do the versions of the app and this node fit? {exc}")
