"""The Picam backend with the camera of a Raspberry Pi. The camera must not be in use, for example by a running node."""

import asyncio
import importlib
import importlib.util
import io
import time
import uuid

import pytest
from PIL import Image

from wigglecam.backends.cameras.output.base import CameraOutput
from wigglecam.config.camera_picamera2 import CfgCameraPicamera2
from wigglecam.dto import FrameMessage, ImageMessage, TriggerMessage

# only a missing picamera2 skips the test. A broken installation or a missing camera fails it.
pytestmark = pytest.mark.skipif(importlib.util.find_spec("picamera2") is None, reason="needs picamera2 of Raspberry Pi OS")


class DummyOutput(CameraOutput):
    def __init__(self):
        super().__init__()
        self.written = []

    def write(self, buf: bytes) -> int:
        self.written.append(buf)
        return len(buf)

    async def awrite(self, buf: bytes) -> int:
        return self.write(buf)


async def wait_for_output(camera_task: asyncio.Task, *outputs: DummyOutput):
    while not all(output.written for output in outputs):
        if camera_task.done():
            camera_task.result()  # raises what stopped the camera
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
async def test_camera_delivers_preview_frames_and_a_photo(monkeypatch: pytest.MonkeyPatch):
    picam = importlib.import_module("wigglecam.backends.cameras.picam")
    picamera2_class = picam.Picamera2
    opened = []

    def open_camera(**kwargs):
        opened.append(picamera2_class(**kwargs))
        return opened[-1]

    monkeypatch.setattr(picam, "Picamera2", open_camera)  # the backend never closes the camera, the test has to
    lores_output, hires_output, frames_output = DummyOutput(), DummyOutput(), DummyOutput()
    camera = picam.Picam(0, lores_output, hires_output, frames_output)
    task = asyncio.create_task(camera.run())

    try:
        await asyncio.wait_for(wait_for_output(task, lores_output, frames_output), timeout=10)
        trigger = TriggerMessage(uuid.uuid4(), time.time_ns() + 200_000_000)
        await camera.trigger_hires_capture(trigger)
    finally:
        task.cancel()
        for picamera2 in opened:
            picamera2.stop_recording()
            picamera2.close()

    config = CfgCameraPicamera2()
    with Image.open(io.BytesIO(ImageMessage.from_bytes(lores_output.written[0]).jpg_bytes)) as preview:
        preview.load()
        assert preview.size == (config.stream_res_width, config.stream_res_height)

    photo = ImageMessage.from_bytes(hires_output.written[0])
    assert (photo.device_id, photo.job_id) == (0, trigger.job_id)
    assert photo.timestamp > trigger.capture_after  # the frames are timestamped with the system clock
    with Image.open(io.BytesIO(photo.jpg_bytes)) as image:
        image.load()
        assert (image.format, image.size) == ("JPEG", (config.camera_res_width, config.camera_res_height))

    assert FrameMessage.from_bytes(frames_output.written[0]).frame_duration > 0
