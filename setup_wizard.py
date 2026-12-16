"""Interactive setup wizard to configure PocketBridge safely (.env & folders)."""

from __future__ import annotations

import shutil
from pathlib import Path

from pocket_bridge.tailscale_server import detect_tailscale_ip


def prompt_non_empty(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        val = input(f"{label}{suffix}: ").strip()
        if val:
            return val
        if default:
            return default
        print("  Please enter a value.")


def main() -> None:
    root = Path(__file__).resolve().parent
    env_file = root / ".env"

    print("=" * 60)
    print("  PocketBridge Setup Wizard (Safe iPhone <-> Laptop Bridge)")
    print("=" * 60)
    print()

    if env_file.exists():
        overwrite = input(".env already exists. Overwrite it? (y/N): ").strip().lower()
        if overwrite not in {"y", "yes"}:
            print("Cancelled. Existing .env kept intact.")
            return

    print("1) Telegram Bot Setup (Free):")
    print("   - Open @BotFather on Telegram -> /newbot -> copy the Bot Token.")
    print("   - Open @userinfobot on Telegram -> copy your numeric User ID.")
    print("     (Only THIS User ID will be allowed to access your laptop.)")
    bot_token = prompt_non_empty("Telegram Bot Token")
    while True:
        user_id = prompt_non_empty("Your numeric Telegram User ID")
        if user_id.isdigit():
            break
        print("  User ID must be numbers only (e.g. 123456789).")

    print()
    print("2) AI Engine (Free Options):")
    print("   [1] Google Gemini API (Free tier key at https://aistudio.google.com/app/api-keys)")
    print("   [2] Local Ollama (100% offline on your laptop, e.g. http://localhost:11434/v1)")
    choice = prompt_non_empty("Choose AI backend (1 or 2)", default="1")

    backend = "gemini"
    gemini_key = ""
    ollama_model = "gemma4:26b"
    if choice == "2":
        backend = "ollama"
        ollama_model = prompt_non_empty("Ollama model name", default="gemma4:26b")
    else:
        gemini_key = prompt_non_empty("Gemini API Key")

    print()
    print("3) Safe Folder Jail (No Data Leak):")
    default_folder = r"A:\busniness" if Path(r"A:\busniness").exists() else str((Path.home() / "PocketBridge").resolve())
    default_inbox = default_folder
    default_shared = default_folder

    inbox_dir = prompt_non_empty("Inbox folder (saves files sent from your iPhone)", default=default_inbox)
    allowed_dirs = prompt_non_empty(
        "Allowed folders (comma-separated, accessible from your iPhone)",
        default=default_shared,
    )

    Path(inbox_dir).expanduser().mkdir(parents=True, exist_ok=True)
    for d in allowed_dirs.split(","):
        if d.strip():
            Path(d.strip()).expanduser().mkdir(parents=True, exist_ok=True)

    print()
    print("4) Risk Guardrails:")
    allow_shell = input("Allow AI to ask before running shell commands? (y/N, recommended N): ").strip().lower()
    allow_shell_str = "true" if allow_shell in {"y", "yes"} else "false"

    ts_ip = detect_tailscale_ip()
    ffprobe_ok = shutil.which("ffprobe") is not None

    env_lines = [
        f"TELEGRAM_BOT_TOKEN={bot_token}",
        f"ALLOWED_TELEGRAM_USER_ID={user_id}",
        f"AGENT_BACKEND={backend}",
        f"GEMINI_API_KEY={gemini_key}",
        "AGENT_MODEL=",
        "OLLAMA_BASE_URL=http://localhost:11434/v1",
        f"OLLAMA_MODEL={ollama_model}",
        "LITERT_MODEL_PATH=",
        f"INBOX_DIR={inbox_dir}",
        f"ALLOWED_DIRS={allowed_dirs}",
        "TAILSCALE_ENABLED=true",
        "TAILSCALE_PORT=8765",
        "LINK_TTL_SECONDS=900",
        "LINK_MAX_DOWNLOADS=3",
        "MAX_TELEGRAM_MB=48",
        f"ALLOW_SHELL_COMMANDS={allow_shell_str}",
        "CONFIRM_FILE_WRITES=true",
        "APPROVAL_TIMEOUT_SECONDS=120",
    ]
    env_file.write_text("\n".join(env_lines) + "\n", encoding="utf-8")

    print()
    print("=" * 60)
    print(f"Saved config to: {env_file}")
    print(f"Tailscale IP detected: {ts_ip or 'Not detected yet (install/connect Tailscale for >50 MB links)'}")
    print(f"ffprobe detected: {'Yes' if ffprobe_ok else 'No (optional)'}")
    print("Start your bridge anytime with: start_bridge.bat")
    print("=" * 60)


if __name__ == "__main__":
    main()
