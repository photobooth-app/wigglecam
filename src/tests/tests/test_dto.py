import uuid

import pytest

from wigglecam.dto import FrameMessage, TriggerMessage


def test_trigger_message():
    message = TriggerMessage(uuid.uuid4(), 1_798_209_600_000_000_000)

    assert TriggerMessage.from_bytes(message.to_bytes()) == message


@pytest.mark.parametrize("data", [b"", b"x" * 16, b"x" * 25])
def test_unknown_trigger_is_an_error(data: bytes):
    with pytest.raises(Exception):  # noqa: B017
        TriggerMessage.from_bytes(data)


def test_frame_message():
    message = FrameMessage(3, is_sync_server=True, timestamp=1, frame_duration=2, exposure_time=3, sent=4)

    assert FrameMessage.from_bytes(message.to_bytes()) == message
