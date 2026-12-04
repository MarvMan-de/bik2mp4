# bik2mp4

A lightweight, zero-dependency Python CLI tool to convert **Bink 2** (`.bk2` / `.bik` with `KB2*` header) and **Bink 1** (`.bik` with `BIK*` header) video files into standard **H.264 / AAC MP4** — directly from the terminal, without huge temporary files.

---

## Why this tool exists

`ffmpeg` natively decodes **Bink 1** (`BIK*`) video and **Bink Audio** (`binkaudio_dct` / `binkaudio_rdft`), but **does not implement Bink 2 (`KB2*`) video decoding**:

```text
[bink @ ...] Bink 2 video is not implemented
Stream #0:0: Video: none (KB2j / 0x6A32424B), 1920x1080, 30 fps
Stream #0:1: Audio: binkaudio_dct, 48000 Hz, stereo
```

Even many `.bik` files from modern games are actually **Bink 2** containers (`KB2*` magic bytes) under the hood.

`bik2mp4` inspects the binary container header automatically:

- **Bink 1 (`BIK*`)** → encodes directly with `ffmpeg` (fast, no DLL or Wine needed).
- **Bink 2 (`KB2*`)** → decodes video frames through a tiny Win64 C helper (`bink2dump.exe`) wrapping a user-supplied `bink2w64.dll` (natively on Windows, or via `wine` on Linux/macOS), streams raw 32-bit BGRA frames over an OS pipe directly into `ffmpeg`, and muxes the original audio track straight from the `.bik`/`.bk2` file.

```text
  input.bk2 (KB2*)
     ├──► [bink2dump.exe + bink2w64.dll] ── raw BGRA pipe ──► [ffmpeg: libx264] ─┐
     └──► (original audio track) ───────────────────────────► [ffmpeg: aac]     ─┴──► output.mp4
```

No unpacked frame sequences or multi-gigabyte temporary AVI files are written to disk.

---

## Features

- **Automatic Bink 1 / Bink 2 detection** by binary header (`BIK*` vs `KB2*`), independent of file extension.
- **Zero Python dependencies** — uses only the Python 3.10+ standard library.
- **Auto-compiles `bink2dump.exe`** on first run via MinGW-w64 (`x86_64-w64-mingw32-gcc` on Linux/macOS, `gcc` on Windows).
- **Zero-temp-file streaming** via OS pipe directly from decoder to `ffmpeg`.
- **Correct color channel mapping** using `BINKSURFACE32` (flag `3`, BGRA) so there is no red/blue channel swap.
- **Batch & recursive directory conversion** (`-r`), preserving folder hierarchy when writing to an output directory.
- **Built-in diagnostics** (`--doctor`), **header/audio inspection** (`--info`), **dry-run preview** (`--dry-run`), and **live progress bar with FPS & ETA**.

---

## Requirements

| Dependency | Needed for | Notes |
| --- | --- | --- |
| **Python 3.10+** | CLI | Standard library only |
| **ffmpeg** (& `ffprobe`) | Bink 1 & Bink 2 | Encodes H.264/AAC MP4 and decodes Bink Audio |
| **MinGW-w64** (`x86_64-w64-mingw32-gcc`) | Bink 2 | Compiles `bik2mp4/native/bink2dump.c` once into `~/.cache/bik2mp4/bink2dump.exe` |
| **Wine** (`wine` / `wine64`) | Bink 2 on Linux/macOS | Not needed on Windows |
| **`bink2w64.dll`** *(user-supplied)* | Bink 2 | Proprietary RAD Game Tools runtime DLL (not bundled — see below) |

### System packages

**Ubuntu / Debian:**
```bash
sudo apt update
sudo apt install -y ffmpeg wine64 mingw-w64
```

**Arch Linux:**
```bash
sudo pacman -S ffmpeg wine mingw-w64-gcc
```

**macOS (Homebrew):**
```bash
brew install ffmpeg mingw-w64
brew install --cask wine-stable
```

