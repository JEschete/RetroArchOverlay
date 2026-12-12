import ctypes
import os
import sys

import pytest

from retroarch_overlay import process_memory as win32

windows = pytest.mark.skipif(sys.platform != "win32", reason="Win32 process memory")


@windows
def test_real_win32_calls_find_read_and_write_a_block_in_this_process() -> None:
    marker = os.urandom(32) + b"retroarch-overlay process memory test"
    block = ctypes.create_string_buffer(marker + bytes(4096))
    address = ctypes.addressof(block)
    handle = win32.open_process(os.getpid())
    try:
        assert win32.read_process(handle, address, len(marker)) == marker
        hits = win32.search(handle, (marker,), win32.memory_regions(handle, include_image=True))
        assert address in hits[marker]
        win32.write_process(handle, address + len(marker), b"\x5a\xa5")
        assert block.raw[len(marker):len(marker) + 2] == b"\x5a\xa5"
        with pytest.raises(OSError):
            win32.read_process(handle, 0, 16)  # the null page never reads
    finally:
        win32.close_handle(handle)
    assert win32.process_image_path(os.getpid()).casefold().endswith(".exe")
    assert win32.has_module(os.getpid(), "kernel32.dll")
    assert all(path is not None for _, path in win32.retroarch_processes())


def test_stable_windows_ignore_churn_and_need_most_to_match() -> None:
    before = bytes(range(256))
    after = bytearray(before)
    after[64:128] = bytes(64)  # churned between the process reads: not considered
    live = {0: before[0:64], 64: bytes(64), 128: before[128:192], 192: bytes(64)}
    assert win32.stable_windows(before, bytes(after), live, 64) == (3, 2)
    assert not win32.mostly_matches(3, 2)  # too few windows, and only 2 of 3 agree
    assert win32.mostly_matches(10, 9) and not win32.mostly_matches(10, 8)
    assert win32.stable_windows(bytes(256), bytes(256), {0: bytes(64)}, 64) == (0, 0)  # too uniform


def test_partial_write_reports_how_much_landed() -> None:
    error = win32.PartialProcessWrite(0x6000, 3, 8)
    assert isinstance(error, win32.ProcessMemoryError)
    assert (error.address, error.written, error.total) == (0x6000, 3, 8)
    assert "3 of 8" in str(error)
