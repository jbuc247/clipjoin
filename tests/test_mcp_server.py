#!/usr/bin/env python3
"""Automated unit & E2E tests for ClipJoin MCP Server (stdio, Streamable HTTP, SSE, Auth, Cloudflared)."""

from __future__ import annotations

import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import mcp_server  # noqa: E402


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestClipJoinMCP(unittest.TestCase):
    def test_stdio_protocol_and_real_ad_render(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "mcp_server.py"), "--dir", td],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(ROOT),
            )
            assert proc.stdin and proc.stdout

            def rpc(payload: dict) -> dict:
                proc.stdin.write(json.dumps(payload) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                self.assertTrue(line, "Expected JSON-RPC response line on stdout")
                return json.loads(line)

            try:
                # 1. Initialize
                init = rpc({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test", "version": "1.0"}},
                })
                self.assertEqual(init["result"]["serverInfo"]["name"], "clipjoin-mcp")
                self.assertEqual(init["result"]["protocolVersion"], "2025-03-26")

                # Notification (no response expected)
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
                proc.stdin.flush()

                # 2. List tools & schema resource
                tools = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                names = {t["name"] for t in tools["result"]["tools"]}
                self.assertIn("clipjoin_create_ad", names)
                self.assertIn("clipjoin_render", names)
                self.assertIn("clipjoin_detect_pauses", names)

                schema = rpc({
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "resources/read",
                    "params": {"uri": "clipjoin://schema"},
                })
                schema_doc = json.loads(schema["result"]["contents"][0]["text"])
                self.assertIn("slideleft", schema_doc["valid_transitions"])
                self.assertIn("pop", schema_doc["valid_anim_in"])

                # 3. Create & render a real zero-footage motion-graphics ad (preview mode)
                created = rpc({
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "clipjoin_create_ad",
                        "arguments": {
                            "name": "MCP Demo Ad",
                            "aspect": "9:16",
                            "output": "mcp_demo_ad.mp4",
                            "render_mode": "preview",
                            "segments": [
                                {"type": "card", "duration": 2.5, "color1": "#111827", "color2": "#1db954", "angle": 135, "motion": "zoom_in"},
                            ],
                            "texts": [
                                ["AI POWERED", 540, 820, 88, 0.2, 2.3, {"color": "#ffffff", "anim_in": "slide_up"}],
                                ["BUY NOW", 540, 1020, 48, 0.5, 2.3, {"color": "#101412", "bg": "#1db954", "radius": 40, "anim_in": "pop"}],
                            ],
                            "sfx": [{"file": "pop.wav", "start": 0.5, "volume_db": -6}],
                        },
                    },
                })
                self.assertFalse(created["result"]["isError"], created)
                data = json.loads(created["result"]["content"][0]["text"])
                self.assertTrue(data["saved"]["saved"])
                self.assertTrue(data["render"]["rendered"])
                self.assertEqual(data["render"]["media"]["video"]["width"], 360)
                self.assertEqual(data["render"]["media"]["video"]["height"], 640)
                out_file = Path(td) / data["render"]["output_file"]
                self.assertTrue(out_file.is_file() and out_file.stat().st_size > 1000)

                # Saved project must exist in work_dir/projects/ for ClipJoin Studio
                self.assertTrue((Path(td) / "projects" / "mcp_demo_ad.json").is_file())
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)

    def test_http_streamable_auth_sse_and_download(self) -> None:
        token = "test-secret-token-123"
        port = _free_port()
        with tempfile.TemporaryDirectory() as td:
            backend = mcp_server.ClipJoinMCPBackend(Path(td), f"http://127.0.0.1:{port}", token)
            protocol = mcp_server.MCPProtocolHandler(backend)
            httpd = mcp_server.ThreadingHTTPServer(("127.0.0.1", port), mcp_server.make_http_handler(protocol, token))
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"

                # 1. Public /health
                with urllib.request.urlopen(f"{base}/health", timeout=5) as r:
                    health = json.loads(r.read().decode())
                    self.assertEqual(health["status"], "ok")
                    self.assertTrue(health["auth_required"])

                # 2. Unauthorized POST /mcp must return 401
                req = urllib.request.Request(
                    f"{base}/mcp",
                    data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 401)

                # 3. Authorized Streamable HTTP initialize + render + download
                def post_mcp(payload: dict) -> tuple[dict, dict]:
                    rq = urllib.request.Request(
                        f"{base}/mcp",
                        data=json.dumps(payload).encode(),
                        headers={
                            "Content-Type": "application/json",
                            "Authorization": f"Bearer {token}",
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(rq, timeout=60) as resp:
                        return json.loads(resp.read().decode()), dict(resp.headers)

                init, hdrs = post_mcp({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
                self.assertEqual(init["result"]["serverInfo"]["name"], "clipjoin-mcp")
                self.assertIn("Mcp-Session-Id", hdrs)

                # Render built-in square_kinetic template in preview mode
                rend, _ = post_mcp({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "clipjoin_render",
                        "arguments": {"project_id": "square_kinetic", "preview": True},
                    },
                })
                self.assertFalse(rend["result"]["isError"], rend)
                rdata = json.loads(rend["result"]["content"][0]["text"])
                dl_url = rdata["download_url"]
                self.assertIn("/download/", dl_url)

                # Download MP4 over HTTP via tokenized download URL
                with urllib.request.urlopen(dl_url, timeout=10) as dl:
                    mp4_bytes = dl.read()
                    self.assertGreater(len(mp4_bytes), 2000)
                    self.assertIn(b"ftyp", mp4_bytes[:32])

                # Path traversal must be blocked
                trav, _ = post_mcp({
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "clipjoin_probe_media", "arguments": {"filename": "../etc/passwd"}},
                })
                self.assertTrue(trav["result"]["isError"])

                # 4. Legacy SSE transport test
                sse_req = urllib.request.Request(
                    f"{base}/sse",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with urllib.request.urlopen(sse_req, timeout=10) as sse:
                    ev_line = sse.readline().decode().strip()
                    data_line = sse.readline().decode().strip()
                    sse.readline()  # blank
                    self.assertEqual(ev_line, "event: endpoint")
                    self.assertTrue(data_line.startswith("data: /messages?sessionId="))
                    ep = data_line.split("data: ", 1)[1]

                    msg_req = urllib.request.Request(
                        f"{base}{ep}",
                        data=json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}).encode(),
                        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
                        method="POST",
                    )
                    with urllib.request.urlopen(msg_req, timeout=5) as mr:
                        self.assertEqual(mr.status, 202)

                    msg_ev = sse.readline().decode().strip()
                    msg_data = sse.readline().decode().strip()
                    self.assertEqual(msg_ev, "event: message")
                    parsed = json.loads(msg_data.split("data: ", 1)[1])
                    self.assertEqual(parsed["id"], 99)
                    self.assertEqual(parsed["result"], {})
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_cloudflared_tunnel_url_detection(self) -> None:
        """Verify --tunnel spawns cloudflared, detects trycloudflare.com URL, and auto-generates bearer auth."""
        port = _free_port()
        with tempfile.TemporaryDirectory() as td:
            fake_bin = Path(td) / "bin"
            fake_bin.mkdir()
            fake_cf = fake_bin / "cloudflared"
            fake_cf.write_text(
                "#!/bin/sh\n"
                "echo '2026-12-28T00:00:00Z INF +------------------------------------------------+'\n"
                "echo '2026-12-28T00:00:00Z INF |  https://clipjoin-demo-test.trycloudflare.com  |'\n"
                "echo '2026-12-28T00:00:00Z INF +------------------------------------------------+'\n"
                "sleep 30\n",
                encoding="utf-8",
            )
            fake_cf.chmod(fake_cf.stat().st_mode | stat.S_IXUSR)

            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"

            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "mcp_server.py"), "--dir", td, "--http", "--port", str(port), "--tunnel"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                cwd=str(ROOT),
            )
            assert proc.stderr
            collected = []
            try:
                deadline = time.monotonic() + 8.0
                found_url = False
                found_token = False
                while time.monotonic() < deadline:
                    line = proc.stderr.readline()
                    if not line:
                        break
                    collected.append(line)
                    if "https://clipjoin-demo-test.trycloudflare.com/mcp" in line:
                        found_url = True
                    if "Bearer Token" in line and "(auth disabled)" not in line:
                        found_token = True
                    if found_url and found_token:
                        break
                self.assertTrue(found_url, "Did not detect trycloudflare.com URL:\n" + "".join(collected))
                self.assertTrue(found_token, "Did not auto-generate bearer token:\n" + "".join(collected))
            finally:
                proc.terminate()
                proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