**Windows:**
- Install [FFmpeg](https://ffmpeg.org/download.html) (on `PATH`).
- Install MinGW-w64 (e.g. via [MSYS2](https://www.msys2.org/) or `winget install BrechtSanders.WinLibs.POSIX.UCRT`) so `gcc` is on `PATH`.
- Wine is **not** required — `bink2dump.exe` runs natively.

---

## Installation

Clone the repository and install the `bik2mp4` CLI command:

```bash
git clone https://github.com/MarvMan-de/bik2mp4.git
cd bik2mp4
pip install .
```

Or with `pipx` / `uv`:
```bash
pipx install .
# or:
uv tool install .
```

You can also run it without installing:
```bash
python3 -m bik2mp4 --help
```

### Supplying `bink2w64.dll` (for Bink 2 files)

> **Note:** `bink2w64.dll` is proprietary software owned by RAD Game Tools / Epic Games Tools and is **not** included in this repository. Use a `bink2w64.dll` from the official RAD Video Tools or from a game/application you legally own.

`bik2mp4` searches for `bink2w64.dll` automatically in this order:
1. `--dll /path/to/bink2w64.dll` (CLI flag)
2. `BINK2_DLL` environment variable
3. `./bink2w64.dll` (current working directory)
4. `<input_dir>/bink2w64.dll` (next to the input video)
5. `~/.local/share/bik2mp4/bink2w64.dll` (Linux/macOS) or `%LOCALAPPDATA%\bik2mp4\bink2w64.dll` (Windows)

Placing your `bink2w64.dll` in `~/.local/share/bik2mp4/` lets you run `bik2mp4` from any folder without passing `--dll` every time.

---

## Quick Start

### 1. Check your setup

```bash
bik2mp4 --doctor
```

Example output:
```text
bik2mp4 1.0.0 - environment check

  [OK]   ffmpeg          /usr/bin/ffmpeg  (Bink 1 & Bink 2)
  [OK]   ffprobe         /usr/bin/ffprobe  (audio inspection)
  [OK]   wine            /usr/bin/wine  (Bink 2 (Linux/macOS))
  [OK]   mingw-w64 gcc   /usr/bin/x86_64-w64-mingw32-gcc  (building bink2dump.exe)
  [OK]   bink2dump.exe   /home/user/.cache/bik2mp4/bink2dump.exe  (Bink 2 decoding)
  [OK]   bink2w64.dll    /home/user/.local/share/bik2mp4/bink2w64.dll  (Bink 2 decoding)

Ready for Bink 1 and Bink 2 conversion.
```

### 2. Inspect a file without converting

```bash
bik2mp4 --info cutscene.bk2
```

```text
File:       /path/to/cutscene.bk2
Format:     Bink 2 (rev 'j', KB2j)
Resolution: 1920x1080
Framerate:  60.000 fps (60)
Frames:     3600
Duration:   1:00.00
Size:       142.3 MB
Audio #0:   binkaudio_dct, 48000 Hz, stereo
Pipeline:   bink2dump.exe + bink2w64.dll -> ffmpeg
```

### 3. Convert a single file

```bash
# Writes intro.mp4 next to intro.bk2
bik2mp4 intro.bk2 --dll /path/to/bink2w64.dll

# Specify output file and higher quality (lower CRF = higher quality)
bik2mp4 intro.bik -o intro_hq.mp4 --crf 18 --preset slow
```

### 4. Batch-convert a folder recursively

```bash
bik2mp4 ./game_movies/ -r -o ./converted_mp4/
```

### 5. Preview commands without running (`--dry-run`)

```bash
bik2mp4 intro.bk2 --dry-run
```

---

## CLI Reference

| Option | Default | Description |
| --- | --- | --- |
| `inputs` | *(required)* | One or more `.bik`/`.bk2` files or directories |
| `-o`, `--output PATH` | Beside input | Output `.mp4` path (single file) or output directory (batch) |
| `-r`, `--recursive` | `false` | Recursively scan input directories for `.bik` and `.bk2` files |
| `--dll PATH` | Auto-detected | Path to `bink2w64.dll` (file or containing directory) |
| `--helper PATH` | Auto-built | Path to a prebuilt `bink2dump.exe` |
| `--crf N` | `20` | H.264 Constant Rate Factor (`0`–`51`, lower = better quality / larger file) |
| `--preset NAME` | `medium` | x264 preset (`ultrafast` … `veryslow`) |
| `--audio-bitrate RATE` | `192k` | AAC audio bitrate (e.g. `128k`, `192k`, `320k`) |
| `--audio-track N` | `0` | Zero-based audio track index (useful for multi-language game videos) |
| `--no-audio` | `false` | Encode video only (strip audio) |
| `--width PX` | Original | Resize output width in pixels while preserving aspect ratio |
| `-f`, `--force` | `false` | Overwrite existing `.mp4` output files |
| `--info` | `false` | Print Bink header & audio track details without converting |
| `--dry-run` | `false` | Print the exact shell pipeline without executing |
| `--doctor` | `false` | Verify all system tools and `bink2w64.dll` |
| `--build` | `false` | Compile `bink2dump.exe` from `bik2mp4/native/bink2dump.c` and exit |
| `-q`, `--quiet` | `false` | Suppress progress bar and status messages |
| `-V`, `--version` | — | Show version and exit |

---

## How `bink2dump.c` works

The helper in [`bik2mp4/native/bink2dump.c`](bik2mp4/native/bink2dump.c) is ~160 lines of plain C with no external headers beyond `<windows.h>`. It dynamically resolves the standard Bink 2 C exports from `bink2w64.dll` via `LoadLibraryA` / `GetProcAddress`:

- `BinkOpen`, `BinkGetSummary`, `BinkDoFrame`, `BinkCopyToBuffer`, `BinkNextFrame`, `BinkClose`

For each frame, it calls `BinkCopyToBuffer(..., BINKSURFACE32)` (flag `3`), which writes tightly packed 32-bit BGRA pixels directly to binary `stdout`, matching `ffmpeg -f rawvideo -pix_fmt bgra`. Using `BINKSURFACE32` (`3`) avoids the red/blue color swap produced by `BINKSURFACE32R` (`12`).

---

## Development & Tests

```bash
make build   # Cross-compile build/bink2dump.exe
make test    # Run unit & build tests
make clean   # Remove build artifacts
```

---

## License & Disclaimer

This project is licensed under the [MIT License](LICENSE).

Bink and Bink 2 are trademarks of RAD Game Tools, Inc. / Epic Games Tools. This repository contains **no** proprietary RAD Game Tools binaries, DLLs, or copyrighted media. Users are responsible for supplying their own lawfully obtained `bink2w64.dll` and complying with the licenses of any media files they convert.
