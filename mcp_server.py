#!/usr/bin/env python3
"""
ClipJoin MCP Server (Model Context Protocol) — Zero extra dependencies!

Runs locally on Android (Termux), Linux, macOS, and Windows using only the
Python 3 standard library alongside clipjoin.py, server.py, Pillow, and FFmpeg.

Supported transports:
  1. Local stdio (default — for local AI agents):
       python mcp_server.py
       python mcp_server.py --dir /path/to/videos

  2. Streamable HTTP + Legacy SSE (local or behind Cloudflare Tunnel):
       python mcp_server.py --http --port 8765 --token YOUR_SECRET

  3. One-command Termux + Cloudflared remote tunnel:
       python mcp_server.py --http --tunnel
       python mcp_server.py --http --tunnel --tunnel-token YOUR_CLOUDFLARE_TOKEN
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import clipjoin
import server as studio_server

SERVER_NAME = "clipjoin-mcp"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOLS = ("2025-03-26", "2024-11-05")

ASPECT_DIMENSIONS: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
}

TRYCLOUDFLARE_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)

# Built-in starter templates matching ClipJoin Studio's Projects tab
BUILTIN_TEMPLATES: dict[str, dict[str, Any]] = {
    "flash_sale": {
        "name": "Flash Sale Ad (9:16)",
        "description": "Zero-footage 9:16 vertical motion-graphics promo using 3 animated gradient cards, CTA pill, Offer Badge, transitions, and SFX.",
        "project": {
            "width": 1080,
            "height": 1920,
            "output": "flash_sale_9x16.mp4",
            "segments": [
                {"type": "card", "duration": 3.5, "color1": "#1e1b4b", "color2": "#ff6b5e", "angle": 135, "motion": "zoom_in", "transition": "cut", "transition_dur": 0.4},
                {"type": "card", "duration": 3.8, "color1": "#0f172a", "color2": "#1d4ed8", "angle": 145, "motion": "pan_right", "transition": "slideleft", "transition_dur": 0.4},
                {"type": "card", "duration": 4.0, "color1": "#111827", "color2": "#f59e0b", "angle": 150, "motion": "zoom_out", "transition": "fade", "transition_dur": 0.4},
            ],
            "texts": [
                ["FLASH SALE", 540, 680, 96, 0.25, 3.3, {"color": "#ffffff", "anim_in": "zoom", "anim_out": "fade", "anim_dur": 0.35}],
                ["50% OFF TODAY ONLY", 540, 860, 44, 0.6, 3.3, {"color": "#111827", "bg": "#fbbf24", "bg_alpha": 0.96, "radius": 32, "pad_x": 34, "pad_y": 14, "anim_in": "slide_down", "anim_out": "fade", "anim_dur": 0.35}],
                ["FAST DELIVERY", 540, 760, 82, 3.5, 6.7, {"color": "#ffffff", "anim_in": "slide_up", "anim_out": "fade", "anim_dur": 0.35}],
                ["Nationwide · Cash on Delivery", 540, 900, 44, 3.9, 6.7, {"color": "#e2e8f0", "anim_in": "fade", "anim_out": "fade", "anim_dur": 0.35}],
                ["YOUR BRAND", 540, 720, 88, 6.9, 10.4, {"color": "#ffffff", "anim_in": "slide_up", "anim_out": "cut", "anim_dur": 0.35}],
                ["SHOP NOW ->", 540, 920, 48, 7.3, 10.4, {"color": "#ffffff", "bg": "#ff6b5e", "bg_alpha": 0.98, "radius": 44, "pad_x": 46, "pad_y": 18, "anim_in": "pop", "anim_out": "cut", "anim_dur": 0.35}],
            ],
            "sfx": [
                {"file": "pop.wav", "start": 0.6, "volume_db": -6},
                {"file": "whoosh.wav", "start": 3.1, "volume_db": -6},
                {"file": "ding.wav", "start": 7.3, "volume_db": -5},
            ],
        },
    },
    "service_promo": {
        "name": "Service Promo (16:9)",
        "description": "Widescreen 16:9 3-scene motion-graphics promo with gradient brand cards, slide transitions, and CTA pill.",
        "project": {
            "width": 1920,
            "height": 1080,
            "output": "service_promo_16x9.mp4",
            "segments": [
                {"type": "card", "duration": 4.0, "color1": "#0f172a", "color2": "#1e3a8a", "angle": 135, "motion": "zoom_in", "transition": "cut", "transition_dur": 0.4},
                {"type": "card", "duration": 4.2, "color1": "#111827", "color2": "#065f46", "angle": 145, "motion": "pan_right", "transition": "slideleft", "transition_dur": 0.45},
                {"type": "card", "duration": 4.5, "color1": "#0b0d14", "color2": "#7c2d12", "angle": 155, "motion": "zoom_out", "transition": "zoomin", "transition_dur": 0.45},
            ],
            "texts": [
                ["GROW YOUR BUSINESS", 960, 460, 92, 0.3, 3.7, {"color": "#ffffff", "anim_in": "slide_up", "anim_out": "fade", "anim_dur": 0.4}],
                ["Fast · Reliable · Modern", 960, 590, 48, 0.8, 3.7, {"color": "#93c5fd", "anim_in": "fade", "anim_out": "fade", "anim_dur": 0.35}],
                ["RESULTS THAT SPEAK", 960, 500, 86, 4.1, 7.6, {"color": "#ffffff", "anim_in": "slide_left", "anim_out": "fade", "anim_dur": 0.4}],
                ["BOOK FREE CALL", 960, 580, 50, 8.2, 11.7, {"color": "#111827", "bg": "#34d399", "bg_alpha": 0.98, "radius": 44, "pad_x": 46, "pad_y": 18, "anim_in": "pop", "anim_out": "cut", "anim_dur": 0.35}],
            ],
            "sfx": [
                {"file": "whoosh.wav", "start": 3.55, "volume_db": -6},
                {"file": "riser.wav", "start": 7.0, "volume_db": -6},
                {"file": "pop.wav", "start": 8.2, "volume_db": -5},
            ],
        },
    },
    "square_kinetic": {
        "name": "Square Kinetic Ad (1:1)",
        "description": "1080x1080 square social feed promo with 2 animated gradient cards, headline, and CTA pill.",
        "project": {
            "width": 1080,
            "height": 1080,
            "output": "square_kinetic_1x1.mp4",
            "segments": [
                {"type": "card", "duration": 4.0, "color1": "#18181b", "color2": "#be123c", "angle": 135, "motion": "zoom_in", "transition": "cut", "transition_dur": 0.4},
                {"type": "card", "duration": 4.5, "color1": "#09090b", "color2": "#065f46", "angle": 150, "motion": "pan_up", "transition": "fade", "transition_dur": 0.45},
            ],
            "texts": [
                ["NEW DROP", 540, 460, 108, 0.3, 3.6, {"color": "#ffffff", "anim_in": "zoom", "anim_out": "fade", "anim_dur": 0.35}],
                ["Limited Edition", 540, 600, 48, 0.7, 3.6, {"color": "#fecdd3", "anim_in": "fade", "anim_out": "fade", "anim_dur": 0.35}],
                ["ORDER TODAY", 540, 540, 52, 4.3, 7.9, {"color": "#0b0d14", "bg": "#34d399", "bg_alpha": 0.98, "radius": 44, "pad_x": 46, "pad_y": 18, "anim_in": "pop", "anim_out": "cut", "anim_dur": 0.35}],
            ],
            "sfx": [
                {"file": "whoosh.wav", "start": 3.55, "volume_db": -6},
                {"file": "pop.wav", "start": 4.3, "volume_db": -5},
            ],
        },
    },
}


def build_schema_doc() -> dict[str, Any]:
    """Return exact ClipJoin project.json schema and enum values for AI agents."""
    return {
        "canvas_presets": {
            "16:9": {"width": 1920, "height": 1080},
            "9:16": {"width": 1080, "height": 1920},
            "1:1": {"width": 1080, "height": 1080},
        },
        "fps": clipjoin.FPS,
        "voice_delay_ms": clipjoin.VOICE_DELAY_MS,
        "valid_transitions": sorted(clipjoin.VALID_TRANSITIONS),
        "valid_motions": sorted(clipjoin.VALID_MOTIONS),
        "valid_looks": sorted(clipjoin.VALID_LOOKS),
        "valid_anim_in": sorted(clipjoin.VALID_ANIM_IN),
        "valid_anim_out": sorted(clipjoin.VALID_ANIM_OUT),
        "segment_types": {
            "video": {"required": ["file", "start", "end"], "optional": ["speed", "hold_to", "zoom", "pan_x", "pan_y", "look", "dim", "transition", "transition_dur", "keep_audio", "audio_volume_db"]},
            "photo": {"required": ["type='photo'", "file", "duration"], "optional": ["motion", "look", "dim", "transition", "transition_dur"]},
            "card": {"required": ["type='card'", "duration", "color1", "color2"], "optional": ["angle", "motion", "look", "dim", "transition", "transition_dur"]},
        },
        "text_tuple_format": "[text, x, y, size, start, end, {color?, bg?, bg_alpha?, radius?, pad_x?, pad_y?, anim_in?, anim_out?, anim_dur?}]",
        "image_object_format": {"file": "logo.png", "x": 960, "y": 300, "width": 200, "start": 0.0, "end": 5.0, "opacity": 1.0, "anim_in": "zoom", "anim_out": "fade", "anim_dur": 0.4},
        "sfx_object_format": {"file": "whoosh.wav | pop.wav | ding.wav | riser.wav | custom.wav", "start": 1.5, "volume_db": -6},
        "music_object_format": {"file": "music.mp3", "volume_db": -17, "fade_in": 0.5, "fade_out": 1.5},
        "notes": [
            "Adding xfade transitions shortens total video duration by sum(transition_dur). Ensure text/image end times stay <= total video duration.",
            "Built-in SFX files (whoosh.wav, pop.wav, ding.wav, riser.wav) resolve automatically from clipjoin/sfx/.",
            "Use clipjoin_validate_project before rendering to verify total duration and file paths.",
        ],
    }


def _safe_output_name(raw: str, default: str = "clipjoin_output.mp4") -> str:
    name = studio_server.safe_filename(raw or default)
    if not name.lower().endswith(".mp4"):
        name += ".mp4"
    return name


def _normalize_project_payload(project: dict[str, Any], aspect: str | None = None) -> dict[str, Any]:
    proj = json.loads(json.dumps(project))
    if aspect:
        a = aspect.strip()
        if a not in ASPECT_DIMENSIONS:
            raise ValueError(f"Unsupported aspect '{aspect}'. Use one of: 16:9, 9:16, 1:1.")
        w, h = ASPECT_DIMENSIONS[a]
        proj["width"] = w
        proj["height"] = h
    elif "aspect" in proj and "width" not in proj and "height" not in proj:
        a = str(proj.pop("aspect")).strip()
        if a in ASPECT_DIMENSIONS:
            proj["width"], proj["height"] = ASPECT_DIMENSIONS[a]
    if "output" not in proj or not str(proj["output"]).strip():
        proj["output"] = "clipjoin_output.mp4"
    else:
        proj["output"] = _safe_output_name(str(proj["output"]))
    return proj


class ClipJoinMCPBackend:
    """Implements all ClipJoin MCP tools and resources safely inside work_dir."""

    def __init__(self, work_dir: Path, public_base_url: str | None = None, auth_token: str | None = None) -> None:
        self.work_dir = work_dir.resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.public_base_url = public_base_url.rstrip("/") if public_base_url else None
        self.auth_token = auth_token
        self._render_lock = threading.Lock()

    def set_public_base_url(self, url: str) -> None:
        self.public_base_url = url.rstrip("/")

    def _download_url(self, filename: str) -> str | None:
        if not self.public_base_url:
            return None
        quoted = urllib.parse.quote(filename)
        if self.auth_token:
            return f"{self.public_base_url}/download/{quoted}?token={urllib.parse.quote(self.auth_token)}"
        return f"{self.public_base_url}/download/{quoted}"

    def _resolve_project_dict(self, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """Resolve project JSON either from inline 'project', saved 'project_id', or built-in template."""
        if isinstance(args.get("project"), dict):
            return _normalize_project_payload(args["project"], args.get("aspect")), "inline"
        raw_id = str(args.get("project_id") or args.get("name") or "").strip()
        if not raw_id:
            raise ValueError("Provide either 'project' (JSON object) or 'project_id' (saved project / template id).")
        if raw_id in BUILTIN_TEMPLATES:
            return _normalize_project_payload(BUILTIN_TEMPLATES[raw_id]["project"], args.get("aspect")), raw_id
        slug = studio_server.safe_project_slug(raw_id)
        p = self.work_dir / "projects" / f"{slug}.json"
        if not p.is_file():
            # Also check root project.json if user asked for 'project' or 'default'
            root_p = self.work_dir / "project.json"
            if raw_id in ("project", "project.json", "default") and root_p.is_file():
                return _normalize_project_payload(json.loads(root_p.read_text(encoding="utf-8")), args.get("aspect")), "project.json"
            raise FileNotFoundError(f"Saved project '{raw_id}' not found in {self.work_dir / 'projects'}.")
        raw = json.loads(p.read_text(encoding="utf-8"))
        proj = raw.get("project", raw) if isinstance(raw, dict) else {}
        return _normalize_project_payload(proj, args.get("aspect")), slug

    def _write_temp_project(self, project: dict[str, Any]) -> Path:
        """Write project JSON to a temporary file inside work_dir so relative asset paths resolve in work_dir."""
        fd, tmp_name = tempfile.mkstemp(prefix=".clipjoin_mcp_", suffix=".json", dir=str(self.work_dir))
        os.close(fd)
        tmp_path = Path(tmp_name)
        tmp_path.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")
        return tmp_path

    # ---- Tool definitions ----

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "clipjoin_status",
                "description": "Check ClipJoin environment (FFmpeg, ffprobe, Pillow, Poppins font, Termux gallery availability, workspace directory, media count, SFX, and saved projects).",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "clipjoin_list_media",
                "description": "List all video clips, photos, transparent PNG logos, audio files in the ClipJoin workspace (with duration and resolution), plus all built-in SFX stingers.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "clipjoin_probe_media",
                "description": "Inspect exact technical metadata (resolution, fps, codecs, duration, file size, audio presence) of any media file or rendered MP4 in the workspace.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"filename": {"type": "string", "description": "Filename inside the workspace directory (e.g., 'clip1.mp4' or 'my_ad.mp4')."}},
                    "required": ["filename"],
                },
            },
            {
                "name": "clipjoin_list_projects",
                "description": "List all saved ClipJoin projects on disk (projects/*.json) as well as built-in motion-graphics ad templates.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "clipjoin_get_project",
                "description": "Read the full JSON of a saved project (by project_id/name) or a built-in template ('flash_sale', 'service_promo', 'square_kinetic').",
                "inputSchema": {
                    "type": "object",
                    "properties": {"project_id": {"type": "string", "description": "Saved project slug/name, 'default' for root project.json, or template ID ('flash_sale', 'service_promo', 'square_kinetic')."}},
                    "required": ["project_id"],
                },
            },
            {
                "name": "clipjoin_save_project",
                "description": "Save a named ClipJoin project to projects/<slug>.json so it appears in ClipJoin Studio's Projects tab and can be rendered anytime.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Human-readable project name (e.g., 'Coffee Promo 9x16')."},
                        "project": {"type": "object", "description": "ClipJoin project JSON object (width, height, output, segments, texts, images, sfx, voice, music)."},
                        "aspect": {"type": "string", "enum": ["16:9", "9:16", "1:1"], "description": "Optional aspect shortcut that sets width/height automatically."},
                    },
                    "required": ["name", "project"],
                },
            },
            {
                "name": "clipjoin_delete_project",
                "description": "Delete a saved project from projects/<slug>.json.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"project_id": {"type": "string", "description": "Saved project slug or name."}},
                    "required": ["project_id"],
                },
            },
            {
                "name": "clipjoin_validate_project",
                "description": "Validate a saved project or raw ClipJoin project JSON using clipjoin.py without rendering. Returns exact calculated duration (including xfade overlaps), canvas dimensions, and any missing files or timing errors.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "project_id": {"type": "string", "description": "Saved project slug or template ID."},
                        "project": {"type": "object", "description": "Inline ClipJoin project JSON object."},
                        "aspect": {"type": "string", "enum": ["16:9", "9:16", "1:1"]},
                    },
                },
            },
            {
                "name": "clipjoin_create_ad",
                "description": "High-level tool to build, validate, save, and optionally render a complete ClipJoin motion-graphics ad in one step (supports gradient cards, Ken Burns photos, trimmed/sped video clips, animated headlines/CTA pills, PNG logos, transitions, looks, dim overlays, voiceover, music, and SFX).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "Project name to save under projects/."},
                        "aspect": {"type": "string", "enum": ["16:9", "9:16", "1:1"], "default": "16:9"},
                        "output": {"type": "string", "description": "Output MP4 filename (e.g., 'promo_ad.mp4')."},
                        "segments": {"type": "array", "description": "List of video, photo, or card segments.", "items": {"type": "object"}},
                        "texts": {"type": "array", "description": "List of 6- or 7-element text tuples [text, x, y, size, start, end, opts?].", "items": {"type": "array"}},
                        "images": {"type": "array", "description": "Optional list of logo/image overlay objects.", "items": {"type": "object"}},
                        "sfx": {"type": "array", "description": "Optional list of SFX objects {file, start, volume_db}.", "items": {"type": "object"}},
                        "voice": {"type": "string", "description": "Optional voiceover audio filename in workspace."},
                        "voice_cleanup": {"type": "boolean", "default": False},
                        "music": {"type": "object", "description": "Optional background music object {file, volume_db, fade_in, fade_out}."},
                        "render_mode": {"type": "string", "enum": ["none", "preview", "full"], "default": "preview", "description": "Whether to skip render ('none'), run fast draft ('preview'), or full HD ('full')."},
                    },
                    "required": ["name", "segments"],
                },
            },
            {
                "name": "clipjoin_render",
                "description": "Render a saved ClipJoin project, template, or inline project JSON into an MP4 using FFmpeg + Pillow (H.264 CRF 18, 24 fps, AAC 192k, -14 LUFS).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "project_id": {"type": "string", "description": "Saved project slug or template ID."},
                        "project": {"type": "object", "description": "Inline ClipJoin project JSON object."},
                        "aspect": {"type": "string", "enum": ["16:9", "9:16", "1:1"]},
                        "preview": {"type": "boolean", "default": False, "description": "True for fast draft preview resolution; False for full HD render."},
                        "output": {"type": "string", "description": "Optional override MP4 filename inside workspace."},
                    },
                },
            },
            {
                "name": "clipjoin_detect_pauses",
                "description": "Detect silences (-35 dB, >= 0.2 s) in a voiceover audio file using FFmpeg silencedetect so captions and transitions align cleanly to speech gaps.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"filename": {"type": "string", "description": "Audio filename inside the workspace directory (e.g., 'voice.mp3')."}},
                    "required": ["filename"],
                },
            },
            {
                "name": "clipjoin_save_to_gallery",
                "description": "On Android Termux (after termux-setup-storage), copy a rendered MP4 from the workspace into the phone's Movies/ClipJoin gallery folder.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"filename": {"type": "string", "description": "Rendered MP4 filename inside the workspace directory."}},
                    "required": ["filename"],
                },
            },
        ]

    # ---- Resource definitions ----

    def list_resources(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": "clipjoin://schema",
                "name": "ClipJoin Project JSON Schema",
                "description": "Complete verified ClipJoin project.json specification, canvas sizes, transitions, Ken Burns motions, color looks, and animation presets.",
                "mimeType": "application/json",
            },
            {
                "uri": "clipjoin://status",
                "name": "ClipJoin Workspace Status",
                "description": "Live status of FFmpeg, Pillow, workspace media files, SFX, and saved projects.",
                "mimeType": "application/json",
            },
            {
                "uri": "clipjoin://templates",
                "name": "ClipJoin Built-in Ad Templates",
                "description": "Ready-to-use motion-graphics ad templates (16:9, 9:16, 1:1).",
                "mimeType": "application/json",
            },
        ]

    def read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "clipjoin://schema":
            payload = build_schema_doc()
        elif uri == "clipjoin://status":
            payload = self._tool_status()
        elif uri == "clipjoin://templates":
            payload = BUILTIN_TEMPLATES
        else:
            raise FileNotFoundError(f"Unknown resource URI: {uri}")
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, indent=2),
                }
            ]
        }

    # ---- Tool execution ----

    def call_tool(self, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}
        dispatch = {
            "clipjoin_status": lambda: self._tool_status(),
            "clipjoin_list_media": lambda: self._tool_list_media(),
            "clipjoin_probe_media": lambda: self._tool_probe_media(args),
            "clipjoin_list_projects": lambda: self._tool_list_projects(),
            "clipjoin_get_project": lambda: self._tool_get_project(args),
            "clipjoin_save_project": lambda: self._tool_save_project(args),
            "clipjoin_delete_project": lambda: self._tool_delete_project(args),
            "clipjoin_validate_project": lambda: self._tool_validate_project(args),
            "clipjoin_create_ad": lambda: self._tool_create_ad(args),
            "clipjoin_render": lambda: self._tool_render(args),
            "clipjoin_detect_pauses": lambda: self._tool_detect_pauses(args),
            "clipjoin_save_to_gallery": lambda: self._tool_save_to_gallery(args),
        }
        fn = dispatch.get(name)
        if fn is None:
            return {
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                "isError": True,
            }
        try:
            result = fn()
            return {
                "content": [{"type": "text", "text": json.dumps(result, indent=2)}],
                "isError": False,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "content": [{"type": "text", "text": json.dumps({"error": str(exc)}, indent=2)}],
                "isError": True,
            }

    def _tool_status(self) -> dict[str, Any]:
        ffmpeg_ok = bool(shutil.which("ffmpeg"))
        ffprobe_ok = bool(shutil.which("ffprobe"))
        cloudflared_ok = bool(shutil.which("cloudflared"))
        try:
            font_path = str(clipjoin.find_poppins_bold(self.work_dir))
        except Exception:  # noqa: BLE001
            font_path = None
        media = studio_server.list_workspace_media(self.work_dir)
        sfx = studio_server.list_sfx_files(self.work_dir)
        projects = studio_server.list_saved_projects(self.work_dir)
        gallery = studio_server.termux_gallery_dir()
        return {
            "server": SERVER_NAME,
            "version": SERVER_VERSION,
            "work_dir": str(self.work_dir),
            "public_url": self.public_base_url,
            "tools": {
                "ffmpeg": ffmpeg_ok,
                "ffprobe": ffprobe_ok,
                "cloudflared": cloudflared_ok,
                "poppins_font": font_path,
            },
            "termux_gallery_available": gallery is not None,
            "counts": {
                "media_files": len(media),
                "sfx_files": len(sfx),
                "saved_projects": len(projects),
                "builtin_templates": len(BUILTIN_TEMPLATES),
            },
        }

    def _tool_list_media(self) -> dict[str, Any]:
        return {
            "work_dir": str(self.work_dir),
            "media": studio_server.list_workspace_media(self.work_dir),
            "sfx": studio_server.list_sfx_files(self.work_dir),
        }

    def _tool_probe_media(self, args: dict[str, Any]) -> dict[str, Any]:
        fname = studio_server.safe_filename(str(args.get("filename", "")))
        target = self.work_dir / fname
        if not target.is_file():
            raise FileNotFoundError(f"File '{fname}' not found in {self.work_dir}.")
        probe = clipjoin.probe_media(target)
        streams = probe.get("streams", [])
        fmt = probe.get("format", {})
        vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
        astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
        info: dict[str, Any] = {
            "filename": fname,
            "size_bytes": target.stat().st_size,
            "duration_sec": round(float(fmt.get("duration", 0) or 0), 3),
            "video": (
                {
                    "codec": vstream.get("codec_name"),
                    "width": vstream.get("width"),
                    "height": vstream.get("height"),
                    "fps": vstream.get("r_frame_rate"),
                }
                if vstream
                else None
            ),
            "audio": (
                {
                    "codec": astream.get("codec_name"),
                    "sample_rate": astream.get("sample_rate"),
                    "channels": astream.get("channels"),
                }
                if astream
                else None
            ),
        }
        dl = self._download_url(fname)
        if dl and fname.lower().endswith(".mp4"):
            info["download_url"] = dl
        return info

    def _tool_list_projects(self) -> dict[str, Any]:
        return {
            "saved_projects": studio_server.list_saved_projects(self.work_dir),
            "builtin_templates": [
                {"id": k, "name": v["name"], "description": v["description"]}
                for k, v in BUILTIN_TEMPLATES.items()
            ],
        }

    def _tool_get_project(self, args: dict[str, Any]) -> dict[str, Any]:
        proj, source_id = self._resolve_project_dict(args)
        return {"project_id": source_id, "project": proj}

    def _tool_save_project(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name", "")).strip() or "Untitled Project"
        raw_proj = args.get("project")
        if not isinstance(raw_proj, dict):
            raise ValueError("'project' must be a JSON object.")
        proj = _normalize_project_payload(raw_proj, args.get("aspect"))
        slug = studio_server.safe_project_slug(name)
        proj_dir = self.work_dir / "projects"
        proj_dir.mkdir(exist_ok=True)
        dest = proj_dir / f"{slug}.json"
        dest.write_text(
            json.dumps({"id": slug, "name": name, "project": proj}, indent=2) + "\n",
            encoding="utf-8",
        )
        return {
            "saved": True,
            "project_id": slug,
            "name": name,
            "path": str(dest),
            "width": proj.get("width", 1920),
            "height": proj.get("height", 1080),
        }

    def _tool_delete_project(self, args: dict[str, Any]) -> dict[str, Any]:
        slug = studio_server.safe_project_slug(str(args.get("project_id", "")))
        target = self.work_dir / "projects" / f"{slug}.json"
        if not target.is_file():
            raise FileNotFoundError(f"Saved project '{slug}' not found.")
        target.unlink()
        return {"deleted": slug}

    def _tool_validate_project(self, args: dict[str, Any]) -> dict[str, Any]:
        proj, source_id = self._resolve_project_dict(args)
        tmp = self._write_temp_project(proj)
        try:
            cfg = clipjoin.load_and_validate_project(tmp)
            return {
                "valid": True,
                "source": source_id,
                "width": cfg["width"],
                "height": cfg["height"],
                "total_duration_sec": round(cfg["total_duration"], 3),
                "output": str(cfg["output"].name),
                "segments": len(cfg["segments"]),
                "texts": len(cfg["texts"]),
                "images": len(cfg["images"]),
                "sfx": len(cfg["sfx"]),
                "has_voice": cfg["voice"] is not None,
                "has_music": cfg["music"] is not None,
            }
        finally:
            tmp.unlink(missing_ok=True)

    def _tool_create_ad(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name", "")).strip() or "AI Generated Ad"
        aspect = str(args.get("aspect", "16:9")).strip()
        if aspect not in ASPECT_DIMENSIONS:
            raise ValueError(f"Unsupported aspect '{aspect}'. Use 16:9, 9:16, or 1:1.")
        w, h = ASPECT_DIMENSIONS[aspect]
        slug = studio_server.safe_project_slug(name)
        output = _safe_output_name(str(args.get("output") or f"{slug}.mp4"))
        project: dict[str, Any] = {
            "width": w,
            "height": h,
            "output": output,
            "segments": args.get("segments", []),
        }
        if args.get("texts"):
            project["texts"] = args["texts"]
        if args.get("images"):
            project["images"] = args["images"]
        if args.get("sfx"):
            project["sfx"] = args["sfx"]
        if args.get("voice"):
            project["voice"] = str(args["voice"])
        if args.get("voice_cleanup"):
            project["voice_cleanup"] = True
        if args.get("music"):
            project["music"] = args["music"]

        # Validate first before saving!
        val = self._tool_validate_project({"project": project})
        saved = self._tool_save_project({"name": name, "project": project})
        render_mode = str(args.get("render_mode", "preview")).strip().lower()
        out: dict[str, Any] = {
            "saved": saved,
            "validation": val,
        }
        if render_mode in ("preview", "full"):
            out["render"] = self._tool_render(
                {"project": project, "preview": (render_mode == "preview")}
            )
        return out

    def _tool_render(self, args: dict[str, Any]) -> dict[str, Any]:
        proj, source_id = self._resolve_project_dict(args)
        preview = bool(args.get("preview", False))
        override_name = args.get("output")
        if override_name:
            out_name = _safe_output_name(str(override_name))
            out_override = self.work_dir / out_name
        else:
            base_out = _safe_output_name(str(proj.get("output", "clipjoin_output.mp4")))
            if preview and not base_out.lower().endswith("_preview.mp4"):
                out_name = f"{Path(base_out).stem}_preview.mp4"
                out_override = self.work_dir / out_name
            else:
                out_name = base_out
                out_override = self.work_dir / out_name

        tmp = self._write_temp_project(proj)
        started = time.monotonic()
        try:
            with self._render_lock:
                rendered_path = clipjoin.render_project(tmp, preview=preview, output_override=out_override)
            elapsed = round(time.monotonic() - started, 2)
            probe_info = self._tool_probe_media({"filename": rendered_path.name})
            resp: dict[str, Any] = {
                "rendered": True,
                "source": source_id,
                "mode": "preview" if preview else "full",
                "output_file": rendered_path.name,
                "output_path": str(rendered_path),
                "elapsed_sec": elapsed,
                "media": probe_info,
            }
            dl = self._download_url(rendered_path.name)
            if dl:
                resp["download_url"] = dl
            return resp
        finally:
            tmp.unlink(missing_ok=True)

    def _tool_detect_pauses(self, args: dict[str, Any]) -> dict[str, Any]:
        fname = studio_server.safe_filename(str(args.get("filename", "")))
        target = self.work_dir / fname
        if not target.is_file():
            raise FileNotFoundError(f"Audio file '{fname}' not found in {self.work_dir}.")
        pauses = clipjoin.detect_pauses(target)
        return {
            "filename": fname,
            "threshold": clipjoin.SILENCE_NOISE_DB,
            "min_duration_sec": clipjoin.SILENCE_MIN_DURATION,
            "count": len(pauses),
            "pauses": [
                {"start": round(s, 3), "end": round(e, 3), "duration": round(d, 3)}
                for s, e, d in pauses
            ],
        }

    def _tool_save_to_gallery(self, args: dict[str, Any]) -> dict[str, Any]:
        fname = studio_server.safe_filename(str(args.get("filename", "")))
        src = self.work_dir / fname
        if not src.is_file():
            raise FileNotFoundError(f"File '{fname}' not found in {self.work_dir}.")
        gallery = studio_server.termux_gallery_dir()
        if gallery is None:
            raise RuntimeError(
                "Termux Movies gallery folder not found. Run 'termux-setup-storage' in Termux first."
            )
        dest_dir = gallery / "ClipJoin"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / fname
        shutil.copy2(src, dest)
        return {"saved": True, "gallery_path": str(dest)}


# =============================================================================
# JSON-RPC 2.0 MCP Protocol Dispatcher
# =============================================================================

class MCPProtocolHandler:
    def __init__(self, backend: ClipJoinMCPBackend) -> None:
        self.backend = backend

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return self._error(None, -32600, "Invalid Request: expected JSON object.")
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        # Notifications have no 'id' -> return None (no response)
        is_notification = "id" not in msg

        if not isinstance(method, str):
            return None if is_notification else self._error(req_id, -32600, "Invalid Request: missing 'method'.")

        if method == "initialize":
            client_proto = str(params.get("protocolVersion", SUPPORTED_PROTOCOLS[0]))
            negotiated = client_proto if client_proto in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
            return self._result(
                req_id,
                {
                    "protocolVersion": negotiated,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                    "instructions": (
                        "ClipJoin MCP controls a local ClipJoin video & motion-graphics studio powered by Python, Pillow, and FFmpeg. "
                        "Read resource 'clipjoin://schema' for exact project.json enums (transitions, looks, animations). "
                        "Use clipjoin_list_media to inspect available files, clipjoin_create_ad or clipjoin_render to build MP4s."
                    ),
                },
            )

        if method in ("notifications/initialized", "notifications/cancelled"):
            return None

        if method == "ping":
            return None if is_notification else self._result(req_id, {})

        if method == "tools/list":
            return self._result(req_id, {"tools": self.backend.list_tools()})

        if method == "tools/call":
            tname = params.get("name")
            targs = params.get("arguments", {})
            if not isinstance(tname, str) or not tname:
                return self._error(req_id, -32602, "Invalid params: 'name' is required.")
            return self._result(req_id, self.backend.call_tool(tname, targs))

        if method == "resources/list":
            return self._result(req_id, {"resources": self.backend.list_resources()})

        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri:
                return self._error(req_id, -32602, "Invalid params: 'uri' is required.")
            try:
                return self._result(req_id, self.backend.read_resource(uri))
            except FileNotFoundError as exc:
                return self._error(req_id, -32002, str(exc))

        if is_notification:
            return None
        return self._error(req_id, -32601, f"Method not found: {method}")

    def handle_payload(self, payload: Any) -> Any:
        if isinstance(payload, list):
            if not payload:
                return self._error(None, -32600, "Invalid Request: empty batch.")
            responses = [r for item in payload if (r := self.handle_message(item)) is not None]
            return responses if responses else None
        return self.handle_message(payload)

    @staticmethod
    def _result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


# =============================================================================
# Transport 1: Stdio Loop (Local AI Agents)
# =============================================================================

def run_stdio_server(protocol: MCPProtocolHandler) -> int:
    sys.stderr.write(f"[clipjoin-mcp] stdio ready (work_dir={protocol.backend.work_dir})\n")
    sys.stderr.flush()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = MCPProtocolHandler._error(None, -32700, f"Parse error: {exc}")
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue
        resp = protocol.handle_payload(payload)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0


# =============================================================================
# Transport 2: Streamable HTTP + Legacy SSE (Local & Cloudflare Tunnel)
# =============================================================================

def make_http_handler(protocol: MCPProtocolHandler, auth_token: str | None) -> type[BaseHTTPRequestHandler]:
    sse_sessions: dict[str, queue.Queue[str]] = {}
    sse_lock = threading.Lock()
    streamable_sessions: set[str] = set()

    class MCPHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(f"[clipjoin-mcp] {self.address_string()} - {fmt % args}\n")
            sys.stderr.flush()

        def _send_cors(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, Accept, Mcp-Session-Id")
            self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

        def _send_json(self, obj: Any, status: int = HTTPStatus.OK, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(status)
            self._send_cors()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _is_authorized(self, query_params: dict[str, list[str]]) -> bool:
            if not auth_token:
                return True
            hdr = self.headers.get("Authorization", "").strip()
            if hdr.lower().startswith("bearer "):
                cand = hdr[7:].strip()
                if hmac.compare_digest(cand, auth_token):
                    return True
            qtok = (query_params.get("token") or [""])[0].strip()
            if qtok and hmac.compare_digest(qtok, auth_token):
                return True
            return False

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(HTTPStatus.NO_CONTENT)
            self._send_cors()
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if not self._is_authorized(qs):
                self._send_json({"error": "Unauthorized"}, HTTPStatus.UNAUTHORIZED)
                return
            if parsed.path == "/mcp":
                sid = self.headers.get("Mcp-Session-Id", "").strip()
                if sid:
                    streamable_sessions.discard(sid)
                self.send_response(HTTPStatus.NO_CONTENT)
                self._send_cors()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path in ("/", "/health"):
                self._send_json(
                    {
                        "status": "ok",
                        "server": SERVER_NAME,
                        "version": SERVER_VERSION,
                        "auth_required": bool(auth_token),
                        "endpoints": {"streamable_http": "/mcp", "legacy_sse": "/sse"},
                    }
                )
                return

            if not self._is_authorized(qs):
                self._send_json(
                    {"error": "Unauthorized. Pass 'Authorization: Bearer <token>' header."},
                    HTTPStatus.UNAUTHORIZED,
                )
                return

            if path == "/sse":
                # Legacy MCP HTTP+SSE transport (2024-11-05)
                sid = uuid.uuid4().hex
                q: queue.Queue[str] = queue.Queue()
                with sse_lock:
                    sse_sessions[sid] = q

                self.send_response(HTTPStatus.OK)
                self._send_cors()
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()

                tok_suffix = f"&token={urllib.parse.quote(auth_token)}" if auth_token and "token" in qs else ""
                endpoint_url = f"/messages?sessionId={sid}{tok_suffix}"
                try:
                    self.wfile.write(f"event: endpoint\ndata: {endpoint_url}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=20.0)
                            self.wfile.write(f"event: message\ndata: {msg}\n\n".encode("utf-8"))
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    with sse_lock:
                        sse_sessions.pop(sid, None)
                return

            if path.startswith("/download/"):
                try:
                    fname = studio_server.safe_filename(urllib.parse.unquote(path[len("/download/"):]))
                except ValueError as exc:
                    self._send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                target = protocol.backend.work_dir / fname
                if not target.is_file():
                    self._send_json({"error": f"File not found: {fname}"}, HTTPStatus.NOT_FOUND)
                    return
                size = target.stat().st_size
                self.send_response(HTTPStatus.OK)
                self._send_cors()
                self.send_header("Content-Type", "video/mp4" if fname.lower().endswith(".mp4") else "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(size))
                self.end_headers()
                with target.open("rb") as fh:
                    while chunk := fh.read(65536):
                        self.wfile.write(chunk)
                return

            if path == "/mcp":
                self._send_json(
                    {"error": "Use POST /mcp for MCP Streamable HTTP JSON-RPC requests."},
                    HTTPStatus.METHOD_NOT_ALLOWED,
                )
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if not self._is_authorized(qs):
                self._send_json(
                    {"error": "Unauthorized. Pass 'Authorization: Bearer <token>' header."},
                    HTTPStatus.UNAUTHORIZED,
                )
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 10 * 1024 * 1024:
                    raise ValueError("Invalid Content-Length.")
                raw_body = self.rfile.read(length)
                payload = json.loads(raw_body.decode("utf-8"))
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(
                    MCPProtocolHandler._error(None, -32700, f"Parse error: {exc}"),
                    HTTPStatus.BAD_REQUEST,
                )
                return

            if path == "/mcp":
                # Modern MCP Streamable HTTP (2025-03-26)
                sid = self.headers.get("Mcp-Session-Id", "").strip()
                extra_headers: dict[str, str] = {}
                if isinstance(payload, dict) and payload.get("method") == "initialize":
                    sid = uuid.uuid4().hex
                    streamable_sessions.add(sid)
                    extra_headers["Mcp-Session-Id"] = sid
                elif sid:
                    extra_headers["Mcp-Session-Id"] = sid

                resp = protocol.handle_payload(payload)
                if resp is None:
                    self.send_response(HTTPStatus.ACCEPTED)
                    self._send_cors()
                    for k, v in extra_headers.items():
                        self.send_header(k, v)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_json(resp, HTTPStatus.OK, extra_headers=extra_headers)
                return

            if path == "/messages":
                # Legacy MCP SSE POST endpoint
                sid = (qs.get("sessionId") or [""])[0].strip()
                with sse_lock:
                    q = sse_sessions.get(sid)
                if q is None:
                    self._send_json({"error": "Invalid or expired SSE sessionId."}, HTTPStatus.NOT_FOUND)
                    return
                resp = protocol.handle_payload(payload)
                if resp is not None:
                    q.put(json.dumps(resp))
                self.send_response(HTTPStatus.ACCEPTED)
                self._send_cors()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return MCPHTTPHandler


# =============================================================================
# Cloudflared Tunnel Integration (Termux & PC)
# =============================================================================

def start_cloudflared_tunnel(
    local_port: int,
    backend: ClipJoinMCPBackend,
    auth_token: str | None,
    tunnel_token: str | None = None,
) -> subprocess.Popen[str]:
    cf_bin = shutil.which("cloudflared")
    if not cf_bin:
        raise RuntimeError(
            "cloudflared was not found on PATH.\n"
            "Install it first:\n"
            "  • Android Termux: pkg install cloudflared\n"
            "  • macOS:          brew install cloudflared\n"
            "  • Windows:        winget install Cloudflare.cloudflared\n"
            "  • Ubuntu/Debian:  https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
        )

    if tunnel_token:
        cmd = [cf_bin, "tunnel", "--no-autoupdate", "run", "--token", tunnel_token]
        sys.stderr.write("[clipjoin-mcp] Starting named Cloudflare Tunnel...\n")
    else:
        cmd = [cf_bin, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{local_port}"]
        sys.stderr.write(f"[clipjoin-mcp] Starting Quick Cloudflare Tunnel -> http://127.0.0.1:{local_port} ...\n")
    sys.stderr.flush()

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

    def _watch_output() -> None:
        printed_url = False
        assert proc.stdout is not None
        for line in proc.stdout:
            m = TRYCLOUDFLARE_RE.search(line)
            if m and not printed_url:
                printed_url = True
                pub_url = m.group(0)
                backend.set_public_base_url(pub_url)
                _print_connection_banner(pub_url, auth_token)
            elif "ERR" in line or "error" in line.lower():
                sys.stderr.write(f"[cloudflared] {line}")
                sys.stderr.flush()

    threading.Thread(target=_watch_output, daemon=True).start()
    return proc


def _print_connection_banner(base_url: str, auth_token: str | None) -> None:
    mcp_url = f"{base_url.rstrip('/')}/mcp"
    sse_url = f"{base_url.rstrip('/')}/sse"
    cfg: dict[str, Any] = {"url": mcp_url}
    if auth_token:
        cfg["headers"] = {"Authorization": f"Bearer {auth_token}"}

    banner = [
        "",
        "=" * 68,
        "  ClipJoin MCP Server is LIVE!",
        "=" * 68,
        f"  Streamable HTTP MCP URL : {mcp_url}",
        f"  Legacy SSE MCP URL      : {sse_url}",
        f"  Health Check            : {base_url.rstrip('/')}/health",
        f"  Bearer Token            : {auth_token if auth_token else '(auth disabled)'}",
        "",
        "  Paste into your AI Agent MCP configuration:",
        json.dumps({"mcpServers": {"clipjoin": cfg}}, indent=2),
        "=" * 68,
        "",
    ]
    sys.stderr.write("\n".join(banner) + "\n")
    sys.stderr.flush()


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp_server.py",
        description="ClipJoin MCP Server (stdio, Streamable HTTP + SSE, and Cloudflared tunnel for Termux & PC).",
    )
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path.cwd(),
        help="ClipJoin project/workspace directory (default: current directory).",
    )
    parser.add_argument(
        "--http",
        action="store_true",
        help="Run over Streamable HTTP (/mcp) + Legacy SSE (/sse) instead of stdio.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Bind host for --http mode (default: 127.0.0.1; keep 127.0.0.1 when using cloudflared).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8765,
        help="Bind port for --http mode (default: 8765).",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("CLIPJOIN_MCP_TOKEN", ""),
        help="Bearer auth token for --http mode (or set CLIPJOIN_MCP_TOKEN). Auto-generated if --tunnel is used.",
    )
    parser.add_argument(
        "--no-auth",
        action="store_true",
        help="Disable bearer token authentication in --http mode (only recommended on trusted localhost).",
    )
    parser.add_argument(
        "--tunnel",
        "--cloudflared",
        dest="tunnel",
        action="store_true",
        help="Automatically launch a Cloudflare Tunnel (cloudflared) to expose this MCP server over HTTPS.",
    )
    parser.add_argument(
        "--tunnel-token",
        default=os.environ.get("CLOUDFLARED_TUNNEL_TOKEN", ""),
        help="Optional Cloudflare Zero Trust named tunnel token (for a permanent custom domain instead of trycloudflare.com).",
    )
    parser.add_argument(
        "--public-url",
        default="",
        help="Optional public base URL (e.g., https://mcp.yourdomain.com) when running a named tunnel.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    work_dir = args.dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)

    # If user passed --tunnel without --http, automatically enable --http
    http_mode = bool(args.http or args.tunnel)

    auth_token: str | None = None
    if http_mode and not args.no_auth:
        if args.token.strip():
            auth_token = args.token.strip()
        elif args.tunnel or args.host not in ("127.0.0.1", "localhost"):
            auth_token = secrets.token_urlsafe(24)

    public_url = args.public_url.strip() or (f"http://{args.host}:{args.port}" if http_mode and not args.tunnel else None)
    backend = ClipJoinMCPBackend(work_dir=work_dir, public_base_url=public_url, auth_token=auth_token)
    protocol = MCPProtocolHandler(backend)

    if not http_mode:
        return run_stdio_server(protocol)

    handler_cls = make_http_handler(protocol, auth_token)
    httpd = ThreadingHTTPServer((args.host, args.port), handler_cls)
    actual_port = httpd.server_address[1]
    if not args.tunnel and not args.public_url:
        backend.set_public_base_url(f"http://{args.host}:{actual_port}")
        _print_connection_banner(f"http://{args.host}:{actual_port}", auth_token)
    elif args.public_url:
        _print_connection_banner(args.public_url, auth_token)

    cf_proc: subprocess.Popen[str] | None = None
    if args.tunnel:
        try:
            cf_proc = start_cloudflared_tunnel(
                local_port=actual_port,
                backend=backend,
                auth_token=auth_token,
                tunnel_token=args.tunnel_token.strip() or None,
            )
        except RuntimeError as exc:
            sys.stderr.write(f"[clipjoin-mcp] ERROR: {exc}\n")
            httpd.server_close()
            return 1

    def _shutdown(signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, _shutdown)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        sys.stderr.write("\n[clipjoin-mcp] Shutting down...\n")
    finally:
        httpd.server_close()
        if cf_proc is not None and cf_proc.poll() is None:
            cf_proc.terminate()
            try:
                cf_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cf_proc.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
