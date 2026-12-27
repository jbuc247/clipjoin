#!/usr/bin/env python3
"""ClipJoin: Command-line tool to trim and join video clips with timed text and voiceover."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# Default Blossom ad / V1 settings
DEFAULT_WIDTH = 1920
DEFAULT_HEIGHT = 1080
PREVIEW_WIDTH = 640
PREVIEW_HEIGHT = 360
FPS = 24

VOICE_DELAY_MS = 250
LOUDNORM_I = -14.0
LOUDNORM_TP = -1.5
LOUDNORM_LRA = 11.0
AUDIO_SAMPLE_RATE = 48000
AUDIO_BITRATE = "192k"
VIDEO_CRF = "18"

TEXT_COLOR = (255, 255, 255, 255)
SHADOW_COLOR = (0, 0, 0, 190)
SHADOW_OFFSET_Y = 3.0
SHADOW_BLUR_RADIUS = 8.0
TEXT_FADE_DURATION = 0.2

SILENCE_NOISE_DB = "-35dB"
SILENCE_MIN_DURATION = 0.2
TIME_EPSILON = 1e-3


class ClipJoinError(Exception):
    """Raised for validation, missing input, or rendering errors."""


def check_tool(name: str) -> str:
    """Verify an external executable (ffmpeg/ffprobe) is available on PATH."""
    path = shutil.which(name)
    if not path:
        raise ClipJoinError(
            f"Required tool '{name}' was not found on PATH. "
            "Install FFmpeg (PC: add ffmpeg to PATH; Termux: pkg install ffmpeg)."
        )
    return path


def probe_media(path: Path) -> dict[str, Any]:
    """Inspect a media file with ffprobe and return parsed JSON metadata."""
    ffprobe = check_tool("ffprobe")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit code {proc.returncode}"
        raise ClipJoinError(f"Could not read media file '{path}': {detail}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ClipJoinError(f"Could not parse ffprobe output for '{path}': {exc}") from exc


def get_stream_duration(probe: dict[str, Any], codec_type: str, path: Path) -> float:
    """Return the duration in seconds for the first stream of codec_type, or format duration."""
    streams = [s for s in probe.get("streams", []) if s.get("codec_type") == codec_type]
    if not streams:
        raise ClipJoinError(f"File '{path}' does not contain a {codec_type} stream.")

    candidates: list[float] = []
    for raw in (streams[0].get("duration"), probe.get("format", {}).get("duration")):
        if raw is not None:
            try:
                val = float(raw)
                if val > 0:
                    candidates.append(val)
            except (TypeError, ValueError):
                pass

    if not candidates:
        raise ClipJoinError(f"Could not determine duration of '{path}'.")
    return max(candidates)


def find_poppins_bold(project_dir: Path) -> Path:
    """Locate Poppins Bold font inside a 'fonts' folder."""
    search_dirs: list[Path] = []
    for candidate in (
        project_dir / "fonts",
        Path.cwd() / "fonts",
        Path(__file__).resolve().parent / "fonts",
    ):
        resolved = candidate.resolve()
        if resolved not in search_dirs:
            search_dirs.append(resolved)

    preferred_names = ("Poppins-Bold.ttf", "PoppinsBold.ttf", "Poppins-Bold.otf")
    for folder in search_dirs:
        if not folder.is_dir():
            continue
        for name in preferred_names:
            p = folder / name
            if p.is_file():
                return p
        for entry in sorted(folder.iterdir()):
            if not entry.is_file():
                continue
            low = entry.name.lower()
            if "poppins" in low and "bold" in low and low.endswith((".ttf", ".otf")):
                return entry

    searched = ", ".join(str(d) for d in search_dirs)
    raise ClipJoinError(
        "Font 'Poppins Bold' (Poppins-Bold.ttf) was not found in a 'fonts' folder. "
        f"Searched: {searched}"
    )


def resolve_path(raw_path: str, base_dir: Path) -> Path:
    """Resolve a path relative to the project.json directory if not absolute."""
    p = Path(raw_path)
    if not p.is_absolute():
        p = base_dir / p
    return p


def parse_number(value: Any, label: str) -> float:
    """Validate and convert a JSON numeric field to float."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ClipJoinError(f"{label} must be a number, got {value!r}.")
    return float(value)


