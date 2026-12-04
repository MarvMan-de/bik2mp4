"""Command-line interface for bik2mp4."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from . import __version__
from .decoder import (
    Bik2Mp4Error,
    ConversionOptions,
    VALID_PRESETS,
    build_helper,
    check_environment,
    convert_file,
    format_pipeline_shell,
    inspect_file,
)
from .header import BinkHeaderError

BINK_EXTENSIONS = {".bik", ".bk2"}


def _format_size(num_bytes: int) -> str:
    units = ("B", "KB", "MB", "GB")
    size = float(num_bytes)
    for unit in units:
        if size < 1024.0 or unit == units[-1]:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return f"{num_bytes} B"


def _format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    mins, secs = divmod(seconds, 60.0)
    hours, mins = divmod(int(mins), 60)
    if hours > 0:
        return f"{hours:d}:{mins:02d}:{secs:05.2f}"
    return f"{mins:d}:{secs:05.2f}"


class _ProgressBar:
    """Minimal zero-dependency terminal progress bar for Bink 2 frame streaming."""

    def __init__(self, label: str, enabled: bool) -> None:
        self.label = label
        self.enabled = enabled
        self.start = time.monotonic()
        self.printed = False

    def update(self, current: int, total: int) -> None:
        if not self.enabled or total <= 0:
            return
        pct = min(100.0, (current / total) * 100.0)
        elapsed = max(time.monotonic() - self.start, 1e-6)
        fps = current / elapsed
        eta = (total - current) / fps if fps > 0 else 0.0
        width = 24
        filled = int(width * current / total)
        bar = "#" * filled + "-" * (width - filled)
        sys.stderr.write(
            f"\r  [{bar}] {pct:5.1f}%  {current}/{total} frames  "
            f"{fps:5.1f} fps  ETA {eta:4.0f}s   "
        )
        sys.stderr.flush()
        self.printed = True

    def finish(self) -> None:
        if self.printed:
            sys.stderr.write("\n")
            sys.stderr.flush()


def _collect_inputs(raw_inputs: list[Path], recursive: bool) -> list[tuple[Path, Path | None]]:
    """Expand files and directories into `(input_file, relative_subpath)` pairs."""
    collected: list[tuple[Path, Path | None]] = []
    seen: set[Path] = set()

    for item in raw_inputs:
        p = item.expanduser()
        if p.is_file():
            resolved = p.resolve()
            if resolved not in seen:
                seen.add(resolved)
                collected.append((resolved, None))
        elif p.is_dir():
            pattern = "**/*" if recursive else "*"
            matches = sorted(
                child
                for child in p.glob(pattern)
                if child.is_file() and child.suffix.lower() in BINK_EXTENSIONS
            )
            for match in matches:
                resolved = match.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    rel = match.relative_to(p)
                    collected.append((resolved, rel))
        else:
            raise Bik2Mp4Error(f"Input path does not exist: {item}")

    return collected


def _resolve_output_path(
    src: Path,
    rel: Path | None,
    output_arg: Path | None,
    single_input: bool,
) -> Path:
    """Compute target `.mp4` path for a given input file."""
    if output_arg is None:
        return src.with_suffix(".mp4")

    out = output_arg.expanduser()
    treat_as_file = (
        single_input
        and not out.is_dir()
        and out.suffix.lower() == ".mp4"
    )
    if treat_as_file:
        return out

    # Treat output_arg as an output directory
    if rel is not None:
        return (out / rel).with_suffix(".mp4")
    return out / f"{src.stem}.mp4"


def _run_doctor(dll_path: Path | None) -> int:
    checks = check_environment(explicit_dll=dll_path)
    print(f"bik2mp4 {__version__} - environment check\n")
    all_bink2_ready = True
    for chk in checks:
        tag = "[OK]  " if chk.ok else "[MISS]"
        print(f"  {tag} {chk.name:<15} {chk.detail}  ({chk.required_for})")
        if not chk.ok and chk.hint:
            print(f"         -> {chk.hint}")
        if not chk.ok and chk.name in ("ffmpeg", "wine", "bink2w64.dll"):
            all_bink2_ready = False
    print()
    if all_bink2_ready:
        print("Ready for Bink 1 and Bink 2 conversion.")
        return 0
    print("Some dependencies for Bink 2 are missing (see hints above).")
    return 1


def _run_info(files: list[tuple[Path, Path | None]]) -> int:
    failed = 0
    for src, _ in files:
        try:
            hdr = inspect_file(src)
        except (OSError, BinkHeaderError) as exc:
            print(f"ERROR {src}: {exc}", file=sys.stderr)
            failed += 1
            continue

        print(f"File:       {src}")
        print(f"Format:     {hdr.format_label}")
        print(f"Resolution: {hdr.width}x{hdr.height}")
        print(f"Framerate:  {hdr.fps:.3f} fps ({hdr.fps_str})")
        print(f"Frames:     {hdr.frame_count}")
        print(f"Duration:   {_format_duration(hdr.duration_seconds)}")
        print(f"Size:       {_format_size(src.stat().st_size)}")
        if hdr.audio_tracks:
            for trk in hdr.audio_tracks:
                sr = f"{trk.sample_rate} Hz" if trk.sample_rate else "? Hz"
                ch = trk.channel_layout or (f"{trk.channels}ch" if trk.channels else "? ch")
                print(f"Audio #{trk.index}:   {trk.codec}, {sr}, {ch}")
        else:
            print(f"Audio:      {hdr.audio_track_count} track(s) reported in header")
        decoder_mode = (
            "bink2dump.exe + bink2w64.dll -> ffmpeg"
            if hdr.is_bink2
            else "native ffmpeg (no DLL needed)"
        )
        print(f"Pipeline:   {decoder_mode}")
        print()
    return 0 if failed == 0 else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bik2mp4",
        description=(
            "Convert Bink 2 (.bk2 / .bik KB2*) and Bink 1 (.bik BIK*) videos to "
            "H.264/AAC MP4 directly from the terminal."
        ),
        epilog=(
            "Examples:\n"
            "  bik2mp4 intro.bk2 --dll ./bink2w64.dll\n"
            "  bik2mp4 cutscene.bik -o cutscene.mp4 --crf 18 --preset slow\n"
            "  bik2mp4 ./videos/ -r -o ./mp4_out/\n"
            "  bik2mp4 --info intro.bk2\n"
            "  bik2mp4 --doctor\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        type=Path,
        help="Input .bik / .bk2 file(s) or directory(ies)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help="Output .mp4 file (single input) or output directory (default: beside source)",
    )
    parser.add_argument(
        "-r",
        "--recursive",
        action="store_true",
        help="Search input directories recursively for .bik / .bk2 files",
    )
    parser.add_argument(
        "--dll",
        type=Path,
        default=None,
        help="Path to user-supplied bink2w64.dll (or set BINK2_DLL env var)",
    )
    parser.add_argument(
        "--helper",
        type=Path,
        default=None,
        help="Path to prebuilt bink2dump.exe (default: auto-compiled into cache)",
    )
    parser.add_argument(
        "--crf",
        type=int,
        default=20,
        help="H.264 Constant Rate Factor 0-51, lower is better quality (default: 20)",
    )
    parser.add_argument(
        "--preset",
        choices=VALID_PRESETS,
        default="medium",
        help="x264 encoding speed/compression preset (default: medium)",
    )
    parser.add_argument(
        "--audio-bitrate",
        default="192k",
        help="AAC audio bitrate, e.g. 128k, 192k, 320k (default: 192k)",
    )
    parser.add_argument(
        "--audio-track",
        type=int,
        default=0,
        help="Zero-based audio track index to mux (default: 0)",
    )
    parser.add_argument(
        "--no-audio",
        action="store_true",
        help="Encode video only and omit audio tracks",
    )
    parser.add_argument(
        "--width",
        type=int,
        default=None,
        help="Resize output width in pixels, keeping aspect ratio (e.g. 1280)",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Overwrite existing output .mp4 files",
    )
    parser.add_argument(
        "--info",
        action="store_true",
        help="Show Bink header & audio metadata without converting",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the exact pipeline command(s) without executing",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="Check required system tools and bink2w64.dll availability",
    )
    parser.add_argument(
        "--build",
        action="store_true",
        help="Compile bink2dump.exe from source and exit",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress progress bar and non-essential output",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"bik2mp4 {__version__}",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.crf < 0 or args.crf > 51:
        parser.error("--crf must be between 0 and 51")
    if args.width is not None and args.width < 16:
        parser.error("--width must be at least 16")

    if args.doctor:
        return _run_doctor(args.dll)

    if args.build:
        try:
            exe = build_helper(output_path=args.helper, force=True)
        except Bik2Mp4Error as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"Built helper: {exe}")
        return 0

    if not args.inputs:
        parser.print_help()
        return 1

    try:
        files = _collect_inputs(args.inputs, recursive=args.recursive)
    except Bik2Mp4Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not files:
        print("No .bik or .bk2 files found.", file=sys.stderr)
        return 1

    if args.info:
        return _run_info(files)

    opts = ConversionOptions(
        crf=args.crf,
        preset=args.preset,
        audio_bitrate=args.audio_bitrate,
        audio_track=args.audio_track,
        no_audio=args.no_audio,
        width=args.width,
        force=args.force,
        dry_run=args.dry_run,
        dll_path=args.dll,
        helper_path=args.helper,
    )

    single = len(files) == 1
    ok = 0
    failed = 0
    show_progress = (not args.quiet) and (not args.dry_run) and sys.stderr.isatty()

    for idx, (src, rel) in enumerate(files, start=1):
        dst = _resolve_output_path(src, rel, args.output, single_input=single)
        if not args.quiet:
            prefix = f"[{idx}/{len(files)}] " if len(files) > 1 else ""
            print(f"{prefix}{src.name} -> {dst}")

        bar = _ProgressBar(src.name, enabled=show_progress)
        t0 = time.monotonic()
        try:
            res = convert_file(src, dst, opts, progress_cb=bar.update)
            bar.finish()
            if res.dry_run:
                print(f"  pipeline: {format_pipeline_shell(res.commands)}")
            elif not args.quiet:
                elapsed = time.monotonic() - t0
                print(
                    f"  OK  {res.header.format_label}, "
                    f"{res.header.width}x{res.header.height} @ {res.header.fps:.2f} fps -> "
                    f"{_format_size(res.output_bytes)} in {elapsed:.1f}s"
                )
            ok += 1
        except KeyboardInterrupt:
            bar.finish()
            print("\nInterrupted.", file=sys.stderr)
            return 130
        except (Bik2Mp4Error, BinkHeaderError, OSError) as exc:
            bar.finish()
            print(f"  FAIL {src.name}: {exc}", file=sys.stderr)
            failed += 1

    if len(files) > 1 and not args.quiet:
        print(f"\nDone: {ok} succeeded, {failed} failed.")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
