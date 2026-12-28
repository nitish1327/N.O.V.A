"""Tool registry, JSON schemas (Ollama & Gemini), and confirmation safety gate."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable

from tools.cursor_tools import cursor_control, screen_vision_click
from tools.system_tools import (
    file_action,
    media_and_volume,
    open_app,
    open_url,
    run_shell_command,
    system_control,
    system_stats,
)

ConfirmationCallback = Callable[[str], bool]

# Optional reference to MemoryStore bound from main.py
_memory_store: Any = None


def bind_memory_store(store: Any) -> None:
    """Attach the active MemoryStore so the remember_preference tool persists data."""
    global _memory_store
    _memory_store = store


def remember_preference(key: str, value: str) -> str:
    """Save a simple user preference to local SQLite memory."""
    if _memory_store is None:
        return "Error: Memory store is not initialized."
    try:
        _memory_store.set_preference(key, value)
        return f"Saved preference '{key}' as '{value}'."
    except Exception as exc:
        return f"Error saving preference: {exc}"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    func: Callable[..., str]
    confirmation_check: Callable[[dict[str, Any]], str | None] | None = None


def _check_file_confirmation(args: dict[str, Any]) -> str | None:
    if str(args.get("action", "")).strip().lower() == "delete":
        target = str(args.get("path", "")).strip() or "(unspecified)"
        return f"delete '{target}' from nova_workspace"
    return None


def _check_system_control_confirmation(args: dict[str, Any]) -> str | None:
    action = str(args.get("action", "")).strip().lower().replace("-", "_").replace(" ", "_")
    target = str(args.get("target", "")).strip()
    if action == "kill_process":
        return f"terminate process '{target or '(unspecified)'}'"
    if action in {"shutdown", "restart", "sleep"}:
        return f"{action} this Windows computer"
    return None


def _check_shell_confirmation(args: dict[str, Any]) -> str | None:
    command = str(args.get("command", "")).strip()
    return f"run PowerShell command: {command}"


_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="open_app",
        description="Launch a desktop Windows application such as VS Code, Chrome, Edge, Terminal, File Explorer, Notepad, Calculator, Settings, or Spotify. For websites or URLs (like YouTube or GitHub), use open_url instead.",
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Friendly application name (e.g., 'vscode', 'chrome', 'terminal', 'explorer', 'spotify').",
                }
            },
            "required": ["name"],
        },
        func=open_app,
    ),
    ToolSpec(
        name="open_url",
        description="Open a website or URL (such as YouTube, GitHub, Reddit, or any https link) directly inside Chrome or another browser without launching duplicate apps.",
        parameters={
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Website URL, domain, or common site name (e.g., 'https://www.youtube.com', 'youtube.com', or 'youtube').",
                },
                "browser": {
                    "type": "string",
                    "enum": ["chrome", "edge", "firefox", "default"],
                    "description": "Browser to open the URL in (defaults to 'chrome').",
                },
            },
            "required": ["url"],
        },
        func=open_url,
    ),
    ToolSpec(
        name="system_stats",
        description="Get current Windows CPU percentage, RAM usage, disk usage, and battery status.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        func=system_stats,
    ),
    ToolSpec(
        name="media_and_volume",
        description="Adjust system volume, mute or unmute audio, or control media playback (play/pause, next, previous, stop).",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "set_volume",
                        "volume_up",
                        "volume_down",
                        "get_volume",
                        "mute",
                        "unmute",
                        "toggle_mute",
                        "play_pause",
                        "next_track",
                        "prev_track",
                        "stop",
                    ],
                    "description": "Volume or media action to perform.",
                },
                "level": {
                    "type": "integer",
                    "description": "Volume level (0-100) for set_volume, or step percentage (default 10) for volume_up/volume_down.",
                },
            },
            "required": ["action"],
        },
        func=media_and_volume,
    ),
    ToolSpec(
        name="cursor_control",
        description="Control the mouse cursor and keyboard: move, left/right/double click, scroll, type text, press keys, hotkeys, or query cursor position.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "move",
                        "click",
                        "left_click",
                        "right_click",
                        "double_click",
                        "scroll",
                        "scroll_up",
                        "scroll_down",
                        "type",
                        "press",
                        "hotkey",
                        "position",
                        "screen_size",
                    ],
                    "description": "Cursor or keyboard action to perform.",
                },
                "x": {"type": "integer", "description": "Horizontal pixel coordinate (optional for clicks)."},
                "y": {"type": "integer", "description": "Vertical pixel coordinate (optional for clicks)."},
                "text": {"type": "string", "description": "Text to type when action is 'type'."},
                "hotkey": {"type": "string", "description": "Key or hotkey combination (e.g., 'enter', 'ctrl+c', 'alt+tab')."},
                "amount": {"type": "integer", "description": "Scroll notches (positive up, negative down). Default is 3."},
            },
            "required": ["action"],
        },
        func=cursor_control,
    ),
    ToolSpec(
        name="screen_vision_click",
        description="Capture the current screen and use a local Ollama vision model to locate and click a described UI element.",
        parameters={
            "type": "object",
            "properties": {
                "target_description": {
                    "type": "string",
                    "description": "Clear visual description of the button, icon, or field to click.",
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "If true, locate the element and report coordinates without clicking.",
                },
            },
            "required": ["target_description"],
        },
        func=screen_vision_click,
    ),
    ToolSpec(
        name="file_action",
        description="Manage files strictly inside the sandboxed nova_workspace folder (list, read, create, write, append, or delete). Delete requires user confirmation.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "read", "create", "write", "append", "delete"],
                    "description": "File operation to run inside nova_workspace.",
                },
                "path": {
                    "type": "string",
                    "description": "Relative path inside nova_workspace (omit or '.' for list root).",
                },
                "content": {
                    "type": "string",
                    "description": "Text content for create, write, or append.",
                },
            },
            "required": ["action"],
        },
        func=file_action,
        confirmation_check=_check_file_confirmation,
    ),
    ToolSpec(
        name="system_control",
        description="Lock the workstation, put it to sleep, restart, shut down, or terminate a process. Destructive actions require explicit user confirmation.",
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["kill_process", "shutdown", "restart", "sleep", "lock"],
                    "description": "System control action.",
                },
                "target": {
                    "type": "string",
                    "description": "Process name or PID when action is kill_process.",
                },
            },
            "required": ["action"],
        },
        func=system_control,
        confirmation_check=_check_system_control_confirmation,
    ),
    ToolSpec(
        name="run_shell_command",
        description="Execute a PowerShell command on Windows. Always requires explicit user confirmation before running.",
        parameters={
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Exact PowerShell command to execute.",
                }
            },
            "required": ["command"],
        },
        func=run_shell_command,
        confirmation_check=_check_shell_confirmation,
    ),
    ToolSpec(
        name="remember_preference",
        description="Persist a user preference (such as preferred name, editor, or default app) in local SQLite memory across restarts.",
        parameters={
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Short preference key (e.g., 'preferred_browser')."},
                "value": {"type": "string", "description": "Preference value to remember."},
            },
            "required": ["key", "value"],
        },
        func=remember_preference,
    ),
]

TOOL_REGISTRY: dict[str, ToolSpec] = {spec.name: spec for spec in _SPECS}
TOOLS: dict[str, Callable[..., str]] = {spec.name: spec.func for spec in _SPECS}

# OpenAI / Ollama JSON function-calling schema format
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }
    for spec in _SPECS
]


def get_gemini_function_declarations() -> list[Any]:
    """Build google.genai.types.FunctionDeclaration objects from the shared registry."""
    from google.genai import types

    return [
        types.FunctionDeclaration(
            name=spec.name,
            description=spec.description,
            parameters_json_schema=spec.parameters,
        )
        for spec in _SPECS
    ]


def is_explicit_yes(reply: str) -> bool:
    """Return True only for an unambiguous affirmative confirmation starting with 'yes'."""
    normalized = re.sub(r"[^a-z\s]", "", reply.strip().lower())
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if not normalized:
        return False
    allowed_exact = {
        "yes",
        "yes sir",
        "yes please",
        "yes nova",
        "yes go ahead",
        "yes proceed",
        "yes do it",
        "yes confirm",
        "yes confirmed",
    }
    return normalized in allowed_exact


def is_confirmation_required(name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
    """Check whether executing a tool call requires explicit user confirmation."""
    spec = TOOL_REGISTRY.get(name)
    if spec is None or spec.confirmation_check is None:
        return False, ""
    reason = spec.confirmation_check(arguments)
    return (bool(reason), reason or "")


def execute_tool(
    name: str,
    arguments: dict[str, Any] | None = None,
    confirm_callback: ConfirmationCallback | None = None,
) -> str:
    """Validate, optionally confirm, and execute a registered tool."""
    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        return f"Error: Unknown tool '{name}'."

    args = dict(arguments or {})
    # Guard against unexpected keys hallucinated by small local models
    allowed_keys = set(spec.parameters.get("properties", {}).keys())
    filtered_args = {k: v for k, v in args.items() if k in allowed_keys}

    needs_confirm, reason = is_confirmation_required(name, filtered_args)
    if needs_confirm:
        if confirm_callback is None:
            return f"Cancelled: Action requires explicit user confirmation to {reason}."
        if not confirm_callback(reason):
            return f"Cancelled by user: Did not {reason}."

    try:
        result = spec.func(**filtered_args)
        return str(result)
    except TypeError as exc:
        return f"Error: Invalid arguments for '{name}': {exc}"
    except Exception as exc:
        return f"Error executing '{name}': {exc}"