def load_and_validate_project(
    project_path: Path, output_override: Path | None = None
) -> dict[str, Any]:
    """Load project.json, verify all files, font, and timestamps, and return normalized config."""
    if not project_path.is_file():
        raise ClipJoinError(f"Project file not found: '{project_path}'")

    try:
        raw_text = project_path.read_text(encoding="utf-8")
        data = json.loads(raw_text)
    except OSError as exc:
        raise ClipJoinError(f"Could not read project file '{project_path}': {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ClipJoinError(
            f"Invalid JSON in '{project_path}' (line {exc.lineno}, column {exc.colno}): {exc.msg}"
        ) from exc

    if not isinstance(data, dict):
        raise ClipJoinError("Project JSON root must be an object.")

    project_dir = project_path.resolve().parent

    # Output path
    if output_override is not None:
        output_path = output_override
    else:
        raw_output = data.get("output")
        if not isinstance(raw_output, str) or not raw_output.strip():
            raise ClipJoinError("Project JSON must include a non-empty 'output' file name.")
        output_path = resolve_path(raw_output, project_dir)

    # Segments
    raw_segments = data.get("segments")
    if not isinstance(raw_segments, list) or not raw_segments:
        raise ClipJoinError("Project JSON must include a non-empty 'segments' list.")

    duration_cache: dict[Path, float] = {}
    segments: list[dict[str, Any]] = []
    total_duration = 0.0

    for idx, seg in enumerate(raw_segments, start=1):
        if not isinstance(seg, dict):
            raise ClipJoinError(f"Segment {idx} must be an object.")
        raw_file = seg.get("file")
        if not isinstance(raw_file, str) or not raw_file.strip():
            raise ClipJoinError(f"Segment {idx} is missing a valid 'file' path.")

        seg_path = resolve_path(raw_file, project_dir)
        if not seg_path.is_file():
            raise ClipJoinError(f"Segment {idx} video file not found: '{seg_path}'")

        start = parse_number(seg.get("start"), f"Segment {idx} 'start'")
        end = parse_number(seg.get("end"), f"Segment {idx} 'end'")

        if start < 0:
            raise ClipJoinError(
                f"Segment {idx} ('{raw_file}'): start time ({start:.3f} s) cannot be negative."
            )
        if end <= start:
            raise ClipJoinError(
                f"Segment {idx} ('{raw_file}'): end time ({end:.3f} s) must be greater than "
                f"start time ({start:.3f} s)."
            )

        resolved_seg = seg_path.resolve()
        if resolved_seg not in duration_cache:
            probe = probe_media(seg_path)
            duration_cache[resolved_seg] = get_stream_duration(probe, "video", seg_path)
        clip_duration = duration_cache[resolved_seg]

        if start > clip_duration + TIME_EPSILON:
            raise ClipJoinError(
                f"Segment {idx} ('{raw_file}'): start time ({start:.3f} s) is outside clip "
                f"duration ({clip_duration:.3f} s)."
            )
        if end > clip_duration + TIME_EPSILON:
            raise ClipJoinError(
                f"Segment {idx} ('{raw_file}'): end time ({end:.3f} s) is outside clip "
                f"duration ({clip_duration:.3f} s)."
            )

        clip_len = end - start
        hold_to: float | None = None
        if "hold_to" in seg and seg["hold_to"] is not None:
            hold_to = parse_number(seg["hold_to"], f"Segment {idx} 'hold_to'")
            if hold_to < clip_len - 1e-6:
                raise ClipJoinError(
                    f"Segment {idx} ('{raw_file}'): hold_to ({hold_to:.3f} s) cannot be shorter "
                    f"than the trimmed segment length ({clip_len:.3f} s)."
                )

        zoom = 1.0
        if "zoom" in seg and seg["zoom"] is not None:
            zoom = parse_number(seg["zoom"], f"Segment {idx} 'zoom'")
            if zoom < 1.0 or zoom > 4.0:
                raise ClipJoinError(
                    f"Segment {idx} ('{raw_file}'): zoom ({zoom:.2f}) must be between 1.0 and 4.0."
                )
        pan_x = 0.0
        if "pan_x" in seg and seg["pan_x"] is not None:
            pan_x = max(-1.0, min(1.0, parse_number(seg["pan_x"], f"Segment {idx} 'pan_x'")))
        pan_y = 0.0
        if "pan_y" in seg and seg["pan_y"] is not None:
            pan_y = max(-1.0, min(1.0, parse_number(seg["pan_y"], f"Segment {idx} 'pan_y'")))

        seg_duration = hold_to if hold_to is not None else clip_len
        total_duration += seg_duration
        segments.append(
            {
                "file": seg_path,
                "start": start,
                "end": min(end, clip_duration),
                "clip_len": clip_len,
                "hold_to": hold_to,
                "duration": seg_duration,
                "zoom": zoom,
                "pan_x": pan_x,
                "pan_y": pan_y,
            }
        )

    # Canvas dimensions (default 1920x1080; supports 9:16, 1:1, or custom even sizes)
    canvas_w = DEFAULT_WIDTH
    canvas_h = DEFAULT_HEIGHT
    if "width" in data and data["width"] is not None:
        canvas_w = int(round(parse_number(data["width"], "Project 'width'")))
    if "height" in data and data["height"] is not None:
        canvas_h = int(round(parse_number(data["height"], "Project 'height'")))
    if canvas_w < 64 or canvas_h < 64 or canvas_w > 4096 or canvas_h > 4096:
        raise ClipJoinError("Project width and height must be between 64 and 4096.")
    canvas_w += canvas_w % 2
    canvas_h += canvas_h % 2

    # Voiceover
    raw_voice = data.get("voice")
    voice_path: Path | None = None
    if raw_voice is not None and raw_voice != "":
        if not isinstance(raw_voice, str):
            raise ClipJoinError("Project JSON 'voice' must be a file path string.")
        voice_path = resolve_path(raw_voice, project_dir)
        if not voice_path.is_file():
            raise ClipJoinError(f"Voiceover file not found: '{voice_path}'")
        voice_probe = probe_media(voice_path)
        get_stream_duration(voice_probe, "audio", voice_path)

    voice_cleanup = bool(data.get("voice_cleanup", False))

    # Optional background music track
    raw_music = data.get("music")
    music_cfg: dict[str, Any] | None = None
    if raw_music is not None and raw_music != "":
        if isinstance(raw_music, str):
            raw_music = {"file": raw_music}
        if not isinstance(raw_music, dict):
            raise ClipJoinError("Project JSON 'music' must be an object or filename.")
        raw_mfile = raw_music.get("file")
        if not isinstance(raw_mfile, str) or not raw_mfile.strip():
            raise ClipJoinError("Project JSON 'music' is missing a valid 'file' path.")
        music_path = resolve_path(raw_mfile, project_dir)
        if not music_path.is_file():
            raise ClipJoinError(f"Music file not found: '{music_path}'")
        music_probe = probe_media(music_path)
        get_stream_duration(music_probe, "audio", music_path)
        vol_db = parse_number(raw_music.get("volume_db", -18.0), "Music 'volume_db'")
        fade_in = max(0.0, parse_number(raw_music.get("fade_in", 0.5), "Music 'fade_in'"))
        fade_out = max(0.0, parse_number(raw_music.get("fade_out", 1.5), "Music 'fade_out'"))
        music_cfg = {
            "file": music_path,
            "volume_db": max(-60.0, min(12.0, vol_db)),
            "fade_in": fade_in,
            "fade_out": fade_out,
        }

    # Optional image / logo overlays
    raw_images = data.get("images", [])
    if raw_images is None:
        raw_images = []
    if not isinstance(raw_images, list):
        raise ClipJoinError("Project JSON 'images' must be a list.")

    images: list[dict[str, Any]] = []
    for idx, img_item in enumerate(raw_images, start=1):
        if not isinstance(img_item, dict):
            raise ClipJoinError(f"Image overlay {idx} must be an object.")
        raw_ifile = img_item.get("file")
        if not isinstance(raw_ifile, str) or not raw_ifile.strip():
            raise ClipJoinError(f"Image overlay {idx} is missing a valid 'file' path.")
        img_path = resolve_path(raw_ifile, project_dir)
        if not img_path.is_file():
            raise ClipJoinError(f"Image overlay {idx} file not found: '{img_path}'")
        try:
            with Image.open(img_path) as im_check:
                im_check.verify()
        except Exception as exc:  # noqa: BLE001
            raise ClipJoinError(f"Image overlay {idx} ('{raw_ifile}') could not be opened: {exc}") from exc

        ix = parse_number(img_item.get("x", canvas_w / 2), f"Image overlay {idx} 'x'")
        iy = parse_number(img_item.get("y", canvas_h / 2), f"Image overlay {idx} 'y'")
        iw = parse_number(img_item.get("width", 260), f"Image overlay {idx} 'width'")
        istart = parse_number(img_item.get("start", 0), f"Image overlay {idx} 'start'")
        iend = parse_number(img_item.get("end", total_duration), f"Image overlay {idx} 'end'")
        iop = parse_number(img_item.get("opacity", 1.0), f"Image overlay {idx} 'opacity'")

        if iw <= 0:
            raise ClipJoinError(f"Image overlay {idx} ('{raw_ifile}'): width must be positive.")
        if istart < 0 or iend <= istart:
            raise ClipJoinError(
                f"Image overlay {idx} ('{raw_ifile}'): invalid time range ({istart:.2f}–{iend:.2f} s)."
            )
        if istart >= total_duration + TIME_EPSILON or iend > total_duration + TIME_EPSILON:
            raise ClipJoinError(
                f"Image overlay {idx} ('{raw_ifile}'): times ({istart:.2f}–{iend:.2f} s) are outside "
                f"video duration ({total_duration:.2f} s)."
            )
        images.append(
            {
                "file": img_path,
                "x": ix,
                "y": iy,
                "width": iw,
                "start": istart,
                "end": min(iend, total_duration),
                "opacity": max(0.0, min(1.0, iop)),
            }
        )

    # Text layers
    raw_texts = data.get("texts", [])
    if raw_texts is None:
        raw_texts = []
    if not isinstance(raw_texts, list):
        raise ClipJoinError("Project JSON 'texts' must be a list.")

    texts: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_texts, start=1):
        if not isinstance(item, (list, tuple)) or len(item) != 6:
            raise ClipJoinError(
                f"Text item {idx} must be a 6-element list [text, x, y, size, start, end]."
            )
        content, raw_x, raw_y, raw_size, raw_start, raw_end = item
        if not isinstance(content, str):
            raise ClipJoinError(f"Text item {idx} text must be a string.")
        x = parse_number(raw_x, f"Text item {idx} 'x'")
        y = parse_number(raw_y, f"Text item {idx} 'y'")
        size = parse_number(raw_size, f"Text item {idx} 'size'")
        t_start = parse_number(raw_start, f"Text item {idx} 'start'")
        t_end = parse_number(raw_end, f"Text item {idx} 'end'")

        if size <= 0:
            raise ClipJoinError(f"Text item {idx} ('{content}'): font size must be positive.")
        if t_start < 0:
            raise ClipJoinError(
                f"Text item {idx} ('{content}'): start time ({t_start:.3f} s) cannot be negative."
            )
        if t_end <= t_start:
            raise ClipJoinError(
                f"Text item {idx} ('{content}'): end time ({t_end:.3f} s) must be greater than "
                f"start time ({t_start:.3f} s)."
            )
        if t_start >= total_duration + TIME_EPSILON:
            raise ClipJoinError(
                f"Text item {idx} ('{content}'): start time ({t_start:.3f} s) is outside video "
                f"duration ({total_duration:.3f} s)."
            )
        if t_end > total_duration + TIME_EPSILON:
            raise ClipJoinError(
                f"Text item {idx} ('{content}'): end time ({t_end:.3f} s) is outside video "
                f"duration ({total_duration:.3f} s)."
            )

        texts.append(
            {
                "text": content,
                "x": x,
                "y": y,
                "size": size,
                "start": t_start,
                "end": min(t_end, total_duration),
            }
        )

    font_path: Path | None = None
    if texts:
        font_path = find_poppins_bold(project_dir)
        try:
            ImageFont.truetype(str(font_path), 24)
        except OSError as exc:
            raise ClipJoinError(f"Could not load font '{font_path}': {exc}") from exc

    return {
        "output": output_path,
        "width": canvas_w,
        "height": canvas_h,
        "voice": voice_path,
        "voice_cleanup": voice_cleanup,
        "music": music_cfg,
        "segments": segments,
        "images": images,
        "texts": texts,
        "font": font_path,
        "total_duration": total_duration,
    }


