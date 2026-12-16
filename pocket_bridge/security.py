"""Security, path jailing, secret-file blocking, command filtering, and audit logging."""

from __future__ import annotations

import fnmatch
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable


class SecurityError(Exception):
    """Base error for blocked security operations."""


class PathAccessError(SecurityError):
    """Raised when a path escapes the allowed directory jail or hits a sensitive file."""


# Filenames, extensions, and folder segments that must NEVER be read, listed, or sent.
BLOCKED_NAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
    "*.kdbx",
    "*.sqlite",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "*credentials*",
    "*secret*",
    "*token*",
    "*password*",
    "cookies*",
)

BLOCKED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".ssh",
        ".gnupg",
        ".aws",
        ".azure",
        ".kube",
        "__pycache__",
        ".venv",
    }
)

# Shell command patterns that are always hard-denied even if shell access is enabled.
DANGEROUS_SHELL_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pat, re.IGNORECASE)
    for pat in (
        r"\brm\s+(-[a-z]*r|-[a-z]*f|--recursive|--force)",
        r"\bdel\s+/[sqf]",
        r"\brmdir\s+/s",
        r"\bremove-item\b.*(-recurse|-force)",
        r"\bformat(\.com)?\b",
        r"\bdiskpart\b",
        r"\breg\s+(add|delete|import|export)\b",
        r"\bschtasks\b",
        r"\bnetsh\b",
        r"\bpowershell\b.*(-enc|-encodedcommand)",
        r"\b(curl|wget|invoke-webrequest|iwr|irm|invoke-restmethod|bitsadmin|certutil)\b",
        r"\b(ssh|scp|sftp|nc|ncat|netcat)\b",
        r"\bshutdown\b",
        r"\brestart-computer\b",
        r"\bstop-computer\b",
    )
)

WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def is_authorized_user(user_id: int | None, chat_type: str | None, allowed_user_id: int) -> bool:
    """Allow only direct private messages from the single configured Telegram user."""
    if user_id is None or chat_type != "private":
        return False
    return user_id == allowed_user_id


def is_sensitive_path(path: Path) -> bool:
    """Return True if any path segment matches blocked directories or secret patterns."""
    for part in path.parts:
        lower = part.lower()
        if lower in BLOCKED_DIR_NAMES:
            return True
        for pattern in BLOCKED_NAME_PATTERNS:
            if fnmatch.fnmatch(lower, pattern):
                return True
    return False


def resolve_safe_path(
    user_path: str | Path,
    allowed_dirs: Iterable[Path],
    *,
    must_exist: bool = True,
) -> Path:
    """Resolve user_path and ensure it lies strictly inside allowed_dirs and is non-sensitive."""
    raw = str(user_path).strip().strip('"').strip("'")
    if not raw or "\x00" in raw:
        raise PathAccessError("Invalid or empty file path.")

    allowed_resolved = [d.resolve() for d in allowed_dirs]
    if not allowed_resolved:
        raise PathAccessError("No allowed directories are configured.")

    candidate_input = Path(raw).expanduser()
    candidates: list[Path]
    if candidate_input.is_absolute():
        candidates = [candidate_input]
    else:
        candidates = [base / candidate_input for base in allowed_resolved]

    last_error: Exception | None = None
    for cand in candidates:
        try:
            resolved = cand.resolve(strict=must_exist)
        except OSError as exc:
            last_error = exc
            continue

        if not any(resolved.is_relative_to(base) for base in allowed_resolved):
            raise PathAccessError(
                f"Blocked: '{resolved}' is outside your configured ALLOWED_DIRS."
            )

        if is_sensitive_path(resolved):
            raise PathAccessError(
                f"Blocked: '{resolved.name}' matches a protected secret/system pattern."
            )
        return resolved

    if last_error is not None:
        raise PathAccessError(f"File not found inside allowed folders: {raw}") from last_error
    raise PathAccessError(f"Path '{raw}' is not inside any allowed folder.")


def sanitize_filename(filename: str, fallback: str = "upload.bin") -> str:
    """Strip unsafe characters and Windows reserved names from an incoming filename."""
    base = Path(filename.replace("\\", "/")).name.strip()
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base)
    base = base.strip(". ")
    if not base:
        base = fallback

    stem = Path(base).stem
    if stem.upper() in WINDOWS_RESERVED_NAMES:
        base = f"file_{base}"
    return base[:180]


def unique_destination(directory: Path, filename: str) -> Path:
    """Return a non-colliding path inside directory for incoming uploads."""
    clean = sanitize_filename(filename)
    target = directory / clean
    if not target.exists():
        return target

    stem = Path(clean).stem
    suffix = Path(clean).suffix
    counter = 1
    while True:
        candidate = directory / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def is_dangerous_shell_command(command: str) -> str | None:
    """Return a reason string if the command matches a hard-blocked pattern, else None."""
    if not command or not command.strip():
        return "Empty command."
    for pattern in DANGEROUS_SHELL_PATTERNS:
        if pattern.search(command):
            return f"Blocked high-risk command pattern ({pattern.pattern})."
    return None


class AuditLogger:
    """Appends structured JSONL audit events without logging secrets."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, event: str, *, user_id: int | None = None, details: dict | None = None) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "user_id": user_id,
            "details": details or {},
        }
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
