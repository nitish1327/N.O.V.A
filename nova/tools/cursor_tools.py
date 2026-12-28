"""Cursor/keyboard automation (PyAutoGUI) and optional local Ollama vision clicking."""

from __future__ import annotations

import base64
import io
import json
import re
from typing import Any

import config

# Always enforce PyAutoGUI's corner failsafe whenever it is available.
try:
    import pyautogui as _pyautogui

    _pyautogui.FAILSAFE = True
    _pyautogui.PAUSE = 0.08
except ImportError:
    _pyautogui = None  # type: ignore[assignment]


_KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "windows": "win",
    "super": "win",
    "command": "win",
    "cmd": "win",
    "return": "enter",
    "escape": "esc",
    "del": "delete",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "spacebar": "space",
}


def _require_pyautogui():
    if _pyautogui is None:
        raise RuntimeError("pyautogui is not installed. Install it with 'pip install pyautogui'.")
    # Re-assert safety invariant before every interaction.
    _pyautogui.FAILSAFE = True
    return _pyautogui


def _normalize_key(token: str) -> str:
    cleaned = token.strip().lower()
    return _KEY_ALIASES.get(cleaned, cleaned)


def cursor_control(
    action: str,
    x: int | None = None,
    y: int | None = None,
    text: str = "",
    hotkey: str = "",
    amount: int = 3,
) -> str:
    """Control mouse movement, clicks, scrolling, typing, and hotkeys safely."""
    try:
        pag = _require_pyautogui()
    except RuntimeError as exc:
        return f"Error: {exc}"

    norm = action.strip().lower().replace("-", "_").replace(" ", "_")

    try:
        screen_w, screen_h = pag.size()

        if norm == "position":
            pos = pag.position()
            return f"Cursor is at ({pos.x}, {pos.y}) on a {screen_w}x{screen_h} screen."

        if norm == "screen_size":
            return f"Screen resolution is {screen_w}x{screen_h}."

        if norm == "move":
            if x is None or y is None:
                return "Error: 'x' and 'y' coordinates are required to move the cursor."
            tx = max(0, min(screen_w - 1, int(x)))
            ty = max(0, min(screen_h - 1, int(y)))
            pag.moveTo(tx, ty, duration=0.2)
            return f"Moved cursor to ({tx}, {ty})."

        if norm in {"click", "left_click"}:
            if x is not None and y is not None:
                tx = max(0, min(screen_w - 1, int(x)))
                ty = max(0, min(screen_h - 1, int(y)))
                pag.click(tx, ty, button="left")
                return f"Left-clicked at ({tx}, {ty})."
            pag.click(button="left")
            pos = pag.position()
            return f"Left-clicked at ({pos.x}, {pos.y})."

        if norm == "right_click":
            if x is not None and y is not None:
                tx = max(0, min(screen_w - 1, int(x)))
                ty = max(0, min(screen_h - 1, int(y)))
                pag.click(tx, ty, button="right")
                return f"Right-clicked at ({tx}, {ty})."
            pag.click(button="right")
            pos = pag.position()
            return f"Right-clicked at ({pos.x}, {pos.y})."

        if norm == "double_click":
            if x is not None and y is not None:
                tx = max(0, min(screen_w - 1, int(x)))
                ty = max(0, min(screen_h - 1, int(y)))
                pag.doubleClick(tx, ty)
                return f"Double-clicked at ({tx}, {ty})."
            pag.doubleClick()
            pos = pag.position()
            return f"Double-clicked at ({pos.x}, {pos.y})."

        if norm == "scroll":
            pag.scroll(int(amount) * 120)
            direction = "up" if amount >= 0 else "down"
            return f"Scrolled {direction} by {abs(int(amount))} notches."

        if norm == "scroll_up":
            step = abs(int(amount)) if amount else 3
            pag.scroll(step * 120)
            return f"Scrolled up by {step} notches."

        if norm == "scroll_down":
            step = abs(int(amount)) if amount else 3
            pag.scroll(-step * 120)
            return f"Scrolled down by {step} notches."

        if norm == "type":
            if not text:
                return "Error: 'text' is required for type action."
            pag.write(text, interval=0.015)
            return f"Typed {len(text)} characters."

        if norm == "press":
            key_name = _normalize_key(hotkey or text)
            if not key_name:
                return "Error: Specify a key name in 'hotkey' (e.g., enter, escape, tab)."
            pag.press(key_name)
            return f"Pressed key '{key_name}'."

        if norm == "hotkey":
            if not hotkey:
                return "Error: 'hotkey' is required (e.g., 'ctrl+c', 'alt+tab', 'win+d')."
            keys = [_normalize_key(k) for k in hotkey.split("+") if k.strip()]
            if not keys:
                return "Error: Could not parse any keys from hotkey string."
            pag.hotkey(*keys)
            return f"Pressed hotkey '{'+'.join(keys)}'."

        return (
            f"Error: Unknown cursor action '{action}'. Valid actions: move, click, "
            "right_click, double_click, scroll, scroll_up, scroll_down, type, press, "
            "hotkey, position, screen_size."
        )
    except pag.FailSafeException:
        return "Aborted: PyAutoGUI failsafe triggered because the mouse reached a screen corner."
    except Exception as exc:
        return f"Error performing cursor action '{action}': {exc}"


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    """Parse a JSON object from raw model output, tolerating code fences or brief prose."""
    cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{[^{}]*\}", cleaned, flags=re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def screen_vision_click(target_description: str, dry_run: bool = False) -> str:
    """Capture a screenshot via mss and ask a local Ollama vision model where to click."""
    target = target_description.strip()
    if not target:
        return "Error: Provide a target description of the UI element to locate."

    try:
        import mss
        from PIL import Image
        import ollama
    except ImportError as exc:
        return (
            f"Error: Missing dependency for screen vision ({exc}). "
            "Ensure 'mss', 'Pillow', and 'ollama' are installed."
        )

    if not dry_run:
        try:
            pag = _require_pyautogui()
        except RuntimeError as exc:
            return f"Error: {exc}"
    else:
        pag = None

    try:
        with mss.mss() as sct:
            # monitor[1] is the primary display (monitor[0] is the combined virtual desktop)
            monitor = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw_shot = sct.grab(monitor)
            image = Image.frombytes("RGB", raw_shot.size, raw_shot.rgb)
            mon_left = int(monitor["left"])
            mon_top = int(monitor["top"])
            orig_w, orig_h = image.size

        # Downscale for faster local VLM inference while preserving aspect ratio
        max_width = 1280
        if orig_w > max_width:
            ratio = max_width / float(orig_w)
            resized = image.resize((max_width, int(orig_h * ratio)))
        else:
            resized = image

        buffer = io.BytesIO()
        resized.save(buffer, format="PNG")
        img_b64 = base64.b64encode(buffer.getvalue()).decode("ascii")

        vision_prompt = (
            "You are a UI element locator. Find the center of the requested element on this screenshot.\n"
            f"Target element: {target}\n"
            "Respond with ONLY a single JSON object using normalized coordinates from 0 to 1000:\n"
            '{"found": true, "x": 500, "y": 500, "confidence": 0.9, "label": "short name"}\n'
            'If the element is not visible, respond: {"found": false, "x": 0, "y": 0, "confidence": 0.0, "label": ""}'
        )

        client = ollama.Client(host=config.OLLAMA_HOST, timeout=config.OLLAMA_TIMEOUT)
        kwargs: dict[str, Any] = {
            "model": config.OLLAMA_VISION_MODEL,
            "messages": [
                {
                    "role": "user",
                    "content": vision_prompt,
                    "images": [img_b64],
                }
            ],
            "options": {"temperature": 0},
        }
        try:
            response = client.chat(**kwargs, think=False)
        except TypeError:
            response = client.chat(**kwargs)

        raw_content = getattr(response.message, "content", "") or ""
        data = _extract_json_object(raw_content)
        if not data:
            return (
                f"Vision model '{config.OLLAMA_VISION_MODEL}' did not return valid coordinates. "
                f"Raw reply: {raw_content[:200]}"
            )

        if not data.get("found"):
            return f"Could not locate '{target}' on the current screen."

        nx = float(data["x"])
        ny = float(data["y"])
        # Clamp normalized 0..1000 coordinates and map back to real display pixels
        nx = max(0.0, min(1000.0, nx))
        ny = max(0.0, min(1000.0, ny))
        real_x = max(mon_left, min(mon_left + orig_w - 1, mon_left + int(round((nx / 1000.0) * orig_w))))
        real_y = max(mon_top, min(mon_top + orig_h - 1, mon_top + int(round((ny / 1000.0) * orig_h))))
        label = str(data.get("label") or target)

        if dry_run or pag is None:
            return f"Located '{label}' at approximately ({real_x}, {real_y}). Dry run only; did not click."

        pag.moveTo(real_x, real_y, duration=0.25)
        pag.click(real_x, real_y, button="left")
        return f"Located and clicked '{label}' at ({real_x}, {real_y})."
    except Exception as exc:
        if _pyautogui is not None and isinstance(exc, _pyautogui.FailSafeException):
            return "Aborted: PyAutoGUI failsafe triggered because the mouse reached a screen corner."
        return (
            f"Error running screen_vision_click with model '{config.OLLAMA_VISION_MODEL}': {exc}. "
            "Ensure a vision-capable Ollama model is pulled and set in OLLAMA_VISION_MODEL."
        )
