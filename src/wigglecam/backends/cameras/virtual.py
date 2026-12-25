import asyncio
import io
import logging
import time

import numpy
from PIL import Image, ImageDraw

from ...config.camera_virtual import CfgCameraVirtual
from ...dto import FrameMessage, ImageMessage, TriggerMessage
from .base import CameraBackend
from .frameselector import FrameSelector
from .output.base import CameraOutput

logger = logging.getLogger(__name__)


class Virtual(CameraBackend):
    """
    A fake camera backend that generates synthetic frames.
    Produces both 'lores' and 'hires' frames as byte strings.
    The frames start at multiples of their duration on the system clock, so virtual nodes are synchronized to each other.
    """

    def __init__(self, device_id: int, output_lores: CameraOutput, output_hires: CameraOutput, output_frames: CameraOutput):
        self.__config = CfgCameraVirtual()
        super().__init__(device_id, output_lores, output_hires, output_frames)

        self.__offset_x = 0
        self.__offset_y = 0
        self.__color_current = 0
        self.__frame_number = 0
        self.__frame_duration = int(1e9 / self.__config.fps_nominal)

        logger.info(f"VirtualBackend initialized, {device_id=}, listening for subs")

    async def run(self):
        while True:
            start = time.time_ns() // self.__frame_duration * self.__frame_duration
            # Offload CPU‑bound work to a thread
            produced_frame, fno = await asyncio.to_thread(self._produce_dummy_image)

            # For demo, use same image for lores and hires
            msg_bytes = ImageMessage(self._device_id, jpg_bytes=produced_frame, timestamp=fno).to_bytes()
            await self._output_lores.awrite(msg_bytes)

            frame_msg = FrameMessage(
                self._device_id,
                is_sync_server=self._device_id == 0,
                timestamp=start,
                frame_duration=self.__frame_duration,
                exposure_time=self.__frame_duration // 2,
                sent=time.time_ns(),
            )
            await self._output_frames.awrite(frame_msg.to_bytes())

            await self._sleep_until(start + self.__frame_duration)

    async def _sleep_until(self, timestamp: int):
        while (remaining := timestamp - time.time_ns()) > 0:
            await asyncio.sleep(remaining / 1e9)

    async def trigger_hires_capture(self, trigger: TriggerMessage):
        logger.debug("start producing hires capture")
        job_id = trigger.job_id

        start = time.time_ns()
        if trigger.capture_after - start < FrameSelector.MAX_WAIT:
            start = (trigger.capture_after // self.__frame_duration + 1) * self.__frame_duration
            await self._sleep_until(start)

        produced_frame, _ = await asyncio.to_thread(self._produce_dummy_image)

        msg_bytes = ImageMessage(self._device_id, jpg_bytes=produced_frame, job_id=job_id, timestamp=start).to_bytes()
        await self._output_hires.awrite(msg_bytes)

        logger.info(f"hires capture {len(msg_bytes)} bytes written to output, device_id={self._device_id} {job_id=} ")

    def _produce_dummy_image(self) -> tuple[bytes, int]:
        """CPU-intensive image generator — run in a worker thread."""
        offset_x = self.__offset_x
        offset_y = self.__offset_y

        size = 400
        ellipse_divider = 3
        color_steps = 100
        byte_io = io.BytesIO()

        mask = Image.new("L", (size, size), 0)
        draw = ImageDraw.Draw(mask)
        draw.ellipse((0, 0, size // ellipse_divider, size // ellipse_divider), fill=255)

        time_normalized = self.__color_current / color_steps
        self.__color_current = self.__color_current + 1 if self.__color_current < color_steps else 0

        imarray = numpy.empty((size, size, 3))
        imarray[:, :, 0] = 0.5 + 0.5 * numpy.sin(2 * numpy.pi * (0 / 3 + time_normalized))
        imarray[:, :, 1] = 0.5 + 0.5 * numpy.sin(2 * numpy.pi * (1 / 3 + time_normalized))
        imarray[:, :, 2] = 0.5 + 0.5 * numpy.sin(2 * numpy.pi * (2 / 3 + time_normalized))
        imarray = numpy.round(255 * imarray).astype(numpy.uint8)

        random_image = Image.fromarray(imarray, "RGB")
        random_image.paste(mask, (size // ellipse_divider + offset_x, size // ellipse_divider + offset_y), mask=mask)

        ImageDraw.Draw(random_image).text((size / 2, size / 2 + 10), f"#{self.__frame_number}", (0, 0, 0))

        random_image.save(byte_io, format="JPEG", quality=85)
        self.__frame_number += 1

        return byte_io.getvalue(), self.__frame_number
