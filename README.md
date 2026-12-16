# PocketBridge — Safe iPhone ↔ Laptop Bridge

Control your home Windows laptop from your iPhone using **Telegram** + **Tailscale** + **Google Antigravity SDK**, with strict zero-leak guardrails.

## What It Does
- **Phone → Laptop Files:**
  - Files **≤ 20 MB**: Send directly in Telegram → saved into your laptop's `Inbox`.
  - Large files **> 20 MB (up to 4 GB/file)**: Run `/upload` (or just try sending it in Telegram and the bot automatically replies with an upload link) → opens a private Tailscale-only Safari upload page that streams directly into your laptop's `Inbox` with zero cloud storage.
- **Laptop → Phone Files:** Ask the bot in plain English (e.g. *"send me the 3 edited reels"*) or use `/get <filename>`.
  - Files **≤ 48 MB** are sent directly inside Telegram.
  - Files **> 48 MB** (like 4K reels) — or any file requested via `/link <filename>` for uncompressed full quality — generate a **one-time, expiring Tailscale-only download link** (`http://100.x.y.z:8765/dl/...`) that only works between your iPhone and your laptop over WireGuard encryption.
- **Instagram Reel Handoff:** Ask *"prep reel my_video.mp4 with caption ..."* or run `/reel my_video.mp4 | caption`. It checks video orientation/duration, delivers the full-quality video to your iPhone, and gives you a copy-ready caption + hashtags so you just tap Post on Instagram.
- **AI Task Execution (Low-Risk Mode):** Runs tasks using **Google Antigravity SDK** locked inside your configured folders.

## Security & No-Data-Leak Guardrails
1. **Single-User Lock:** Only your exact numeric `ALLOWED_TELEGRAM_USER_ID` in a private DM can talk to the bot. Everyone else and all group chats are ignored.
2. **Strict Folder Jail:** The bot and AI agent can **only** access folders listed in `ALLOWED_DIRS` + `INBOX_DIR`.
3. **Secret File Blocklist:** `.env`, `*.key`, `*.pem`, `id_rsa*`, `*credentials*`, `*secret*`, `*token*`, `.git/`, `.ssh/`, and cookie files are hard-blocked even inside allowed folders.
4. **Tailscale-Only Binding:** The large-file HTTP server binds **only** to your Tailscale IPv4 (`100.64.0.0/10`), never `0.0.0.0` — invisible to college Wi-Fi, home routers, and the public internet.
5. **Human-in-the-Loop Approvals:**
   - Shell commands (`run_command`) are **disabled by default** (`ALLOW_SHELL_COMMANDS=false`). Even if enabled, destructive/exfiltration commands (`rm -rf`, `curl`, `Invoke-WebRequest`, `reg`, etc.) are hard-blocked, and all other commands require tapping **Approve / Deny** on your iPhone.
   - File writes/edits outside `Inbox` also require tapping **Approve / Deny** on your iPhone when `CONFIRM_FILE_WRITES=true`.

## Quick Setup (Free)

### 1. Create Your Telegram Bot & Get Your ID (Free)
1. Message `@BotFather` on Telegram → send `/newbot` → copy your **Bot Token**.
2. Message `@userinfobot` on Telegram → copy your numeric **Id**.

### 2. Get a Free AI Key (or Use Local Ollama)
- **Gemini API (Free Tier):** Create a key at [Google AI Studio](https://aistudio.google.com/app/api-keys).
- **OR Local Ollama (100% Offline):** Install [Ollama](https://ollama.com), pull a model (e.g. `ollama pull gemma4:26b`), and choose option 2 in the wizard.

### 3. Install Tailscale (Free, Recommended for >50 MB Reels)
1. Install Tailscale on Windows (`winget install Tailscale.Tailscale` or from [tailscale.com/download](https://tailscale.com/download)) and sign in.
2. Install the **Tailscale** iOS app on your iPhone and sign in with the **same account**.

### 4. Configure & Run
Double-click `start_bridge.bat` (or run from PowerShell):
```powershell
.\.venv\Scripts\python.exe setup_wizard.py
.\.venv\Scripts\python.exe -m pocket_bridge
```

### 5. Keep Your Home Laptop Awake While at College
In Windows **Settings → System → Power & battery → Screen and sleep**:
- Set **"When plugged in, put my device to sleep after"** to **Never** (keep screen turn-off at 5–10 min to save power).

## Bot Commands
- `/status` — Check Tailscale IP, AI backend, allowed folders, and active links
- `/files [filter]` — List recent files in your allowed folders (uses zero AI tokens)
- `/get <name_or_path>` — Send a file to your phone immediately (uses zero AI tokens)
- `/link <name_or_path>` — Generate a full-quality Tailscale download link (no compression or 50 MB cap)
- `/upload` — Generate a private Tailscale upload link to send large files (>20 MB, up to 4 GB/file) from iPhone to laptop
- `/reel <filename> | <caption>` — Prep & send an Instagram Reel + copyable caption
- `/revoke` — Immediately revoke all active Tailscale download links
- `/reset` — Start a fresh AI conversation session
- Or just chat normally in plain English!
