import math
import struct

import pytest

from plotune_sdk import protocol
from plotune_sdk.contract import BINARY_FRAME_MAX


def test_live_frame_round_trip_with_shared_times():
    times = [0.0, 0.01, 0.02]
    frame = protocol.encode_live(3, 2, [(7, times, [1.0, 2.0, 3.0]), (9, times, [4.0, 5.0, 6.0])])
    decoded = protocol.decode(frame)
    assert decoded.kind == 1
    assert decoded.seq == 3
    assert decoded.dropped == 2
    assert decoded.sink == 0
    assert decoded.blocks[0] == (7, times, [1.0, 2.0, 3.0])
    assert decoded.blocks[1] == (9, times, [4.0, 5.0, 6.0])
    # The second block shares the times of the first: 16 header + 16 block +
    # 3 * 8 times + 3 * 8 values + 16 block + 3 * 8 values.
    assert len(frame) == 16 + 16 + 24 + 24 + 16 + 24


def test_file_bytes_and_samples_round_trip():
    frame = protocol.encode_file_bytes(5, b"hello")
    decoded = protocol.decode(frame)
    assert decoded.kind == 2 and decoded.seq == 5 and decoded.payload == b"hello"

    frame = protocol.encode_file_samples(6, [0.0, 1.5], [10.0, 20.0])
    decoded = protocol.decode(frame)
    assert decoded.kind == 3 and decoded.seq == 6
    assert decoded.times == [0.0, 1.5]
    assert decoded.values == [10.0, 20.0]


def test_sink_frame_round_trip():
    frame = protocol.encode_sink(2, 4, 1, [(1, [0.0, 0.1], [1.0, 2.0])])
    decoded = protocol.decode(frame)
    assert decoded.kind == 4
    assert decoded.sink == 2
    assert decoded.seq == 4
    assert decoded.dropped == 1


@pytest.mark.parametrize(
    "frame",
    [
        b"",
        b"\x01",
        b"\x01\x00\x00\x00" + b"\x00" * 12,
        protocol.encode_file_bytes(1, b"").replace(b"\x02", b"\x00", 1),
    ],
)
def test_malformed_frames_are_refused(frame):
    with pytest.raises(protocol.FrameError):
        protocol.decode(frame)


def test_a_block_without_samples_is_refused():
    frame = bytearray(protocol.encode_live(1, 0, [(1, [0.0], [1.0])]))
    struct.pack_into("<I", frame, 20, 0)  # n = 0
    with pytest.raises(protocol.FrameError):
        protocol.decode(bytes(frame))


def test_a_time_that_goes_back_is_refused():
    with pytest.raises(protocol.FrameError):
        protocol.decode(protocol.encode_live(1, 0, [(1, [1.0, 0.5], [1.0, 2.0])]))


def test_a_time_that_is_not_finite_is_refused():
    with pytest.raises(protocol.FrameError):
        protocol.decode(protocol.encode_live(1, 0, [(1, [math.nan], [1.0])]))


def test_leftover_bytes_are_refused():
    frame = protocol.encode_live(1, 0, [(1, [0.0], [1.0])])
    with pytest.raises(protocol.FrameError):
        protocol.decode(frame + b"\x00")


def test_a_frame_over_4_mib_is_refused():
    frame = bytearray(16 + BINARY_FRAME_MAX + 1)
    frame[0] = 2
    with pytest.raises(protocol.FrameError):
        protocol.decode(bytes(frame))


def test_non_finite_values_are_a_gap_not_an_error():
    decoded = protocol.decode(protocol.encode_live(1, 0, [(1, [0.0], [math.nan])]))
    assert math.isnan(decoded.blocks[0][2][0])


def test_encode_live_into_copies_arrays_and_subtracts_the_epoch():
    from array import array

    times = array("d", [100.0, 100.001, 100.002])
    values = array("d", [1.0, 2.0, 3.0])
    shared = array("d", [100.0, 100.001, 100.002])
    blocks = [(5, times, 0, 3, values), (6, shared, 0, 3, array("d", [4.0, 5.0, 6.0]))]
    buffer = bytearray(4096)
    size = protocol.encode_live_into(buffer, 9, 1, blocks, epoch=100.0)
    decoded = protocol.decode(bytes(buffer[:size]))
    assert decoded.seq == 9
    assert decoded.dropped == 1
    assert decoded.blocks[0][1] == pytest.approx([0.0, 0.001, 0.002])
    assert decoded.blocks[1][1] == pytest.approx([0.0, 0.001, 0.002])
    assert decoded.blocks[0][2] == [1.0, 2.0, 3.0]
    assert decoded.blocks[1][2] == [4.0, 5.0, 6.0]
