"""Media inspection and Instagram Reel prep utilities using ffprobe/ffmpeg."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class VideoMetadata:
    """Video properties parsed from ffprobe."""

    path: Path
    size_bytes: int
    duration_seconds: float | None
    width: int | None
    height: int | None
    codec: str | None

    @property
    def size_mb(self) -> float:
        return self.size_bytes / (1024 * 1024)

    @property
    def is_vertical_reel(self) -> bool | None:
        if self.width is None or self.height is None or self.height == 0:
            return None
        return self.height > self.width

    def summary_lines(self) -> list[str]:
        lines = [f"File: {self.path.name} ({self.size_mb:.1f} MB)"]
        if self.width and self.height:
            orientation = "9:16 Vertical (Reel-ready)" if self.is_vertical_reel else "Horizontal/Square"
            lines.append(f"Resolution: {self.width}x{self.height} — {orientation}")
        if self.duration_seconds is not None:
            lines.append(f"Duration: {self.duration_seconds:.1f}s")
        if self.codec:
            lines.append(f"Codec: {self.codec}")
        return lines


def inspect_video(path: Path) -> VideoMetadata:
    """Inspect a video file with ffprobe if available, falling back to basic file size."""
    size_bytes = path.stat().st_size
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return VideoMetadata(
            path=path,
            size_bytes=size_bytes,
            duration_seconds=None,
            width=None,
            height=None,
            codec=None,
        )

    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return VideoMetadata(path, size_bytes, None, None, None, None)

        data = json.loads(proc.stdout)
        duration_raw = data.get("format", {}).get("duration")
        duration = float(duration_raw) if duration_raw is not None else None

        width = None
        height = None
        codec = None
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video":
                width = stream.get("width")
                height = stream.get("height")
                codec = stream.get("codec_name")
                break

        return VideoMetadata(
            path=path,
            size_bytes=size_bytes,
            duration_seconds=duration,
            width=width,
            height=height,
            codec=codec,
        )
    except (OSError, ValueError, json.JSONDecodeError, subprocess.SubprocessError):
        return VideoMetadata(path, size_bytes, None, None, None, None)


def format_instagram_handoff(
    meta: VideoMetadata,
    caption: str = "",
    hashtags: str = "",
    *,
    tailscale_url: str | None = None,
) -> str:
    """Build a clean copy-pasteable Instagram Reel handoff message for iPhone."""
    parts = ["🎬 *Instagram Reel Ready*", ""]
    parts.extend(meta.summary_lines())

    if tailscale_url:
        parts.extend(
            [
                "",
                "📥 *Full-Quality Download (Tailscale only):*",
                tailscale_url,
                "_(Open on your iPhone with Tailscale enabled → Save to Photos)_",
            ]
        )
    else:
        parts.extend(["", "📥 Video attached above — save it to your iPhone Photos."])

    clean_caption = caption.strip()
    clean_tags = hashtags.strip()
    if clean_caption or clean_tags:
        parts.extend(["", "📋 *Copy Caption:*", "```"])
        if clean_caption:
            parts.append(clean_caption)
        if clean_tags:
            if clean_caption:
                parts.append("")
            parts.append(clean_tags)
        parts.append("```")

    return "\n".join(parts)
