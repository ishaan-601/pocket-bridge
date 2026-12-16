"""Tests for BridgeConfig, Antigravity SDK config assembly, media formatting, and chunking."""

from __future__ import annotations

from pathlib import Path

import pytest

from pocket_bridge.agent_runner import PocketAgentRunner
from pocket_bridge.bot import split_telegram_text
from pocket_bridge.config import BridgeConfig
from pocket_bridge.media_tools import VideoMetadata, format_instagram_handoff
from pocket_bridge.security import AuditLogger


def test_config_from_env_and_agent_builder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "TELEGRAM_BOT_TOKEN",
        "ALLOWED_TELEGRAM_USER_ID",
        "AGENT_BACKEND",
        "GEMINI_API_KEY",
        "INBOX_DIR",
        "ALLOWED_DIRS",
    ):
        monkeypatch.delenv(var, raising=False)

    inbox = tmp_path / "inbox"
    reels = tmp_path / "reels"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "TELEGRAM_BOT_TOKEN=123456:TESTTOKEN",
                "ALLOWED_TELEGRAM_USER_ID=987654321",
                "AGENT_BACKEND=gemini",
                "GEMINI_API_KEY=test-key-placeholder",
                f"INBOX_DIR={inbox}",
                f"ALLOWED_DIRS={reels}",
                "ALLOW_SHELL_COMMANDS=false",
                "CONFIRM_FILE_WRITES=true",
            ]
        ),
        encoding="utf-8",
    )

    cfg = BridgeConfig.from_env(env_path=env_file)
    assert cfg.allowed_telegram_user_id == 987654321
    assert cfg.inbox_dir == inbox.resolve()
    assert cfg.allowed_dirs == (inbox.resolve(), reels.resolve())

    async def dummy_approval(tool_name: str, summary: str) -> bool:
        return False

    runner = PocketAgentRunner(
        config=cfg,
        audit=AuditLogger(tmp_path / "audit.jsonl"),
        approval_cb=dummy_approval,
    )
    sdk_cfg = runner._build_agent_config()
    assert sdk_cfg.workspaces == [str(inbox.resolve()), str(reels.resolve())]
    assert len(sdk_cfg.tools) == 3


def test_instagram_handoff_and_text_splitting(tmp_path: Path) -> None:
    meta = VideoMetadata(
        path=tmp_path / "reel_final.mp4",
        size_bytes=60 * 1024 * 1024,
        duration_seconds=28.5,
        width=1080,
        height=1920,
        codec="h264",
    )
    msg = format_instagram_handoff(
        meta,
        caption="Morning study vlog!",
        hashtags="#college #reels",
        tailscale_url="http://100.64.0.2:8765/dl/abc",
    )
    assert "9:16 Vertical" in msg
    assert "http://100.64.0.2:8765/dl/abc" in msg
    assert "Morning study vlog!" in msg
    assert "#college #reels" in msg

    long_text = ("line\n" * 1200).strip()
    chunks = split_telegram_text(long_text, max_len=3900)
    assert len(chunks) > 1
    assert all(len(c) <= 3900 for c in chunks)
