#!/usr/bin/env python3
"""End-to-end test suite for ClipJoin."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

REPO_DIR = Path(__file__).resolve().parent.parent
CLIPJOIN = REPO_DIR / "clipjoin.py"
BLOSSOM_PROJECT = REPO_DIR / "project.json"
FONTS_DIR = REPO_DIR / "fonts"


def run_cmd(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)


def ffprobe_json(path: Path) -> dict:
    proc = run_cmd(
        [
            "ffprobe",
            "-v",
            "error",
            "-count_frames",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ]
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def make_blossom_assets(workdir: Path) -> None:
    """Create synthetic clip1.mp4 (10s, 16:9, red 0..5.5s then green 5.5..10s + loud clip audio),
    clip2.mp4 (4.1s, 9:16 portrait blue->cyan gradient changing over time), and voice.mp3 (with pauses)."""
    clip1 = workdir / "clip1.mp4"
    clip2 = workdir / "clip2.mp4"
    voice = workdir / "voice.mp3"

    # clip1: 10s, 1280x720 @ 30fps, first 5.5s dark red, last 4.5s dark green, WITH loud 1kHz audio to verify audio is ignored
    proc = run_cmd(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=#551111:s=1280x720:r=30:d=5.5",
            "-f",
            "lavfi",
            "-i",
            "color=c=#115511:s=1280x720:r=30:d=4.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=1000:sample_rate=44100:duration=10",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map",
            "[v]",
            "-map",
            "2:a",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(clip1),
        ]
    )
    assert proc.returncode == 0, proc.stderr

    # clip2: 4.1s, 720x1280 (portrait 9:16 to test scale+center-crop!), 25fps, dark navy with moving white bar
    # The moving bar moves horizontally in the center until t=4.03s, then freezes on hold!
    proc = run_cmd(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=#112255:s=720x1280:r=25:d=4.1",
            "-vf",
            "drawbox=x='min(680, t*150)':y=600:w=40:h=80:color=yellow:t=fill",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(clip2),
        ]
    )
    assert proc.returncode == 0, proc.stderr

    # voice.mp3: speech bursts separated by known silences (>0.2s)
    # 0.0-1.2s tone, 1.2-1.8s silence (0.6s), 1.8-3.0s tone, 3.0-3.5s silence (0.5s), 3.5-8.0s tone
    proc = run_cmd(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=300:sample_rate=44100:duration=1.2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono:d=0.6",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=350:sample_rate=44100:duration=1.2",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono:d=0.5",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=400:sample_rate=44100:duration=4.5",
            "-filter_complex",
            "[0:a][1:a][2:a][3:a][4:a]concat=n=5:v=0:a=1,volume=-2dB[a]",
            "-map",
            "[a]",
            "-c:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(voice),
        ]
    )
    assert proc.returncode == 0, proc.stderr


class TestClipJoin(unittest.TestCase):
    def test_blossom_full_render_and_preview(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cj_test_") as td:
            work = Path(td)
            make_blossom_assets(work)
            proj = work / "project.json"
            shutil.copy(BLOSSOM_PROJECT, proj)
            shutil.copytree(FONTS_DIR, work / "fonts")

            # 1. Full 1080p render
            proc = run_cmd([sys.executable, str(CLIPJOIN), str(proj)], cwd=work)
            self.assertEqual(proc.returncode, 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}")

            out_mp4 = work / "blossom_ad_15s.mp4"
            self.assertTrue(out_mp4.is_file())

            # Verify faststart (moov atom before mdat atom)
            raw_head = out_mp4.read_bytes()[:65536]
            moov_idx = raw_head.find(b"moov")
            mdat_idx = raw_head.find(b"mdat")
            self.assertNotEqual(moov_idx, -1, "moov atom not found near start (+faststart)")
            if mdat_idx != -1:
                self.assertLess(moov_idx, mdat_idx, "moov should precede mdat (+faststart)")

            info = ffprobe_json(out_mp4)
            v_streams = [s for s in info["streams"] if s["codec_type"] == "video"]
            a_streams = [s for s in info["streams"] if s["codec_type"] == "audio"]
            self.assertEqual(len(v_streams), 1)
            self.assertEqual(len(a_streams), 1)

            v = v_streams[0]
            a = a_streams[0]
            self.assertEqual(v["codec_name"], "h264")
            self.assertEqual(v["width"], 1920)
            self.assertEqual(v["height"], 1080)
            self.assertEqual(v["pix_fmt"], "yuv420p")
            self.assertEqual(v["r_frame_rate"], "24/1")
            self.assertEqual(int(v["nb_read_frames"]), 360)
            self.assertAlmostEqual(float(info["format"]["duration"]), 15.0, places=2)

            self.assertEqual(a["codec_name"], "aac")
            self.assertEqual(int(a["sample_rate"]), 48000)
            self.assertAlmostEqual(float(a["duration"]), 15.0, places=1)

            # Verify loudnorm targets (<= -1.5 dBTP, ~ -14 LUFS) and 0.25s initial silence
            ln = run_cmd(
                [
                    "ffmpeg",
                    "-i",
                    str(out_mp4),
                    "-af",
                    "loudnorm=I=-14:TP=-1.5:print_format=json",
                    "-f",
                    "null",
                    "-",
                ]
            )
            m = re.search(r"\{[^{}]*input_i[^{}]*\}", ln.stderr, re.S)
            self.assertIsNotNone(m, ln.stderr)
            stats = json.loads(m.group(0))
            self.assertLessEqual(float(stats["input_tp"]), -1.0)
            self.assertAlmostEqual(float(stats["input_i"]), -14.0, delta=1.5)

            # Verify first 0.20s of audio is silent (0.25s delay + ignored clip audio)
            vol = run_cmd(
                [
                    "ffmpeg",
                    "-i",
                    str(out_mp4),
                    "-af",
                    "atrim=0:0.20,volumedetect",
                    "-f",
                    "null",
                    "-",
                ]
            )
            self.assertIn("max_volume: -91.0 dB", vol.stderr)

            # Verify cuts and text timing frame by frame
            frames_dir = work / "frames"
            frames_dir.mkdir()
            # Extract key frames directly using select/ss for speed
            def extract_frame(frame_idx: int) -> Image.Image:
                p = frames_dir / f"f_{frame_idx}.png"
                r = run_cmd(
                    [
                        "ffmpeg",
                        "-y",
                        "-i",
                        str(out_mp4),
                        "-vf",
                        f"select=eq(n\\,{frame_idx})",
                        "-vframes",
                        "1",
                        str(p),
                    ]
                )
                self.assertEqual(r.returncode, 0, r.stderr)
                return Image.open(p).convert("RGB")

            # Cut 1 at 5.35s: frame 128 (5.333s) = red seg1, frame 129 (5.375s) = green seg2
            f128 = extract_frame(128)
            f129 = extract_frame(129)
            r128, g128, b128 = f128.getpixel((100, 100))
            r129, g129, b129 = f129.getpixel((100, 100))
            self.assertGreater(r128, g128 + 30, f"Expected red before 5.35s cut, got {(r128,g128,b128)}")
            self.assertGreater(g129, r129 + 30, f"Expected green after 5.35s cut, got {(r129,g129,b129)}")

            # Cut 2 at 7.35s: frame 176 (7.333s) = green seg2, frame 177 (7.375s) = blue seg3
            f176 = extract_frame(176)
            f177 = extract_frame(177)
            r176, g176, b176 = f176.getpixel((100, 100))
            r177, g177, b177 = f177.getpixel((100, 100))
            self.assertGreater(g176, b176 + 30, f"Expected green before 7.35s cut, got {(r176,g176,b176)}")
            self.assertGreater(b177, g177 + 20, f"Expected blue after 7.35s cut, got {(r177,g177,b177)}")

            # Text 1 ("Planning a family?" at 960, 950, 0.25..1.45):
            # Check max brightness in caption box around (960, 950)
            def box_max_luma(img: Image.Image, box: tuple[int, int, int, int]) -> int:
                crop = img.crop(box).convert("L")
                return max(crop.tobytes())

            cap_box = (650, 910, 1270, 995)
            luma_before = box_max_luma(extract_frame(5), cap_box)   # t=0.208s
            luma_fade = box_max_luma(extract_frame(8), cap_box)     # t=0.333s (mid fade)
            luma_full = box_max_luma(extract_frame(20), cap_box)    # t=0.833s (full white)
            luma_end_in = box_max_luma(extract_frame(34), cap_box)  # t=1.417s (still visible)
            luma_after = box_max_luma(extract_frame(35), cap_box)   # t=1.458s (hard gone)

            self.assertLess(luma_before, 80)
            self.assertGreater(luma_fade, luma_before + 30)
            self.assertLess(luma_fade, luma_full - 40)
            self.assertGreater(luma_full, 220)
            self.assertGreater(luma_end_in, 220)
            self.assertLess(luma_after, 80)

            # Hold check: frame 280 (11.67s) and frame 350 (14.58s) should be identical in upper-left moving box area
            f280 = extract_frame(280).crop((0, 0, 900, 1080)).tobytes()
            f350 = extract_frame(350).crop((0, 0, 900, 1080)).tobytes()
            # Compare mean absolute pixel diff (H.264 compression noise < 2)
            mean_diff = sum(abs(a - b) for a, b in zip(f280, f350)) / len(f280)
            self.assertLess(mean_diff, 2.0, "Hold region should be frozen")

            # 2. Preview render (640x360)
            preview_out = work / "blossom_preview.mp4"
            proc_prev = run_cmd(
                [sys.executable, str(CLIPJOIN), str(proj), "--preview", "-o", str(preview_out)],
                cwd=work,
            )
            self.assertEqual(proc_prev.returncode, 0, proc_prev.stderr)
            pinfo = ffprobe_json(preview_out)
            pv = [s for s in pinfo["streams"] if s["codec_type"] == "video"][0]
            self.assertEqual(pv["width"], 640)
            self.assertEqual(pv["height"], 360)
            self.assertEqual(int(pv["nb_read_frames"]), 360)
            self.assertAlmostEqual(float(pinfo["format"]["duration"]), 15.0, places=2)

            # Verify scaled text appears at scaled coordinates (960/3=320, 950/3=317) on frame 20
            p20 = work / "p20.png"
            run_cmd(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(preview_out),
                    "-vf",
                    "select=eq(n\\,20)",
                    "-vframes",
                    "1",
                    str(p20),
                ]
            )
            prev_luma = box_max_luma(Image.open(p20).convert("RGB"), (215, 300, 425, 335))
            self.assertGreater(prev_luma, 200, "Scaled preview caption not visible at 1/3 coords")

    def test_pauses_detection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cj_pauses_") as td:
            work = Path(td)
            make_blossom_assets(work)
            proc = run_cmd([sys.executable, str(CLIPJOIN), "--pauses", str(work / "voice.mp3")])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            # Should detect the 2 silences around 1.2..1.8s and 3.0..3.5s
            lines = [ln for ln in proc.stdout.splitlines() if re.match(r"^\s+\d+\.", ln)]
            self.assertEqual(len(lines), 2, proc.stdout)
            self.assertIn("1.2", lines[0])
            self.assertIn("3.0", lines[1])

    def test_spaces_in_filenames(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cj_spaces_") as td:
            work = Path(td)
            make_blossom_assets(work)
            clip_sp = work / "my clip 1.mp4"
            voice_sp = work / "my voice over.mp3"
            out_sp = work / "final output video.mp4"
            (work / "clip1.mp4").rename(clip_sp)
            (work / "voice.mp3").rename(voice_sp)
            shutil.copytree(FONTS_DIR, work / "fonts")

            proj = work / "my project.json"
            proj.write_text(
                json.dumps(
                    {
                        "output": "final output video.mp4",
                        "voice": "my voice over.mp3",
                        "segments": [{"file": "my clip 1.mp4", "start": 0, "end": 2.0}],
                        "texts": [["Hello World", 960, 540, 64, 0.2, 1.8]],
                    }
                ),
                encoding="utf-8",
            )
            proc = run_cmd([sys.executable, str(CLIPJOIN), str(proj), "--preview"])
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertTrue(out_sp.is_file())
            info = ffprobe_json(out_sp)
            self.assertAlmostEqual(float(info["format"]["duration"]), 2.0, places=2)

    def test_validation_errors_leave_no_half_written_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cj_errs_") as td:
            work = Path(td)
            make_blossom_assets(work)
            shutil.copytree(FONTS_DIR, work / "fonts")

            # 1. Missing video clip
            p1 = work / "missing_clip.json"
            p1.write_text(
                json.dumps(
                    {
                        "output": "out1.mp4",
                        "voice": "voice.mp3",
                        "segments": [{"file": "nope.mp4", "start": 0, "end": 1}],
                        "texts": [],
                    }
                )
            )
            r1 = run_cmd([sys.executable, str(CLIPJOIN), str(p1)])
            self.assertNotEqual(r1.returncode, 0)
            self.assertIn("not found", r1.stderr.lower())
            self.assertFalse((work / "out1.mp4").exists())

            # 2. Time outside clip duration (clip1 is 10s, end=12s)
            p2 = work / "bad_time.json"
            p2.write_text(
                json.dumps(
                    {
                        "output": "out2.mp4",
                        "voice": "voice.mp3",
                        "segments": [{"file": "clip1.mp4", "start": 0, "end": 12}],
                        "texts": [],
                    }
                )
            )
            r2 = run_cmd([sys.executable, str(CLIPJOIN), str(p2)])
            self.assertNotEqual(r2.returncode, 0)
            self.assertIn("outside clip duration", r2.stderr.lower())
            self.assertFalse((work / "out2.mp4").exists())

            # 3. Missing voice file
            p3 = work / "missing_voice.json"
            p3.write_text(
                json.dumps(
                    {
                        "output": "out3.mp4",
                        "voice": "missing.mp3",
                        "segments": [{"file": "clip1.mp4", "start": 0, "end": 2}],
                        "texts": [],
                    }
                )
            )
            r3 = run_cmd([sys.executable, str(CLIPJOIN), str(p3)])
            self.assertNotEqual(r3.returncode, 0)
            self.assertIn("voiceover file not found", r3.stderr.lower())
            self.assertFalse((work / "out3.mp4").exists())

            # 4. Missing font (run a copy of clipjoin.py in a folder with no fonts/)
            no_font_dir = work / "nofont"
            no_font_dir.mkdir()
            shutil.copy(CLIPJOIN, no_font_dir / "clipjoin.py")
            shutil.copy(work / "clip1.mp4", no_font_dir / "clip1.mp4")
            p4 = no_font_dir / "project.json"
            p4.write_text(
                json.dumps(
                    {
                        "output": "out4.mp4",
                        "segments": [{"file": "clip1.mp4", "start": 0, "end": 2}],
                        "texts": [["Test", 960, 540, 62, 0.2, 1.5]],
                    }
                )
            )
            r4 = run_cmd([sys.executable, str(no_font_dir / "clipjoin.py"), str(p4)], cwd=no_font_dir)
            self.assertNotEqual(r4.returncode, 0)
            self.assertIn("poppins", r4.stderr.lower())
            self.assertFalse((no_font_dir / "out4.mp4").exists())

            # 5. Missing audio for --pauses
            r5 = run_cmd([sys.executable, str(CLIPJOIN), "--pauses", str(work / "missing.mp3")])
            self.assertNotEqual(r5.returncode, 0)
            self.assertIn("not found", r5.stderr.lower())

            # Ensure no leftover .tmp.mp4 files anywhere
            self.assertEqual(list(work.rglob("*.tmp.mp4")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
