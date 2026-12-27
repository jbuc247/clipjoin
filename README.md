# ClipJoin

Command-line Python tool that trims and joins video clips, adds timed text overlays and a normalised voiceover, and exports a finished MP4. Runs on PC and Android (Termux) using only Pillow and the Python standard library alongside FFmpeg.

## Setup

### Termux (Android)

```bash
pkg update
pkg install python ffmpeg python-pillow
termux-setup-storage
```

### PC (Linux / macOS / Windows)

Install Python 3 and FFmpeg (with `ffmpeg` and `ffprobe` on `PATH`), then install Pillow:

```bash
pip install pillow
```

### Font

Place `Poppins-Bold.ttf` in the `fonts/` folder (included in `fonts/Poppins-Bold.ttf`).

## Usage

Render a project at `1920x1080`, `24 fps` (`libx264`, CRF 18, `yuv420p`, AAC 192 kbps @ 48 kHz, `+faststart`):

```bash
python clipjoin.py project.json
```

Render a faster `640x360` preview (scaling text positions, sizes, and shadows to match):

```bash
python clipjoin.py project.json --preview
```

Override the output path on the command line:

```bash
python clipjoin.py project.json --preview -o preview.mp4
```

List silences in a voiceover track (`silencedetect`, `-35 dB`, `0.2 s`) to help time captions:

```bash
python clipjoin.py --pauses voice.mp3
```