def render_text_png(
    text: str,
    x: float,
    y: float,
    size: float,
    font_path: Path,
    width: int,
    height: int,
    scale: float,
    dest_path: Path,
) -> tuple[int, int] | None:
    """Render a text layer with drop shadow to a transparent PNG.

    Returns the (offset_x, offset_y) position where the cropped PNG should be
    overlaid, or None if the rendered layer is completely transparent.
    """
    sx = x * scale
    sy = y * scale
    font_size = max(1, round(size * scale))
    shadow_dy = SHADOW_OFFSET_Y * scale
    blur_radius = SHADOW_BLUR_RADIUS * scale

    font = ImageFont.truetype(str(font_path), font_size)

    shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    fg = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    fg_draw = ImageDraw.Draw(fg)

    if "\n" in text:
        shadow_draw.multiline_text(
            (sx, sy + shadow_dy),
            text,
            font=font,
            fill=SHADOW_COLOR,
            anchor="mm",
            align="center",
        )
        fg_draw.multiline_text(
            (sx, sy),
            text,
            font=font,
            fill=TEXT_COLOR,
            anchor="mm",
            align="center",
        )
    else:
        shadow_draw.text((sx, sy + shadow_dy), text, font=font, fill=SHADOW_COLOR, anchor="mm")
        fg_draw.text((sx, sy), text, font=font, fill=TEXT_COLOR, anchor="mm")

    if blur_radius > 0:
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=blur_radius))

    combined = Image.alpha_composite(shadow, fg)
    bbox = combined.getbbox()
    if bbox is None:
        return None

    # Align crop origin to even coordinates so YUV420 chroma stays aligned on overlay.
    left = max(0, bbox[0] & ~1)
    top = max(0, bbox[1] & ~1)
    right = min(width, bbox[2] + (bbox[2] & 1))
    bottom = min(height, bbox[3] + (bbox[3] & 1))

    cropped = combined.crop((left, top, right, bottom))
    cropped.save(dest_path, format="PNG")
    return left, top


