import os
import subprocess
import time
from pathlib import Path

import ffmpeg

from utils.logger_manager import logger

# A malformed/stalled FLV must never hang the recorder thread forever; mirror
# recorder_service._convert's bounded ffmpeg run.
_FFMPEG_TIMEOUT_S = 600


class VideoManagement:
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
            output_file = file.replace("_flv.mp4", ".mp4")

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
                ffmpeg_path or "ffmpeg",
                *ffmpeg.input(file).output(output_file, **output_args).get_args(),
            ]
            subprocess.run(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                check=True,
                timeout=_FFMPEG_TIMEOUT_S,
            )

        except subprocess.TimeoutExpired:
            logger.error(
                f"ffmpeg conversion timed out after {_FFMPEG_TIMEOUT_S}s: {file}"
            )
            return
        except subprocess.CalledProcessError as e:
            stderr = (
                e.stderr.decode(errors="replace")
                if isinstance(e.stderr, bytes)
                else str(e.stderr or e)
            )
            logger.error(f"ffmpeg conversion failed: {stderr}")
            return
        except Exception as e:
            logger.error(f"ffmpeg conversion failed: {e}")
            return

        # Never delete the source unless ffmpeg produced a non-empty output.
        output_path = Path(output_file)
        if not output_path.is_file() or output_path.stat().st_size == 0:
            logger.error(
                f"ffmpeg produced no usable MP4 at {output_file}; "
                f"keeping the source recording {file}."
            )
            return

        os.remove(file)
        logger.info(f"Finished converting {output_path.resolve()}\n")
