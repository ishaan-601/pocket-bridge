"""Configuration loading and validation for PocketBridge."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or value.strip() == "":
        return default
    return int(value.strip())


def _default_base_dir() -> Path:
    return Path.home() / "PocketBridge"


@dataclass(frozen=True)
class BridgeConfig:
    """Immutable runtime configuration loaded from environment / .env."""

    telegram_bot_token: str
    allowed_telegram_user_id: int
    agent_backend: str
    gemini_api_key: str
    agent_model: str
    ollama_base_url: str
    ollama_model: str
    litert_model_path: str
    inbox_dir: Path
    allowed_dirs: tuple[Path, ...]
    tailscale_enabled: bool = True
    tailscale_port: int = 8765
    link_ttl_seconds: int = 900
    link_max_downloads: int = 3
    max_telegram_mb: int = 48
    allow_shell_commands: bool = False
    confirm_file_writes: bool = True
    approval_timeout_seconds: int = 120
    audit_log_path: Path = field(
        default_factory=lambda: Path(__file__).resolve().parent.parent / "logs" / "audit.jsonl"
    )

    @property
    def max_telegram_bytes(self) -> int:
        return self.max_telegram_mb * 1024 * 1024

    @classmethod
    def from_env(cls, env_path: Path | None = None) -> "BridgeConfig":
        """Load and validate configuration from .env and process environment."""
        if env_path is not None:
            load_dotenv(dotenv_path=env_path, override=False)
        else:
            default_env = Path(__file__).resolve().parent.parent / ".env"
            if default_env.exists():
                load_dotenv(dotenv_path=default_env, override=False)

        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN is required. Run setup_wizard.py or fill .env.")

        raw_user_id = os.getenv("ALLOWED_TELEGRAM_USER_ID", "").strip()
        if not raw_user_id or not raw_user_id.isdigit():
            raise ValueError(
                "ALLOWED_TELEGRAM_USER_ID must be a numeric Telegram user ID (get it from @userinfobot)."
            )
        allowed_user_id = int(raw_user_id)

        backend = os.getenv("AGENT_BACKEND", "gemini").strip().lower()
        if backend not in {"gemini", "ollama", "litert"}:
            raise ValueError("AGENT_BACKEND must be one of: gemini, ollama, litert.")

        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        if backend == "gemini" and not gemini_key:
            raise ValueError(
                "GEMINI_API_KEY is required when AGENT_BACKEND=gemini. "
                "Get a free key at https://aistudio.google.com/app/api-keys"
            )

        preferred_dir = Path(r"A:\busniness")
        base_dir = _default_base_dir()
        raw_inbox = os.getenv("INBOX_DIR", "").strip()
        if raw_inbox:
            inbox_dir = Path(raw_inbox).expanduser().resolve()
        elif preferred_dir.exists():
            inbox_dir = preferred_dir.resolve()
        else:
            inbox_dir = (base_dir / "Inbox").resolve()
        inbox_dir.mkdir(parents=True, exist_ok=True)

        raw_allowed = os.getenv("ALLOWED_DIRS", "").strip()
        parsed_dirs: list[Path] = []
        if raw_allowed:
            for item in raw_allowed.split(","):
                cleaned = item.strip()
                if cleaned:
                    p = Path(cleaned).expanduser().resolve()
                    p.mkdir(parents=True, exist_ok=True)
                    parsed_dirs.append(p)
        elif preferred_dir.exists():
            parsed_dirs.append(preferred_dir.resolve())
        else:
            shared_dir = (base_dir / "Shared").resolve()
            shared_dir.mkdir(parents=True, exist_ok=True)
            parsed_dirs.append(shared_dir)

        # Always include inbox_dir inside allowed_dirs (deduplicated, order-preserved).
        deduped: list[Path] = []
        for p in [inbox_dir, *parsed_dirs]:
            if p not in deduped:
                deduped.append(p)

        return cls(
            telegram_bot_token=token,
            allowed_telegram_user_id=allowed_user_id,
            agent_backend=backend,
            gemini_api_key=gemini_key,
            agent_model=os.getenv("AGENT_MODEL", "").strip(),
            ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1").strip(),
            ollama_model=os.getenv("OLLAMA_MODEL", "gemma4:26b").strip(),
            litert_model_path=os.getenv("LITERT_MODEL_PATH", "").strip(),
            inbox_dir=inbox_dir,
            allowed_dirs=tuple(deduped),
            tailscale_enabled=_parse_bool(os.getenv("TAILSCALE_ENABLED"), True),
            tailscale_port=_parse_int(os.getenv("TAILSCALE_PORT"), 8765),
            link_ttl_seconds=_parse_int(os.getenv("LINK_TTL_SECONDS"), 900),
            link_max_downloads=_parse_int(os.getenv("LINK_MAX_DOWNLOADS"), 3),
            max_telegram_mb=_parse_int(os.getenv("MAX_TELEGRAM_MB"), 48),
            allow_shell_commands=_parse_bool(os.getenv("ALLOW_SHELL_COMMANDS"), False),
            confirm_file_writes=_parse_bool(os.getenv("CONFIRM_FILE_WRITES"), True),
            approval_timeout_seconds=_parse_int(os.getenv("APPROVAL_TIMEOUT_SECONDS"), 120),
        )
