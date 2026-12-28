"""Dark-mode J.A.R.V.I.S.-inspired desktop HUD for N.O.V.A. built with PySide6."""

from __future__ import annotations

import ast
import ctypes
import ctypes.wintypes
import html
import json
import math
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

# Ensure sibling modules resolve cleanly regardless of working directory
_BASE_DIR = Path(__file__).resolve().parent
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

import config
from memory import MemoryStore
from router import HybridRouter
from tools import bind_memory_store, is_explicit_yes
from tools.system_tools import get_system_stats_dict


def format_tool_badge(raw_event: str) -> str | None:
    """Format a router tool event string into a concise HUD badge label.

    Examples:
        "tool:open_app({'name': 'chrome'})" -> "open_app → chrome"
        "tool:open_url({'url': 'youtube', 'browser': 'chrome'})" -> "open_url → youtube (chrome)"
        "tool:system_stats({})" -> "system_stats"
        "result:..." -> None (hidden from compact badge stream)
    """
    if not raw_event.startswith("tool:"):
        return None
    body = raw_event[5:].strip()
    paren_idx = body.find("(")
    if paren_idx == -1 or not body.endswith(")"):
        return body

    fn_name = body[:paren_idx].strip()
    args_str = body[paren_idx + 1 : -1].strip()
    args: dict[str, Any] = {}
    if args_str:
        try:
            parsed = ast.literal_eval(args_str)
            if isinstance(parsed, dict):
                args = parsed
        except (ValueError, SyntaxError):
            short = args_str[:48] + ("..." if len(args_str) > 48 else "")
            return f"{fn_name} → {short}"

    if not args:
        return fn_name
    if fn_name == "open_app" and "name" in args:
        return f"open_app → {args['name']}"
    if fn_name == "open_url" and "url" in args:
        browser = args.get("browser")
        return f"open_url → {args['url']} ({browser})" if browser else f"open_url → {args['url']}"
    if fn_name == "file_action":
        action = args.get("action", "")
        path = args.get("path", "")
        return f"file_action → {action} {path}".strip()
    if fn_name == "media_and_volume":
        action = args.get("action", "")
        level = args.get("level")
        return f"media_and_volume → {action} ({level})" if level is not None else f"media_and_volume → {action}"
    if fn_name == "cursor_control":
        action = args.get("action", "")
        if "x" in args and "y" in args:
            return f"cursor_control → {action} ({args['x']}, {args['y']})"
        if args.get("hotkey"):
            return f"cursor_control → {action} {args['hotkey']}"
        return f"cursor_control → {action}".strip()
    if fn_name == "screen_vision_click" and args.get("target_description"):
        return f"screen_vision_click → {str(args['target_description'])[:40]}"
    if fn_name == "system_control":
        target = args.get("target", "")
        return f"system_control → {args.get('action', '')} {target}".strip()
    if fn_name == "run_shell_command" and args.get("command"):
        cmd = str(args["command"])
        return f"run_shell_command → {cmd[:42]}{'...' if len(cmd) > 42 else ''}"
    if fn_name == "remember_preference":
        return f"remember_preference → {args.get('key', '')} = {args.get('value', '')}"

    summary = ", ".join(f"{k}={v}" for k, v in list(args.items())[:2])
    if len(summary) > 48:
        summary = summary[:45] + "..."
    return f"{fn_name} → {summary}"


def _enable_windows_dark_titlebar(hwnd: int) -> None:
    """Ask Windows DWM to paint the native window frame dark obsidian."""
    if sys.platform != "win32":
        return
    try:
        value = ctypes.c_int(1)
        # DWMWA_USE_IMMERSIVE_DARK_MODE (20 on Win11 / Win10 2004+)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.wintypes.HWND(hwnd), 20, ctypes.byref(value), ctypes.sizeof(value)
        )
    except Exception:
        pass


