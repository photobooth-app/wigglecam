import struct
import uuid
from dataclasses import dataclass


@dataclass
class ImageMessage:
    """
    Binary Message Layout (Header + Payload)
    ----------------------------------------

    Header (32 bytes total):

    Offset | Size | Type   | Field
    -------+------+---------+-------------------------
    0x00   | 4    | int32   | device_id
    0x04   | 4    | uint32  | jpg_len
    0x08   | 16   | bytes   | job_id (UUID, 16 bytes)
    0x18   | 8    | uint64  | timestamp (nanoseconds)

    Payload:

    Offset | Size
    -------+-------------------------------
    0x20   | jpg_len bytes (JPEG payload)

    ----------------------------------------
    Struct Format String:
        "iI16sQ"

    Total header size:
        4 + 4 + 16 + 8 = 32 bytes

    """

    device_id: int
    jpg_bytes: bytes
    job_id: uuid.UUID | None = None
    timestamp: int = 0  # live view: only to compare frames of the same node. photo: start of the frame on the system clock of the node

    _header_fmt = "iI16sQ"  # device_id, jpg_len, uuid (16 Bytes), timestamp

    def to_bytes(self) -> bytes:
        sid_bytes = self.job_id.bytes if self.job_id else b"\x00" * 16
        header = struct.pack(self._header_fmt, self.device_id, len(self.jpg_bytes), sid_bytes, self.timestamp)

        return header + self.jpg_bytes

    @classmethod
    def from_bytes(cls, data: bytes) -> "ImageMessage":
        header_size = struct.calcsize(cls._header_fmt)
        device_id, jpg_len, uuid_bytes, timestamp = struct.unpack(cls._header_fmt, data[:header_size])
        jpg_bytes = data[header_size : header_size + jpg_len]
        job_id = None if uuid_bytes == b"\x00" * 16 else uuid.UUID(bytes=uuid_bytes)

        return cls(device_id, jpg_bytes, job_id, timestamp)


@dataclass
class FrameMessage:
    """
    Sent by a node for every frame of its camera. The app derives from it when the next frames start, so it can tell all
    nodes which frame to use for a photo.

    All times are in nanoseconds. Points in time are on the system clock of the node (time.time_ns).

    Binary Message Layout
    ----------------------------------------

    Offset | Size | Type    | Field
    -------+------+---------+-------------------------
    0x00   | 4    | int32   | device_id
    0x04   | 1    | bool    | is_sync_server
    0x05   | 8    | uint64  | timestamp (start of the frame)
    0x0D   | 8    | uint64  | frame_duration
    0x15   | 8    | uint64  | exposure_time
    0x1D   | 8    | uint64  | sent

    ----------------------------------------
    Struct Format String (little-endian, no padding):
        "<i?QQQQ"

    Total size:
        4 + 1 + 8 + 8 + 8 + 8 = 37 bytes

    """

    device_id: int
    is_sync_server: bool  # the other cameras follow the frames of this one
    timestamp: int  # start of the frame, its first line was exposed until then
    frame_duration: int
    exposure_time: int
    sent: int  # when the message was sent, tells the clock of the node to the receiver

    _fmt = "<i?QQQQ"

    def to_bytes(self) -> bytes:
        return struct.pack(self._fmt, self.device_id, self.is_sync_server, self.timestamp, self.frame_duration, self.exposure_time, self.sent)

    @classmethod
    def from_bytes(cls, data: bytes) -> "FrameMessage":
        return cls(*struct.unpack(cls._fmt, data))


@dataclass
class TriggerMessage:
    """
    Sent by the app to take a photo on all nodes.

    Binary Message Layout
    ----------------------------------------

    Offset | Size | Type    | Field
    -------+------+---------+-------------------------
    0x00   | 16   | bytes   | job_id (UUID, 16 bytes)
    0x10   | 8    | uint64  | capture_after (nanoseconds, time.time_ns of the nodes)

    ----------------------------------------
    Struct Format String (little-endian, no padding):
        "<16sQ"

    Total size:
        16 + 8 = 24 bytes

    """

    job_id: uuid.UUID
    capture_after: int  # use the first frame that starts after this point in time (time.time_ns of the nodes)

    _fmt = "<16sQ"

    def to_bytes(self) -> bytes:
        return struct.pack(self._fmt, self.job_id.bytes, self.capture_after)

    @classmethod
    def from_bytes(cls, data: bytes) -> "TriggerMessage":
        job_id, capture_after = struct.unpack(cls._fmt, data)

        return cls(uuid.UUID(bytes=job_id), capture_after)
