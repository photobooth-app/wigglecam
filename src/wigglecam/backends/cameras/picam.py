import asyncio
import io
import logging
import time

from libcamera import Transform, controls  # type: ignore
from picamera2 import Picamera2  # type: ignore
from picamera2.devices.imx708 import IMX708  # type: ignore
from picamera2.encoders import MJPEGEncoder, Quality  # type: ignore
from picamera2.outputs.output import Output  # type: ignore
from picamera2.request import CompletedRequest  # type: ignore

from ...config.camera_picamera2 import CfgCameraPicamera2
from ...dto import FrameMessage, ImageMessage, TriggerMessage
from .base import CameraBackend
from .frameselector import FrameSelector
from .output.base import CameraOutput

# Suppress debug logs from picamera2
logging.getLogger("picamera2").setLevel(logging.INFO)
logger = logging.getLogger(__name__)


class PicameraEncoderOutputAdapter(Output):
    def __init__(self, device_id: int, output: CameraOutput):
        self.__device_id = device_id
        self.__output = output

    def outputframe(self, frame, keyframe=True, timestamp=None, packet=None, audio=False):
        ts = timestamp if timestamp is not None else 0
        self.__output.write(ImageMessage(self.__device_id, jpg_bytes=frame, job_id=None, timestamp=ts).to_bytes())


