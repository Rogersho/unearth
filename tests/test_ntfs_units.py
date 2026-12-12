"""NTFS building blocks checked against Windows itself (no admin needed)."""
import ctypes
import random
import sys

import pytest

from unearth.fs.ntfs import apply_fixups, decode_runlist, lznt1_decompress


@pytest.mark.skipif(sys.platform != "win32", reason="uses ntdll")
@pytest.mark.parametrize("kind", ["text", "random", "zeros", "mixed"])
def test_lznt1_matches_windows(kind):
    ntdll = ctypes.WinDLL("ntdll")
    rnd = random.Random(1)
    data = {
        "text": b"The quick brown fox jumps over the lazy dog. " * 2000,
        "random": bytes(rnd.getrandbits(8) for _ in range(70000)),
        "zeros": b"\0" * 65536,
        "mixed": b"".join(bytes(rnd.getrandbits(8) for _ in range(rnd.randint(1, 50))) * rnd.randint(1, 30)
                          for _ in range(800)),
    }[kind]
    fmt = 2  # COMPRESSION_FORMAT_LZNT1
    ws1, ws2 = ctypes.c_ulong(), ctypes.c_ulong()
    assert ntdll.RtlGetCompressionWorkSpaceSize(fmt, ctypes.byref(ws1), ctypes.byref(ws2)) == 0
    work = ctypes.create_string_buffer(ws1.value)
    out = ctypes.create_string_buffer(len(data) * 2 + 4096)
    final = ctypes.c_ulong()
    st = ntdll.RtlCompressBuffer(fmt, data, len(data), out, len(out), 4096, ctypes.byref(final), work)
    if st == 0x117:  # STATUS_BUFFER_ALL_ZEROS: NTFS stores this as a sparse run instead
        assert kind == "zeros"
        return
    assert st == 0, hex(st & 0xFFFFFFFF)
    assert lznt1_decompress(out.raw[:final.value], len(data)) == data


def test_runlist_decoding():
    # 0x21: 1 length byte, 2 offset bytes. Runs: 0x18 clusters @ 0x5634, 0x10 @ +0x100, sparse 8
    raw = bytes([0x21, 0x18, 0x34, 0x56, 0x21, 0x10, 0x00, 0x01, 0x01, 0x08, 0x00])
    assert decode_runlist(raw, 0, len(raw)) == [(0x5634, 0x18), (0x5734, 0x10), (None, 8)]
    # negative relative offset
    raw = bytes([0x11, 0x04, 0x40, 0x11, 0x02, 0xF0, 0x00])
    assert decode_runlist(raw, 0, len(raw)) == [(0x40, 4), (0x30, 2)]


def test_fixups():
    rec = bytearray(1024)
    rec[0:4] = b"FILE"
    rec[4:8] = (48).to_bytes(2, "little") + (3).to_bytes(2, "little")
    rec[48:50] = b"\x07\x00"           # update sequence number
    rec[50:52] = b"AB"                 # real last bytes of sector 1
    rec[52:54] = b"CD"                 # real last bytes of sector 2
    rec[510:512] = b"\x07\x00"
    rec[1022:1024] = b"\x07\x00"
    assert apply_fixups(rec)
    assert rec[510:512] == b"AB" and rec[1022:1024] == b"CD"
