# ClipJoin MCP Server (AI Agent Control on Termux & PC + Cloudflared)

`mcp_server.py` turns **ClipJoin** into a full **Model Context Protocol (MCP)** server with **zero extra Python packages** (Python 3 stdlib + your existing Pillow & FFmpeg install).

Any MCP-compatible AI agent (Claude Desktop, Cursor, Antigravity, Gemini CLI, ChatGPT MCP, or custom agents) can inspect your media, detect voiceover pauses, design ads with gradient cards / Ken Burns photos / transitions / CTA pills / SFX, save projects that open directly in ClipJoin Studio, render MP4s, and even save finished videos straight to your Android Phone Gallery!

---

## 1. Quick Start on Android (Termux) + Cloudflared (Remote AI Agents)

Install `cloudflared` once in Termux:

```bash
pkg update
pkg install -y cloudflared
```

Start ClipJoin MCP with an automatic **Cloudflare Quick Tunnel**:

```bash
cd ~/clipjoin
python mcp_server.py --http --tunnel
```

What happens automatically:
1. Starts the MCP HTTP + SSE server locally on `127.0.0.1:8765`.
2. Auto-generates a strong **Bearer Token** so only your AI agent can access your phone.
3. Launches `cloudflared tunnel --url http://127.0.0.1:8765` and prints your live HTTPS URL (`https://<random>.trycloudflare.com/mcp`) plus a ready-to-paste MCP client JSON snippet!

Example output in Termux:
```json
{
  "mcpServers": {
    "clipjoin": {
      "url": "https://example-slug.trycloudflare.com/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_AUTO_GENERATED_TOKEN"
      }
    }
  }
}
```

### Custom Token, Folder, or Permanent Cloudflare Domain
```bash
# Use your own memorable token and a specific project folder
python mcp_server.py --http --tunnel --dir ~/storage/movies/my-ads --token my-secret-token

# Or run a permanent Cloudflare Zero Trust named tunnel (fixed custom domain)
python mcp_server.py --http --tunnel \
  --tunnel-token "$CLOUDFLARED_TUNNEL_TOKEN" \
  --public-url https://clipjoin-mcp.yourdomain.com \
  --token my-secret-token
```

### Two-Terminal Manual Cloudflared Mode (Optional)
If you prefer running `cloudflared` in a separate Termux session:
```bash
# Terminal 1
python mcp_server.py --http --port 8765 --token my-secret-token

# Terminal 2
cloudflared tunnel --url http://127.0.0.1:8765
```

---

## 2. Local Stdio Mode (PC or Local Termux AI Agent — No Tunnel Needed)

For local AI agents running on the same machine (Claude Desktop, Cursor, Antigravity, Gemini CLI):

```json
{
  "mcpServers": {
    "clipjoin": {
      "command": "python",
      "args": ["/absolute/path/to/clipjoin/mcp_server.py", "--dir", "/absolute/path/to/clipjoin"]
    }
  }
}
```

---

## 3. Supported Endpoints (`--http` Mode)

| Endpoint | Transport / Purpose | Auth Required |
| :--- | :--- | :---: |
| `POST /mcp` | **Modern MCP Streamable HTTP** (`2025-03-26`) | Yes (Bearer token) |
| `GET /sse` + `POST /messages` | **Legacy MCP HTTP+SSE** (`2024-11-05`) | Yes (Bearer token) |
| `GET /download/<file.mp4>` | Direct MP4 download link returned after render | Yes (Bearer header or `?token=...`) |
| `GET /health` | Liveness check (`{"status": "ok"}`) | No |

---

## 4. Available MCP Tools (12 Tools) & Resources (3 Resources)

| Tool | What It Lets Your AI Agent Do |
| :--- | :--- |
| `clipjoin_status` | Verify FFmpeg, ffprobe, Pillow, `cloudflared`, font, Termux gallery, and file counts |
| `clipjoin_list_media` | List workspace videos, photos, logos, audio files (with durations/sizes) and built-in SFX |
| `clipjoin_probe_media` | Inspect exact resolution, fps, codecs, and duration of any clip or rendered MP4 |
| `clipjoin_list_projects` | List saved `projects/*.json` files and built-in ad templates (`flash_sale`, `service_promo`, `square_kinetic`) |
| `clipjoin_get_project` | Read any saved project or built-in template JSON |
| `clipjoin_save_project` | Save a project to `projects/<slug>.json` (immediately visible inside ClipJoin Studio's Projects tab) |
| `clipjoin_delete_project` | Delete a saved project |
| `clipjoin_validate_project` | Validate clips, paths, and timings via `clipjoin.py` without rendering |
| `clipjoin_create_ad` | One-step build + validate + save + optional `preview` or `full` render of a full motion-graphics ad |
| `clipjoin_render` | Render any saved project, template, or raw JSON into `preview` or `full` MP4 (returns `download_url` in HTTP/tunnel mode) |
| `clipjoin_detect_pauses` | Run FFmpeg `-35 dB` silence detection on any voiceover file |
| `clipjoin_save_to_gallery` | Copy a rendered MP4 into Android's `Movies/ClipJoin/` gallery folder (Termux) |

**MCP Resources:**
- `clipjoin://schema` — Complete `project.json` schema, canvas presets, valid transitions, Ken Burns motions, color looks, and animations.
- `clipjoin://status` — Live workspace & toolchain status JSON.
- `clipjoin://templates` — Full built-in starter ad templates.

---

## 5. Security Best Practices

- **Keep authentication enabled** whenever using `--tunnel` (enabled automatically with a random 32-character bearer token). Only use `--no-auth` on trusted localhost testing.
- **Bind host stays `127.0.0.1`:** `cloudflared` connects locally to `127.0.0.1:8765`, so your local Wi-Fi network cannot access the port directly.
- **Workspace sandboxing:** All filenames and project slugs are strictly validated against directory traversal (`../`).
