"""The Picam backend with stand-ins for libcamera and picamera2, which are only available on a Raspberry Pi."""

import asyncio
import importlib
import itertools
import logging
import sys
import threading
import time
import uuid
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest

from wigglecam.app import CameraApp
from wigglecam.backends.cameras.output.base import CameraOutput
from wigglecam.backends.triggers.input.base import TriggerInput
from wigglecam.dto import ImageMessage, TriggerMessage

STALL_TIMEOUT = 0.5
FRAME = {"FrameWallClock": 0, "FrameDuration": 20_000, "ExposureTime": 10_000}
# what a request looks like that libcamera returns after "Camera frontend has timed out!"
INCOMPLETE_FRAME = {"FrameWallClock": 0}


class FakePicamera2:
    """Calls post_callback from its own thread like picamera2. An exception in the callback ends that thread for good."""

    frames = iter(())  # metadata of the requests the camera returns, nothing comes after the last one
    requests: list[MagicMock] = []  # what the camera returned

    def __init__(self, camera_num: int = 0):
        self.post_callback = MagicMock()  # replaced by the backend
        self.camera_config = self.camera_controls = self.controls = self.camera_properties = None

    def create_still_configuration(self, **kwargs):
        return kwargs

    def configure(self, config):
        pass

    def start(self):
        pass

    def set_controls(self, controls):
        pass

    def start_recording(self, encoder, output, quality):
        threading.Thread(target=self._event_loop, daemon=True).start()

    def _event_loop(self):
        for metadata in self.frames:
            time.sleep(0.02)
            request = MagicMock()
            request.get_metadata.return_value = metadata
            request.save.side_effect = lambda name, buffer, format, start=metadata["FrameWallClock"]: buffer.write(
                f"{name} {format} {start}".encode()
            )
            self.requests.append(request)
            try:
                self.post_callback(request)
            except Exception:
                logging.getLogger("picamera2").exception("Exception during process_requests()")
                return


class DummyOutput(CameraOutput):
    def __init__(self):
        super().__init__()
        self.written = []

    def write(self, buf: bytes) -> int:
        self.written.append(buf)
        return len(buf)

    async def awrite(self, buf: bytes) -> int:
        return self.write(buf)


class NoTrigger(TriggerInput):
    def __init__(self):
        super().__init__()

    async def receive_trigger(self) -> TriggerMessage:
        return await asyncio.Future()


def fake_module(name: str, **attributes) -> ModuleType:
    module = ModuleType(name)
    module.__dict__.update(attributes)
    return module


def live_frames():
    """frames that start now, unlike FRAME with its fixed point in time"""
    for _ in range(200):
        yield FRAME | {"FrameWallClock": time.time_ns()}


@pytest.fixture
def picam(monkeypatch: pytest.MonkeyPatch):
    fakes = [
        fake_module("libcamera", Transform=MagicMock(), controls=MagicMock()),
        fake_module("picamera2", Picamera2=FakePicamera2),
        fake_module("picamera2.devices"),
        fake_module("picamera2.devices.imx708", IMX708=MagicMock()),
        fake_module("picamera2.encoders", MJPEGEncoder=MagicMock(), Quality=MagicMock()),
        fake_module("picamera2.outputs"),
        fake_module("picamera2.outputs.output", Output=object),
        fake_module("picamera2.request", CompletedRequest=MagicMock),
    ]
    for module in fakes:
        monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(FakePicamera2, "requests", [])

    monkeypatch.delitem(sys.modules, "wigglecam.backends.cameras.picam", raising=False)
    module = importlib.import_module("wigglecam.backends.cameras.picam")
    monkeypatch.setattr(module.Picam, "STALL_TIMEOUT", STALL_TIMEOUT, raising=False)

    yield module

    sys.modules.pop("wigglecam.backends.cameras.picam")


def node(picam, frames_output: DummyOutput | None = None) -> CameraApp:
    camera = picam.Picam(0, DummyOutput(), DummyOutput(), frames_output or DummyOutput())
    return CameraApp(camera, NoTrigger())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frames",
    [
        pytest.param([FRAME] * 3 + [INCOMPLETE_FRAME], id="frontend timeout"),
        pytest.param([FRAME] * 3, id="frames stop"),
        pytest.param([], id="no frame at all"),
    ],
)
async def test_node_ends_if_the_camera_delivers_no_more_frames(picam, monkeypatch: pytest.MonkeyPatch, frames: list):
    monkeypatch.setattr(FakePicamera2, "frames", iter(frames))

    with pytest.raises(RuntimeError, match="no frames"):
        await asyncio.wait_for(node(picam).run(), timeout=10 * STALL_TIMEOUT)


@pytest.mark.asyncio
async def test_node_keeps_running_as_long_as_frames_arrive(picam, monkeypatch: pytest.MonkeyPatch):
    # a single incomplete request in between must not stop the thread that delivers the frames
    monkeypatch.setattr(FakePicamera2, "frames", itertools.chain([FRAME, INCOMPLETE_FRAME], itertools.repeat(FRAME, 100)))
    frames_output = DummyOutput()

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(node(picam, frames_output).run(), timeout=3 * STALL_TIMEOUT)

    assert len(frames_output.written) > 10


@pytest.mark.asyncio
async def test_photo_is_taken_from_the_first_frame_after_the_trigger(picam, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(FakePicamera2, "frames", live_frames())
    hires_output = DummyOutput()
    camera = picam.Picam(3, DummyOutput(), hires_output, DummyOutput())
    task = asyncio.create_task(camera.run())
    trigger = TriggerMessage(uuid.uuid4(), time.time_ns() + 100_000_000)

    await camera.trigger_hires_capture(trigger)
    task.cancel()

    photo = ImageMessage.from_bytes(hires_output.written[0])
    starts = [request.get_metadata()["FrameWallClock"] for request in FakePicamera2.requests]
    assert (photo.device_id, photo.job_id) == (3, trigger.job_id)
    assert photo.timestamp == min(start for start in starts if start > trigger.capture_after)
    assert photo.jpg_bytes == f"main jpeg {photo.timestamp}".encode()

    used = [request for request in FakePicamera2.requests if request.acquire.called]
    assert len(used) == 1
    used[0].release.assert_called_once()  # the camera needs its buffer back


def test_a_failed_node_exits_with_an_error_code(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    import wigglecam.__main__

    monkeypatch.setattr(wigglecam.__main__, "PynngTriggerInput", lambda address: NoTrigger())
    monkeypatch.setattr(wigglecam.__main__, "PynngCameraOutput", lambda address: DummyOutput())
    monkeypatch.setattr(wigglecam.__main__.CameraApp, "run", AsyncMock(side_effect=RuntimeError("no frames from the camera")))
    monkeypatch.setattr("logging.shutdown", MagicMock())  # would close the handlers of pytest
    exit_process = MagicMock()
    monkeypatch.setattr("os._exit", exit_process)

    wigglecam.__main__.main([])

    exit_process.assert_called_once_with(1)
    assert "no frames from the camera" in caplog.text