def render_image_png(
    src_path: Path,
    x: float,
    y: float,
    target_w: float,
    opacity: float,
    width: int,
    height: int,
    scale: float,
    dest_path: Path,
) -> tuple[int, int] | None:
    """Render a positioned, resized, opacity-adjusted image overlay to a cropped RGBA PNG."""
    with Image.open(src_path) as im:
        rgba = im.convert("RGBA")
        ow, oh = rgba.size
        if ow <= 0 or oh <= 0:
            return None
        new_w = max(2, round(target_w * scale))
        new_h = max(2, round(new_w * (oh / ow)))
        resized = rgba.resize((new_w, new_h), Image.Resampling.LANCZOS)

        if opacity < 0.999:
            r, g, b, a = resized.split()
            a = a.point(lambda px: round(px * opacity))
            resized = Image.merge("RGBA", (r, g, b, a))

        canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        px = round(x * scale - new_w / 2)
        py = round(y * scale - new_h / 2)
        canvas.alpha_composite(resized, dest=(px, py))

    bbox = canvas.getbbox()
    if bbox is None:
        return None
    left = max(0, bbox[0] & ~1)
    top = max(0, bbox[1] & ~1)
    right = min(width, bbox[2] + (bbox[2] & 1))
    bottom = min(height, bbox[3] + (bbox[3] & 1))
    canvas.crop((left, top, right, bottom)).save(dest_path, format="PNG")
    return left, top


