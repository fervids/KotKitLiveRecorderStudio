import os
import subprocess
import time
from pathlib import Path

import ffmpeg

from utils.ffmpeg import resolve_ffmpeg
from utils.no_window import kwargs as _no_window_kwargs
from utils.logger_manager import logger

# A malformed/stalled FLV must never hang the recorder thread forever; mirror
# recorder_service._convert's bounded ffmpeg run.
_FFMPEG_TIMEOUT_S = 600


def _renamed(path: str | Path, extension: str) -> str:
    """Change only the filename's capture suffix, never a directory substring.

    A plain ``str.replace("_flv.mp4", ...)`` also rewrites parent directories
    containing that text and sends ffmpeg's output to a path nobody created.
    """
    p = Path(path)
    name = p.name
    if name.endswith("_flv.mp4"):
        base = name[:-len("_flv.mp4")]
    else:
        base = p.stem
    return str(p.with_name(base + extension))


class VideoManagement:
    @staticmethod
    def _discard_partial(output_file: str, source: str) -> None:
        """Remove ffmpeg's partial output after a failed conversion."""
        out = Path(output_file)
        candidates = [out]
        try:
            candidates.extend(out.parent.glob(out.stem + ".tmp*.mp4"))
        except OSError:
            pass
        for candidate in candidates:
            if str(candidate) == source:
                continue
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def wait_for_file_release(file: str | Path, timeout: int = 10) -> bool:
        """
        Wait until the file is released (not locked anymore) or timeout is reached.

        Returns False for a missing path instead of creating an empty file via
        ``open(..., "ab")``, so a bad path cannot pass the lock check.
        """
        path = Path(file)
        if not path.is_file():
            return False

        start_time = time.time()
        while time.time() - start_time < timeout:
            try:
                with open(path, "ab"):
                    return True
            except PermissionError:
                time.sleep(0.5)
        return False

    @staticmethod
    def convert_flv_to_mp4(
        file: str | Path,
        bitrate: str | None = None,
        ffmpeg_path: str | None = None,
        force_reencode: bool = False,
    ) -> None:
        """
        Convert the video from flv format to mp4 format with a bounded ffmpeg run.

        ``force_reencode`` is needed when a reconnect changed the H.264 decoder
        configuration: MP4 stores SPS/PPS once, so -c copy would keep the old
        config and every later frame would be undecodable.
        """
        file = str(file)
        output_file = _renamed(file, ".mp4")
        logger.info("Converting {} to MP4 format...".format(file))

        if not VideoManagement.wait_for_file_release(file):
            logger.error(
                f"File {file} is still locked after waiting. Skipping conversion."
            )
            return

        try:
            output_args = {
                "c": "copy",
                "y": None,  # ffmpeg-python emits a bare -y for None
                "movflags": "+faststart",
            }
            if bitrate or force_reencode:
                del output_args["c"]
                output_args["c:v"] = "libx264"
                output_args["c:a"] = "copy"
                output_args["preset"] = "veryfast"
                if bitrate:
                    output_args["b:v"] = bitrate
                else:
                    output_args["crf"] = "23"

            # Compile the ffmpeg-python stream into an argument list, then run
            # it ourselves so we can bound the wait and check the exit status.
            cmd = [
                resolve_ffmpeg(ffmpeg_path),
                *ffmpeg.input(file).output(output_file, **output_args).get_args(),
            ]
            subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=True,
                timeout=_FFMPEG_TIMEOUT_S,
                **_no_window_kwargs(),
            )

        except subprocess.TimeoutExpired:
            VideoManagement._discard_partial(output_file, file)
            logger.error(
                f"ffmpeg conversion timed out after {_FFMPEG_TIMEOUT_S}s: {file}"
            )
            return
        except subprocess.CalledProcessError as e:
            VideoManagement._discard_partial(output_file, file)
            stderr = (
                e.stderr.decode(errors="replace")
                if isinstance(e.stderr, bytes)
                else str(e.stderr or e)
            )
            logger.error(f"ffmpeg conversion failed: {stderr}")
            return
        except Exception as e:
            VideoManagement._discard_partial(output_file, file)
            logger.error(f"ffmpeg conversion failed: {e}")
            return

        # Never delete the source unless ffmpeg produced a non-empty output.
        output_path = Path(output_file)
        if not output_path.is_file() or output_path.stat().st_size == 0:
            VideoManagement._discard_partial(output_file, file)
            logger.error(
                f"ffmpeg produced no usable MP4 at {output_file}; "
                f"keeping the source recording {file}."
            )
            return

        os.remove(file)
        logger.info(f"Finished converting {output_path.resolve()}\n")
