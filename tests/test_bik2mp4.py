"""Unit and build tests for bik2mp4 (uses synthetic headers only)."""

from __future__ import annotations

import io
import shutil
import struct
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from bik2mp4.cli import _collect_inputs, _resolve_output_path, main
from bik2mp4.decoder import (
    Bik2Mp4Error,
    ConversionOptions,
    build_bink1_ffmpeg_cmd,
    build_bink2_commands,
    build_helper,
    convert_file,
    find_bink2_dll,
    find_mingw_compiler,
)
from bik2mp4.header import BinkHeaderError, parse_bink_header


def make_synthetic_bink(
    path: Path,
    magic: bytes = b"KB2j",
    width: int = 1920,
    height: int = 1080,
    frames: int = 120,
    fps_num: int = 60,
    fps_den: int = 1,
    audio_tracks: int = 1,
) -> Path:
    """Create a minimal 44-byte synthetic Bink 1 or Bink 2 header file."""
    header = magic + struct.pack(
        "<10I",
        36,  # file_size_field (44 - 8)
        frames,
        4096,  # largest_frame_size
        frames,
        width,
        height,
        fps_num,
        fps_den,
        0,  # video_flags
        audio_tracks,
    )
    path.write_bytes(header)
    return path


class TestBinkHeaderParser(unittest.TestCase):
    def test_parse_bink2_header(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = make_synthetic_bink(
                Path(td) / "clip.bk2",
                magic=b"KB2j",
                width=1920,
                height=1080,
                frames=300,
                fps_num=30,
                fps_den=1,
                audio_tracks=2,
            )
            hdr = parse_bink_header(f)
            self.assertTrue(hdr.is_bink2)
            self.assertEqual(hdr.version, 2)
            self.assertEqual(hdr.revision, "j")
            self.assertEqual(hdr.magic, "KB2j")
            self.assertEqual((hdr.width, hdr.height), (1920, 1080))
            self.assertEqual(hdr.frame_count, 300)
            self.assertEqual(hdr.fps_str, "30")
            self.assertAlmostEqual(hdr.duration_seconds or 0.0, 10.0)
            self.assertEqual(hdr.audio_track_count, 2)

    def test_parse_bink1_fractional_fps(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            f = make_synthetic_bink(
                Path(td) / "old.bik",
                magic=b"BIKi",
                width=1280,
                height=720,
                frames=240,
                fps_num=24000,
                fps_den=1001,
                audio_tracks=0,
            )
            hdr = parse_bink_header(f)
            self.assertFalse(hdr.is_bink2)
            self.assertEqual(hdr.version, 1)
            self.assertEqual(hdr.revision, "i")
            self.assertEqual(hdr.fps_str, "24000/1001")
            self.assertAlmostEqual(hdr.fps, 24000 / 1001, places=4)

    def test_rejects_non_bink_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "not_bink.bik"
            bad.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40)
            with self.assertRaises(BinkHeaderError):
                parse_bink_header(bad)

    def test_rejects_truncated_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            short = Path(td) / "short.bk2"
            short.write_bytes(b"KB2j1234")
            with self.assertRaises(BinkHeaderError):
                parse_bink_header(short)


class TestCommandBuilders(unittest.TestCase):
    def test_bink1_command_with_audio_and_resize(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = make_synthetic_bink(Path(td) / "a.bik", magic=b"BIKi", audio_tracks=1)
            hdr = parse_bink_header(src)
            dst = Path(td) / "a.mp4"
            opts = ConversionOptions(crf=18, preset="slow", audio_bitrate="256k", width=1280)
            cmd = build_bink1_ffmpeg_cmd(hdr, dst, opts)
            self.assertEqual(cmd[0], "ffmpeg")
            self.assertIn("-crf", cmd)
            self.assertEqual(cmd[cmd.index("-crf") + 1], "18")
            self.assertEqual(cmd[cmd.index("-preset") + 1], "slow")
            self.assertEqual(cmd[cmd.index("-b:a") + 1], "256k")
            self.assertIn("scale=1280:-2", cmd)
            self.assertIn("0:a:0", cmd)

    def test_bink2_commands_no_audio(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = make_synthetic_bink(
                Path(td) / "b.bk2",
                magic=b"KB2j",
                width=1920,
                height=1080,
                fps_num=60,
                fps_den=1,
                audio_tracks=1,
            )
            hdr = parse_bink_header(src)
            dst = Path(td) / "b.mp4"
            helper = Path(td) / "bink2dump.exe"
            dll = Path(td) / "bink2w64.dll"
            helper.write_bytes(b"")
            dll.write_bytes(b"")

            opts = ConversionOptions(no_audio=True)
            dump_cmd, ff_cmd = build_bink2_commands(hdr, dst, opts, helper, dll)
            self.assertTrue(any("bink2dump.exe" in arg for arg in dump_cmd))
            self.assertIn("bgra", ff_cmd)
            self.assertIn("1920x1080", ff_cmd)
            self.assertIn("60", ff_cmd)
            self.assertIn("-an", ff_cmd)
            self.assertNotIn("-shortest", ff_cmd)

    def test_invalid_audio_track_raises(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = make_synthetic_bink(Path(td) / "c.bik", magic=b"BIKi", audio_tracks=1)
            hdr = parse_bink_header(src)
            with self.assertRaises(Bik2Mp4Error):
                build_bink1_ffmpeg_cmd(hdr, Path(td) / "c.mp4", ConversionOptions(audio_track=2))


class TestCliAndHelpers(unittest.TestCase):
    def test_dll_discovery_next_to_input(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = make_synthetic_bink(Path(td) / "v.bk2")
            dll = Path(td) / "bink2w64.dll"
            dll.write_bytes(b"MZ")
            found = find_bink2_dll(explicit=None, input_path=src)
            self.assertEqual(found, dll.resolve())

    def test_dry_run_and_info_cli(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = make_synthetic_bink(Path(td) / "sample.bk2")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["--info", str(src)])
            self.assertEqual(rc, 0)
            self.assertIn("Bink 2 (rev 'j', KB2j)", buf.getvalue())
            self.assertIn("1920x1080", buf.getvalue())

            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = main([str(src), "--dry-run"])
            self.assertEqual(rc2, 0)
            self.assertIn("pipeline:", buf2.getvalue())
            self.assertIn("libx264", buf2.getvalue())

    def test_refuses_overwrite_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = make_synthetic_bink(Path(td) / "clip.bik", magic=b"BIKi")
            dst = Path(td) / "clip.mp4"
            dst.write_bytes(b"existing")
            with self.assertRaises(Bik2Mp4Error):
                convert_file(src, dst, ConversionOptions(force=False, dry_run=True))

    def test_recursive_collection_and_output_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "in"
            sub = root / "act1"
            sub.mkdir(parents=True)
            f1 = make_synthetic_bink(root / "logo.bik")
            f2 = make_synthetic_bink(sub / "intro.bk2")
            (sub / "readme.txt").write_text("ignore")

            collected = _collect_inputs([root], recursive=True)
            self.assertEqual([p for p, _ in collected], [f2.resolve(), f1.resolve()])

            out_dir = Path(td) / "out"
            mapped = _resolve_output_path(f2.resolve(), Path("act1/intro.bk2"), out_dir, False)
            self.assertEqual(mapped, out_dir / "act1" / "intro.mp4")

    @unittest.skipUnless(find_mingw_compiler() is not None, "MinGW-w64 compiler not installed")
    def test_compile_bink2dump_c(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            exe = build_helper(output_path=Path(td) / "bink2dump.exe", force=True)
            self.assertTrue(exe.is_file())
            self.assertGreater(exe.stat().st_size, 1024)
            # PE header starts with "MZ"
            self.assertEqual(exe.read_bytes()[:2], b"MZ")

    @unittest.skipUnless(shutil.which("ffmpeg") is not None, "ffmpeg not installed")
    def test_doctor_runs(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            main(["--doctor"])
        self.assertIn("ffmpeg", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
