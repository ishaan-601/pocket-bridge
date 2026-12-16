"""Tailscale-only token-gated async file server for large two-way transfers (downloads & uploads)."""

from __future__ import annotations

import html
import ipaddress
import secrets
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import quote

from aiohttp import web

from .security import is_sensitive_path, unique_destination

TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
DEFAULT_MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB per file
STREAM_CHUNK_SIZE = 64 * 1024  # 64 KB chunks

UploadCallback = Callable[[list[Path]], Awaitable[None]]


def is_tailscale_ip(ip_str: str) -> bool:
    """Return True if ip_str is an IPv4 address in Tailscale's CGNAT range (100.64.0.0/10)."""
    try:
        addr = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False
    return isinstance(addr, ipaddress.IPv4Address) and addr in TAILSCALE_NET


def detect_tailscale_ip() -> str | None:
    """Detect the host's Tailscale IPv4 address without opening any external connections."""
    ts_exe = shutil.which("tailscale")
    if not ts_exe:
        win_default = Path(r"C:\Program Files\Tailscale\tailscale.exe")
        if win_default.is_file():
            ts_exe = str(win_default)
    if ts_exe:
        try:
            proc = subprocess.run(
                [ts_exe, "ip", "-4"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    candidate = line.strip()
                    if is_tailscale_ip(candidate):
                        return candidate
        except (OSError, subprocess.SubprocessError):
            pass

    # Fallback: check local host interfaces via getaddrinfo
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, family=socket.AF_INET)
        for info in infos:
            candidate = info[4][0]
            if is_tailscale_ip(candidate):
                return candidate
    except OSError:
        pass

    return None


@dataclass
class DownloadTicket:
    """Short-lived, token-protected file download entry."""

    token: str
    file_path: Path
    expires_at: float
    remaining_downloads: int
    url: str


@dataclass
class UploadTicket:
    """Short-lived, token-protected upload slot for iPhone -> Laptop large transfers."""

    token: str
    dest_dir: Path
    expires_at: float
    remaining_uploads: int
    max_bytes: int
    url: str


def _render_upload_page(token: str, remaining_uploads: int, max_gb: float) -> str:
    safe_token = html.escape(token, quote=True)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PocketBridge — Private Upload</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    max-width: 520px; margin: 24px auto; padding: 0 16px;
    background: #0f172a; color: #f8fafc; line-height: 1.5;
  }}
  @media (prefers-color-scheme: light) {{
    body {{ background: #f8fafc; color: #0f172a; }}
    .card {{ background: #ffffff; border-color: #cbd5e1; }}
  }}
  .card {{
    background: #1e293b; border: 1px solid #334155; border-radius: 16px;
    padding: 20px; box-shadow: 0 8px 24px rgba(0,0,0,0.18);
  }}
  h1 {{ font-size: 1.25rem; margin: 0 0 8px; }}
  p {{ margin: 0 0 16px; opacity: 0.85; font-size: 0.95rem; }}
  input[type="file"] {{
    display: block; width: 100%; padding: 12px; margin-bottom: 14px;
    border: 2px dashed #64748b; border-radius: 12px; box-sizing: border-box;
    background: transparent; color: inherit;
  }}
  button {{
    width: 100%; padding: 14px; border: 0; border-radius: 12px;
    background: #2563eb; color: #ffffff; font-size: 1rem; font-weight: 600;
    cursor: pointer;
  }}
  button:disabled {{ opacity: 0.55; cursor: not-allowed; }}
  progress {{ width: 100%; height: 14px; margin-top: 14px; display: none; }}
  #status {{ margin-top: 12px; font-size: 0.92rem; white-space: pre-wrap; }}
</style>
</head>
<body>
  <div class="card">
    <h1>PocketBridge Private Upload</h1>
    <p>Direct WireGuard transfer to your laptop Inbox (up to {max_gb:.1f} GB per file, {remaining_uploads} upload batch(es) left).</p>
    <form id="uploadForm">
      <input id="fileInput" type="file" name="file" multiple required>
      <button id="submitBtn" type="submit">Send to Laptop</button>
    </form>
    <progress id="progressBar" value="0" max="100"></progress>
    <div id="status"></div>
  </div>
<script>
const form = document.getElementById('uploadForm');
const fileInput = document.getElementById('fileInput');
const btn = document.getElementById('submitBtn');
const bar = document.getElementById('progressBar');
const statusEl = document.getElementById('status');

form.addEventListener('submit', (e) => {{
  e.preventDefault();
  if (!fileInput.files.length) return;
  const data = new FormData();
  for (const f of fileInput.files) {{
    data.append('file', f, f.name);
  }}
  btn.disabled = true;
  bar.style.display = 'block';
  bar.value = 0;
  statusEl.textContent = 'Uploading directly to laptop...';

  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/up/{safe_token}');
  xhr.upload.onprogress = (ev) => {{
    if (ev.lengthComputable) {{
      const pct = Math.round((ev.loaded / ev.total) * 100);
      bar.value = pct;
      const mb = (ev.loaded / (1024 * 1024)).toFixed(1);
      const totalMb = (ev.total / (1024 * 1024)).toFixed(1);
      statusEl.textContent = `Uploading: ${{pct}}% (${{mb}} / ${{totalMb}} MB)`;
    }}
  }};
  xhr.onload = () => {{
    btn.disabled = false;
    try {{
      const res = JSON.parse(xhr.responseText);
      if (xhr.status >= 200 && xhr.status < 300) {{
        statusEl.textContent = 'Saved to laptop Inbox:\\n' + res.saved.map(x => '• ' + x.name + ' (' + x.size_mb + ' MB)').join('\\n');
        fileInput.value = '';
      }} else {{
        statusEl.textContent = 'Error: ' + (res.error || xhr.statusText);
      }}
    }} catch {{
      statusEl.textContent = xhr.responseText || ('HTTP ' + xhr.status);
    }}
  }};
  xhr.onerror = () => {{
    btn.disabled = false;
    statusEl.textContent = 'Upload failed. Make sure Tailscale is connected on your iPhone and laptop.';
  }};
  xhr.send(data);
}});
</script>
</body>
</html>
"""


class TailscaleFileServer:
    """Serves token-gated downloads and streaming uploads strictly over Tailscale."""

    def __init__(
        self,
        *,
        port: int = 8765,
        ttl_seconds: int = 900,
        max_downloads: int = 3,
        max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
        bind_host: str | None = None,
        on_upload_complete: UploadCallback | None = None,
    ) -> None:
        self.port = port
        self.ttl_seconds = ttl_seconds
        self.max_downloads = max_downloads
        self.max_upload_bytes = max_upload_bytes
        self._explicit_bind_host = bind_host
        self.bind_host: str | None = None
        self._on_upload_complete = on_upload_complete
        self._tickets: dict[str, DownloadTicket] = {}
        self._upload_tickets: dict[str, UploadTicket] = {}
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None

    @property
    def is_running(self) -> bool:
        return self._runner is not None and self.bind_host is not None

    @property
    def is_tailscale_active(self) -> bool:
        return self.bind_host is not None and is_tailscale_ip(self.bind_host)

    @property
    def active_ticket_count(self) -> int:
        self.prune_expired()
        return len(self._tickets) + len(self._upload_tickets)

    def prune_expired(self) -> int:
        now = time.monotonic()
        expired_dl = [
            tok
            for tok, ticket in self._tickets.items()
            if ticket.expires_at <= now or ticket.remaining_downloads <= 0 or not ticket.file_path.exists()
        ]
        for tok in expired_dl:
            self._tickets.pop(tok, None)

        expired_up = [
            tok
            for tok, ticket in self._upload_tickets.items()
            if ticket.expires_at <= now or ticket.remaining_uploads <= 0 or not ticket.dest_dir.exists()
        ]
        for tok in expired_up:
            self._upload_tickets.pop(tok, None)

        return len(expired_dl) + len(expired_up)

    def revoke_all(self) -> int:
        count = len(self._tickets) + len(self._upload_tickets)
        self._tickets.clear()
        self._upload_tickets.clear()
        return count

    def register_file(self, file_path: Path) -> DownloadTicket:
        if not self.is_running or not self.bind_host:
            raise RuntimeError("Tailscale file server is not running.")
        self.prune_expired()

        token = secrets.token_urlsafe(32)
        url = f"http://{self.bind_host}:{self.port}/dl/{token}"
        ticket = DownloadTicket(
            token=token,
            file_path=file_path.resolve(),
            expires_at=time.monotonic() + self.ttl_seconds,
            remaining_downloads=self.max_downloads,
            url=url,
        )
        self._tickets[token] = ticket
        return ticket

    def register_upload(
        self,
        dest_dir: Path,
        *,
        max_uploads: int = 5,
        max_bytes: int | None = None,
    ) -> UploadTicket:
        if not self.is_running or not self.bind_host:
            raise RuntimeError("Tailscale file server is not running.")
        self.prune_expired()

        resolved_dir = dest_dir.resolve()
        resolved_dir.mkdir(parents=True, exist_ok=True)

        token = secrets.token_urlsafe(32)
        url = f"http://{self.bind_host}:{self.port}/up/{token}"
        ticket = UploadTicket(
            token=token,
            dest_dir=resolved_dir,
            expires_at=time.monotonic() + self.ttl_seconds,
            remaining_uploads=max(1, max_uploads),
            max_bytes=max_bytes if max_bytes is not None else self.max_upload_bytes,
            url=url,
        )
        self._upload_tickets[token] = ticket
        return ticket

    async def start(self) -> str | None:
        """Start the HTTP server bound strictly to Tailscale IP (never 0.0.0.0)."""
        host = self._explicit_bind_host or detect_tailscale_ip()
        if not host:
            self.bind_host = None
            return None

        # client_max_size=0 disables aiohttp's 1 MB body cap; we enforce per-file limits while streaming.
        app = web.Application(client_max_size=0)
        app.router.add_get("/health", self._handle_health)
        app.router.add_route("*", "/dl/{token}", self._handle_download)
        app.router.add_route("*", "/up/{token}", self._handle_upload)

        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, host=host, port=self.port)
        await self._site.start()
        self.bind_host = host
        return host

    async def stop(self) -> None:
        self.revoke_all()
        if self._runner is not None:
            await self._runner.cleanup()
        self._runner = None
        self._site = None
        self.bind_host = None

    async def _handle_health(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "active_links": self.active_ticket_count})

    async def _handle_download(self, request: web.Request) -> web.StreamResponse:
        if request.method not in {"GET", "HEAD"}:
            raise web.HTTPMethodNotAllowed(request.method, ["GET", "HEAD"])

        self.prune_expired()
        token = request.match_info.get("token", "")
        ticket = self._tickets.get(token)
        if ticket is None or not ticket.file_path.is_file():
            raise web.HTTPNotFound(text="Download link expired, revoked, or invalid.")

        # Count initial GETs toward max_downloads; allow iOS Safari Range continuations & HEAD.
        if request.method == "GET":
            range_hdr = request.headers.get("Range", "").strip().lower()
            if not range_hdr or range_hdr.startswith("bytes=0-"):
                if ticket.remaining_downloads <= 0:
                    self._tickets.pop(token, None)
                    raise web.HTTPNotFound(text="Download limit reached.")
                ticket.remaining_downloads -= 1

        encoded_name = quote(ticket.file_path.name)
        headers = {
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        }
        return web.FileResponse(path=ticket.file_path, headers=headers)

    async def _handle_upload(self, request: web.Request) -> web.Response:
        if request.method not in {"GET", "POST"}:
            raise web.HTTPMethodNotAllowed(request.method, ["GET", "POST"])

        self.prune_expired()
        token = request.match_info.get("token", "")
        ticket = self._upload_tickets.get(token)
        if ticket is None or not ticket.dest_dir.is_dir():
            raise web.HTTPNotFound(text="Upload link expired, revoked, or invalid.")

        if request.method == "GET":
            max_gb = ticket.max_bytes / (1024 * 1024 * 1024)
            page = _render_upload_page(token, ticket.remaining_uploads, max_gb)
            return web.Response(
                text=page,
                content_type="text/html",
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "no-store",
                },
            )

        if ticket.remaining_uploads <= 0:
            self._upload_tickets.pop(token, None)
            raise web.HTTPNotFound(text="Upload limit reached.")

        if not request.content_type.startswith("multipart/"):
            return web.json_response({"error": "Expected multipart/form-data upload."}, status=400)

        reader = await request.multipart()
        saved_paths: list[Path] = []
        saved_meta: list[dict] = []

        while True:
            part = await reader.next()
            if part is None:
                break
            if not part.filename:
                continue

            if is_sensitive_path(Path(part.filename)):
                return web.json_response(
                    {"error": f"Blocked sensitive filename: {part.filename}"},
                    status=400,
                )

            dest = unique_destination(ticket.dest_dir, part.filename)
            if is_sensitive_path(dest):
                return web.json_response(
                    {"error": f"Blocked sensitive filename: {dest.name}"},
                    status=400,
                )

            written = 0
            try:
                with dest.open("wb") as f:
                    while True:
                        chunk = await part.read_chunk(STREAM_CHUNK_SIZE)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > ticket.max_bytes:
                            raise web.HTTPRequestEntityTooLarge(
                                max_size=ticket.max_bytes,
                                actual_size=written,
                            )
                        f.write(chunk)
            except Exception:
                if dest.exists():
                    dest.unlink(missing_ok=True)
                raise

            saved_paths.append(dest)
            saved_meta.append(
                {
                    "name": dest.name,
                    "size_bytes": written,
                    "size_mb": round(written / (1024 * 1024), 2),
                }
            )

        if not saved_paths:
            return web.json_response({"error": "No files were included in the upload."}, status=400)

        ticket.remaining_uploads -= 1
        if ticket.remaining_uploads <= 0:
            self._upload_tickets.pop(token, None)

        if self._on_upload_complete is not None:
            await self._on_upload_complete(saved_paths)

        return web.json_response({"ok": True, "saved": saved_meta})