_HUD_STYLESHEET = """
QMainWindow, QWidget#root {
    background-color: #060A10;
    color: #DCEFF7;
    font-family: "Segoe UI", "Inter", sans-serif;
}

QFrame#headerBar, QFrame#orbPanel, QFrame#statsBar, QFrame#inputBar {
    background-color: #0B121D;
    border: 1px solid rgba(0, 229, 255, 0.22);
    border-radius: 12px;
}

QFrame#chatFrame {
    background-color: #080E17;
    border: 1px solid rgba(0, 229, 255, 0.16);
    border-radius: 12px;
}

QFrame#confirmBanner {
    background-color: rgba(48, 28, 6, 0.94);
    border: 1px solid rgba(255, 179, 0, 0.72);
    border-radius: 10px;
}

QLabel#titleLabel {
    color: #00E5FF;
    font-size: 20px;
    font-weight: 700;
    letter-spacing: 5px;
    background: transparent;
}

QLabel#subtitleLabel {
    color: #6797AA;
    font-size: 9px;
    font-weight: 600;
    letter-spacing: 2px;
    background: transparent;
}

QLabel#orbCaption {
    color: #8CDDF0;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 2px;
    background: transparent;
}

QLabel#orbSubCaption {
    color: #5E8092;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 10px;
    background: transparent;
}

QLabel#statusBadge {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px;
    font-weight: 700;
    padding: 5px 12px;
    border-radius: 12px;
    background-color: rgba(0, 229, 255, 0.12);
    color: #00E5FF;
    border: 1px solid rgba(0, 229, 255, 0.45);
}

QPushButton#modeToggle {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 10px;
    font-weight: 700;
    padding: 6px 12px;
    border-radius: 12px;
    background-color: rgba(0, 229, 255, 0.10);
    color: #9EEFFF;
    border: 1px solid rgba(0, 229, 255, 0.40);
}
QPushButton#modeToggle:hover {
    background-color: rgba(0, 229, 255, 0.20);
}
QPushButton#modeToggle[mode="web"] {
    background-color: rgba(0, 145, 234, 0.24);
    color: #80D8FF;
    border: 1px solid #29B6F6;
}

QPushButton#ghostButton {
    font-size: 11px;
    padding: 5px 10px;
    border-radius: 8px;
    color: #7FA5B6;
    background-color: transparent;
    border: 1px solid rgba(127, 165, 182, 0.26);
}
QPushButton#ghostButton:hover {
    color: #00E5FF;
    border: 1px solid rgba(0, 229, 255, 0.55);
    background-color: rgba(0, 229, 255, 0.08);
}

QScrollArea#chatScroll {
    background: transparent;
    border: none;
}
QWidget#chatContainer {
    background: transparent;
}

QScrollBar:vertical {
    background: rgba(11, 18, 29, 0.6);
    width: 7px;
    margin: 6px 2px 6px 0px;
    border-radius: 3px;
}
QScrollBar::handle:vertical {
    background: rgba(0, 229, 255, 0.35);
    min-height: 28px;
    border-radius: 3px;
}
QScrollBar::handle:vertical:hover {
    background: rgba(0, 229, 255, 0.65);
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}

QLabel#statTitle {
    color: #5C8396;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 1px;
    background: transparent;
}

QLabel#statValue {
    color: #B8F2FF;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 11px;
    font-weight: 600;
    background: transparent;
}

QProgressBar#statBar {
    background-color: rgba(255, 255, 255, 0.07);
    border: none;
    border-radius: 3px;
    min-height: 5px;
    max-height: 5px;
}
QProgressBar#statBar::chunk {
    background-color: #00E5FF;
    border-radius: 3px;
}

QLineEdit#chatInput {
    background-color: #070C14;
    color: #E6F8FF;
    border: 1px solid rgba(0, 229, 255, 0.28);
    border-radius: 10px;
    padding: 9px 14px;
    font-size: 13px;
    selection-background-color: #00B8D4;
}
QLineEdit#chatInput:focus {
    border: 1px solid #00E5FF;
    background-color: #08101B;
}

QPushButton#sendButton {
    background-color: rgba(0, 229, 255, 0.18);
    color: #00E5FF;
    border: 1px solid #00E5FF;
    border-radius: 10px;
    padding: 9px 18px;
    font-size: 12px;
    font-weight: 700;
    letter-spacing: 1px;
}
QPushButton#sendButton:hover {
    background-color: rgba(0, 229, 255, 0.30);
}
QPushButton#sendButton:pressed {
    background-color: rgba(0, 229, 255, 0.44);
}
QPushButton#sendButton:disabled {
    color: #3F5F6D;
    border-color: rgba(63, 95, 109, 0.4);
    background-color: rgba(20, 32, 44, 0.5);
}

QPushButton#micButton {
    background-color: rgba(0, 229, 255, 0.14);
    color: #00E5FF;
    border: 1px solid rgba(0, 229, 255, 0.65);
    border-radius: 20px;
    min-width: 40px;
    max-width: 40px;
    min-height: 40px;
    max-height: 40px;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 10px;
    font-weight: 700;
}
QPushButton#micButton:hover {
    background-color: rgba(0, 229, 255, 0.28);
}
QPushButton#micButton[recording="true"] {
    background-color: rgba(0, 255, 200, 0.28);
    color: #00FFC8;
    border: 2px solid #00FFC8;
}

QPushButton#wakeToggle {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 10px;
    font-weight: 700;
    padding: 8px 12px;
    border-radius: 10px;
    background-color: rgba(255, 255, 255, 0.04);
    color: #7FA2B3;
    border: 1px solid rgba(127, 162, 179, 0.32);
}
QPushButton#wakeToggle:hover {
    border-color: rgba(0, 229, 255, 0.55);
    color: #AEEFFF;
}
QPushButton#wakeToggle:checked {
    background-color: rgba(0, 255, 200, 0.16);
    color: #00FFC8;
    border: 1px solid #00FFC8;
}

QPushButton#confirmYesBtn {
    background-color: rgba(255, 179, 0, 0.24);
    color: #FFD54F;
    border: 1px solid #FFB300;
    border-radius: 8px;
    padding: 6px 14px;
    font-weight: 700;
    font-size: 11px;
}
QPushButton#confirmYesBtn:hover {
    background-color: rgba(255, 179, 0, 0.40);
}

QPushButton#confirmNoBtn {
    background-color: rgba(255, 82, 82, 0.16);
    color: #FF8A80;
    border: 1px solid rgba(255, 82, 82, 0.65);
    border-radius: 8px;
    padding: 6px 14px;
    font-weight: 700;
    font-size: 11px;
}
QPushButton#confirmNoBtn:hover {
    background-color: rgba(255, 82, 82, 0.30);
}

QFrame#userBubble {
    background-color: #102033;
    border: 1px solid rgba(0, 184, 212, 0.35);
    border-radius: 12px;
}

QFrame#assistantBubble {
    background-color: #091420;
    border: 1px solid rgba(0, 229, 255, 0.22);
    border-left: 3px solid #00E5FF;
    border-radius: 12px;
}

QLabel#toolBadge {
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 10px;
    color: #00E5FF;
    background-color: rgba(0, 229, 255, 0.10);
    border: 1px solid rgba(0, 229, 255, 0.32);
    border-radius: 8px;
    padding: 3px 9px;
}

QLabel#noticeLabel {
    font-size: 11px;
    color: #84B4C6;
    background-color: rgba(0, 229, 255, 0.05);
    border: 1px dashed rgba(0, 229, 255, 0.22);
    border-radius: 8px;
    padding: 5px 10px;
}
QLabel#noticeLabel[level="warn"] {
    color: #FFCC80;
    background-color: rgba(255, 179, 0, 0.08);
    border: 1px dashed rgba(255, 179, 0, 0.38);
}
QLabel#noticeLabel[level="error"] {
    color: #FF8A80;
    background-color: rgba(255, 82, 82, 0.09);
    border: 1px dashed rgba(255, 82, 82, 0.42);
}
"""


def _import_pyside6():
    try:
        from PySide6 import QtCore, QtGui, QtWidgets

        return QtCore, QtGui, QtWidgets
    except ImportError:
        print(
            "PySide6 is not installed in this Python environment.\n"
            "Install it with:\n"
            "    pip install PySide6\n"
            "Then launch the HUD with:\n"
            "    python ui_app.py"
        )
        return None


