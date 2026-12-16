"""Antigravity SDK agent wrapper with strict path jailing, budget caps, and Telegram approval hooks."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from google.antigravity import (
    Agent,
    LiteRTAgentConfig,
    LocalAgentConfig,
    LocalOpenAIAgentConfig,
    types,
)
from google.antigravity.hooks import hooks, policy

from .config import BridgeConfig
from .media_tools import inspect_video
from .security import (
    AuditLogger,
    PathAccessError,
    is_dangerous_shell_command,
    is_sensitive_path,
    resolve_safe_path,
)

ApprovalCallback = Callable[[str, str], Awaitable[bool]]

FILE_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "view_file",
        "edit_file",
        "create_file",
        "list_directory",
        "search_directory",
        "find_file",
    }
)


@dataclass
class OutboundItem:
    """File or Instagram Reel package queued by the agent for delivery to Telegram."""

    path: Path
    kind: str  # "file" or "reel"
    caption: str = ""
    hashtags: str = ""
    force_tailscale: bool = False


@dataclass
class AgentTurnResult:
    """Final text response plus any queued files/reels produced during a turn."""

    text: str
    deliveries: list[OutboundItem] = field(default_factory=list)


def list_allowed_files(
    allowed_dirs: tuple[Path, ...],
    query: str = "",
    limit: int = 40,
) -> list[Path]:
    """List recent non-sensitive files inside allowed_dirs matching an optional substring."""
    q = query.strip().lower()
    matches: list[tuple[float, Path]] = []
    for base in allowed_dirs:
        if not base.exists():
            continue
        for item in base.rglob("*"):
            if not item.is_file() or is_sensitive_path(item):
                continue
            if q and q not in item.name.lower() and q not in str(item).lower():
                continue
            try:
                mtime = item.stat().st_mtime
            except OSError:
                continue
            matches.append((mtime, item))
    matches.sort(key=lambda pair: pair[0], reverse=True)
    return [p for _, p in matches[:limit]]


def _extract_path_args(args: dict) -> list[str]:
    found: list[str] = []
    for key, val in args.items():
        if isinstance(val, str) and any(tok in key.lower() for tok in ("path", "file", "dir")):
            found.append(val)
    return found


class PocketAgentRunner:
    """Maintains a single persistent Antigravity Agent session for the authorized user."""

    def __init__(
        self,
        config: BridgeConfig,
        audit: AuditLogger,
        approval_cb: ApprovalCallback,
    ) -> None:
        self.config = config
        self.audit = audit
        self.approval_cb = approval_cb
        self._agent: Agent | None = None
        self._lock = asyncio.Lock()
        self._pending_deliveries: list[OutboundItem] = []

        root = Path(__file__).resolve().parent.parent
        self._state_dir = root / "state"
        self._app_data_dir = root / "data"
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._app_data_dir.mkdir(parents=True, exist_ok=True)

    def _build_custom_tools(self) -> list:
        config = self.config
        deliveries = self._pending_deliveries
        audit = self.audit

        def list_shared_files(query: str = "", limit: int = 30) -> str:
            """List recent files inside the laptop's allowed folders (e.g., Inbox, Shared, Reels).

            Args:
                query: Optional filename or folder filter (case-insensitive substring).
                limit: Maximum number of files to return (default 30, max 60).
            """
            capped = max(1, min(limit, 60))
            files = list_allowed_files(config.allowed_dirs, query=query, limit=capped)
            if not files:
                return "No matching files found inside your allowed folders."
            lines = []
            for f in files:
                size_mb = f.stat().st_size / (1024 * 1024)
                lines.append(f"- {f} ({size_mb:.1f} MB)")
            return "\n".join(lines)

        def send_file_to_phone(
            file_path: str,
            caption: str = "",
            force_tailscale: bool = False,
        ) -> str:
            """Queue a file from an allowed laptop folder to be delivered to the user's iPhone on Telegram.

            Files up to MAX_TELEGRAM_MB are uploaded directly in Telegram; larger files automatically
            receive a one-time Tailscale-only download link.

            Args:
                file_path: Absolute path or path relative to an allowed folder.
                caption: Optional short message to send alongside the file.
                force_tailscale: Set True to force a Tailscale download link even for smaller files.
            """
            try:
                safe = resolve_safe_path(file_path, config.allowed_dirs, must_exist=True)
            except PathAccessError as exc:
                audit.log("tool_path_blocked", details={"tool": "send_file_to_phone", "path": file_path})
                return f"ERROR: {exc}"

            if not safe.is_file():
                return f"ERROR: '{safe}' is not a regular file."

            deliveries.append(
                OutboundItem(
                    path=safe,
                    kind="file",
                    caption=caption.strip(),
                    force_tailscale=force_tailscale,
                )
            )
            size_mb = safe.stat().st_size / (1024 * 1024)
            audit.log("queue_file_delivery", details={"path": str(safe), "size_mb": round(size_mb, 2)})
            return f"Queued '{safe.name}' ({size_mb:.1f} MB) for delivery to iPhone."

        def prep_instagram_reel(
            video_path: str,
            caption: str = "",
            hashtags: str = "",
        ) -> str:
            """Prepare an edited video reel and queue it with a copy-ready Instagram caption for iPhone.

            Args:
                video_path: Absolute path or path relative to an allowed folder.
                caption: Post caption text to include for easy copy/paste on iPhone.
                hashtags: Space-separated hashtags (e.g. '#coding #reels').
            """
            try:
                safe = resolve_safe_path(video_path, config.allowed_dirs, must_exist=True)
            except PathAccessError as exc:
                audit.log("tool_path_blocked", details={"tool": "prep_instagram_reel", "path": video_path})
                return f"ERROR: {exc}"

            if not safe.is_file():
                return f"ERROR: '{safe}' is not a regular file."

            meta = inspect_video(safe)
            deliveries.append(
                OutboundItem(
                    path=safe,
                    kind="reel",
                    caption=caption.strip(),
                    hashtags=hashtags.strip(),
                )
            )
            audit.log("queue_reel_handoff", details={"path": str(safe), "size_mb": round(meta.size_mb, 2)})
            return "Prepared Instagram Reel handoff:\n" + "\n".join(meta.summary_lines())

        return [list_shared_files, send_file_to_phone, prep_instagram_reel]

    def _build_policies_and_hooks(self):
        config = self.config
        audit = self.audit
        approval_cb = self.approval_cb

        async def handle_approval(tool_call: types.ToolCall, reason: str = "") -> bool:
            name = str(tool_call.name)
            if name == "run_command":
                cmd = str(tool_call.args.get("CommandLine", ""))
                blocked_reason = is_dangerous_shell_command(cmd)
                if blocked_reason:
                    audit.log("shell_hard_blocked", details={"cmd": cmd, "reason": blocked_reason})
                    return False
                summary = f"Run command:\n`{cmd}`"
            else:
                summary = f"Tool `{name}`\nArgs: `{tool_call.args}`"
                if reason:
                    summary += f"\nReason: {reason}"

            approved = await approval_cb(name, summary)
            audit.log("tool_approval", details={"tool": name, "approved": approved})
            return approved

        @hooks.pre_tool_call_decide
        async def enforce_jail(data: types.ToolCall) -> types.HookResult:
            name = str(data.name)
            if name in FILE_TOOL_NAMES:
                for p in _extract_path_args(data.args):
                    try:
                        resolve_safe_path(p, config.allowed_dirs, must_exist=False)
                    except PathAccessError as exc:
                        audit.log("hook_path_blocked", details={"tool": name, "path": p})
                        return types.HookResult(allow=False, message=str(exc))

            if name == "run_command":
                if not config.allow_shell_commands:
                    return types.HookResult(
                        allow=False,
                        message="Shell execution is disabled (ALLOW_SHELL_COMMANDS=false).",
                    )
                cmd = str(data.args.get("CommandLine", ""))
                blocked_reason = is_dangerous_shell_command(cmd)
                if blocked_reason:
                    audit.log("hook_shell_blocked", details={"cmd": cmd})
                    return types.HookResult(allow=False, message=blocked_reason)

            return types.HookResult(allow=True)

        def is_outside_inbox(args: dict) -> bool:
            paths = _extract_path_args(args)
            if not paths:
                return True
            for p in paths:
                try:
                    resolved = resolve_safe_path(p, config.allowed_dirs, must_exist=False)
                    if not resolved.is_relative_to(config.inbox_dir):
                        return True
                except PathAccessError:
                    return True
            return False

        policies = [
            *policy.workspace_only([str(d) for d in config.allowed_dirs]),
            policy.allow("list_shared_files"),
            policy.allow("send_file_to_phone"),
            policy.allow("prep_instagram_reel"),
            policy.allow("view_file"),
            policy.allow("list_directory"),
            policy.allow("search_directory"),
            policy.allow("find_file"),
        ]

        if config.allow_shell_commands:
            policies.append(policy.ask_user("run_command", handler=handle_approval))
        else:
            policies.append(policy.deny("run_command"))

        if config.confirm_file_writes:
            shared_single_dir = (
                len(config.allowed_dirs) == 1 and config.allowed_dirs[0] == config.inbox_dir
            )
            write_predicate = None if shared_single_dir else is_outside_inbox
            policies.append(
                policy.ask_user("edit_file", when=write_predicate, handler=handle_approval)
            )
            policies.append(
                policy.ask_user("create_file", when=write_predicate, handler=handle_approval)
            )

        return policies, [enforce_jail]

    def _build_agent_config(self):
        config = self.config
        policies, agent_hooks = self._build_policies_and_hooks()
        tools = self._build_custom_tools()

        allowed_list = "\n".join(f"- {d}" for d in config.allowed_dirs)
        system_instructions = (
            "You are PocketBridge, the user's personal laptop assistant reachable from their iPhone via Telegram.\n"
            "Strict security rules:\n"
            "1. Only operate inside these allowed folders:\n"
            f"{allowed_list}\n"
            f"   Incoming iPhone files are saved in: {config.inbox_dir}\n"
            "2. Never attempt to read secrets, .env files, SSH keys, browser cookies, or folders outside allowed folders.\n"
            "3. When the user asks for files (e.g. edited reels, documents, photos), find them with `list_shared_files` "
            "or file search tools, then call `send_file_to_phone` for each requested file.\n"
            "4. When the user asks to prep or post an Instagram Reel, call `prep_instagram_reel` with the video path, "
            "a natural caption, and relevant hashtags so the user can post safely from their iPhone.\n"
            "5. Keep replies concise and mobile-friendly."
        )

        capabilities = types.CapabilitiesConfig(
            enable_subagents=False,
            disabled_tools=[
                types.BuiltinTools.SEARCH_WEB,
                types.BuiltinTools.READ_URL_CONTENT,
                types.BuiltinTools.INVOKE_SUBAGENT,
                types.BuiltinTools.ASK_QUESTION,
            ],
            run_command_config=types.RunCommandConfig(
                enable_sandbox=True,
                timeout_seconds=60.0,
            ),
        )
        budget = types.BudgetConfig(
            max_model_calls=15,
            max_tool_calls=25,
            max_total_tokens=150_000,
            scope=types.BudgetScope.FORWARD_LOOKING,
        )

        common = dict(
            system_instructions=system_instructions,
            capabilities=capabilities,
            tools=tools,
            policies=policies,
            hooks=agent_hooks,
            workspaces=[str(d) for d in config.allowed_dirs],
            save_dir=str(self._state_dir),
            app_data_dir=str(self._app_data_dir),
            budget_config=budget,
        )

        if config.agent_backend == "ollama":
            cfg = LocalOpenAIAgentConfig(
                model=config.ollama_model,
                base_url=config.ollama_base_url,
                **common,
            ).lightweight()
            return cfg

        if config.agent_backend == "litert":
            if not config.litert_model_path:
                raise ValueError("LITERT_MODEL_PATH is required when AGENT_BACKEND=litert.")
            return LiteRTAgentConfig(model_path=config.litert_model_path, **common)

        kwargs = {**common, "api_key": config.gemini_api_key}
        if config.agent_model:
            kwargs["model"] = config.agent_model
        return LocalAgentConfig(**kwargs)

    async def start(self) -> None:
        if self._agent is not None:
            return
        cfg = self._build_agent_config()
        self._agent = Agent(config=cfg)
        await self._agent.__aenter__()

    async def stop(self) -> None:
        if self._agent is not None:
            await self._agent.__aexit__(None, None, None)
            self._agent = None

    async def reset(self) -> None:
        async with self._lock:
            await self.stop()
            await self.start()

    async def run_prompt(self, prompt: str) -> AgentTurnResult:
        async with self._lock:
            if self._agent is None:
                await self.start()
            assert self._agent is not None
            self._pending_deliveries.clear()
            response = await self._agent.chat(prompt)
            text = (await response.text()).strip()
            deliveries = list(self._pending_deliveries)
            self._pending_deliveries.clear()
            return AgentTurnResult(text=text or "Done.", deliveries=deliveries)
