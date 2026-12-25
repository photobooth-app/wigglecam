import asyncio
import io
import time
import uuid
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from wigglecam.backends.cameras.output.base import CameraOutput
from wigglecam.backends.cameras.virtual import Virtual
from wigglecam.dto import FrameMessage, ImageMessage, TriggerMessage


class DummyOutput(CameraOutput):
    """Mock CameraOutput that just stores written data."""

    def __init__(self):
        super().__init__()

        self.written = []

    def write(self, buf: bytes) -> int:
        self.written.append(buf)
        return len(buf)

    async def awrite(self, buf: bytes) -> int:
        self.written.append(buf)
        return len(buf)


@pytest.mark.asyncio
async def test_produce_dummy_image_returns_valid_jpeg():
    lores = DummyOutput()
    hires = DummyOutput()
    cam = Virtual(device_id=1, output_lores=lores, output_hires=hires, output_frames=DummyOutput())

    img_bytes, frame_number1 = cam._produce_dummy_image()

    # Ensure bytes are non-empty and can be opened as JPEG
    assert isinstance(img_bytes, bytes)
    assert len(img_bytes) > 100  # sanity check
    img = Image.open(io.BytesIO(img_bytes))
    assert img.format == "JPEG"
    assert img.size == (400, 400)

    _, frame_number2 = cam._produce_dummy_image()

    assert frame_number2 > frame_number1


@pytest.mark.asyncio
async def test_trigger_hires_capture_writes_to_output():
    lores = DummyOutput()
    hires = DummyOutput()
    cam = Virtual(device_id=42, output_lores=lores, output_hires=hires, output_frames=DummyOutput())

    job_id = uuid.uuid4()
    await cam.trigger_hires_capture(TriggerMessage(job_id, time.time_ns()))

    # Ensure something was written to hires output
    assert len(hires.written) == 1
    hires_bytes = hires.written[0]
    assert isinstance(hires_bytes, bytes)
    assert job_id.bytes in hires_bytes

    hires_imgmsg = ImageMessage.from_bytes(hires_bytes)
    assert hires_imgmsg.job_id == job_id
    assert hires_imgmsg.device_id == 42
    with Image.open(io.BytesIO(hires_imgmsg.jpg_bytes)) as img:
        img.verify()
        assert img.format == "JPEG"


@pytest.mark.asyncio
async def test_run_writes_to_lores_once():
    lores = DummyOutput()
    hires = DummyOutput()
    cam = Virtual(device_id=42, output_lores=lores, output_hires=hires, output_frames=DummyOutput())

    task = asyncio.create_task(cam.run())

    # give it time to produce at least one frame
    while len(lores.written) == 0:
        await asyncio.sleep(0.05)

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert len(lores.written) >= 1
    lores_bytes = lores.written[0]
    assert isinstance(lores_bytes, bytes)

    lores_imgmsg = ImageMessage.from_bytes(lores_bytes)
    assert lores_imgmsg.job_id is None
    assert lores_imgmsg.device_id == 42
    with Image.open(io.BytesIO(lores_imgmsg.jpg_bytes)) as img:
        img.verify()
        assert img.format == "JPEG"


@pytest.mark.asyncio
async def test_trigger_hires_capture_with_mock():
    lores = AsyncMock()
    hires = AsyncMock()
    cam = Virtual(device_id=1, output_lores=lores, output_hires=hires, output_frames=DummyOutput())

    job_id = uuid.uuid4()
    await cam.trigger_hires_capture(TriggerMessage(job_id, time.time_ns()))

    hires.awrite.assert_called_once()
    # You can still inspect the actual bytes if needed:
    written_bytes = hires.awrite.call_args[0][0]
    assert isinstance(written_bytes, bytes)


@pytest.mark.asyncio
async def test_nodes_use_the_same_frame_for_a_point_in_time():
    outputs = [DummyOutput(), DummyOutput()]
    cams = [Virtual(device_id, DummyOutput(), output, DummyOutput()) for device_id, output in enumerate(outputs)]
    capture_after = time.time_ns() + 150_000_000

    await asyncio.gather(*(cam.trigger_hires_capture(TriggerMessage(uuid.uuid4(), capture_after)) for cam in cams))

    timestamps = [ImageMessage.from_bytes(output.written[0]).timestamp for output in outputs]
    assert timestamps[0] == timestamps[1] > capture_after


@pytest.mark.asyncio
async def test_every_frame_is_reported():
    frames = DummyOutput()
    task = asyncio.create_task(Virtual(0, DummyOutput(), DummyOutput(), frames).run())
    while len(frames.written) < 3:
        await asyncio.sleep(0.05)
    task.cancel()

    messages = [FrameMessage.from_bytes(data) for data in frames.written[:3]]
    assert all(message.is_sync_server and message.device_id == 0 for message in messages)
    assert messages[1].timestamp - messages[0].timestamp >= messages[0].frame_duration
    assert messages[0].timestamp <= messages[0].sent