def _build_ui_classes(QtCore: Any, QtGui: Any, QtWidgets: Any):
    QColor = QtGui.QColor
    QPainter = QtGui.QPainter
    QPen = QtGui.QPen
    QRadialGradient = QtGui.QRadialGradient
    Qt = QtCore.Qt
    Signal = QtCore.Signal
    QTimer = QtCore.QTimer
    QRectF = QtCore.QRectF

    STATE_COLORS: dict[str, str] = {
        "Idle": "#00E5FF",
        "Listening...": "#00FFC8",
        "Thinking...": "#FFB300",
        "Speaking...": "#38D6FF",
        "Confirming": "#FF9100",
        "Error": "#FF5252",
    }

    class VoiceOrbWidget(QtWidgets.QWidget):
        """Animated Arc-Reactor-style voice orb with reactive radial waveform bars."""

        def __init__(self, parent: Any = None) -> None:
            super().__init__(parent)
            self.setMinimumSize(170, 150)
            self.setMaximumHeight(168)
            self._state = "Idle"
            self._phase = 0.0
            self._target_level = 0.0
            self._display_level = 0.0
            self._bars = 36

            self._anim_timer = QTimer(self)
            self._anim_timer.setInterval(33)  # ~30 FPS smooth, low CPU
            self._anim_timer.timeout.connect(self._tick)
            self._anim_timer.start()

        def set_state(self, state: str) -> None:
            self._state = state
            if state not in {"Listening...", "Speaking..."}:
                self._target_level = 0.0
            self.update()

        def set_audio_level(self, level: float) -> None:
            self._target_level = max(0.0, min(1.0, float(level)))

        def _tick(self) -> None:
            speed = {
                "Idle": 0.028,
                "Listening...": 0.075,
                "Thinking...": 0.115,
                "Speaking...": 0.085,
                "Confirming": 0.065,
                "Error": 0.045,
            }.get(self._state, 0.03)
            self._phase += speed

            lerp = 0.38 if self._target_level > self._display_level else 0.16
            self._display_level += (self._target_level - self._display_level) * lerp
            self.update()

        def paintEvent(self, _event: Any) -> None:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing, True)

            w = float(self.width())
            h = float(self.height())
            cx, cy = w * 0.5, h * 0.5
            base_r = min(w, h) * 0.30

            accent = QColor(STATE_COLORS.get(self._state, "#00E5FF"))
            breath = 0.5 + 0.5 * math.sin(self._phase * 1.6)
            energy = self._display_level
            if self._state == "Thinking...":
                energy = max(energy, 0.25 + 0.20 * breath)
            elif self._state == "Listening...":
                energy = max(energy, 0.14 + 0.08 * breath)
            elif self._state == "Speaking...":
                energy = max(energy, 0.18 + 0.12 * math.sin(self._phase * 2.4))
            elif self._state == "Confirming":
                energy = max(energy, 0.22 * breath)

            # 1. Soft outer ambient halo
            halo_r = base_r * (1.85 + 0.38 * energy + 0.08 * breath)
            halo = QRadialGradient(cx, cy, halo_r)
            c0 = QColor(accent)
            c0.setAlpha(int(68 + 65 * energy))
            c1 = QColor(accent)
            c1.setAlpha(int(18 + 20 * energy))
            c2 = QColor(accent)
            c2.setAlpha(0)
            halo.setColorAt(0.0, c0)
            halo.setColorAt(0.55, c1)
            halo.setColorAt(1.0, c2)
            painter.setPen(Qt.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QRectF(cx - halo_r, cy - halo_r, halo_r * 2, halo_r * 2))

            # 2. Outer compass tick ring
            tick_r1 = base_r * 1.48
            tick_r2 = base_r * 1.56
            tick_color = QColor(accent)
            tick_color.setAlpha(95)
            painter.setPen(QPen(tick_color, 1.2))
            for i in range(48):
                angle = (i * 2.0 * math.pi / 48.0) + self._phase * 0.18
                length_boost = 3.5 if i % 6 == 0 else 0.0
                x1 = cx + math.cos(angle) * tick_r1
                y1 = cy + math.sin(angle) * tick_r1
                x2 = cx + math.cos(angle) * (tick_r2 + length_boost)
                y2 = cy + math.sin(angle) * (tick_r2 + length_boost)
                painter.drawLine(QtCore.QPointF(x1, y1), QtCore.QPointF(x2, y2))

            # 3. Rotating segmented HUD arcs
            outer_arc_r = base_r * 1.32
            outer_rect = QRectF(cx - outer_arc_r, cy - outer_arc_r, outer_arc_r * 2, outer_arc_r * 2)
            arc_c = QColor(accent)
            arc_c.setAlpha(185)
            painter.setPen(QPen(arc_c, 2.2, Qt.SolidLine, Qt.RoundCap))
            base_deg = (self._phase * 28.0) % 360.0
            for start_offset, span in ((0, 72), (120, 62), (240, 82)):
                painter.drawArc(outer_rect, int((base_deg + start_offset) * 16), int(span * 16))

            # Counter-rotating inner tech arc
            inner_arc_r = base_r * 1.08
            inner_rect = QRectF(cx - inner_arc_r, cy - inner_arc_r, inner_arc_r * 2, inner_arc_r * 2)
            inner_c = QColor(accent)
            inner_c.setAlpha(140)
            painter.setPen(QPen(inner_c, 1.8, Qt.SolidLine, Qt.RoundCap))
            rev_deg = (-self._phase * 44.0) % 360.0
            for start_offset, span in ((15, 115), (195, 115)):
                painter.drawArc(inner_rect, int((rev_deg + start_offset) * 16), int(span * 16))

            # 4. Reactive radial waveform bars
            bar_base = base_r * 0.84
            bar_c = QColor(accent)
            bar_c.setAlpha(int(165 + 80 * energy))
            painter.setPen(QPen(bar_c, 2.2, Qt.SolidLine, Qt.RoundCap))
            for i in range(self._bars):
                angle = (i * 2.0 * math.pi / self._bars) - self._phase * 0.35
                wave = 0.5 + 0.5 * math.sin(i * 0.65 + self._phase * 3.8)
                wave2 = 0.5 + 0.5 * math.cos(i * 1.2 - self._phase * 2.6)
                bar_len = base_r * (0.08 + 0.08 * breath * wave + 0.44 * energy * (0.45 + 0.55 * wave2))
                x1 = cx + math.cos(angle) * bar_base
                y1 = cy + math.sin(angle) * bar_base
                x2 = cx + math.cos(angle) * (bar_base + bar_len)
                y2 = cy + math.sin(angle) * (bar_base + bar_len)
                painter.drawLine(QtCore.QPointF(x1, y1), QtCore.QPointF(x2, y2))

            # 5. Glowing central core sphere
            core_r = base_r * (0.62 + 0.06 * breath + 0.14 * energy)
            core_grad = QRadialGradient(cx, cy, core_r)
            white_hot = QColor(235, 252, 255, int(195 + 55 * energy))
            mid_tone = QColor(accent)
            mid_tone.setAlpha(int(180 + 60 * energy))
            edge_tone = QColor(accent)
            edge_tone.setAlpha(35)
            core_grad.setColorAt(0.0, white_hot)
            core_grad.setColorAt(0.45, mid_tone)
            core_grad.setColorAt(1.0, edge_tone)
            painter.setPen(Qt.NoPen)
            painter.setBrush(core_grad)
            painter.drawEllipse(QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2))

            ring_pen = QColor(accent)
            ring_pen.setAlpha(230)
            painter.setPen(QPen(ring_pen, 1.5))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2))

    class NovaController(QtCore.QObject):
        """Coordinates background STT, wake-word, Ollama/Gemini router, TTS, and hotkey safely."""

        state_changed = Signal(str, str)
        audio_level = Signal(float)
        user_message = Signal(str, str)
        assistant_message = Signal(str, str, str, list)
        tool_badge = Signal(str)
        notice_message = Signal(str, str)
        confirm_requested = Signal(str)
        confirm_resolved = Signal()
        wake_state_changed = Signal(bool, str)

        def __init__(
            self,
            memory: MemoryStore,
            model_override: str | None = None,
        ) -> None:
            super().__init__()
            self.memory = memory
            self.router = HybridRouter(
                memory=memory,
                model_override=model_override,
                on_tool_event=self._on_tool_event,
            )
            self.routing_mode = "offline"  # "offline" (default local-first) | "web" (force Gemini)

            self._stt: Any = None
            self._tts: Any = None
            self._wake: Any = None

            self._shutdown_event = threading.Event()
            self._turn_lock = threading.Lock()
            self._record_stop_event = threading.Event()
            self._record_finish_event = threading.Event()
            self._recording_active = threading.Event()

            # Wake-word loop control
            self._wake_enabled = False
            self._wake_pause_event = threading.Event()
            self._wake_loop_stop = threading.Event()
            self._wake_thread: threading.Thread | None = None
            self._wake_stream_idle = threading.Event()
            self._wake_stream_idle.set()

            # Global hotkey listener
            self._hotkey_listener: Any = None

            # Interactive confirmation coordination
            self._confirm_lock = threading.Lock()
            self._confirm_event: threading.Event | None = None
            self._confirm_result: bool = False
            self._confirm_stt_stop: threading.Event | None = None

        def _on_tool_event(self, raw_event: str) -> None:
            badge = format_tool_badge(raw_event)
            if badge:
                self.tool_badge.emit(badge)

        def start_services(self) -> None:
            """Launch non-blocking startup diagnostics and global Ctrl+Space hotkey listener."""
            self._start_global_hotkey()
            threading.Thread(target=self._run_startup_checks, daemon=True).start()

        def _run_startup_checks(self) -> None:
            # Check Ollama connectivity without stalling window startup
            tags_url = config.OLLAMA_HOST.rstrip("/") + "/api/tags"
            try:
                with urllib.request.urlopen(tags_url, timeout=2.5) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                models = [str(m.get("name", "")) for m in payload.get("models", [])]
                target = self.router.ollama_model
                if not any(m == target or m.startswith(target + ":") for m in models):
                    self.notice_message.emit(
                        "warn",
                        f"Ollama is online, but model '{target}' is not pulled yet. Run: ollama pull {target}",
                    )
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
                self.notice_message.emit(
                    "warn",
                    f"Ollama is not reachable at {config.OLLAMA_HOST}. Start Ollama before chatting offline.",
                )

            # Lazy-init TTS to surface clear missing model notice without crashing
            try:
                from voice_tts import LocalTTS

                self._tts = LocalTTS()
                hint = self._tts.get_missing_model_hint()
                if hint:
                    self.notice_message.emit("info", hint)
            except Exception as exc:
                self.notice_message.emit("warn", f"TTS unavailable: {exc}")

            # Check wake-word model readiness (informational only; does not grab mic yet)
            if not config.VOSK_MODEL_PATH.is_dir() and not config.OPENWAKEWORD_MODEL:
                self.notice_message.emit(
                    "info",
                    "Wake word model not downloaded yet. Add vosk-model-small-en-us-0.15 "
                    "to nova/models/ (or press Ctrl+Space / Mic anytime).",
                )

            if not config.GEMINI_API_KEY:
                self.notice_message.emit(
                    "info",
                    "Running 100% offline. Set GEMINI_API_KEY in nova/.env to enable live Web (Gemini) search.",
                )

        def _start_global_hotkey(self) -> None:
            try:
                from pynput import keyboard

                def on_hotkey() -> None:
                    if not self._shutdown_event.is_set():
                        self.trigger_voice_input(origin="hotkey")

                listener = keyboard.GlobalHotKeys({config.PTT_HOTKEY_PYNPUT: on_hotkey})
                listener.daemon = True
                listener.start()
                self._hotkey_listener = listener
            except Exception as exc:
                self.notice_message.emit(
                    "warn",
                    f"Global hotkey '{config.PTT_HOTKEY}' unavailable ({exc}). Use the Mic button instead.",
                )

        def set_routing_mode(self, mode: str) -> str:
            """Switch between 'offline' (local-first Ollama) and 'web' (Gemini Search)."""
            if mode == "web" and not config.GEMINI_API_KEY:
                self.routing_mode = "offline"
                self.notice_message.emit(
                    "warn",
                    "GEMINI_API_KEY is not set in nova/.env — staying in Offline (Ollama) mode.",
                )
                return self.routing_mode
            self.routing_mode = "web" if mode == "web" else "offline"
            label = "Web (Gemini Search)" if self.routing_mode == "web" else f"Offline ({self.router.ollama_model})"
            self.notice_message.emit("info", f"Routing mode switched to {label}.")
            return self.routing_mode

        def has_pending_confirmation(self) -> bool:
            with self._confirm_lock:
                return self._confirm_event is not None and not self._confirm_event.is_set()

        def resolve_confirmation(self, accepted: bool) -> None:
            with self._confirm_lock:
                if self._confirm_event is None or self._confirm_event.is_set():
                    return
                self._confirm_result = bool(accepted)
                if self._confirm_stt_stop is not None:
                    self._confirm_stt_stop.set()
                self._confirm_event.set()
            self.confirm_resolved.emit()

        def _ensure_stt(self) -> Any:
            if self._stt is None:
                from voice_stt import LocalSTT

                self._stt = LocalSTT()
            return self._stt

        def _ensure_tts(self) -> Any:
            if self._tts is None:
                from voice_tts import LocalTTS

                self._tts = LocalTTS()
            return self._tts

        def _request_confirmation(self, reason: str, listen_voice: bool) -> bool:
            event = threading.Event()
            stt_stop = threading.Event()
            with self._confirm_lock:
                self._confirm_event = event
                self._confirm_result = False
                self._confirm_stt_stop = stt_stop

            self.state_changed.emit("Confirming", f"Approval required to {reason}")
            self.confirm_requested.emit(reason)

            # Speak confirmation prompt asynchronously if TTS is ready
            tts = self._ensure_tts()
            if tts.initialize() != "none":
                prompt_text = f"Sir, please confirm before I {reason}. Say yes or click Confirm."
                threading.Thread(
                    target=lambda: tts.speak(prompt_text, on_level=self.audio_level.emit),
                    daemon=True,
                ).start()

            # Optionally accept verbal "yes"/"no" alongside UI buttons
            if listen_voice:
                def _voice_wait() -> None:
                    try:
                        stt = self._ensure_stt()
                        reply = stt.listen_and_transcribe(
                            prompt_label="Listening for verbal confirmation...",
                            no_speech_timeout=12.0,
                            stop_event=stt_stop,
                            on_level=self.audio_level.emit,
                        )
                        if reply and not stt_stop.is_set():
                            self.user_message.emit(reply, "voice-confirm")
                            if is_explicit_yes(reply):
                                self.resolve_confirmation(True)
                            elif reply.strip().lower().strip(".!?") in {"no", "cancel", "stop", "abort", "no sir"}:
                                self.resolve_confirmation(False)
                    except Exception:
                        pass

                threading.Thread(target=_voice_wait, daemon=True).start()

            # Block the worker thread (never the GUI thread!) until resolved or shutdown
            while not event.is_set() and not self._shutdown_event.is_set():
                event.wait(0.1)

            stt_stop.set()
            with self._confirm_lock:
                accepted = self._confirm_result if event.is_set() else False
                self._confirm_event = None
                self._confirm_stt_stop = None

            self.confirm_resolved.emit()
            return accepted

        def submit_text(self, text: str) -> None:
            """Handle text submitted from the bottom input bar."""
            cleaned = text.strip()
            if not cleaned:
                return

            if self.has_pending_confirmation():
                self.user_message.emit(cleaned, "text")
                self.resolve_confirmation(is_explicit_yes(cleaned))
                return

            threading.Thread(
                target=self._run_prompt_turn,
                args=(cleaned, "text", False),
                daemon=True,
            ).start()

        def finish_active_recording(self) -> None:
            """Signal an active STT recording to finish early and transcribe captured audio."""
            if self._recording_active.is_set():
                self._record_finish_event.set()

        def is_recording(self) -> bool:
            return self._recording_active.is_set()

        def trigger_voice_input(self, origin: str = "mic") -> None:
            """Start a non-blocking voice capture → STT → LLM → TTS cycle."""
            if self._recording_active.is_set():
                self._record_finish_event.set()
                return
            if self._turn_lock.locked():
                self.notice_message.emit("info", "Still processing the previous command, sir.")
                return
            threading.Thread(
                target=self._run_voice_turn,
                args=(origin,),
                daemon=True,
            ).start()

        def _pause_wake_for_mic(self) -> None:
            if self._wake_enabled:
                self._wake_pause_event.set()
                self._wake_loop_stop.set()
                # Wait briefly so wake-word InputStream closes cleanly before STT opens it
                self._wake_stream_idle.wait(timeout=1.5)

        def _resume_wake_after_mic(self) -> None:
            if self._wake_enabled and not self._shutdown_event.is_set():
                self._wake_pause_event.clear()
                self._wake_loop_stop.clear()
                self._ensure_wake_thread()

        def _run_voice_turn(self, origin: str) -> None:
            if not self._turn_lock.acquire(blocking=False):
                return
            try:
                self._pause_wake_for_mic()
                self._ensure_tts().stop()
                self._record_stop_event.clear()
                self._record_finish_event.clear()
                self._recording_active.set()

                try:
                    from wake_word import play_chime

                    play_chime()
                except Exception:
                    pass

                self.state_changed.emit("Listening...", f"Speak now ({origin}) — click Mic again to send")
                stt = self._ensure_stt()
                transcript = stt.listen_and_transcribe(
                    prompt_label="Listening...",
                    stop_event=self._record_stop_event,
                    finish_event=self._record_finish_event,
                    on_level=self.audio_level.emit,
                )
                self._recording_active.clear()
                self.audio_level.emit(0.0)

                if not transcript:
                    self.state_changed.emit("Idle", "No speech detected.")
                    return

                self._execute_prompt_locked(transcript, origin=origin, speak_reply=True, listen_confirm=True)
            except Exception as exc:
                self._recording_active.clear()
                self.audio_level.emit(0.0)
                self.state_changed.emit("Error", f"Voice input error: {exc}")
                self.notice_message.emit("error", f"Microphone/STT error: {exc}")
            finally:
                self._recording_active.clear()
                self.audio_level.emit(0.0)
                self._turn_lock.release()
                self._resume_wake_after_mic()

        def _run_prompt_turn(self, text: str, origin: str, speak_reply: bool) -> None:
            if not self._turn_lock.acquire(blocking=False):
                self.notice_message.emit("info", "Busy with the current request, sir.")
                return
            try:
                self._execute_prompt_locked(text, origin=origin, speak_reply=speak_reply, listen_confirm=False)
            finally:
                self._turn_lock.release()

        def _execute_prompt_locked(
            self,
            text: str,
            origin: str,
            speak_reply: bool,
            listen_confirm: bool,
        ) -> None:
            self.user_message.emit(text, origin)
            mode_label = "Querying Gemini..." if self.routing_mode == "web" else f"Thinking ({self.router.ollama_model})..."
            self.state_changed.emit("Thinking...", mode_label)

            force_mode = "web" if self.routing_mode == "web" else None
            result = self.router.respond(
                text,
                confirm_callback=lambda reason: self._request_confirmation(reason, listen_voice=listen_confirm),
                force_mode=force_mode,
            )

            self.assistant_message.emit(result.text, result.source, result.model, result.sources)

            if result.source == "error":
                self.state_changed.emit("Error", result.text[:80])
                return

            if speak_reply:
                tts = self._ensure_tts()
                if tts.initialize() != "none":
                    self.state_changed.emit("Speaking...", f"Speaking via {tts.active_engine}")
                    tts.speak(result.text, on_level=self.audio_level.emit)
                    self.audio_level.emit(0.0)

            idle_note = (
                f"Listening for '{config.WAKE_WORD_PHRASE}'..."
                if self._wake_enabled
                else f"Ready • {config.PTT_HOTKEY}"
            )
            self.state_changed.emit("Idle", idle_note)

        def set_wake_word_enabled(self, enabled: bool) -> None:
            """Enable or disable continuous background 'Nova' wake-word detection."""
            if not enabled:
                self._wake_enabled = False
                self._wake_loop_stop.set()
                self.wake_state_changed.emit(False, f"Wake word off • {config.PTT_HOTKEY}")
                if not self._turn_lock.locked():
                    self.state_changed.emit("Idle", f"Ready • {config.PTT_HOTKEY}")
                return

            def _enable_worker() -> None:
                try:
                    from wake_word import WakeWordDetector

                    if self._wake is None:
                        self._wake = WakeWordDetector(ptt_only=False)
                    engine = self._wake.initialize()
                    if engine == "hotkey":
                        hint = self._wake.get_status_hint() or (
                            "No wake-word model found. Place vosk-model-small-en-us-0.15 in nova/models/."
                        )
                        self._wake_enabled = False
                        self.wake_state_changed.emit(False, "Wake word model missing")
                        self.notice_message.emit("warn", hint)
                        return

                    self._wake_enabled = True
                    self._wake_pause_event.clear()
                    self._wake_loop_stop.clear()
                    self.wake_state_changed.emit(True, f"Wake word ON ({engine}: '{config.WAKE_WORD_PHRASE}')")
                    self.notice_message.emit(
                        "info",
                        f"Continuous wake word active via {engine}. Say '{config.WAKE_WORD_PHRASE}' anytime.",
                    )
                    if not self._turn_lock.locked():
                        self.state_changed.emit("Idle", f"Listening for '{config.WAKE_WORD_PHRASE}'...")
                    self._ensure_wake_thread()
                except Exception as exc:
                    self._wake_enabled = False
                    self.wake_state_changed.emit(False, f"Wake word error: {exc}")
                    self.notice_message.emit("error", f"Could not enable wake word: {exc}")

            threading.Thread(target=_enable_worker, daemon=True).start()

        def _ensure_wake_thread(self) -> None:
            if self._wake_thread is not None and self._wake_thread.is_alive():
                return
            self._wake_thread = threading.Thread(target=self._wake_loop, daemon=True)
            self._wake_thread.start()

        def _wake_loop(self) -> None:
            while self._wake_enabled and not self._shutdown_event.is_set():
                if self._wake_pause_event.is_set() or self._turn_lock.locked():
                    time.sleep(0.15)
                    continue
                self._wake_stream_idle.clear()
                try:
                    trigger = self._wake.wait_for_trigger(
                        stop_event=self._wake_loop_stop,
                        use_hotkey=False,
                    )
                except Exception as exc:
                    self._wake_stream_idle.set()
                    self.notice_message.emit("error", f"Wake word listener stopped: {exc}")
                    self._wake_enabled = False
                    self.wake_state_changed.emit(False, "Wake word error")
                    return
                finally:
                    self._wake_stream_idle.set()

                if trigger == "wake_word" and self._wake_enabled and not self._shutdown_event.is_set():
                    self.trigger_voice_input(origin="wake_word")
                    # Wait until turn begins and finishes before resuming wake stream
                    time.sleep(0.25)
                    while self._turn_lock.locked() and not self._shutdown_event.is_set():
                        time.sleep(0.15)

        def clear_history(self) -> int:
            return self.memory.clear_messages()

        def shutdown(self) -> None:
            """Stop all background listeners, audio streams, and pending confirmations cleanly."""
            self._shutdown_event.set()
            self._wake_enabled = False
            self._wake_loop_stop.set()
            self._record_stop_event.set()
            self.resolve_confirmation(False)
            if self._tts is not None:
                try:
                    self._tts.stop()
                except Exception:
                    pass
            if self._hotkey_listener is not None:
                try:
                    self._hotkey_listener.stop()
                except Exception:
                    pass

    class NovaHUDWindow(QtWidgets.QMainWindow):
        """Sleek dark-mode J.A.R.V.I.S. HUD desktop window for N.O.V.A."""

        def __init__(self, model_override: str | None = None, clear_memory: bool = False) -> None:
            super().__init__()
            config.ensure_directories()

            self.memory = MemoryStore()
            bind_memory_store(self.memory)
            if clear_memory:
                self.memory.clear_messages()

            self.controller = NovaController(memory=self.memory, model_override=model_override)
            self._mic_press_ts: float = 0.0
            self._mic_hold_active: bool = False

            self.setWindowTitle("N.O.V.A. — Neural Offline Virtual Assistant")
            self.resize(780, 820)
            self.setMinimumSize(620, 680)
            self.setStyleSheet(_HUD_STYLESHEET)

            self._build_layout()
            self._connect_signals()
            self._load_recent_history()
            self._start_stats_timer()
            self.controller.start_services()

        def showEvent(self, event: Any) -> None:
            super().showEvent(event)
            _enable_windows_dark_titlebar(int(self.winId()))

        def _build_layout(self) -> None:
            root = QtWidgets.QWidget()
            root.setObjectName("root")
            self.setCentralWidget(root)

            outer = QtWidgets.QVBoxLayout(root)
            outer.setContentsMargins(14, 14, 14, 14)
            outer.setSpacing(10)

            # 1. Header Bar
            header = QtWidgets.QFrame()
            header.setObjectName("headerBar")
            h_layout = QtWidgets.QHBoxLayout(header)
            h_layout.setContentsMargins(16, 10, 14, 10)
            h_layout.setSpacing(10)

            title_col = QtWidgets.QVBoxLayout()
            title_col.setSpacing(1)
            title = QtWidgets.QLabel("N.O.V.A.")
            title.setObjectName("titleLabel")
            subtitle = QtWidgets.QLabel("NEURAL OFFLINE VIRTUAL ASSISTANT")
            subtitle.setObjectName("subtitleLabel")
            title_col.addWidget(title)
            title_col.addWidget(subtitle)
            h_layout.addLayout(title_col)

            h_layout.addStretch(1)

            self.status_badge = QtWidgets.QLabel("● Idle")
            self.status_badge.setObjectName("statusBadge")
            h_layout.addWidget(self.status_badge)

            self.mode_btn = QtWidgets.QPushButton("OFFLINE · OLLAMA")
            self.mode_btn.setObjectName("modeToggle")
            self.mode_btn.setProperty("mode", "offline")
            self.mode_btn.setCursor(Qt.PointingHandCursor)
            self.mode_btn.setToolTip(
                "Offline-first via Ollama (explicit live web prompts auto-route to Gemini if configured). "
                "Click to switch to Web (Gemini Search) mode."
            )
            self.mode_btn.clicked.connect(self._toggle_mode)
            h_layout.addWidget(self.mode_btn)

            self.clear_btn = QtWidgets.QPushButton("Clear")
            self.clear_btn.setObjectName("ghostButton")
            self.clear_btn.setCursor(Qt.PointingHandCursor)
            self.clear_btn.clicked.connect(self._clear_chat)
            h_layout.addWidget(self.clear_btn)

            outer.addWidget(header)

            # 2. Animated Voice Orb Panel
            orb_panel = QtWidgets.QFrame()
            orb_panel.setObjectName("orbPanel")
            orb_layout = QtWidgets.QVBoxLayout(orb_panel)
            orb_layout.setContentsMargins(12, 6, 12, 10)
            orb_layout.setSpacing(2)

            self.orb = VoiceOrbWidget()
            orb_layout.addWidget(self.orb, alignment=Qt.AlignCenter)

            self.orb_caption = QtWidgets.QLabel("SYSTEMS NOMINAL  •  AWAITING COMMAND")
            self.orb_caption.setObjectName("orbCaption")
            self.orb_caption.setAlignment(Qt.AlignCenter)
            orb_layout.addWidget(self.orb_caption)

            self.orb_subcaption = QtWidgets.QLabel(
                f"LLM: {self.controller.router.ollama_model}   •   Hotkey: {config.PTT_HOTKEY}"
            )
            self.orb_subcaption.setObjectName("orbSubCaption")
            self.orb_subcaption.setAlignment(Qt.AlignCenter)
            orb_layout.addWidget(self.orb_subcaption)

            outer.addWidget(orb_panel)

            # 3. Scrollable Chat Log
            chat_frame = QtWidgets.QFrame()
            chat_frame.setObjectName("chatFrame")
            chat_frame_layout = QtWidgets.QVBoxLayout(chat_frame)
            chat_frame_layout.setContentsMargins(8, 8, 8, 8)

            self.chat_scroll = QtWidgets.QScrollArea()
            self.chat_scroll.setObjectName("chatScroll")
            self.chat_scroll.setWidgetResizable(True)
            self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

            self.chat_container = QtWidgets.QWidget()
            self.chat_container.setObjectName("chatContainer")
            self.chat_layout = QtWidgets.QVBoxLayout(self.chat_container)
            self.chat_layout.setContentsMargins(6, 6, 10, 6)
            self.chat_layout.setSpacing(8)
            self.chat_layout.addStretch(1)

            self.chat_scroll.setWidget(self.chat_container)
            chat_frame_layout.addWidget(self.chat_scroll)
            outer.addWidget(chat_frame, stretch=1)

            # 4. Confirmation Banner (hidden unless a destructive/sensitive action awaits approval)
            self.confirm_banner = QtWidgets.QFrame()
            self.confirm_banner.setObjectName("confirmBanner")
            self.confirm_banner.setVisible(False)
            cb_layout = QtWidgets.QHBoxLayout(self.confirm_banner)
            cb_layout.setContentsMargins(14, 10, 14, 10)
            cb_layout.setSpacing(10)

            self.confirm_label = QtWidgets.QLabel("Confirmation required.")
            self.confirm_label.setWordWrap(True)
            self.confirm_label.setStyleSheet(
                "color: #FFE082; font-size: 12px; font-weight: 600; background: transparent;"
            )
            cb_layout.addWidget(self.confirm_label, stretch=1)

            confirm_yes = QtWidgets.QPushButton("Confirm")
            confirm_yes.setObjectName("confirmYesBtn")
            confirm_yes.setCursor(Qt.PointingHandCursor)
            confirm_yes.clicked.connect(lambda: self.controller.resolve_confirmation(True))
            cb_layout.addWidget(confirm_yes)

            confirm_no = QtWidgets.QPushButton("Cancel")
            confirm_no.setObjectName("confirmNoBtn")
            confirm_no.setCursor(Qt.PointingHandCursor)
            confirm_no.clicked.connect(lambda: self.controller.resolve_confirmation(False))
            cb_layout.addWidget(confirm_no)

            outer.addWidget(self.confirm_banner)

            # 5. Live System Stats Bar
            stats_bar = QtWidgets.QFrame()
            stats_bar.setObjectName("statsBar")
            stats_layout = QtWidgets.QHBoxLayout(stats_bar)
            stats_layout.setContentsMargins(16, 8, 16, 8)
            stats_layout.setSpacing(18)

            self.cpu_val, self.cpu_bar = self._make_stat_tile(stats_layout, "CPU")
            self.ram_val, self.ram_bar = self._make_stat_tile(stats_layout, "RAM")
            self.bat_val, self.bat_bar = self._make_stat_tile(stats_layout, "BATTERY")

            outer.addWidget(stats_bar)

            # 6. Bottom Input Bar
            input_bar = QtWidgets.QFrame()
            input_bar.setObjectName("inputBar")
            in_layout = QtWidgets.QHBoxLayout(input_bar)
            in_layout.setContentsMargins(10, 8, 10, 8)
            in_layout.setSpacing(8)

            self.mic_btn = QtWidgets.QPushButton("MIC")
            self.mic_btn.setObjectName("micButton")
            self.mic_btn.setProperty("recording", "false")
            self.mic_btn.setCursor(Qt.PointingHandCursor)
            self.mic_btn.setToolTip(
                f"Click to talk (click again to send), hold to record, or press {config.PTT_HOTKEY}"
            )
            self.mic_btn.pressed.connect(self._on_mic_pressed)
            self.mic_btn.released.connect(self._on_mic_released)
            in_layout.addWidget(self.mic_btn)

            self.input_box = QtWidgets.QLineEdit()
            self.input_box.setObjectName("chatInput")
            self.input_box.setPlaceholderText("Ask N.O.V.A. anything, or type a command...")
            self.input_box.returnPressed.connect(self._on_send_clicked)
            in_layout.addWidget(self.input_box, stretch=1)

            self.send_btn = QtWidgets.QPushButton("SEND")
            self.send_btn.setObjectName("sendButton")
            self.send_btn.setCursor(Qt.PointingHandCursor)
            self.send_btn.clicked.connect(self._on_send_clicked)
            in_layout.addWidget(self.send_btn)

            self.wake_btn = QtWidgets.QPushButton('"Nova" OFF')
            self.wake_btn.setObjectName("wakeToggle")
            self.wake_btn.setCheckable(True)
            self.wake_btn.setCursor(Qt.PointingHandCursor)
            self.wake_btn.setToolTip("Toggle continuous offline 'Nova' wake-word detection")
            self.wake_btn.toggled.connect(self._on_wake_toggled)
            in_layout.addWidget(self.wake_btn)

            outer.addWidget(input_bar)

        def _make_stat_tile(self, parent_layout: Any, label: str) -> tuple[Any, Any]:
            box = QtWidgets.QVBoxLayout()
            box.setSpacing(3)
            top = QtWidgets.QHBoxLayout()
            title = QtWidgets.QLabel(label)
            title.setObjectName("statTitle")
            value = QtWidgets.QLabel("--%")
            value.setObjectName("statValue")
            top.addWidget(title)
            top.addStretch(1)
            top.addWidget(value)
            bar = QtWidgets.QProgressBar()
            bar.setObjectName("statBar")
            bar.setTextVisible(False)
            bar.setRange(0, 100)
            bar.setValue(0)
            box.addLayout(top)
            box.addWidget(bar)
            parent_layout.addLayout(box, stretch=1)
            return value, bar

        def _connect_signals(self) -> None:
            c = self.controller
            c.state_changed.connect(self._on_state_changed)
            c.audio_level.connect(self.orb.set_audio_level)
            c.user_message.connect(self._add_user_bubble)
            c.assistant_message.connect(self._add_assistant_bubble)
            c.tool_badge.connect(self._add_tool_badge)
            c.notice_message.connect(self._add_notice)
            c.confirm_requested.connect(self._show_confirmation)
            c.confirm_resolved.connect(self._hide_confirmation)
            c.wake_state_changed.connect(self._on_wake_state_changed)

        def _load_recent_history(self) -> None:
            turns = self.memory.get_recent_messages(limit=8)
            if not turns:
                self._add_assistant_bubble(
                    "Online and at your service, sir. Press Ctrl+Space, click Mic, or type below.",
                    "system",
                    self.controller.router.ollama_model,
                    [],
                )
                return
            for msg in turns:
                if msg["role"] == "user":
                    self._add_user_bubble(msg["content"], "history")
                else:
                    self._add_assistant_bubble(msg["content"], "history", self.controller.router.ollama_model, [])

        def _start_stats_timer(self) -> None:
            self._update_stats()
            self._stats_timer = QTimer(self)
            self._stats_timer.setInterval(2500)
            self._stats_timer.timeout.connect(self._update_stats)
            self._stats_timer.start()

        def _set_bar_color(self, bar: Any, pct: float) -> None:
            color = "#00E5FF"
            if pct >= 90:
                color = "#FF5252"
            elif pct >= 78:
                color = "#FFB300"
            bar.setStyleSheet(
                f"QProgressBar#statBar::chunk {{ background-color: {color}; border-radius: 3px; }}"
            )

        def _update_stats(self) -> None:
            try:
                stats = get_system_stats_dict(interval=None)
            except Exception:
                self.cpu_val.setText("N/A")
                self.ram_val.setText("N/A")
                self.bat_val.setText("N/A")
                return

            cpu = float(stats["cpu_percent"])
            ram = float(stats["ram_percent"])
            self.cpu_val.setText(f"{cpu:.0f}%")
            self.cpu_bar.setValue(int(round(cpu)))
            self._set_bar_color(self.cpu_bar, cpu)

            self.ram_val.setText(f"{ram:.0f}% ({stats['ram_used_gb']:.1f}G)")
            self.ram_bar.setValue(int(round(ram)))
            self._set_bar_color(self.ram_bar, ram)

            bat_pct = stats["battery_percent"]
            if bat_pct is None:
                self.bat_val.setText("AC / Desktop")
                self.bat_bar.setValue(100)
                self._set_bar_color(self.bat_bar, 20)
            else:
                tag = "CHG" if stats["battery_plugged"] else "BAT"
                self.bat_val.setText(f"{bat_pct:.0f}% {tag}")
                self.bat_bar.setValue(int(round(bat_pct)))
                color = "#00FFC8" if stats["battery_plugged"] else ("#FF5252" if bat_pct <= 20 else "#00E5FF")
                self.bat_bar.setStyleSheet(
                    f"QProgressBar#statBar::chunk {{ background-color: {color}; border-radius: 3px; }}"
                )

        def _scroll_to_bottom(self) -> None:
            QTimer.singleShot(
                20,
                lambda: self.chat_scroll.verticalScrollBar().setValue(
                    self.chat_scroll.verticalScrollBar().maximum()
                ),
            )

        def _insert_chat_widget(self, widget: Any) -> None:
            idx = max(0, self.chat_layout.count() - 1)
            self.chat_layout.insertWidget(idx, widget)
            self._scroll_to_bottom()

        def _add_user_bubble(self, text: str, origin: str) -> None:
            row = QtWidgets.QWidget()
            row_layout = QtWidgets.QHBoxLayout(row)
            row_layout.setContentsMargins(60, 0, 0, 0)
            row_layout.addStretch(1)

            bubble = QtWidgets.QFrame()
            bubble.setObjectName("userBubble")
            b_layout = QtWidgets.QVBoxLayout(bubble)
            b_layout.setContentsMargins(12, 8, 12, 8)
            b_layout.setSpacing(3)

            stamp = datetime.now().strftime("%H:%M")
            meta_txt = "YOU" if origin in {"text", "history"} else f"YOU · {origin.upper()}"
            meta = QtWidgets.QLabel(f"{meta_txt}  {stamp}")
            meta.setStyleSheet(
                "color: #5DAEC4; font-family: 'Cascadia Mono', 'Consolas', monospace; "
                "font-size: 9px; font-weight: 700; background: transparent;"
            )
            meta.setAlignment(Qt.AlignRight)

            body = QtWidgets.QLabel(html.escape(text))
            body.setTextFormat(Qt.RichText)
            body.setWordWrap(True)
            body.setTextInteractionFlags(Qt.TextSelectableByMouse)
            body.setStyleSheet("color: #E7F7FD; font-size: 13px; background: transparent;")

            b_layout.addWidget(meta)
            b_layout.addWidget(body)
            row_layout.addWidget(bubble)
            self._insert_chat_widget(row)

        def _add_assistant_bubble(
            self,
            text: str,
            source: str,
            model: str,
            sources: list[str],
        ) -> None:
            row = QtWidgets.QWidget()
            row_layout = QtWidgets.QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 56, 0)

            bubble = QtWidgets.QFrame()
            bubble.setObjectName("assistantBubble")
            b_layout = QtWidgets.QVBoxLayout(bubble)
            b_layout.setContentsMargins(13, 9, 13, 9)
            b_layout.setSpacing(3)

            meta_label = f"N.O.V.A.  ·  {source.upper()}" if source in {"gemini", "local-fallback", "error"} else "N.O.V.A."
            if source in {"local", "gemini", "gemini-tools", "local-fallback"}:
                meta_label = f"N.O.V.A.  ·  {source} ({model})"
            meta = QtWidgets.QLabel(meta_label)
            meta_color = "#FF8A80" if source == "error" else ("#4FC3F7" if "gemini" in source else "#00E5FF")
            meta.setStyleSheet(
                f"color: {meta_color}; font-family: 'Cascadia Mono', 'Consolas', monospace; "
                "font-size: 9px; font-weight: 700; background: transparent;"
            )

            body = QtWidgets.QLabel(html.escape(text))
            body.setTextFormat(Qt.RichText)
            body.setWordWrap(True)
            body.setTextInteractionFlags(Qt.TextSelectableByMouse)
            body.setStyleSheet("color: #DCF2F9; font-size: 13px; background: transparent;")

            b_layout.addWidget(meta)
            b_layout.addWidget(body)

            if sources:
                src_lbl = QtWidgets.QLabel("Sources: " + ", ".join(str(s) for s in sources[:4]))
                src_lbl.setWordWrap(True)
                src_lbl.setStyleSheet(
                    "color: #5C8CA1; font-size: 10px; font-style: italic; background: transparent;"
                )
                b_layout.addWidget(src_lbl)

            row_layout.addWidget(bubble)
            row_layout.addStretch(1)
            self._insert_chat_widget(row)

        def _add_tool_badge(self, badge_text: str) -> None:
            row = QtWidgets.QWidget()
            row_layout = QtWidgets.QHBoxLayout(row)
            row_layout.setContentsMargins(10, 0, 10, 0)
            pill = QtWidgets.QLabel(f"[{badge_text}]")
            pill.setObjectName("toolBadge")
            pill.setTextInteractionFlags(Qt.TextSelectableByMouse)
            row_layout.addWidget(pill)
            row_layout.addStretch(1)
            self._insert_chat_widget(row)

        def _add_notice(self, level: str, text: str) -> None:
            lbl = QtWidgets.QLabel(text)
            lbl.setObjectName("noticeLabel")
            lbl.setProperty("level", level)
            lbl.setWordWrap(True)
            lbl.style().unpolish(lbl)
            lbl.style().polish(lbl)
            self._insert_chat_widget(lbl)

        def _on_state_changed(self, state: str, detail: str) -> None:
            color = STATE_COLORS.get(state, "#00E5FF")
            self.status_badge.setText(f"● {state}")
            self.status_badge.setStyleSheet(
                f"font-family: 'Cascadia Mono', 'Consolas', monospace; font-size: 11px; "
                f"font-weight: 700; padding: 5px 12px; border-radius: 12px; "
                f"color: {color}; background-color: rgba(11, 18, 29, 0.9); "
                f"border: 1px solid {color};"
            )
            self.orb.set_state(state)
            caption_map = {
                "Idle": "SYSTEMS NOMINAL  •  AWAITING COMMAND",
                "Listening...": "AUDIO INPUT ACTIVE  •  LISTENING",
                "Thinking...": "PROCESSING REQUEST  •  STANDBY",
                "Speaking...": "VOCAL SYNTHESIS ACTIVE  •  SPEAKING",
                "Confirming": "SAFETY OVERRIDE  •  APPROVAL REQUIRED",
                "Error": "DIAGNOSTIC ALERT  •  CHECK STATUS",
            }
            self.orb_caption.setText(caption_map.get(state, state.upper()))
            self.orb_subcaption.setText(detail)

            is_listening = state == "Listening..."
            self.mic_btn.setProperty("recording", "true" if is_listening else "false")
            self.mic_btn.setText("STOP" if is_listening else "MIC")
            self.mic_btn.style().unpolish(self.mic_btn)
            self.mic_btn.style().polish(self.mic_btn)

        def _show_confirmation(self, reason: str) -> None:
            self.confirm_label.setText(
                f"Safety Check — Allow N.O.V.A. to {reason}? (Click Confirm or say 'yes')"
            )
            self.confirm_banner.setVisible(True)

        def _hide_confirmation(self) -> None:
            self.confirm_banner.setVisible(False)

        def _on_send_clicked(self) -> None:
            text = self.input_box.text().strip()
            if not text:
                return
            self.input_box.clear()
            self.controller.submit_text(text)

        def _on_mic_pressed(self) -> None:
            self._mic_press_ts = time.monotonic()
            if self.controller.is_recording():
                self._mic_hold_active = False
                self.controller.finish_active_recording()
                return
            self._mic_hold_active = True
            self.controller.trigger_voice_input(origin="mic")

        def _on_mic_released(self) -> None:
            if not self._mic_hold_active:
                return
            self._mic_hold_active = False
            held_sec = time.monotonic() - self._mic_press_ts
            # Press-and-hold (>0.38s) stops on release; quick tap stays open until silence/second click
            if held_sec >= 0.38 and self.controller.is_recording():
                self.controller.finish_active_recording()

        def _on_wake_toggled(self, checked: bool) -> None:
            self.controller.set_wake_word_enabled(checked)

        def _on_wake_state_changed(self, active: bool, status_text: str) -> None:
            self.wake_btn.blockSignals(True)
            self.wake_btn.setChecked(active)
            self.wake_btn.setText('"Nova" ON' if active else '"Nova" OFF')
            self.wake_btn.blockSignals(False)
            self.orb_subcaption.setText(status_text)

        def _toggle_mode(self) -> None:
            desired = "web" if self.controller.routing_mode == "offline" else "offline"
            actual = self.controller.set_routing_mode(desired)
            if actual == "web":
                self.mode_btn.setText("WEB · GEMINI")
                self.mode_btn.setProperty("mode", "web")
            else:
                self.mode_btn.setText("OFFLINE · OLLAMA")
                self.mode_btn.setProperty("mode", "offline")
            self.mode_btn.style().unpolish(self.mode_btn)
            self.mode_btn.style().polish(self.mode_btn)

        def _clear_chat(self) -> None:
            removed = self.controller.clear_history()
            while self.chat_layout.count() > 1:
                item = self.chat_layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            self._add_notice("info", f"Cleared {removed} stored conversation message(s). Preferences preserved.")

        def closeEvent(self, event: Any) -> None:
            if hasattr(self, "_stats_timer"):
                self._stats_timer.stop()
            self.controller.shutdown()
            super().closeEvent(event)

    return NovaHUDWindow


def run_ui(model_override: str | None = None, clear_memory: bool = False) -> int:
    """Launch the N.O.V.A. dark-mode PySide6 desktop HUD."""
    qt = _import_pyside6()
    if qt is None:
        return 1
    QtCore, _QtGui, QtWidgets = qt
    NovaHUDWindow = _build_ui_classes(*qt)

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setApplicationName("N.O.V.A.")
    window = NovaHUDWindow(model_override=model_override, clear_memory=clear_memory)
    window.show()
    return int(app.exec())


if __name__ == "__main__":
    raise SystemExit(run_ui())
