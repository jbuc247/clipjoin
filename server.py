#!/usr/bin/env python3
"""Local Python bridge server for ClipJoin Studio (runs on PC and Termux).

Serves index.html and connects the browser UI directly to clipjoin.py + FFmpeg
for real MP4 rendering, file uploads, FFmpeg silence detection, and Gallery export.
Uses only the Python standard library alongside clipjoin.py.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
import sys
import threading
import time
import subprocess
import urllib.parse
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image

import clipjoin

BASE_DIR = Path(__file__).resolve().parent
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".3gp"}
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS | IMAGE_EXTS

JOBS_LOCK = threading.Lock()
JOBS: dict[str, dict[str, Any]] = {}
STRIP_LOCK = threading.Lock()
STRIP_CACHE: dict[tuple[str, int, float, float, int], bytes] = {}


def safe_filename(raw: str) -> str:
    """Sanitize a filename so it stays strictly inside BASE_DIR."""
    name = Path(raw).name.strip()
    name = re.sub(r"[\x00-\x1f/\\]", "", name)
    if not name or name in {".", ".."} or name.startswith("."):
        raise ValueError("Invalid filename.")
    return name


def media_kind(path: Path) -> str | None:
    ext = path.suffix.lower()
    if ext in VIDEO_EXTS:
        return "video"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in IMAGE_EXTS:
        return "image"
    return None


def probe_image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as im:
        w, h = im.size
        im.verify()
    return w, h


def build_filmstrip(video_path: Path, start: float, end: float, count: int) -> bytes:
    """Generate a tiled horizontal JPEG contact strip for timeline clip previews."""
    st = video_path.stat()
    start = max(0.0, round(start, 2))
    dur = max(0.1, round(end - start, 2))
    count = max(1, min(12, count))
    key = (video_path.name, st.st_mtime_ns, start, round(start + dur, 2), count)
    with STRIP_LOCK:
        cached = STRIP_CACHE.get(key)
        if cached is not None:
            return cached

    ffmpeg = clipjoin.check_tool("ffmpeg")
    fps_val = max(0.05, count / dur)
    vf = (
        f"fps={fps_val:.4f},"
        f"scale=120:68:force_original_aspect_ratio=increase,"
        f"crop=120:68,"
        f"tile={count}x1"
    )
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{dur:.3f}",
        "-i",
        str(video_path),
        "-vf",
        vf,
        "-frames:v",
        "1",
        "-q:v",
        "6",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        # Fallback: single frame thumbnail
        fb = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error",
                "-ss", f"{start:.3f}", "-i", str(video_path),
                "-vf", "scale=120:68:force_original_aspect_ratio=increase,crop=120:68",
                "-frames:v", "1", "-q:v", "6", "-f", "image2pipe", "-vcodec", "mjpeg", "-",
            ],
            capture_output=True,
        )
        if fb.returncode != 0 or not fb.stdout:
            raise clipjoin.ClipJoinError("Could not generate filmstrip thumbnail.")
        jpg = fb.stdout
    else:
        jpg = proc.stdout

    with STRIP_LOCK:
        if len(STRIP_CACHE) >= 64:
            STRIP_CACHE.pop(next(iter(STRIP_CACHE)))
        STRIP_CACHE[key] = jpg
    return jpg


def list_workspace_media(work_dir: Path) -> list[dict[str, Any]]:
    """List video, audio, and image files in work_dir with metadata."""
    items: list[dict[str, Any]] = []
    for entry in sorted(work_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file() or entry.name.startswith("."):
            continue
        kind = media_kind(entry)
        if not kind:
            continue
        dur = 0.0
        img_w = 0
        img_h = 0
        try:
            if kind == "image":
                img_w, img_h = probe_image_size(entry)
            else:
                probe = clipjoin.probe_media(entry)
                dur = round(clipjoin.get_stream_duration(probe, kind, entry), 2)
        except Exception:  # noqa: BLE001
            continue
        item: dict[str, Any] = {
            "name": entry.name,
            "kind": kind,
            "size": entry.stat().st_size,
            "dur": dur,
            "url": "/media/" + urllib.parse.quote(entry.name),
        }
        if kind == "image":
            item["width"] = img_w
            item["height"] = img_h
        items.append(item)
    return items


def list_sfx_files(work_dir: Path) -> list[dict[str, Any]]:
    """List built-in and workspace SFX stingers (sfx/*.wav, *.mp3)."""
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for folder in (work_dir / "sfx", BASE_DIR / "sfx"):
        if not folder.is_dir():
            continue
        for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file() or entry.name.startswith("."):
                continue
            if media_kind(entry) != "audio" or entry.name in seen:
                continue
            dur = 0.5
            try:
                probe = clipjoin.probe_media(entry)
                dur = round(clipjoin.get_stream_duration(probe, "audio", entry), 2)
            except Exception:  # noqa: BLE001
                pass
            seen.add(entry.name)
            label = entry.stem.replace("_", " ").replace("-", " ").title()
            items.append(
                {
                    "name": entry.name,
                    "label": label,
                    "file": f"sfx/{entry.name}",
                    "dur": dur,
                    "url": "/sfx/" + urllib.parse.quote(entry.name),
                }
            )
    return items


def safe_project_slug(raw: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", raw.strip().lower()).strip("_")
    if not slug:
        slug = "project"
    return slug[:60]


def list_saved_projects(work_dir: Path) -> list[dict[str, Any]]:
    """List saved JSON projects inside work_dir/projects/."""
    proj_dir = work_dir / "projects"
    if not proj_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for entry in sorted(proj_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            raw = json.loads(entry.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            proj = raw.get("project", raw)
            name = str(raw.get("name") or entry.stem.replace("_", " ").title())
            w = int(proj.get("width", 1920) or 1920)
            h = int(proj.get("height", 1080) or 1080)
            ratio = "9:16" if h > w else ("1:1" if w == h else "16:9")
            clips = len(proj.get("segments", [])) if isinstance(proj.get("segments"), list) else 0
            out.append(
                {
                    "id": entry.stem,
                    "name": name,
                    "aspect": ratio,
                    "clips": clips,
                    "updated": int(entry.stat().st_mtime),
                }
            )
        except Exception:  # noqa: BLE001
            continue
    return out


def termux_gallery_dir() -> Path | None:
    """Return Termux Movies folder if termux-setup-storage has been run."""
    movies = Path.home() / "storage" / "movies"
    if movies.is_dir():
        return movies
    shared = Path.home() / "storage" / "shared" / "Movies"
    if shared.is_dir():
        return shared
    return None


def run_render_job(job_id: str, project_path: Path, preview: bool) -> None:
    started = time.monotonic()
    try:
        out_path = clipjoin.render_project(project_path, preview=preview)
        elapsed = round(time.monotonic() - started, 2)
        size = out_path.stat().st_size if out_path.is_file() else 0
        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "status": "done",
                    "output": out_path.name,
                    "output_url": "/media/" + urllib.parse.quote(out_path.name) + f"?v={int(time.time())}",
                    "download_url": "/api/download/" + urllib.parse.quote(out_path.name),
                    "size_bytes": size,
                    "elapsed_sec": elapsed,
                    "error": None,
                }
            )
    except Exception as exc:  # noqa: BLE001
        elapsed = round(time.monotonic() - started, 2)
        with JOBS_LOCK:
            JOBS[job_id].update(
                {
                    "status": "error",
                    "elapsed_sec": elapsed,
                    "error": str(exc),
                }
            )


def make_handler(work_dir: Path) -> type[BaseHTTPRequestHandler]:
    class ClipJoinHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            sys.stderr.write(f"[ClipJoin] {self.address_string()} - {fmt % args}\n")

        def send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def serve_file_with_ranges(self, file_path: Path, download: bool = False) -> None:
            if not file_path.is_file():
                self.send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
                return

            file_size = file_path.stat().st_size
            ctype, _ = mimetypes.guess_type(str(file_path))
            ctype = ctype or "application/octet-stream"

            range_header = self.headers.get("Range")
            start = 0
            end = file_size - 1
            status = HTTPStatus.OK

            if range_header and not download:
                m = re.match(r"bytes=(\d*)-(\d*)", range_header.strip())
                if m:
                    s_str, e_str = m.groups()
                    if s_str:
                        start = int(s_str)
                        end = int(e_str) if e_str else file_size - 1
                    elif e_str:
                        suffix = int(e_str)
                        start = max(0, file_size - suffix)
                        end = file_size - 1
                    if start >= file_size or start > end:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    end = min(end, file_size - 1)
                    status = HTTPStatus.PARTIAL_CONTENT

            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-cache")
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            if download:
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="{file_path.name}"',
                )
            self.end_headers()

            if self.command == "HEAD":
                return

            with file_path.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(65536, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break
                    remaining -= len(chunk)

        def do_HEAD(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path.startswith("/media/"):
                try:
                    name = safe_filename(urllib.parse.unquote(parsed.path[len("/media/"):]))
                except ValueError:
                    self.send_response(HTTPStatus.BAD_REQUEST)
                    self.end_headers()
                    return
                self.serve_file_with_ranges(work_dir / name)
            else:
                self.send_response(HTTPStatus.NOT_FOUND)
                self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path in {"/", "/index.html"}:
                index_file = BASE_DIR / "index.html"
                if not index_file.is_file():
                    self.send_json({"error": "index.html not found"}, HTTPStatus.NOT_FOUND)
                    return
                body = index_file.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if path == "/api/status":
                has_ffmpeg = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
                has_font = False
                try:
                    clipjoin.find_poppins_bold(work_dir)
                    has_font = True
                except clipjoin.ClipJoinError:
                    has_font = False

                saved_project = None
                proj_file = work_dir / "project.json"
                if proj_file.is_file():
                    try:
                        saved_project = json.loads(proj_file.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        saved_project = None

                self.send_json(
                    {
                        "connected": True,
                        "cwd": str(work_dir),
                        "has_ffmpeg": has_ffmpeg,
                        "has_font": has_font,
                        "has_gallery": termux_gallery_dir() is not None,
                        "files": list_workspace_media(work_dir),
                        "sfx_files": list_sfx_files(work_dir),
                        "saved_projects": list_saved_projects(work_dir),
                        "project": saved_project,
                    }
                )
                return

            if path == "/api/projects":
                self.send_json({"projects": list_saved_projects(work_dir)})
                return

            if path.startswith("/api/projects/"):
                try:
                    slug = safe_project_slug(urllib.parse.unquote(path[len("/api/projects/"):]))
                    target = work_dir / "projects" / f"{slug}.json"
                    if not target.is_file():
                        self.send_json({"error": "Saved project not found"}, HTTPStatus.NOT_FOUND)
                        return
                    raw = json.loads(target.read_text(encoding="utf-8"))
                    self.send_json(raw)
                except Exception as exc:  # noqa: BLE001
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path.startswith("/sfx/"):
                try:
                    name = safe_filename(urllib.parse.unquote(path[len("/sfx/"):]))
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                sfx_target = work_dir / "sfx" / name
                if not sfx_target.is_file():
                    sfx_target = BASE_DIR / "sfx" / name
                self.serve_file_with_ranges(sfx_target, download=False)
                return

            if path.startswith("/api/render/"):
                job_id = path[len("/api/render/"):].strip("/")
                with JOBS_LOCK:
                    job = JOBS.get(job_id)
                if not job:
                    self.send_json({"error": "Unknown render job"}, HTTPStatus.NOT_FOUND)
                    return
                self.send_json(job)
                return

            if path.startswith("/api/filmstrip/"):
                try:
                    name = safe_filename(urllib.parse.unquote(path[len("/api/filmstrip/"):]))
                    target = work_dir / name
                    if not target.is_file() or media_kind(target) != "video":
                        self.send_json({"error": "Video not found"}, HTTPStatus.NOT_FOUND)
                        return
                    qs = urllib.parse.parse_qs(parsed.query)
                    start = float(qs.get("start", ["0"])[0])
                    end = float(qs.get("end", ["5"])[0])
                    count = int(qs.get("count", ["6"])[0])
                    jpg = build_filmstrip(target, start, end, count)
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(jpg)))
                    self.send_header("Cache-Control", "public, max-age=3600")
                    self.end_headers()
                    self.wfile.write(jpg)
                except Exception as exc:  # noqa: BLE001
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path.startswith("/media/"):
                try:
                    name = safe_filename(urllib.parse.unquote(path[len("/media/"):]))
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self.serve_file_with_ranges(work_dir / name, download=False)
                return

            if path.startswith("/api/download/"):
                try:
                    name = safe_filename(urllib.parse.unquote(path[len("/api/download/"):]))
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                self.serve_file_with_ranges(work_dir / name, download=True)
                return

            self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path

            if path == "/api/upload":
                qs = urllib.parse.parse_qs(parsed.query)
                raw_name = self.headers.get("X-Filename") or (qs.get("name", [""])[0])
                try:
                    name = safe_filename(urllib.parse.unquote(raw_name))
                except ValueError as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                ext = Path(name).suffix.lower()
                if ext not in MEDIA_EXTS:
                    self.send_json(
                        {"error": "Supported files: video, audio, and PNG/JPG/WebP images."},
                        HTTPStatus.BAD_REQUEST,
                    )
                    return

                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0:
                    self.send_json({"error": "Empty upload body."}, HTTPStatus.BAD_REQUEST)
                    return

                dest = work_dir / name
                tmp = work_dir / f".upload_{uuid.uuid4().hex}{ext}"
                img_w = 0
                img_h = 0
                dur = 0.0
                try:
                    remaining = length
                    with tmp.open("wb") as out:
                        while remaining > 0:
                            chunk = self.rfile.read(min(65536, remaining))
                            if not chunk:
                                break
                            out.write(chunk)
                            remaining -= len(chunk)
                    kind = media_kind(tmp)
                    assert kind is not None
                    if kind == "image":
                        img_w, img_h = probe_image_size(tmp)
                    else:
                        probe = clipjoin.probe_media(tmp)
                        dur = round(clipjoin.get_stream_duration(probe, kind, tmp), 2)
                    os.replace(tmp, dest)
                except Exception as exc:  # noqa: BLE001
                    if tmp.exists():
                        tmp.unlink(missing_ok=True)
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return

                resp_item: dict[str, Any] = {
                    "name": dest.name,
                    "kind": kind,
                    "size": dest.stat().st_size,
                    "dur": dur,
                    "url": "/media/" + urllib.parse.quote(dest.name),
                }
                if kind == "image":
                    resp_item["width"] = img_w
                    resp_item["height"] = img_h
                self.send_json(resp_item)
                return

            if path == "/api/pauses":
                try:
                    data = self.read_json_body()
                    name = safe_filename(str(data.get("file", "")))
                    audio_path = work_dir / name
                    pauses = clipjoin.detect_pauses(audio_path)
                    self.send_json(
                        {
                            "file": name,
                            "pauses": [
                                {"start": round(s, 2), "end": round(e, 2), "dur": round(d, 2)}
                                for s, e, d in pauses
                            ],
                        }
                    )
                except (ValueError, clipjoin.ClipJoinError) as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/save":
                try:
                    data = self.read_json_body()
                    project = data.get("project", data)
                    proj_path = work_dir / "project.json"
                    proj_path.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")
                    self.send_json({"saved": str(proj_path)})
                except (ValueError, OSError) as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/projects":
                try:
                    data = self.read_json_body()
                    name = str(data.get("name", "")).strip() or "Untitled Project"
                    project = data.get("project")
                    if not isinstance(project, dict):
                        raise ValueError("Missing 'project' object.")
                    slug = safe_project_slug(name)
                    proj_dir = work_dir / "projects"
                    proj_dir.mkdir(exist_ok=True)
                    dest = proj_dir / f"{slug}.json"
                    dest.write_text(
                        json.dumps({"id": slug, "name": name, "project": project}, indent=2) + "\n",
                        encoding="utf-8",
                    )
                    self.send_json({"saved": slug, "projects": list_saved_projects(work_dir)})
                except (ValueError, OSError) as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/render":
                try:
                    data = self.read_json_body()
                    project = data.get("project")
                    preview = bool(data.get("preview", False))
                    if not isinstance(project, dict):
                        raise ValueError("Missing 'project' object.")
                    proj_path = work_dir / "project.json"
                    proj_path.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")
                    # Pre-validate synchronously so bad inputs fail fast with a clear message
                    clipjoin.load_and_validate_project(proj_path)
                except (ValueError, OSError, clipjoin.ClipJoinError) as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return

                job_id = uuid.uuid4().hex[:12]
                with JOBS_LOCK:
                    JOBS[job_id] = {
                        "job_id": job_id,
                        "status": "running",
                        "preview": preview,
                        "output": project.get("output", ""),
                        "error": None,
                    }
                worker = threading.Thread(
                    target=run_render_job,
                    args=(job_id, proj_path, preview),
                    daemon=True,
                )
                worker.start()
                self.send_json({"job_id": job_id, "status": "running"}, HTTPStatus.ACCEPTED)
                return

            if path == "/api/save-to-gallery":
                try:
                    data = self.read_json_body()
                    name = safe_filename(str(data.get("file", "")))
                    src = work_dir / name
                    if not src.is_file():
                        raise ValueError(f"Rendered file '{name}' not found.")
                    gal = termux_gallery_dir()
                    if not gal:
                        raise ValueError(
                            "Termux Movies folder not found. Run 'termux-setup-storage' first."
                        )
                    dest = gal / name
                    shutil.copy2(src, dest)
                    self.send_json({"saved_to": str(dest)})
                except (ValueError, OSError) as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return

            self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/media/"):
                try:
                    name = safe_filename(urllib.parse.unquote(path[len("/api/media/"):]))
                    target = work_dir / name
                    if target.suffix.lower() not in MEDIA_EXTS:
                        raise ValueError("Can only delete media files.")
                    if target.is_file():
                        target.unlink()
                    self.send_json({"deleted": name})
                except (ValueError, OSError) as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            if path.startswith("/api/projects/"):
                try:
                    slug = safe_project_slug(urllib.parse.unquote(path[len("/api/projects/"):]))
                    target = work_dir / "projects" / f"{slug}.json"
                    if target.is_file():
                        target.unlink()
                    self.send_json({"deleted": slug, "projects": list_saved_projects(work_dir)})
                except (ValueError, OSError) as exc:
                    self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
                return
            self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return ClipJoinHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="server.py",
        description="Run ClipJoin Studio locally with Python + FFmpeg rendering.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Local port to listen on (default: 8000).",
    )
    parser.add_argument(
        "--dir",
        default=str(BASE_DIR),
        help="Project folder containing clips, voiceover, and project.json (default: script folder).",
    )
    args = parser.parse_args(argv)
    work_dir = Path(args.dir).resolve()
    if not work_dir.is_dir():
        print(f"Error: project directory not found: {work_dir}", file=sys.stderr)
        return 1

    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(work_dir))
    url = f"http://127.0.0.1:{args.port}"
    print(f"ClipJoin Studio (Python + FFmpeg) running at: {url}")
    print(f"Project folder: {work_dir}")
    print("Open that URL in your browser. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping ClipJoin Studio server.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
