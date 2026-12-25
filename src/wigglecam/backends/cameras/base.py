import abc

from ...dto import TriggerMessage
from .output.base import CameraOutput


class CameraBackend(abc.ABC):
    @abc.abstractmethod
    def __init__(self, device_id: int, output_lores: CameraOutput, output_hires: CameraOutput, output_frames: CameraOutput):
        self._device_id = device_id
        self._output_lores = output_lores
        self._output_hires = output_hires
        self._output_frames = output_frames

    @abc.abstractmethod
    async def run(self):
        """function that is run in an eventloop to run the camera"""

    @abc.abstractmethod
    async def trigger_hires_capture(self, trigger: TriggerMessage):
        """signals to the camera to produce a hires capture at the point in time given by the trigger"""
