"""Tests for recording health guards and honest conversion failures."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests._path import *  # noqa: F401,F403
from gui.recorder_service import FlvTimestampNormalizer, RecordingJob


class FakeApi:
    def is_room_alive(self, room_id):
        return True

    def download_live_stream(self, url):
        yield b"x" * 4096


class FlvTimestampTests(unittest.TestCase):
    @staticmethod
    def _flv(data_size=3):
        # Real FLV streams have a 4-byte PreviousTagSize (zero) after the
        # 9-byte header, before the first tag.
        return b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"

    @staticmethod
    def _tag(ts, data=b"abc", tag_type=18):
        size = len(data)
        return bytes([
            tag_type,
            (size >> 16) & 0xFF,
            (size >> 8) & 0xFF,
            size & 0xFF,
            (ts >> 16) & 0xFF,
            (ts >> 8) & 0xFF,
            ts & 0xFF,
            (ts >> 24) & 0xFF,
            0, 0, 0,
        ]) + data + (11 + size).to_bytes(4, "big")

    def _timestamp(self, raw, index):
        tag = raw[13 + index * 18:]
        return (tag[4] << 16) | (tag[5] << 8) | tag[6] | (tag[7] << 24)

    def test_large_forward_jump_is_spliced(self):
        normalizer = FlvTimestampNormalizer()
        # Feed in broken chunks to exercise buffering across tag boundaries.
        stream = self._flv() + self._tag(1000) + self._tag(5_000_000)
        out = normalizer.feed(stream[:7]) + normalizer.feed(stream[7:25])
        out += normalizer.feed(stream[25:]) + normalizer.finish()
        self.assertEqual(normalizer.splices, 1)
        self.assertEqual(self._timestamp(out, 0), 1000)
        self.assertEqual(self._timestamp(out, 1), 1040)

    def test_backward_jump_is_spliced(self):
        normalizer = FlvTimestampNormalizer()
        out = normalizer.feed(self._flv() + self._tag(5000) + self._tag(20))
        self.assertEqual(normalizer.splices, 1)
        self.assertEqual(self._timestamp(out, 1), 5040)

    def test_non_flv_data_passes_through(self):
        normalizer = FlvTimestampNormalizer()
        out = normalizer.feed(b"not an flv stream") + normalizer.finish()
        self.assertEqual(out, b"not an flv stream")

    def test_prev_tag_size_header_does_not_drop_tags(self):
        """Regression: the 4-byte PreviousTagSize0 after the FLV header must
        be skipped, otherwise tag parsing loses sync and drops the stream."""
        normalizer = FlvTimestampNormalizer()
        stream = self._flv() + self._tag(0) + self._tag(40) + self._tag(80)
        out = normalizer.feed(stream) + normalizer.finish()
        self.assertEqual(out, stream)
        self.assertEqual(normalizer.tag_count, 3)
        self.assertEqual(normalizer.splices, 0)
        for index, expected_ts in enumerate((0, 40, 80)):
            self.assertEqual(self._timestamp(out, index), expected_ts)

    def test_jump_keeps_original_frame_spacing(self):
        normalizer = FlvTimestampNormalizer()
        stream = (
            self._flv() + self._tag(0) + self._tag(1_000_000)
            + self._tag(1_000_020) + self._tag(1_000_040)
        )
        out = normalizer.feed(stream)
        self.assertEqual(normalizer.splices, 1)
        self.assertEqual(
            [self._timestamp(out, i) for i in range(4)],
            [0, 40, 60, 80],
        )

    def test_midstream_reconnect_header_does_not_swallow_tags(self):
        """An IncompleteRead forces a fresh CDN connection with another FLV
        header. Parsing that header as a tag yields a ~5 MB size and freezes
        the rest of the recording. It must be skipped and the new clock spliced.
        """
        normalizer = FlvTimestampNormalizer()
        first = self._flv() + self._tag(0) + self._tag(40)
        reconnect = self._flv() + self._tag(0) + self._tag(40) + self._tag(80)
        out = normalizer.feed(first)

        # IncompleteRead leaves a *partial* tag pending whose declared size
        # reaches into the next connection's bytes, so the new FLV header lands
        # inside that tag's data rather than at a tag boundary.
        partial = bytes([9, 0, 0, 200]) + b"\x00" * 11  # declares 200-byte tag
        out += normalizer.feed(partial)
        out += normalizer.feed(reconnect)

        self.assertEqual(normalizer.reconnects, 1)
        self.assertEqual(out.count(b"FLV"), 1)  # second header never written
        self.assertEqual(
            [self._timestamp(out, i) for i in range(5)],
            [0, 40, 80, 120, 160],
        )

    def test_header_split_across_chunks_keeps_all_bytes(self):
        normalizer = FlvTimestampNormalizer()
        stream = self._flv() + self._tag(0) + self._tag(40)
        out = b"".join(normalizer.feed(stream[i:i + 1]) for i in range(len(stream)))
        out += normalizer.finish()
        self.assertEqual(out, stream)
        self.assertEqual(normalizer.tag_count, 2)

    def test_two_reconnects_in_one_feed_are_both_spliced(self):
        normalizer = FlvTimestampNormalizer()
        stream = (
            self._flv() + self._tag(0) + self._tag(40)
            + self._flv() + self._tag(0) + self._tag(40)
            + self._flv() + self._tag(0) + self._tag(40)
        )
        out = normalizer.feed(stream) + normalizer.finish()
        self.assertEqual(normalizer.reconnects, 2)
        self.assertEqual(normalizer.splices, 2)
        self.assertEqual(out.count(b"FLV"), 1)
        self.assertEqual(
            [self._timestamp(out, i) for i in range(6)],
            [0, 40, 80, 120, 160, 200],
        )

    def test_timestamps_stay_strictly_increasing_after_reconnect(self):
        # A script tag, AVC sequence header and first frame can all carry the
        # same timestamp on a new connection; duplicate DTS breaks stream copy.
        normalizer = FlvTimestampNormalizer()
        stream = (
            self._flv() + self._tag(0) + self._tag(40)
            + self._flv() + self._tag(0) + self._tag(0) + self._tag(40)
        )
        out = normalizer.feed(stream) + normalizer.finish()
        stamps = [self._timestamp(out, i) for i in range(5)]
        self.assertTrue(all(b > a for a, b in zip(stamps, stamps[1:])), stamps)

    def test_changed_avc_config_is_detected(self):
        normalizer = FlvTimestampNormalizer()
        avcc_a = bytes.fromhex("0164001fffe100046764001f01000468eaef")
        avcc_b = bytes.fromhex("0164001effe100046764001e01000468eaef")
        seq = lambda a: bytes([0x17, 0x00, 0, 0, 0]) + a
        normalizer.feed(
            self._flv() + self._tag(0, seq(avcc_a), 9) + self._tag(40, seq(avcc_a), 9)
        )
        self.assertFalse(normalizer.avc_config_changed)
        normalizer.feed(self._flv() + self._tag(0, seq(avcc_b), 9))
        self.assertTrue(normalizer.avc_config_changed)
        self.assertEqual(normalizer.first_avcc, avcc_a)


class ConversionTests(unittest.TestCase):
    def test_failed_conversion_keeps_honestly_named_flv(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "TK_creator_2026.01.01_00-00-00_flv.mp4"
            src.write_bytes(b"FLVDATA")
            # Python cannot execute the "-y" argument, so ffmpeg "fails".
            job = RecordingJob(username="creator", ffmpeg_path=sys.executable)
            final, ok = job._convert(str(src))
            self.assertFalse(ok)
            self.assertTrue(final.endswith(".flv"))
            self.assertTrue(Path(final).exists())
            self.assertFalse(src.exists())

    def test_successful_conversion_deletes_raw_capture(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "TK_creator_x_flv.mp4"
            src.write_bytes(b"FLVDATA")

            def fake_run(cmd, **kwargs):
                Path(cmd[-1]).write_bytes(b"MP4DATA")
                return SimpleNamespace(returncode=0)

            with patch("gui.recorder_service.subprocess.run", side_effect=fake_run):
                job = RecordingJob(ffmpeg_path="ffmpeg")
                final, ok = job._convert(str(src))
            self.assertTrue(ok)
            self.assertTrue(final.endswith(".mp4"))
            self.assertTrue(Path(final).exists())
            self.assertFalse(src.exists())

    def test_avc_config_change_forces_reencode_instead_of_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / "TK_creator_x_flv.mp4"
            src.write_bytes(b"FLVDATA")
            seen = []

            def fake_run(cmd, **kwargs):
                seen.append(cmd)
                if str(cmd[-1]).endswith(".mp4"):
                    Path(cmd[-1]).write_bytes(b"MP4DATA")
                return SimpleNamespace(returncode=0, stderr=b"")

            with patch("gui.recorder_service.subprocess.run", side_effect=fake_run):
                job = RecordingJob(username="creator", ffmpeg_path="ffmpeg")
                final, ok = job._convert(str(src), force_reencode=True)
            self.assertTrue(ok)
            self.assertTrue(final.endswith(".mp4"))
            cmd = next(c for c in seen if "-movflags" in c)
            self.assertIn("-c:v", cmd)
            self.assertNotEqual(cmd[cmd.index("-c:v") + 1], "copy")
            self.assertIn("-c:a", cmd)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg unavailable")
class DecodeRegressionTests(unittest.TestCase):
    """End-to-end guard for the 14-minute corruption incident.

    A CDN reconnect that changes resolution/SPS must be re-encoded; a plain
    stream copy leaves the original avcC in the MP4 and every later frame
    decodes with the wrong parameter sets.
    """

    FFMPEG = shutil.which("ffmpeg")

    @classmethod
    def _run(cls, args):
        return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=180)

    @classmethod
    def _make_flv(cls, folder, name, size):
        path = Path(folder) / name
        result = cls._run([
            cls.FFMPEG, "-y", "-v", "error", "-f", "lavfi",
            "-i", f"testsrc=duration=1:size={size}:rate=25",
            "-c:v", "libx264", "-preset", "ultrafast", "-g", "10",
            "-pix_fmt", "yuv420p", "-f", "flv", str(path),
        ])
        assert result.returncode == 0, result.stderr
        return path.read_bytes()

    @staticmethod
    def _video_tags(raw):
        tags = []
        pos = 13
        while pos + 11 <= len(raw):
            size = (raw[pos + 1] << 16) | (raw[pos + 2] << 8) | raw[pos + 3]
            total = 11 + size + 4
            if pos + total > len(raw):
                break
            if raw[pos] == 9:
                ts = (raw[pos + 4] << 16) | (raw[pos + 5] << 8) | raw[pos + 6] | (raw[pos + 7] << 24)
                tags.append((ts, raw[pos + 11:pos + 11 + size]))
            pos += total
        return tags

    def test_spliced_flv_with_changed_sps_decodes_cleanly(self):
        flv = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"

        def tag(ts, payload):
            size = len(payload)
            return bytes([9, (size >> 16) & 255, (size >> 8) & 255, size & 255,
                          (ts >> 16) & 255, (ts >> 8) & 255, ts & 255,
                          (ts >> 24) & 255, 0, 0, 0]) + payload + (11 + size).to_bytes(4, "big")

        with tempfile.TemporaryDirectory() as folder:
            first = self._video_tags(self._make_flv(folder, "a.flv", "320x240"))
            second = self._video_tags(self._make_flv(folder, "b.flv", "640x360"))
            seq_b = next(payload for _ts, payload in second if payload[:2] == b"\x17\x00")
            stream = flv + b"".join(tag(ts, payload) for ts, payload in first[:6])
            stream += flv + tag(0, seq_b)
            stream += b"".join(tag(_ts, payload) for _ts, payload in second[1:9])

            normalizer = FlvTimestampNormalizer()
            raw = normalizer.feed(stream) + normalizer.finish()
            self.assertTrue(normalizer.avc_config_changed)
            src = Path(folder) / "capture_flv.mp4"
            src.write_bytes(raw)

            job = RecordingJob(username="creator", ffmpeg_path=self.FFMPEG)
            final, ok = job._convert(
                str(src), force_reencode=normalizer.avc_config_changed, validate=True
            )
            self.assertTrue(ok)
            decoded = self._run([self.FFMPEG, "-v", "error", "-i", final, "-f", "null", "-"])
            markers = ("error while decoding", "first_mb_in_slice", "decode_slice_header",
                       "cabac decode", "concealing", "corrupted", "invalid nal",
                       "non-existing pps", "out of range")
            bad = [line for line in decoded.stderr.splitlines()
                   if any(m in line.lower() for m in markers)]
            self.assertEqual(bad, [], decoded.stderr[:1000])


class HealthGuardTests(unittest.TestCase):
    def test_low_disk_space_stops_with_clear_reason(self):
        with tempfile.TemporaryDirectory() as folder:
            job = RecordingJob(
                username="creator",
                output_dir=folder,
                min_free_gb=1e9,  # impossible threshold -> guard fires immediately
                stall_timeout=5,
            )
            out = str(Path(folder) / "capture_flv.mp4")
            job._record_stream(FakeApi(), "creator", "123", ["https://cdn/a.flv"], out)
            self.assertEqual(job.stats.status, "stopped")
            self.assertEqual(job.stats.message, "Stopped: low disk space")


if __name__ == "__main__":
    unittest.main()