def render_project(project_path: Path, preview: bool = False, output_override: Path | None = None) -> Path:
    """Validate and render a ClipJoin project to MP4."""
    ffmpeg = check_tool("ffmpeg")
    check_tool("ffprobe")

    config = load_and_validate_project(project_path, output_override=output_override)
    canvas_w: int = config["width"]
    canvas_h: int = config["height"]

    if preview:
        if canvas_w == DEFAULT_WIDTH and canvas_h == DEFAULT_HEIGHT:
            width, height = PREVIEW_WIDTH, PREVIEW_HEIGHT
        elif canvas_w == DEFAULT_HEIGHT and canvas_h == DEFAULT_WIDTH:
            width, height = PREVIEW_HEIGHT, PREVIEW_WIDTH
        elif canvas_w == canvas_h:
            width, height = 480, 480
        else:
            factor = 640.0 / max(canvas_w, canvas_h)
            width = max(64, round(canvas_w * factor))
            height = max(64, round(canvas_h * factor))
            width += width % 2
            height += height % 2
    else:
        width, height = canvas_w, canvas_h

    scale = width / float(canvas_w)
    total_duration: float = config["total_duration"]
    output_path: Path = config["output"]

    if output_path.parent and not output_path.parent.exists():
        output_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="clipjoin_") as tmpdir:
        tmp_dir_path = Path(tmpdir)

        # Render image overlays first (so text captions appear cleanly above logos/images)
        overlay_layers: list[dict[str, Any]] = []
        for idx, item in enumerate(config["images"]):
            png_path = tmp_dir_path / f"img_{idx:03d}.png"
            pos = render_image_png(
                src_path=item["file"],
                x=item["x"],
                y=item["y"],
                target_w=item["width"],
                opacity=item["opacity"],
                width=width,
                height=height,
                scale=scale,
                dest_path=png_path,
            )
            if pos is not None:
                overlay_layers.append(
                    {
                        "path": png_path,
                        "ox": pos[0],
                        "oy": pos[1],
                        "start": item["start"],
                        "end": item["end"],
                    }
                )

        # Render text overlays as transparent PNGs in temporary directory
        font_path: Path | None = config["font"]
        for idx, item in enumerate(config["texts"]):
            assert font_path is not None
            png_path = tmp_dir_path / f"text_{idx:03d}.png"
            pos = render_text_png(
                text=item["text"],
                x=item["x"],
                y=item["y"],
                size=item["size"],
                font_path=font_path,
                width=width,
                height=height,
                scale=scale,
                dest_path=png_path,
            )
            if pos is not None:
                overlay_layers.append(
                    {
                        "path": png_path,
                        "ox": pos[0],
                        "oy": pos[1],
                        "start": item["start"],
                        "end": item["end"],
                    }
                )

        # Build FFmpeg inputs and filter_complex
        cmd: list[str] = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        filter_parts: list[str] = []
        input_idx = 0

        # 1. Video segment inputs (one input per segment avoids split buffering in RAM)
        seg_labels: list[str] = []
        for idx, seg in enumerate(config["segments"]):
            cmd.extend(["-i", str(seg["file"])])
            seg_label = f"seg{idx}"
            zoom = seg.get("zoom", 1.0)
            pan_x = seg.get("pan_x", 0.0)
            pan_y = seg.get("pan_y", 0.0)
            sw = max(width, round(width * zoom))
            sh = max(height, round(height * zoom))
            sw += sw % 2
            sh += sh % 2
            fx = (1.0 - pan_x) * 0.5
            fy = (1.0 - pan_y) * 0.5
            crop_expr = (
                f"crop={width}:{height}"
                if abs(pan_x) < 1e-6 and abs(pan_y) < 1e-6
                else f"crop={width}:{height}:(iw-ow)*{fx:.6f}:(ih-oh)*{fy:.6f}"
            )
            chain = (
                f"[{input_idx}:v]"
                f"trim=start={seg['start']:.6f}:end={seg['end']:.6f},"
                f"setpts=PTS-STARTPTS,"
                f"scale={sw}:{sh}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"{crop_expr},"
                f"setsar=1,"
                f"format=yuv420p"
            )
            hold_to = seg["hold_to"]
            if hold_to is not None and hold_to > seg["clip_len"] + 1e-6:
                extra = hold_to - seg["clip_len"]
                # Add a 1s cushion before trimming so frame quantization never comes up short.
                chain += (
                    f",tpad=stop_mode=clone:stop_duration={extra + 1.0:.6f},"
                    f"trim=duration={hold_to:.6f},"
                    f"setpts=PTS-STARTPTS"
                )
            chain += f"[{seg_label}]"
            filter_parts.append(chain)
            seg_labels.append(f"[{seg_label}]")
            input_idx += 1

        # 2. Voiceover input (if present)
        voice_idx: int | None = None
        if config["voice"] is not None:
            cmd.extend(["-i", str(config["voice"])])
            voice_idx = input_idx
            input_idx += 1

        # 2b. Optional background music input (looped so short tracks cover any duration)
        music_idx: int | None = None
        if config["music"] is not None:
            cmd.extend(["-stream_loop", "-1", "-i", str(config["music"]["file"])])
            music_idx = input_idx
            input_idx += 1

        # 3. Image & Text PNG overlay inputs
        layer_inputs: list[tuple[int, dict[str, Any]]] = []
        for layer in overlay_layers:
            dur = layer["end"] - layer["start"]
            cmd.extend(
                [
                    "-loop",
                    "1",
                    "-framerate",
                    str(FPS),
                    "-t",
                    f"{dur + 0.1:.6f}",
                    "-i",
                    str(layer["path"]),
                ]
            )
            layer_inputs.append((input_idx, layer))
            input_idx += 1

        # 4. Concatenate segments and set output fps
        if len(seg_labels) > 1:
            filter_parts.append(
                f"{''.join(seg_labels)}concat=n={len(seg_labels)}:v=1:a=0,"
                f"fps={FPS},trim=duration={total_duration:.6f},setpts=PTS-STARTPTS[v0]"
            )
        else:
            filter_parts.append(
                f"{seg_labels[0]}fps={FPS},trim=duration={total_duration:.6f},"
                f"setpts=PTS-STARTPTS[v0]"
            )

        # 5. Chain alpha-faded overlays (images first, then text captions)
        current_v = "v0"
        for idx, (png_in_idx, layer) in enumerate(layer_inputs):
            start = layer["start"]
            end = layer["end"]
            fade_d = min(TEXT_FADE_DURATION, end - start)
            ov_label = f"ov{idx}"
            next_v = f"v{idx + 1}"
            filter_parts.append(
                f"[{png_in_idx}:v]format=rgba,"
                f"fade=t=in:st=0:d={fade_d:.6f}:alpha=1,"
                f"setpts=PTS+{start:.6f}/TB[{ov_label}]"
            )
            filter_parts.append(
                f"[{current_v}][{ov_label}]"
                f"overlay={layer['ox']}:{layer['oy']}:"
                f"enable='gte(t,{start:.6f})*lt(t,{end:.6f})':"
                f"eof_action=pass[{next_v}]"
            )
            current_v = next_v

        filter_parts.append(f"[{current_v}]format=yuv420p[vout]")

        # 6. Audio filter chain (ignore clips' audio; optional voice cleanup + background music)
        voice_label: str | None = None
        if voice_idx is not None:
            voice_chain = f"[{voice_idx}:a]"
            if config["voice_cleanup"]:
                voice_chain += (
                    "highpass=f=80,lowpass=f=12000,afftdn=nf=-25,"
                    "acompressor=threshold=-20dB:ratio=3:attack=5:release=60,"
                )
            voice_chain += (
                f"adelay={VOICE_DELAY_MS}:all=1,"
                f"loudnorm=I={LOUDNORM_I}:TP={LOUDNORM_TP}:LRA={LOUDNORM_LRA},"
                f"apad,"
                f"atrim=0:{total_duration:.6f},"
                f"asetpts=PTS-STARTPTS"
            )
            if music_idx is not None:
                filter_parts.append(f"{voice_chain}[vo_clean]")
                voice_label = "[vo_clean]"
            else:
                filter_parts.append(f"{voice_chain}[aout]")
                voice_label = "[aout]"

        if music_idx is not None:
            mcfg = config["music"]
            assert mcfg is not None
            m_chain = (
                f"[{music_idx}:a]"
                f"atrim=0:{total_duration:.6f},"
                f"asetpts=PTS-STARTPTS,"
                f"volume={mcfg['volume_db']:.2f}dB"
            )
            fi = min(mcfg["fade_in"], total_duration / 2.0)
            fo = min(mcfg["fade_out"], total_duration / 2.0)
            if fi > 0.01:
                m_chain += f",afade=t=in:st=0:d={fi:.3f}"
            if fo > 0.01:
                fo_st = max(0.0, total_duration - fo)
                m_chain += f",afade=t=out:st={fo_st:.3f}:d={fo:.3f}"
            if voice_label is not None:
                filter_parts.append(f"{m_chain}[mus_bed]")
                filter_parts.append(
                    f"{voice_label}[mus_bed]"
                    f"amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                    f"alimiter=limit=0.84[aout]"
                )
            else:
                filter_parts.append(f"{m_chain}[aout]")

        if voice_idx is None and music_idx is None:
            filter_parts.append(
                f"anullsrc=channel_layout=stereo:sample_rate={AUDIO_SAMPLE_RATE},"
                f"atrim=0:{total_duration:.6f},"
                f"asetpts=PTS-STARTPTS[aout]"
            )

        filter_complex = ";".join(filter_parts)

        # Write to a temporary MP4 in the same folder and atomically replace on success
        # so errors or interrupts never leave a half-written output file.
        tmp_fd, tmp_out_str = tempfile.mkstemp(
            prefix=f".{output_path.stem}.",
            suffix=".tmp.mp4",
            dir=str(output_path.parent or Path(".")),
        )
        os.close(tmp_fd)
        tmp_out = Path(tmp_out_str)

        cmd.extend(
            [
                "-filter_complex",
                filter_complex,
                "-map",
                "[vout]",
                "-map",
                "[aout]",
                "-c:v",
                "libx264",
                "-crf",
                VIDEO_CRF,
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                AUDIO_BITRATE,
                "-ar",
                str(AUDIO_SAMPLE_RATE),
                "-movflags",
                "+faststart",
                str(tmp_out),
            ]
        )

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                detail = proc.stderr.strip() or f"FFmpeg exited with code {proc.returncode}"
                raise ClipJoinError(f"FFmpeg render failed:\n{detail}")
            os.replace(tmp_out, output_path)
        except BaseException:
            if tmp_out.exists():
                try:
                    tmp_out.unlink()
                except OSError:
                    pass
            raise

    return output_path


