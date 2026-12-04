"""Bink 1 and Bink 2 decoding and MP4 encoding pipelines."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .header import BinkHeader, parse_bink_header, probe_audio_streams

IS_WINDOWS = sys.platform == "win32"
NATIVE_C_SOURCE = Path(__file__).resolve().parent / "native" / "bink2dump.c"
VALID_PRESETS = (
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
)


class Bik2Mp4Error(RuntimeError):
    """Base error for conversion and tooling failures."""


class DependencyError(Bik2Mp4Error):
    """Raised when a required external tool or DLL is missing."""


@dataclass(frozen=True)
class ConversionOptions:
    """User-configurable encoding and pipeline options."""

    crf: int = 20
    preset: str = "medium"
    audio_bitrate: str = "192k"
    audio_track: int = 0
    no_audio: bool = False
    width: int | None = None
    force: bool = False
    dry_run: bool = False
    dll_path: Path | None = None
    helper_path: Path | None = None


@dataclass(frozen=True)
class ConversionResult:
    """Summary returned after converting (or dry-running) a single file."""

    source: Path
    destination: Path
    header: BinkHeader
    commands: tuple[list[str], ...]
    dry_run: bool = False
    output_bytes: int = 0


@dataclass(frozen=True)
class DoctorCheck:
    """Single environment check item for `--doctor`."""

    name: str
    ok: bool
    detail: str
    required_for: str
    hint: str = ""


ProgressCallback = Callable[[int, int], None]


def cache_dir() -> Path:
    """Return user cache directory for compiled helper binaries."""
    if IS_WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "bik2mp4" / "cache"
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "bik2mp4"


def data_dir() -> Path:
    """Return user data directory where users can store bink2w64.dll persistently."""
    if IS_WINDOWS:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "bik2mp4"
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "bik2mp4"


def find_wine() -> str | None:
    """Locate a Wine executable on non-Windows platforms."""
    if IS_WINDOWS:
        return None
    return shutil.which("wine") or shutil.which("wine64")


def find_mingw_compiler() -> str | None:
    """Locate a C compiler capable of building the Win64 bink2dump.exe helper."""
    if IS_WINDOWS:
        for candidate in ("gcc", "x86_64-w64-mingw32-gcc", "clang"):
            found = shutil.which(candidate)
            if found:
                return found
        return None
    return shutil.which("x86_64-w64-mingw32-gcc")


def default_helper_path() -> Path:
    """Return the default location for the compiled bink2dump.exe binary."""
    repo_build = Path(__file__).resolve().parent.parent / "build" / "bink2dump.exe"
    if repo_build.is_file():
        return repo_build
    return cache_dir() / "bink2dump.exe"


def build_helper(output_path: Path | None = None, force: bool = False) -> Path:
    """Compile `bink2dump.c` into a Win64 `bink2dump.exe` binary."""
    if not NATIVE_C_SOURCE.is_file():
        raise Bik2Mp4Error(f"Native decoder source missing: {NATIVE_C_SOURCE}")

    target = Path(output_path) if output_path else cache_dir() / "bink2dump.exe"
    if (
        not force
        and target.is_file()
        and target.stat().st_mtime >= NATIVE_C_SOURCE.stat().st_mtime
    ):
        return target

    compiler = find_mingw_compiler()
    if not compiler:
        hint = (
            "Install MinGW-w64 (e.g. `sudo apt install mingw-w64` on Debian/Ubuntu, "
            "`brew install mingw-w64` on macOS, or MSYS2 MinGW-w64 on Windows)."
        )
        raise DependencyError(f"MinGW-w64 C compiler not found. {hint}")

    target.parent.mkdir(parents=True, exist_ok=True)
    cmd = [compiler, "-O2", "-Wall", "-Wextra", "-o", str(target), str(NATIVE_C_SOURCE)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        details = (proc.stderr or proc.stdout).strip()
        raise Bik2Mp4Error(f"Failed to compile bink2dump.c:\n{details}")
    return target


def resolve_helper(explicit: Path | None = None, auto_build: bool = True) -> Path:
    """Locate an existing `bink2dump.exe` or compile it automatically."""
    if explicit:
        p = Path(explicit).expanduser().resolve()
        if not p.is_file():
            raise DependencyError(f"Specified helper binary not found: {p}")
        return p

    env_bin = os.environ.get("BINK2DUMP_BIN")
    if env_bin:
        p = Path(env_bin).expanduser().resolve()
        if p.is_file():
            return p

    candidate = default_helper_path()
    if (
        candidate.is_file()
        and NATIVE_C_SOURCE.is_file()
        and candidate.stat().st_mtime >= NATIVE_C_SOURCE.stat().st_mtime
    ):
        return candidate

    if auto_build:
        return build_helper(output_path=cache_dir() / "bink2dump.exe")

    raise DependencyError(
        "bink2dump.exe is not built yet. Run `bik2mp4 --build` to compile it."
    )


def find_bink2_dll(
    explicit: Path | None = None,
    input_path: Path | None = None,
    helper_path: Path | None = None,
) -> Path | None:
    """Search standard locations for a user-provided `bink2w64.dll`."""
    if explicit is not None:
        p = Path(explicit).expanduser()
        if p.is_dir():
            p = p / "bink2w64.dll"
        if not p.is_file():
            raise DependencyError(f"Specified bink2w64.dll not found: {p}")
        return p.resolve()

    candidates: list[Path] = []
    env_dll = os.environ.get("BINK2_DLL")
    if env_dll:
        ep = Path(env_dll).expanduser()
        candidates.append(ep / "bink2w64.dll" if ep.is_dir() else ep)

    candidates.append(Path.cwd() / "bink2w64.dll")
    if input_path is not None:
        candidates.append(input_path.resolve().parent / "bink2w64.dll")
    candidates.append(data_dir() / "bink2w64.dll")
    if helper_path is not None:
        candidates.append(helper_path.resolve().parent / "bink2w64.dll")

    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    return None


def to_windows_path(path: Path) -> str:
    """Convert a host filesystem path into a Windows path usable by Wine or Windows."""
    resolved = path.resolve()
    if IS_WINDOWS:
        return str(resolved)

    winepath = shutil.which("winepath")
    if winepath:
        env = os.environ.copy()
        env["WINEDEBUG"] = "-all"
        proc = subprocess.run(
            [winepath, "-w", str(resolved)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()

    # Fallback standard Wine Z: drive mapping
    return "Z:" + str(resolved).replace("/", "\\")


def _select_audio_track(header: BinkHeader, opts: ConversionOptions) -> int | None:
    """Determine which audio track index to map, or None if audio should be omitted."""
    if opts.no_audio:
        return None

    # Prefer ffprobe stream count when available, otherwise fall back to header count.
    if header.audio_tracks:
        track_count = len(header.audio_tracks)
    else:
        track_count = header.audio_track_count

    if track_count <= 0:
        return None

    if opts.audio_track < 0 or opts.audio_track >= track_count:
        raise Bik2Mp4Error(
            f"{header.path.name}: requested --audio-track {opts.audio_track}, "
            f"but file only has {track_count} audio track(s) (0..{track_count - 1})."
        )
    return opts.audio_track


def build_bink1_ffmpeg_cmd(
    header: BinkHeader,
    dst: Path,
    opts: ConversionOptions,
) -> list[str]:
    """Build direct ffmpeg command for Bink 1 (BIK*) files."""
    audio_idx = _select_audio_track(header, opts)
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(header.path),
        "-map",
        "0:v:0",
    ]
    if audio_idx is not None:
        cmd += ["-map", f"0:a:{audio_idx}"]

    if opts.width:
        cmd += ["-vf", f"scale={opts.width}:-2"]

    cmd += [
        "-c:v",
        "libx264",
        "-preset",
        opts.preset,
        "-crf",
        str(opts.crf),
        "-pix_fmt",
        "yuv420p",
    ]
    if audio_idx is not None:
        cmd += ["-c:a", "aac", "-b:a", opts.audio_bitrate]
    else:
        cmd += ["-an"]

    cmd += ["-movflags", "+faststart", str(dst)]
    return cmd


def build_bink2_commands(
    header: BinkHeader,
    dst: Path,
    opts: ConversionOptions,
    helper_exe: Path,
    dll_path: Path,
) -> tuple[list[str], list[str]]:
    """Build `(dump_cmd, ffmpeg_cmd)` pipeline commands for Bink 2 (KB2*) files."""
    audio_idx = _select_audio_track(header, opts)

    win_dll = to_windows_path(dll_path)
    win_src = to_windows_path(header.path)
    if IS_WINDOWS:
        dump_cmd = [str(helper_exe), win_dll, win_src]
    else:
        wine = find_wine()
        if not wine:
            raise DependencyError(
                "Wine is required to run bink2dump.exe on Linux/macOS. "
                "Install it with `sudo apt install wine64` (Debian/Ubuntu) or `brew install --cask wine-stable`."
            )
        dump_cmd = [wine, str(helper_exe), win_dll, win_src]

    ffmpeg_cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgra",
        "-s",
        f"{header.width}x{header.height}",
        "-r",
        header.fps_str,
        "-i",
        "-",
    ]

    if audio_idx is not None:
        ffmpeg_cmd += ["-i", str(header.path), "-map", "0:v:0", "-map", f"1:a:{audio_idx}"]
    else:
        ffmpeg_cmd += ["-map", "0:v:0"]

    if opts.width:
        ffmpeg_cmd += ["-vf", f"scale={opts.width}:-2"]

    ffmpeg_cmd += [
        "-c:v",
        "libx264",
        "-preset",
        opts.preset,
        "-crf",
        str(opts.crf),
        "-pix_fmt",
        "yuv420p",
    ]

    if audio_idx is not None:
        ffmpeg_cmd += ["-c:a", "aac", "-b:a", opts.audio_bitrate, "-shortest"]
    else:
        ffmpeg_cmd += ["-an"]

    ffmpeg_cmd += ["-movflags", "+faststart", str(dst)]
    return dump_cmd, ffmpeg_cmd


def format_pipeline_shell(commands: tuple[list[str], ...]) -> str:
    """Format one or more pipeline commands as a readable shell invocation."""
    return " | ".join(shlex.join(cmd) for cmd in commands)


def convert_file(
    src: Path,
    dst: Path,
    opts: ConversionOptions,
    progress_cb: ProgressCallback | None = None,
) -> ConversionResult:
    """Convert a single Bink 1 or Bink 2 file into MP4."""
    src = Path(src).expanduser().resolve()
    dst = Path(dst).expanduser().resolve()

    if src == dst:
        raise Bik2Mp4Error(f"Output path would overwrite input file: {src}")

    if dst.exists() and not opts.force:
        raise Bik2Mp4Error(
            f"Output already exists: {dst} (pass --force / -f to overwrite)"
        )

    header = parse_bink_header(src, probe_audio=True)

    if not opts.dry_run and not shutil.which("ffmpeg"):
        raise DependencyError(
            "ffmpeg not found in PATH. Install it (e.g. `sudo apt install ffmpeg`)."
        )

    if not header.is_bink2:
        ffmpeg_cmd = build_bink1_ffmpeg_cmd(header, dst, opts)
        commands: tuple[list[str], ...] = (ffmpeg_cmd,)
        if opts.dry_run:
            return ConversionResult(
                source=src, destination=dst, header=header, commands=commands, dry_run=True
            )

        dst.parent.mkdir(parents=True, exist_ok=True)
        proc = subprocess.run(ffmpeg_cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            if dst.exists():
                dst.unlink(missing_ok=True)
            err = (proc.stderr or proc.stdout).strip()
            raise Bik2Mp4Error(f"ffmpeg failed for {src.name}: {err}")

        return ConversionResult(
            source=src,
            destination=dst,
            header=header,
            commands=commands,
            dry_run=False,
            output_bytes=dst.stat().st_size if dst.exists() else 0,
        )

    # Bink 2 pipeline
    if opts.dry_run:
        helper_exe = (
            Path(opts.helper_path).expanduser().resolve()
            if opts.helper_path
            else default_helper_path()
        )
        dll_path = find_bink2_dll(opts.dll_path, src, helper_exe) or Path("bink2w64.dll")
        dump_cmd, ffmpeg_cmd = build_bink2_commands(header, dst, opts, helper_exe, dll_path)
        return ConversionResult(
            source=src,
            destination=dst,
            header=header,
            commands=(dump_cmd, ffmpeg_cmd),
            dry_run=True,
        )

    helper_exe = resolve_helper(opts.helper_path, auto_build=True)
    dll_path = find_bink2_dll(opts.dll_path, src, helper_exe)
    if dll_path is None:
        raise DependencyError(
            "bink2w64.dll not found. Bink 2 is a proprietary codec; supply your own "
            "bink2w64.dll via:\n"
            "  - `--dll /path/to/bink2w64.dll`\n"
            "  - `BINK2_DLL=/path/to/bink2w64.dll`\n"
            f"  - copying it to `{data_dir() / 'bink2w64.dll'}` or the current directory."
        )

    dump_cmd, ffmpeg_cmd = build_bink2_commands(header, dst, opts, helper_exe, dll_path)
    commands = (dump_cmd, ffmpeg_cmd)

    dst.parent.mkdir(parents=True, exist_ok=True)

    env = os.environ.copy()
    if not IS_WINDOWS:
        env["WINEDEBUG"] = "-all"

    dumper: subprocess.Popen[bytes] | None = None
    encoder: subprocess.Popen[bytes] | None = None
    dump_errors: list[str] = []

    try:
        dumper = subprocess.Popen(
            dump_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        assert dumper.stdout is not None
        assert dumper.stderr is not None

        encoder = subprocess.Popen(
            ffmpeg_cmd,
            stdin=dumper.stdout,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        # Allow dumper to receive SIGPIPE if ffmpeg exits prematurely.
        dumper.stdout.close()

        for raw_line in dumper.stderr:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            if line.startswith("PROGRESS "):
                parts = line.split()
                if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                    if progress_cb is not None:
                        progress_cb(int(parts[1]), int(parts[2]))
            elif line.startswith("ERROR "):
                dump_errors.append(line[6:].strip())

        dumper_rc = dumper.wait()
        ffmpeg_stderr_bytes = encoder.stderr.read() if encoder.stderr else b""
        encoder_rc = encoder.wait()

        if dumper_rc != 0 or encoder_rc != 0:
            if dst.exists():
                dst.unlink(missing_ok=True)
            msgs: list[str] = []
            if dump_errors:
                msgs.append("bink2dump: " + "; ".join(dump_errors))
            elif dumper_rc != 0:
                msgs.append(f"bink2dump exited with code {dumper_rc}")
            ffmpeg_err = ffmpeg_stderr_bytes.decode("utf-8", errors="replace").strip()
            if ffmpeg_err:
                msgs.append(f"ffmpeg: {ffmpeg_err}")
            elif encoder_rc != 0:
                msgs.append(f"ffmpeg exited with code {encoder_rc}")
            raise Bik2Mp4Error(f"Conversion failed for {src.name}: " + " | ".join(msgs))

    except KeyboardInterrupt:
        for proc in (encoder, dumper):
            if proc is not None and proc.poll() is None:
                proc.terminate()
        for proc in (encoder, dumper):
            if proc is not None:
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if dst.exists():
            dst.unlink(missing_ok=True)
        raise

    if not dst.is_file() or dst.stat().st_size == 0:
        dst.unlink(missing_ok=True)
        raise Bik2Mp4Error(f"Conversion produced no output for {src.name}")

    return ConversionResult(
        source=src,
        destination=dst,
        header=header,
        commands=commands,
        dry_run=False,
        output_bytes=dst.stat().st_size,
    )


def check_environment(explicit_dll: Path | None = None) -> list[DoctorCheck]:
    """Inspect host dependencies and report readiness for Bink 1 and Bink 2."""
    checks: list[DoctorCheck] = []

    ffmpeg = shutil.which("ffmpeg")
    checks.append(
        DoctorCheck(
            name="ffmpeg",
            ok=ffmpeg is not None,
            detail=ffmpeg or "not found",
            required_for="Bink 1 & Bink 2",
            hint="sudo apt install ffmpeg  # or: brew install ffmpeg",
        )
    )

    ffprobe = shutil.which("ffprobe")
    checks.append(
        DoctorCheck(
            name="ffprobe",
            ok=ffprobe is not None,
            detail=ffprobe or "not found (optional, improves audio detection)",
            required_for="audio inspection",
            hint="Installed alongside ffmpeg",
        )
    )

    if not IS_WINDOWS:
        wine = find_wine()
        checks.append(
            DoctorCheck(
                name="wine",
                ok=wine is not None,
                detail=wine or "not found",
                required_for="Bink 2 (Linux/macOS)",
                hint="sudo apt install wine64  # or: brew install --cask wine-stable",
            )
        )

    compiler = find_mingw_compiler()
    checks.append(
        DoctorCheck(
            name="mingw-w64 gcc",
            ok=compiler is not None,
            detail=compiler or "not found",
            required_for="building bink2dump.exe",
            hint="sudo apt install mingw-w64  # or: brew install mingw-w64",
        )
    )

    helper = default_helper_path()
    helper_ok = helper.is_file()
    checks.append(
        DoctorCheck(
            name="bink2dump.exe",
            ok=helper_ok,
            detail=str(helper) if helper_ok else "not built yet (will auto-build on first run)",
            required_for="Bink 2 decoding",
            hint="Run `bik2mp4 --build` to compile now",
        )
    )

    dll_err = ""
    dll: Path | None = None
    try:
        dll = find_bink2_dll(explicit=explicit_dll)
    except DependencyError as exc:
        dll_err = str(exc)

    checks.append(
        DoctorCheck(
            name="bink2w64.dll",
            ok=dll is not None,
            detail=str(dll) if dll else (dll_err or "not found in search paths"),
            required_for="Bink 2 decoding",
            hint=f"Pass --dll <path>, set BINK2_DLL, or place it in {data_dir()}",
        )
    )

    return checks


def inspect_file(path: Path) -> BinkHeader:
    """Parse header and probe audio tracks for `--info` output."""
    return parse_bink_header(path, probe_audio=True)


__all__ = [
    "Bik2Mp4Error",
    "ConversionOptions",
    "ConversionResult",
    "DependencyError",
    "DoctorCheck",
    "VALID_PRESETS",
    "build_bink1_ffmpeg_cmd",
    "build_bink2_commands",
    "build_helper",
    "check_environment",
    "convert_file",
    "data_dir",
    "find_bink2_dll",
    "format_pipeline_shell",
    "inspect_file",
    "probe_audio_streams",
    "resolve_helper",
]
