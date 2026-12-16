"""Tests for Tailscale IP validation and token-gated file server."""

from __future__ import annotations

from pathlib import Path

import aiohttp
import pytest

from pocket_bridge.tailscale_server import TailscaleFileServer, is_tailscale_ip


def test_is_tailscale_ip_range() -> None:
    assert is_tailscale_ip("100.64.0.1") is True
    assert is_tailscale_ip("100.101.55.12") is True
    assert is_tailscale_ip("100.127.255.254") is True

    assert is_tailscale_ip("192.168.1.10") is False
    assert is_tailscale_ip("10.0.0.5") is False
    assert is_tailscale_ip("127.0.0.1") is False
    assert is_tailscale_ip("0.0.0.0") is False
    assert is_tailscale_ip("not-an-ip") is False


@pytest.mark.asyncio
async def test_tailscale_server_token_range_and_revoke(tmp_path: Path) -> None:
    video = tmp_path / "edited_reel.mp4"
    payload = b"0123456789ABCDEF"
    video.write_bytes(payload)

    server = TailscaleFileServer(port=0, ttl_seconds=60, max_downloads=2, bind_host="127.0.0.1")
    await server.start()
    try:
        # Resolve dynamically assigned port from the underlying site/server
        assert server._site is not None
        sockets = server._site._server.sockets  # type: ignore[union-attr]
        actual_port = sockets[0].getsockname()[1]
        server.port = actual_port

        ticket = server.register_file(video)
        base_url = f"http://127.0.0.1:{actual_port}"

        async with aiohttp.ClientSession() as client:
            # Invalid token -> 404
            async with client.get(f"{base_url}/dl/wrong-token") as resp:
                assert resp.status == 404

            # Disallowed method -> 405
            async with client.post(ticket.url) as resp:
                assert resp.status == 405

            # Range chunked download (simulating iOS video fetch): 0-3 counts as 1st download,
            # continuation 4-15 should not consume another download slot.
            async with client.get(ticket.url, headers={"Range": "bytes=0-3"}) as resp:
                assert resp.status == 206
                assert await resp.read() == b"0123"
                assert resp.headers["X-Content-Type-Options"] == "nosniff"

            async with client.get(ticket.url, headers={"Range": "bytes=4-15"}) as resp:
                assert resp.status == 206
                assert await resp.read() == b"456789ABCDEF"

            # 2nd full download works
            async with client.get(ticket.url) as resp:
                assert resp.status == 200
                assert await resp.read() == payload

            # 3rd full download exceeds max_downloads=2 -> 404
            async with client.get(ticket.url) as resp:
                assert resp.status == 404

            # New ticket revoked immediately -> 404
            ticket2 = server.register_file(video)
            assert server.revoke_all() == 1
            async with client.get(ticket2.url) as resp:
                assert resp.status == 404
    finally:
        await server.stop()


@pytest.mark.asyncio
async def test_tailscale_server_streaming_upload_limits_and_revoke(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    notified: list[list[Path]] = []

    async def on_uploaded(paths: list[Path]) -> None:
        notified.append(paths)

    server = TailscaleFileServer(
        port=0,
        ttl_seconds=60,
        max_downloads=2,
        max_upload_bytes=1024,
        bind_host="127.0.0.1",
        on_upload_complete=on_uploaded,
    )
    await server.start()
    try:
        assert server._site is not None
        actual_port = server._site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        server.port = actual_port

        ticket = server.register_upload(inbox, max_uploads=2)
        base_url = f"http://127.0.0.1:{actual_port}"

        async with aiohttp.ClientSession() as client:
            # Invalid token -> 404
            async with client.get(f"{base_url}/up/invalid-token") as resp:
                assert resp.status == 404

            # GET serves mobile upload HTML page
            async with client.get(ticket.url) as resp:
                assert resp.status == 200
                body = await resp.text()
                assert "PocketBridge Private Upload" in body
                assert resp.headers["X-Content-Type-Options"] == "nosniff"

            # Valid multi-file multipart upload streams to inbox and notifies callback
            form = aiohttp.FormData()
            form.add_field("file", b"reel-bytes-1", filename="raw_clip_1.mp4")
            form.add_field("file", b"reel-bytes-2", filename="raw_clip_2.mp4")
            async with client.post(ticket.url, data=form) as resp:
                assert resp.status == 200
                data = await resp.json()
                assert data["ok"] is True
                assert [f["name"] for f in data["saved"]] == ["raw_clip_1.mp4", "raw_clip_2.mp4"]

            assert (inbox / "raw_clip_1.mp4").read_bytes() == b"reel-bytes-1"
            assert (inbox / "raw_clip_2.mp4").read_bytes() == b"reel-bytes-2"
            assert len(notified) == 1 and len(notified[0]) == 2

            # Sensitive filename is blocked
            bad_form = aiohttp.FormData()
            bad_form.add_field("file", b"SECRET=1", filename=".env")
            async with client.post(ticket.url, data=bad_form) as resp:
                assert resp.status == 400
            assert not (inbox / ".env").exists()

            # Oversized file (> 1024 bytes) is rejected with 413 and partial file is cleaned up
            big_form = aiohttp.FormData()
            big_form.add_field("file", b"X" * 2048, filename="too_big.mp4")
            async with client.post(ticket.url, data=big_form) as resp:
                assert resp.status == 413
            assert not (inbox / "too_big.mp4").exists()

            # Revoke invalidates upload ticket immediately
            assert server.revoke_all() == 1
            async with client.get(ticket.url) as resp:
                assert resp.status == 404
    finally:
        await server.stop()
