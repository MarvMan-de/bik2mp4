"""Pure-Python binary header parser for Bink 1 (BIK*) and Bink 2 (KB2*) files."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

HEADER_SIZE = 44


@dataclass(frozen=True)
class AudioTrackInfo:
    """Metadata for a single audio stream detected by ffprobe."""

    index: int
    codec: str
    sample_rate: int | None = None
    channels: int | None = None
    channel_layout: str | None = None


@dataclass(frozen=True)
class BinkHeader:
    """Parsed metadata from the 44-byte Bink 1 / Bink 2 container header."""

    path: Path
    magic: str
    version: int  # 1 for BIK*, 2 for KB2*
    revision: str
    file_size_field: int
    frame_count: int
    largest_frame_size: int
    width: int
    height: int
    fps_num: int
    fps_den: int
    video_flags: int
    audio_track_count: int
    audio_tracks: tuple[AudioTrackInfo, ...] = field(default_factory=tuple)

    @property
    def is_bink2(self) -> bool:
        return self.version == 2

    @property
    def fps(self) -> float:
        if self.fps_den <= 0:
            return float(self.fps_num)
        return self.fps_num / self.fps_den

    @property
    def fps_str(self) -> str:
        if self.fps_den == 1:
            return str(self.fps_num)
        return f"{self.fps_num}/{self.fps_den}"

    @property
    def duration_seconds(self) -> float | None:
        if self.fps <= 0 or self.frame_count <= 0:
            return None
        return self.frame_count / self.fps

    @property
    def format_label(self) -> str:
        return f"Bink {self.version} (rev '{self.revision}', {self.magic})"


class BinkHeaderError(ValueError):
    """Raised when a file is not a valid Bink 1 or Bink 2 container."""


def parse_bink_header(path: Path, probe_audio: bool = False) -> BinkHeader:
    """Read and validate the 44-byte Bink 1 / Bink 2 container header.

    Parameters
    ----------
    path:
        Path to a `.bik` or `.bk2` file.
    probe_audio:
        If True and `ffprobe` is installed, inspect exact audio stream metadata.
    """
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Input file not found: {path}")

    with path.open("rb") as fh:
        raw = fh.read(HEADER_SIZE)

    if len(raw) < HEADER_SIZE:
        raise BinkHeaderError(
            f"{path.name}: file too small ({len(raw)} bytes) to be a Bink video"
        )

    magic_bytes = raw[:4]
    prefix = magic_bytes[:3]
    if prefix == b"BIK":
        version = 1
    elif prefix == b"KB2":
        version = 2
    else:
        hex_sig = magic_bytes.hex()
        raise BinkHeaderError(
            f"{path.name}: not a Bink 1 (BIK*) or Bink 2 (KB2*) file (magic: 0x{hex_sig})"
        )

    magic = magic_bytes.decode("ascii", errors="replace")
    revision = chr(magic_bytes[3]) if 32 <= magic_bytes[3] < 127 else f"0x{magic_bytes[3]:02x}"

    (
        file_size_field,
        frame_count,
        largest_frame_size,
        _frame_count_internal,
        width,
        height,
        fps_num,
        fps_den,
        video_flags,
        audio_track_count,
    ) = struct.unpack("<10I", raw[4:44])

    if width == 0 or height == 0 or width > 16384 or height > 16384:
        raise BinkHeaderError(
            f"{path.name}: invalid dimensions in header ({width}x{height})"
        )

    if fps_den == 0:
        fps_den = 1

    audio_tracks: tuple[AudioTrackInfo, ...] = ()
    if probe_audio:
        audio_tracks = probe_audio_streams(path)

    return BinkHeader(
        path=path,
        magic=magic,
        version=version,
        revision=revision,
        file_size_field=file_size_field,
        frame_count=frame_count,
        largest_frame_size=largest_frame_size,
        width=width,
        height=height,
        fps_num=fps_num,
        fps_den=fps_den,
        video_flags=video_flags,
        audio_track_count=audio_track_count,
        audio_tracks=audio_tracks,
    )


def probe_audio_streams(path: Path) -> tuple[AudioTrackInfo, ...]:
    """Use ffprobe to inspect audio streams in a Bink / Bink 2 file."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return ()

    cmd = [
        ffprobe,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_streams",
        "-select_streams",
        "a",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return ()

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return ()

    tracks: list[AudioTrackInfo] = []
    for idx, stream in enumerate(data.get("streams", [])):
        sr_raw = stream.get("sample_rate")
        sr = int(sr_raw) if sr_raw and str(sr_raw).isdigit() else None
        ch_raw = stream.get("channels")
        ch = int(ch_raw) if isinstance(ch_raw, int) else None
        tracks.append(
            AudioTrackInfo(
                index=idx,
                codec=str(stream.get("codec_name", "unknown")),
                sample_rate=sr,
                channels=ch,
                channel_layout=stream.get("channel_layout"),
            )
        )
    return tuple(tracks)