class Picam(CameraBackend):
    FRAME_TIMEOUT = 2.5  # seconds to wait for the frame of a photo
    STALL_TIMEOUT = 5  # seconds without any frame until the camera is given up
    CLOCK_JUMP = 50_000_000  # ns, smaller corrections of the clock do not disturb the synchronization

    def __init__(self, device_id: int, output_lores: CameraOutput, output_hires: CameraOutput, output_frames: CameraOutput):
        self.__config = CfgCameraPicamera2()
        super().__init__(device_id, output_lores, output_hires, output_frames)

        self.__picamera2: Picamera2 | None = None
        self.__frames: FrameSelector[tuple[CompletedRequest, int]] = FrameSelector()
        self.__frames_received = 0
        self.__picamera2_output_lores = PicameraEncoderOutputAdapter(device_id, self._output_lores)

        logger.info(f"Picamera2Backend initialized, {device_id=}, listening for subs")

    async def trigger_hires_capture(self, trigger: TriggerMessage):
        logger.debug("start producing hires capture")
        job_id = trigger.job_id

        try:
            request, timestamp = await asyncio.wait_for(asyncio.wrap_future(self.__frames.request(trigger.capture_after)), self.FRAME_TIMEOUT)
        except TimeoutError:
            logger.error(f"the camera delivers no frames, no hires capture for {job_id=}")
            return

        jpeg_bytes = await asyncio.to_thread(self._encode_image, request)

        msg_bytes = ImageMessage(self._device_id, jpg_bytes=jpeg_bytes, job_id=job_id, timestamp=timestamp).to_bytes()
        await self._output_hires.awrite(msg_bytes)

        logger.info(f"hires capture {len(msg_bytes)} bytes written to output, device_id={self._device_id} {job_id=} ")

    def _encode_image(self, request: CompletedRequest) -> bytes:
        jpeg_buffer = io.BytesIO()
        try:
            request.save("main", jpeg_buffer, format="jpeg")
        finally:
            request.release()  # the camera needs its buffer back

        return jpeg_buffer.getvalue()

    def _on_frame(self, request: CompletedRequest):
        """called by picamera2 in its own thread for every frame"""
        metadata = request.get_metadata()
        try:
            timestamp = metadata["FrameWallClock"]
            frame_duration = metadata["FrameDuration"] * 1000
            exposure_time = metadata["ExposureTime"] * 1000
        except KeyError as exc:
            # seen after the camera failed. An exception would end the thread of picamera2 and no frame would follow.
            logger.warning(f"ignoring a frame without {exc}")
            return

        self.__frames_received += 1

        def take():
            request.acquire()  # released after encoding
            return request, timestamp

        self.__frames.offer(timestamp, frame_duration, take)

        self._output_frames.write(
            FrameMessage(
                self._device_id,
                is_sync_server=self.__config.software_sync == "server",
                timestamp=timestamp,
                frame_duration=frame_duration,
                exposure_time=exposure_time,
                sent=time.time_ns(),
            ).to_bytes()
        )

    async def _supervise_frames(self):
        """A failed camera, for example after a frontend timeout of libcamera, delivers no frames anymore and does not
        recover by itself. Only a new process helps."""
        steps = 5
        missed, received = 0, self.__frames_received

        # counted in steps instead of measuring the time, so a process that was suspended can receive frames again first
        while missed < steps:
            await asyncio.sleep(self.STALL_TIMEOUT / steps)
            missed = missed + 1 if received == self.__frames_received else 0
            received = self.__frames_received

        raise RuntimeError(f"no frames from the camera for {self.STALL_TIMEOUT}s. If this happens again, check the camera cable.")

    async def _supervise_clock(self):
        """libcamera compares the system clocks of the nodes to synchronize the frames. If the clock is set back, it gets
        out of step for as long as the clock was set back. Starting the synchronization over avoids that."""
        assert self.__picamera2

        def clock_offset() -> int:
            return time.clock_gettime_ns(time.CLOCK_REALTIME) - time.clock_gettime_ns(time.CLOCK_BOOTTIME)

        offset = clock_offset()
        while True:
            await asyncio.sleep(1)

            previous, offset = offset, clock_offset()
            if abs(offset - previous) > self.CLOCK_JUMP:
                logger.warning(f"the system clock jumped by {(offset - previous) / 1e9:.3f}s, starting the camera synchronization over")
                self.__picamera2.set_controls({"SyncMode": controls.rpi.SyncModeEnum.Off})
                await asyncio.sleep(1)  # the camera has to apply it to a frame before it is enabled again
                self.__picamera2.set_controls(self._sync_control())

    def _sync_control(self) -> dict:
        if self.__config.software_sync == "server":
            return {"SyncMode": controls.rpi.SyncModeEnum.Server}
        elif self.__config.software_sync == "client":
            return {"SyncMode": controls.rpi.SyncModeEnum.Client}
        else:
            return {}

    def _set_pi5_hdr(self, enable: bool):
        """enable/disable Pi5 specific HDR."""
        assert self.__picamera2
        if enable:
            self.__picamera2.set_controls({"HdrMode": controls.HdrModeEnum.SingleExposure})
        else:
            self.__picamera2.set_controls({"HdrMode": controls.HdrModeEnum.Off})

    def _set_imx708_hdr(self, enable: bool):
        """enable/disable imx708 (camera module 3) specific HDR. Resolution if enabled is max (Wxxxx,Hyyyy).
        Call before opening a Picamera2 object for regular use."""
        try:
            with IMX708(camera_num=self.__config.camera_num) as cam:
                if enable:
                    cam.set_sensor_hdr_mode(True)
                else:
                    cam.set_sensor_hdr_mode(False)
        except Exception as exc:
            logger.warning(f"could not set imx708 hdr mode, error: {exc}")

    async def run(self):
        # initialize private props

        logger.debug("starting _camera_fun")

        if self.__config.hdr_type == "imx708":
            self._set_imx708_hdr(True)

        self.__picamera2 = Picamera2(camera_num=self.__config.camera_num)

        if self.__config.hdr_type == "pi5":
            self._set_pi5_hdr(True)

        # configure; camera needs to be stopped before
        append_optmemory_format = {}
        if self.__config.optimize_memoryconsumption:
            logger.info("enabled memory optimization by choosing YUV420 format for main/lores streams")
            # if using YUV420 on main, also disable NoisReduction because it's done in software and causes framerate dropping on vc4 devices
            # https://github.com/raspberrypi/picamera2/discussions/1158#discussioncomment-11212355
            append_optmemory_format = {"format": "YUV420"}

        # configure; synchronization enabled?
        if self.__config.software_sync == "off":
            logger.info("synchronization disabled.")
        else:
            logger.info(f"enabled synchronization, this node is configured as {self.__config.software_sync.upper()}")

        camera_configuration = self.__picamera2.create_still_configuration(
            main={"size": (self.__config.camera_res_width, self.__config.camera_res_height), **append_optmemory_format},
            lores={"size": (self.__config.stream_res_width, self.__config.stream_res_height), **append_optmemory_format},
            encode="lores",
            display=None,
            buffer_count=3,  # 3 recommended if sync is used
            controls={
                "FrameRate": self.__config.framerate,
                # noise reduction might have impact on performance https://github.com/raspberrypi/picamera2/discussions/1158
                "NoiseReductionMode": controls.draft.NoiseReductionModeEnum.Minimal,
                **self._sync_control(),
            },
            transform=Transform(hflip=self.__config.flip_horizontal, vflip=self.__config.flip_vertical),
        )
        self.__picamera2.configure(camera_configuration)
        self.__picamera2.post_callback = self._on_frame

        self.__picamera2.start()

        try:
            self.__picamera2.set_controls({"AfMode": controls.AfModeEnum.Continuous})
        except RuntimeError as exc:
            logger.critical(f"control not available on camera - autofocus not working properly {exc}")

        try:
            self.__picamera2.set_controls({"AfSpeed": controls.AfSpeedEnum.Fast})
        except RuntimeError as exc:
            logger.info(f"control not available on all cameras - can ignore {exc}")

        logger.info(f"{self.__picamera2.camera_config=}")
        logger.info(f"{self.__picamera2.camera_controls=}")
        logger.info(f"{self.__picamera2.controls=}")
        logger.info(f"{self.__picamera2.camera_properties=}")

        mjpeg_encoder = MJPEGEncoder()
        mjpeg_encoder.frame_skip_count = self.__config.frame_skip_count
        self.__picamera2.start_recording(mjpeg_encoder, self.__picamera2_output_lores, quality=Quality[self.__config.videostream_quality])

        logger.debug(f"{self.__module__} started")

        supervisors = [self._supervise_frames()]

        if self.__config.software_sync != "off":
            logger.info("the node is configured to sync. ensure there is 1 server to sync to!")
            # The captures are synchronized by libcamera in the background. Whether there is a server is not supervised here,
            # the app compares the timestamps of the photos.
            supervisors.append(self._supervise_clock())

        await asyncio.gather(*supervisors)