def detect_pauses(audio_path: Path) -> list[tuple[float, float, float]]:
    """Detect silences (-35 dB, >= 0.2 s) in an audio file using FFmpeg silencedetect."""
    ffmpeg = check_tool("ffmpeg")
    check_tool("ffprobe")

    if not audio_path.is_file():
        raise ClipJoinError(f"Audio file not found: '{audio_path}'")

    probe = probe_media(audio_path)
    total_duration = get_stream_duration(probe, "audio", audio_path)

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-i",
        str(audio_path),
        "-af",
        f"silencedetect=noise={SILENCE_NOISE_DB}:d={SILENCE_MIN_DURATION}",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"FFmpeg exited with code {proc.returncode}"
        raise ClipJoinError(f"Silence detection failed:\n{detail}")

    start_re = re.compile(r"silence_start:\s*([-+]?\d+(?:\.\d+)?)")
    end_re = re.compile(
        r"silence_end:\s*([-+]?\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s*([-+]?\d+(?:\.\d+)?)"
    )

    pauses: list[tuple[float, float, float]] = []
    open_start: float | None = None

    for line in proc.stderr.splitlines():
        m_start = start_re.search(line)
        if m_start:
            open_start = max(0.0, float(m_start.group(1)))
            continue
        m_end = end_re.search(line)
        if m_end:
            end_val = float(m_end.group(1))
            dur_val = float(m_end.group(2))
            start_val = open_start if open_start is not None else max(0.0, end_val - dur_val)
            pauses.append((start_val, end_val, dur_val))
            open_start = None

    if open_start is not None and total_duration > open_start:
        pauses.append((open_start, total_duration, total_duration - open_start))

    return pauses


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="clipjoin.py",
        description="Trim and join video clips with timed text and voiceover.",
    )
    parser.add_argument(
        "project",
        nargs="?",
        help="Path to project.json to render.",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Render at 640x360 with scaled text for faster checks.",
    )
    parser.add_argument(
        "--pauses",
        metavar="AUDIO",
        help="List silences in an audio file (silencedetect, -35 dB, 0.2 s).",
    )
    parser.add_argument(
        "-o",
        "--output",
        metavar="MP4",
        help="Override the output file path from project.json.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    try:
        if args.pauses:
            if args.project:
                raise ClipJoinError("Cannot pass both a project file and --pauses.")
            audio_path = Path(args.pauses)
            pauses = detect_pauses(audio_path)
            if not pauses:
                print(
                    f"No silences found in {audio_path} "
                    f"(threshold {SILENCE_NOISE_DB}, min {SILENCE_MIN_DURATION} s)."
                )
            else:
                print(
                    f"Silences in {audio_path} "
                    f"(threshold {SILENCE_NOISE_DB}, min {SILENCE_MIN_DURATION} s):"
                )
                for idx, (start, end, dur) in enumerate(pauses, start=1):
                    print(f"  {idx:2d}. {start:6.2f} s - {end:6.2f} s  ({dur:.2f} s)")
            return 0

        if not args.project:
            parser.print_usage(sys.stderr)
            print("Error: specify a project.json file or --pauses <audio>.", file=sys.stderr)
            return 2

        project_path = Path(args.project)
        output_override = Path(args.output) if args.output else None
        out = render_project(
            project_path,
            preview=args.preview,
            output_override=output_override,
        )
        mode = f"{PREVIEW_WIDTH}x{PREVIEW_HEIGHT} preview" if args.preview else f"{DEFAULT_WIDTH}x{DEFAULT_HEIGHT}"
        print(f"Rendered {mode} MP4: {out}")
        return 0
    except ClipJoinError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Error: cancelled by user.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
