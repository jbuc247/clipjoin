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

Then open **http://127.0.0.1:8000** in Chrome on your phone (or PC).

### Organized Studio Layout
The left panel is split into three clean tabs (`Media` | `Motion` | `Projects`) and the right Inspector uses collapsible sections so both desktop and mobile (`< 900 px`) stay uncluttered:

- **Media tab:** Auto-detects or uploads videos, photos (JPG/PNG/WebP), transparent logos, voiceover (`-35 dB` silence detection + one-tap Voice Cleanup), and looping background music with volume & fades.
- **Motion tab:**
  - **Text & Logo Motion Animations:** Choose enter animations (`Fade`, `Slide Up/Down/Left/Right`, `Pop`, `Zoom`, `None`), exit styles (`Cut`, `Fade`, `Slide Down`), and duration — previewed live and rendered smoothly in FFmpeg.
  - **CTA Pill Buttons & Highlight Boxes:** One-tap presets (`CTA Pill Button`, `Offer Badge`, `Headline`, `Brand Title`) plus custom text color, box fill color, opacity, corner radius, and padding.
  - **Animated Brand / Gradient Cards:** Add 2-color gradient motion backgrounds (`Sunset`, `Midnight`, `Warm Ad`, `Emerald`) with Ken Burns camera drift — build complete motion-graphics ads with zero video footage.
  - **Photo-to-Motion (Ken Burns):** Add any photo directly to the Video track (`+ Video`) and animate it with `Zoom In`, `Zoom Out`, `Pan Left`, `Pan Right`, or `Pan Up`.
  - **Sound Effects (SFX) Track:** 4 bundled WAV stingers in `sfx/` (`whoosh`, `pop`, `ding`, `riser`) plus custom audio uploads, draggable on their own timeline lane and mixed into the final MP4 with a broadcast limiter.
- **Projects tab:**
  - **Reusable Ad Templates:** Start instantly with `Flash Sale Ad (9:16)`, `Service Promo (16:9)`, `Square Kinetic Ad (1:1)`, or `Blossom Ad (15s)`.
  - **Saved Projects:** Save, reopen, and delete projects on disk (`projects/*.json`) via `server.py` — no browser storage required.
- **CapCut-Style Timeline & Visual Polish:**
  - **Smooth Scene Transitions (`xfade`):** Tap the transition pill between any two clips to switch between `Cut`, `Fade`, `Fade Black`, `Fade White`, `Slide Left/Right`, `Wipe Left/Right`, `Zoom In`, and `Dissolve` (`0.15–1.5 s`).
  - **Clip Speed (`0.5×`–`2×`), Color Looks & Dim Overlay:** Apply `Vibrant`, `Warm`, `Cinematic`, `B&W`, or `Darken` looks plus a `0–70%` dim overlay so headlines always pop.
  - **Per-Clip Original Audio:** Keep or mute each video clip's original audio with a per-clip volume (dB) slider.
  - **Pro Timeline Controls:** Split at the playhead (`✂ Split` or `S`), drag to reorder, trim handles, FFmpeg filmstrips, `16:9` / `9:16` / `1:1` aspect ratios, and any video length.
- Click **Render / Export → Render MP4** to render directly with Python + FFmpeg, preview inline, and tap **Save to Phone Gallery** (on Termux) or **Download MP4**.

*(You can also open `index.html` standalone without `server.py` to edit and copy `project.json`.)*

## Option 2: Command-Line Only (`clipjoin.py`)

```bash
# Full render (respects aspect ratio, motion animations, transitions, SFX, looks)
python clipjoin.py project.json

# Fast draft preview render (640x360 for 16:9, proportional for 9:16 and 1:1)
python clipjoin.py project.json --preview -o preview.mp4

# List silences in a voiceover (-35 dB, >= 0.2 s)
python clipjoin.py --pauses voice.mp3
```

## Option 3: AI Agent MCP Server (Termux + Cloudflared)

Control ClipJoin directly from any MCP-compatible AI agent (Claude Desktop, Cursor, Antigravity, Gemini CLI, or remote cloud agents) using zero extra Python dependencies:

```bash
# Local stdio MCP (same machine / local AI agent)
python mcp_server.py

# Remote HTTPS MCP on Android Termux via Cloudflare Tunnel (auto-generates Bearer token)
pkg install -y cloudflared
python mcp_server.py --http --tunnel
```

See **[MCP.md](MCP.md)** for full Termux + Cloudflared instructions, permanent named tunnels, client JSON configs, and all 12 MCP tools.
