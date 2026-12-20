from pathlib import Path

from iptv_manager.domain import ScheduleEntry


def ffconcat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def build_ffconcat(entries: list[ScheduleEntry] | tuple[ScheduleEntry, ...]) -> str:
    lines = ["ffconcat version 1.0"]
    for entry in entries:
        lines.extend(
            [
                f"file '{ffconcat_path(entry.path)}'",
                f"inpoint {entry.source_offset:.3f}",
                f"outpoint {entry.source_offset + entry.duration:.3f}",
            ]
        )
    return "\n".join(lines) + "\n"


class FFmpegCommandBuilder:
    @staticmethod
    def _qsv_input_options() -> list[str]:
        return ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]

    def build(self, playlist: Path, encoder: str = "qsv") -> list[str]:
        if encoder not in {"qsv", "software"}:
            raise ValueError("encoder must be qsv or software")
        scale = "scale=w='min(iw,1920)':h='min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2"
        if encoder == "qsv":
            video = [
                "-vf",
                "hwupload=extra_hw_frames=64,"
                "scale_qsv=w='min(iw,1920)':h='min(ih,1080)':force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-c:v",
                "h264_qsv",
                "-global_quality",
                "23",
                "-preset",
                "medium",
            ]
            hardware = self._qsv_input_options()
        else:
            video = [
                "-vf",
                scale,
                "-c:v",
                "libx264",
                "-crf",
                "23",
                "-preset",
                "veryfast",
            ]
            hardware = []
        return [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "info",
            *hardware,
            "-re",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(playlist),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            *video,
            "-g",
            "50",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-f",
            "mpegts",
            "-mpegts_flags",
            "resend_headers",
            "pipe:1",
        ]

    def slate(self, channel: str, encoder: str = "qsv") -> list[str]:
        if encoder not in {"qsv", "software"}:
            raise ValueError("encoder must be qsv or software")
        if encoder == "qsv":
            hardware = self._qsv_input_options()
            upload = ",hwupload=extra_hw_frames=64"
            video = ["-c:v", "h264_qsv", "-global_quality", "23"]
        else:
            hardware = []
            upload = ""
            video = ["-c:v", "libx264", "-crf", "23", "-preset", "veryfast"]
        return [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "info",
            *hardware,
            "-re",
            "-f",
            "lavfi",
            "-i",
            "color=c=0x101820:s=1280x720:r=25:d=300",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=channel_layout=stereo:sample_rate=48000",
            "-vf",
            f"drawtext=text='{channel}: no valid content':fontcolor=white:fontsize=42:x=(w-text_w)/2:y=(h-text_h)/2{upload}",
            *video,
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-t",
            "300",
            "-f",
            "mpegts",
            "pipe:1",
        ]
