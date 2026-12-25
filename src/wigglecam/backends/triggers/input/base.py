import abc

from ....dto import TriggerMessage


class TriggerInput(abc.ABC):
    @abc.abstractmethod
    def __init__(self, *args, **kwargs):
        """Base init to setup a trigger for hq captures"""

    @abc.abstractmethod
    async def receive_trigger(self) -> TriggerMessage:
        """this method is awaited for to return the next trigger"""
