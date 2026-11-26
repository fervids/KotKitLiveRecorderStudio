"""Regression: the live preview must splice CDN timestamp jumps like the recorder.

TikTok FLV streams resume after a reconnect with tag timestamps tens of minutes
ahead of the bytes already sent. Forwarding those raw bytes to mpegts.js freezes
the browser player. The preview proxy now runs them through the same
FlvTimestampNormalizer used for recordings.
"""
import unittest
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
from gui.webapp import stream as stream_mod


FLV_HEADER = b"FLV\x01\x05\x00\x00\x00\x09" + b"\x00\x00\x00\x00"


def tag(ts, data=b"abc"):
    size = len(data)
    header = bytes([
        18,
        (size >> 16) & 0xFF,
        (size >> 8) & 0xFF,
        size & 0xFF,
        (ts >> 16) & 0xFF,
        (ts >> 8) & 0xFF,
        ts & 0xFF,
        (ts >> 24) & 0xFF,
        0, 0, 0,
    ])
    return header + data + (11 + size).to_bytes(4, "big")


def timestamps(raw):
    out = []
    pos = 13
    while pos + 11 <= len(raw):
        size = (raw[pos + 1] << 16) | (raw[pos + 2] << 8) | raw[pos + 3]
        total = 11 + size + 4
        if pos + total > len(raw):
            break
        out.append(
            (raw[pos + 4] << 16) | (raw[pos + 5] << 8)
            | raw[pos + 6] | (raw[pos + 7] << 24)
        )
        pos += total
    return out


class FakeResponse:
    def __init__(self, chunks):
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield from self.chunks


class FakeSession:
    def __init__(self, chunks):
        self.headers = {}
        self.chunks = chunks

    def get(self, *args, **kwargs):
        return FakeResponse(self.chunks)

    def close(self):
        pass


class PreviewTimestampTests(unittest.TestCase):
    def test_preview_splices_large_jump(self):
        stream = FLV_HEADER + tag(1000) + tag(5_000_000) + tag(5_000_040)
        # Deliberately broken chunks: tag headers/bodies span read boundaries.
        chunks = [stream[:7], stream[7:20], stream[20:], b""]
        written = []
        splices = []

        with patch.object(stream_mod, "_session", return_value=FakeSession(chunks)):
            stream_mod.pipe_flv(
                "https://cdn.example/live.flv",
                write=written.append,
                on_splice=splices.append,
            )

        raw = b"".join(written)
        self.assertEqual(timestamps(raw), [1000, 1040, 1080])
        self.assertEqual(splices, [1])

    def test_preview_passes_non_flv_bytes_through(self):
        chunks = [b"not flv ", b"at all"]
        written = []
        with patch.object(stream_mod, "_session", return_value=FakeSession(chunks)):
            stream_mod.pipe_flv("https://cdn.example/live.flv", write=written.append)
        self.assertEqual(b"".join(written), b"not flv at all")

    def test_preview_can_opt_out_of_normalization(self):
        stream = FLV_HEADER + tag(0) + tag(5_000_000)
        written = []
        with patch.object(stream_mod, "_session", return_value=FakeSession([stream])):
            stream_mod.pipe_flv(
                "https://cdn.example/live.flv",
                write=written.append,
                normalize=False,
            )
        self.assertEqual(timestamps(b"".join(written)), [0, 5_000_000])


if __name__ == "__main__":
    unittest.main()
