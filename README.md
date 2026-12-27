# ClipJoin & ClipJoin Studio

ClipJoin trims and joins video clips, adds timed Poppins Bold text overlays and a normalised voiceover, and exports one finished MP4 (`libx264` CRF 18, `yuv420p`, `24 fps`, AAC `192 kbps` @ `48 kHz`, `-14 LUFS`, `-1.5 dB` true peak, `+faststart`).

Runs on **Android (Termux)** and **PC** using only **Pillow**, **FFmpeg**, and the **Python standard library**.

## Setup

### Termux (Android)

```bash
pkg update
pkg install -y git python ffmpeg python-pillow
termux-setup-storage

git clone https://github.com/jbuc247/clipjoin.git
cd clipjoin
```

### PC (Linux / macOS / Windows)

Install Python 3 and FFmpeg (with `ffmpeg` and `ffprobe` on `PATH`), then:

```bash
pip install pillow
```

## Option 1: ClipJoin Studio (Browser Editor + Python + FFmpeg)

Start the local Python studio server in Termux (or on your PC):

```bash
python server.py
```

Then open **http://127.0.0.1:8000** in Chrome on your phone (or PC):

- Clips, voiceover, music, and PNG/JPG/WebP logo files in the `clipjoin/` folder are auto-detected and linked.
- Upload video, audio, or image/logo overlays right from your phone's storage in the browser.
- **CapCut-style timeline:** Split clips at the playhead (`✂ Split` or `S`), drag clips to reorder, trim with drag handles, view real FFmpeg filmstrip thumbnails inside clips, pan/zoom video directly on the preview canvas, and build videos of **any length** (no 15 s cap).
- **Aspect ratios:** Switch between **16:9** (`1920×1080`), **9:16** (`1080×1920` Reels/TikTok/Shorts), and **1:1** (`1080×1080`) with proportional fast draft previews.
- **Audio & voice:** Place captions using real FFmpeg silence detection (`-35 dB`, `0.2 s`), toggle **One-tap Voice Cleanup** (highpass/lowpass + denoise + compression), and mix a looping **Background Music** track with volume (dB) and fade-in/out.
- **Logo / Image overlays:** Drag and resize transparent PNG/JPG/WebP logos directly on the preview frame with centre snap guides and opacity/timing controls.
- Click **Render / Export → Render MP4** to render directly with Python + FFmpeg, preview inline, and tap **Save to Phone Gallery** (on Termux) or **Download MP4**.

*(You can also open `index.html` standalone without `server.py` to edit and copy `project.json`.)*

## Option 2: Command-Line Only (`clipjoin.py`)

```bash
# Full 1920x1080 render
python clipjoin.py project.json

# Fast 640x360 preview render
python clipjoin.py project.json --preview -o preview.mp4

# List silences in a voiceover (-35 dB, >= 0.2 s)
python clipjoin.py --pauses voice.mp3
```
