"""Windows system, media, sandboxed file, power, and shell tools for N.O.V.A."""

from __future__ import annotations

import ctypes
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import webbrowser
from pathlib import Path
from typing import Any

import config

# Virtual key codes for Windows media/volume fallback
_VK_VOLUME_MUTE = 0xAD
_VK_VOLUME_DOWN = 0xAE
_VK_VOLUME_UP = 0xAF
_VK_MEDIA_NEXT_TRACK = 0xB0
_VK_MEDIA_PREV_TRACK = 0xB1
_VK_MEDIA_STOP = 0xB2
_VK_MEDIA_PLAY_PAUSE = 0xB3
_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002

# Friendly app name -> launch specs tried in order
# Spec kinds: ("uri", target) | ("exe", binary_or_path) | ("cmd", list_of_args)
_APP_CATALOG: dict[str, list[tuple[str, Any]]] = {
    "vscode": [
        ("exe", "code"),
        ("path", r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe"),
        ("path", r"%ProgramFiles%\Microsoft VS Code\Code.exe"),
    ],
    "chrome": [
        ("exe", "chrome"),
        ("path", r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        ("path", r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        ("path", r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ],
    "edge": [
        ("exe", "msedge"),
        ("path", r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        ("path", r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
    ],
    "firefox": [
        ("exe", "firefox"),
        ("path", r"%ProgramFiles%\Mozilla Firefox\firefox.exe"),
        ("path", r"%ProgramFiles(x86)%\Mozilla Firefox\firefox.exe"),
    ],
    "terminal": [
        ("exe", "wt"),
        ("exe", "powershell.exe"),
        ("exe", "cmd.exe"),
    ],
    "powershell": [
        ("exe", "pwsh"),
        ("exe", "powershell.exe"),
    ],
    "cmd": [
        ("exe", "cmd.exe"),
    ],
    "explorer": [
        ("exe", "explorer.exe"),
    ],
    "notepad": [
        ("exe", "notepad.exe"),
    ],
    "calculator": [
        ("exe", "calc.exe"),
    ],
    "settings": [
        ("uri", "ms-settings:"),
    ],
    "task manager": [
        ("exe", "taskmgr.exe"),
    ],
    "paint": [
        ("exe", "mspaint.exe"),
    ],
    "spotify": [
        ("path", r"%APPDATA%\Spotify\Spotify.exe"),
        ("uri", "spotify:"),
    ],
    "discord": [
        ("path", r"%LOCALAPPDATA%\Discord\Update.exe"),
        ("uri", "discord:"),
    ],
    "slack": [
        ("path", r"%LOCALAPPDATA%\slack\slack.exe"),
        ("uri", "slack:"),
    ],
    "obs": [
        ("path", r"%ProgramFiles%\obs-studio\bin\64bit\obs64.exe"),
    ],
    "vlc": [
        ("path", r"%ProgramFiles%\VideoLAN\VLC\vlc.exe"),
        ("path", r"%ProgramFiles(x86)%\VideoLAN\VLC\vlc.exe"),
    ],
}

_APP_ALIASES: dict[str, str] = {
    "vs code": "vscode",
    "visual studio code": "vscode",
    "code": "vscode",
    "google chrome": "chrome",
    "browser": "chrome",
    "microsoft edge": "edge",
    "msedge": "edge",
    "mozilla firefox": "firefox",
    "windows terminal": "terminal",
    "wt": "terminal",
    "command prompt": "cmd",
    "file explorer": "explorer",
    "files": "explorer",
    "my computer": "explorer",
    "calc": "calculator",
    "system settings": "settings",
    "windows settings": "settings",
    "taskmgr": "task manager",
    "task manager": "task manager",
    "obs studio": "obs",
}

_PROTECTED_PROCESSES = {
    "system",
    "system idle process",
    "csrss.exe",
    "wininit.exe",
    "winlogon.exe",
    "lsass.exe",
    "services.exe",
    "smss.exe",
    "svchost.exe",
}


def _launch_path(target: Path) -> None:
    if sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(str(target))  # type: ignore[attr-defined]
    else:
        subprocess.Popen([str(target)], shell=False)


def open_app(name: str) -> str:
    """Launch a common Windows application safely by friendly name."""
    raw = name.strip()
    if not raw:
        return "Error: No application name was provided."

    key = raw.lower()
    canonical = _APP_ALIASES.get(key, key)
    specs = _APP_CATALOG.get(canonical)

    if specs is None:
        # Word-boundary match across catalog/aliases so e.g. 'code' doesn't match 'barcode'
        candidates = {**_APP_ALIASES, **{k: k for k in _APP_CATALOG}}
        for alias in sorted(candidates.keys(), key=len, reverse=True):
            if re.search(rf"\b{re.escape(alias)}\b", key):
                canonical = candidates[alias]
                specs = _APP_CATALOG[canonical]
                break

    if specs is not None:
        for kind, target in specs:
            try:
                if kind == "exe":
                    found = shutil.which(target)
                    if found:
                        _launch_path(Path(found))
                        return f"Launched {canonical}."
                elif kind == "path":
                    expanded = Path(os.path.expandvars(target))
                    if expanded.is_file():
                        if canonical == "discord" and expanded.name.lower() == "update.exe":
                            subprocess.Popen(
                                [str(expanded), "--processStart", "Discord.exe"],
                                shell=False,
                            )
                        else:
                            _launch_path(expanded)
                        return f"Launched {canonical}."
                elif kind == "uri":
                    if sys.platform == "win32" and hasattr(os, "startfile"):
                        os.startfile(target)  # type: ignore[attr-defined]
                        return f"Launched {canonical}."
            except OSError:
                continue

    # Last safe check: only allow bare executable names resolvable on PATH (no shell flags/args)
    if all(ch.isalnum() or ch in "._-" for ch in raw):
        found = shutil.which(raw)
        if found:
            try:
                _launch_path(Path(found))
                return f"Launched {raw}."
            except OSError as exc:
                return f"Error: Could not launch {raw}: {exc}"

    supported = ", ".join(sorted(_APP_CATALOG.keys()))
    return f"Error: Application '{raw}' was not found. Supported apps include: {supported}."


def _find_browser_executable(browser: str) -> tuple[str, Path] | None:
    """Resolve a requested browser name to (canonical_name, executable_path)."""
    key = browser.strip().lower()
    canonical = _APP_ALIASES.get(key, key)
    if canonical not in {"chrome", "edge", "firefox"}:
        return None
    for kind, target in _APP_CATALOG.get(canonical, []):
        if kind == "exe":
            found = shutil.which(target)
            if found:
                return canonical, Path(found)
        elif kind == "path":
            expanded = Path(os.path.expandvars(target))
            if expanded.is_file():
                return canonical, expanded
    return None


_KNOWN_SITES: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "reddit": "https://www.reddit.com",
    "wikipedia": "https://www.wikipedia.org",
    "chatgpt": "https://chatgpt.com",
    "netflix": "https://www.netflix.com",
    "spotify": "https://open.spotify.com",
    "twitch": "https://www.twitch.tv",
    "linkedin": "https://www.linkedin.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "stackoverflow": "https://stackoverflow.com",
    "stack overflow": "https://stackoverflow.com",
    "amazon": "https://www.amazon.com",
}


def _normalize_http_url(raw_url: str) -> str:
    """Normalize a site name, domain, or URL into a safe http(s) URL."""
    cleaned = raw_url.strip()
    if not cleaned:
        raise ValueError("No URL or website name was provided.")

    lower = cleaned.lower()
    if lower in _KNOWN_SITES:
        return _KNOWN_SITES[lower]

    if "://" in cleaned:
        parsed = urllib.parse.urlparse(cleaned)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'. Only http and https are allowed.")
        if not parsed.netloc:
            raise ValueError(f"Invalid URL '{raw_url}'.")
        return urllib.parse.urlunparse(parsed)

    # Reject dangerous colon-schemes without '//' (e.g., javascript:, data:, vbscript:, file:)
    scheme_match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):(.*)$", cleaned)
    if scheme_match:
        prefix, rest = scheme_match.group(1), scheme_match.group(2)
        is_host_port = prefix.lower() == "localhost" and bool(re.match(r"^\d+(?:/.*)?$", rest))
        if not is_host_port:
            raise ValueError(f"Unsupported URL scheme '{prefix}'. Only http and https are allowed.")

    if any(ch.isspace() for ch in cleaned):
        # Treat multi-word non-URL phrases as a safe web search query instead of failing
        query = urllib.parse.quote_plus(cleaned)
        return f"https://www.google.com/search?q={query}"

    cleaned = "https://" + cleaned
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Invalid URL '{raw_url}'.")
    return urllib.parse.urlunparse(parsed)


def open_url(url: str, browser: str = "chrome") -> str:
    """Open an http/https URL (or known site name like 'youtube') in the requested browser."""
    try:
        safe_url = _normalize_http_url(url)
    except ValueError as exc:
        return f"Error: {exc}"

    req_browser = (browser or "chrome").strip().lower()
    if req_browser not in {"default", "system", "auto"}:
        resolved = _find_browser_executable(req_browser)
        if resolved is not None:
            canonical, exe_path = resolved
            try:
                subprocess.Popen([str(exe_path), safe_url], shell=False)
                return f"Opened {safe_url} in {canonical}."
            except OSError:
                pass

    try:
        opened = webbrowser.open(safe_url, new=2)
        if opened:
            return f"Opened {safe_url} in the default browser."
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(safe_url)  # type: ignore[attr-defined]
            return f"Opened {safe_url} in the default browser."
        return f"Error: Could not launch a browser for {safe_url}."
    except Exception as exc:
        return f"Error opening URL '{safe_url}': {exc}"


def get_system_stats_dict(interval: float | None = 0.0) -> dict[str, Any]:
    """Return structured CPU, RAM, disk, and battery metrics (non-blocking when interval is None/0)."""
    import psutil

    cpu_pct = float(psutil.cpu_percent(interval=interval))
    vm = psutil.virtual_memory()
    system_root = os.getenv("SystemDrive", "C:") + os.sep if sys.platform == "win32" else "/"
    disk = psutil.disk_usage(system_root)
    battery = psutil.sensors_battery()

    return {
        "cpu_percent": cpu_pct,
        "ram_percent": float(vm.percent),
        "ram_used_gb": vm.used / (1024**3),
        "ram_total_gb": vm.total / (1024**3),
        "disk_root": system_root,
        "disk_percent": float(disk.percent),
        "battery_percent": float(battery.percent) if battery is not None else None,
        "battery_plugged": bool(battery.power_plugged) if battery is not None else None,
    }


def system_stats() -> str:
    """Return CPU usage, RAM usage, disk usage, and battery status via psutil."""
    try:
        stats = get_system_stats_dict(interval=0.25)
    except ImportError:
        return "Error: psutil is not installed. Install it with 'pip install psutil'."
    except Exception as exc:
        return f"Error reading system stats: {exc}"

    parts = [
        f"CPU: {stats['cpu_percent']:.1f}%",
        f"RAM: {stats['ram_percent']:.1f}% ({stats['ram_used_gb']:.1f} / {stats['ram_total_gb']:.1f} GB)",
        f"Disk ({stats['disk_root']}): {stats['disk_percent']:.1f}% used",
    ]
    if stats["battery_percent"] is not None:
        power_state = "charging" if stats["battery_plugged"] else "on battery"
        parts.append(f"Battery: {stats['battery_percent']:.0f}% ({power_state})")
    else:
        parts.append("Battery: not present (desktop power)")
    return "; ".join(parts) + "."


def _press_vk(vk_code: int, repeats: int = 1) -> None:
    if sys.platform != "win32":
        raise RuntimeError("Windows virtual key events are only available on Windows.")
    user32 = ctypes.windll.user32
    for _ in range(max(1, repeats)):
        user32.keybd_event(vk_code, 0, _KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk_code, 0, _KEYEVENTF_EXTENDEDKEY | _KEYEVENTF_KEYUP, 0)


def _get_pycaw_volume_interface():
    """Return (comtypes_module, endpoint_volume_interface, speaker_device)."""
    import comtypes
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    comtypes.CoInitialize()
    speakers = AudioUtilities.GetSpeakers()
    if hasattr(speakers, "EndpointVolume"):
        endpoint = speakers.EndpointVolume
    else:
        interface = speakers.Activate(
            IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None
        )
        endpoint = ctypes.cast(interface, ctypes.POINTER(IAudioEndpointVolume))
    return comtypes, endpoint, speakers


def media_and_volume(action: str, level: int | None = None) -> str:
    """Control Windows system volume, mute state, and media playback."""
    norm = action.strip().lower().replace("-", "_").replace(" ", "_")

    # Media transport actions use Windows virtual media keys directly
    media_keys = {
        "play_pause": (_VK_MEDIA_PLAY_PAUSE, "Toggled media play/pause."),
        "play": (_VK_MEDIA_PLAY_PAUSE, "Toggled media play/pause."),
        "pause": (_VK_MEDIA_PLAY_PAUSE, "Toggled media play/pause."),
        "next_track": (_VK_MEDIA_NEXT_TRACK, "Skipped to the next track."),
        "next": (_VK_MEDIA_NEXT_TRACK, "Skipped to the next track."),
        "prev_track": (_VK_MEDIA_PREV_TRACK, "Returned to the previous track."),
        "previous_track": (_VK_MEDIA_PREV_TRACK, "Returned to the previous track."),
        "previous": (_VK_MEDIA_PREV_TRACK, "Returned to the previous track."),
        "stop": (_VK_MEDIA_STOP, "Stopped media playback."),
    }
    if norm in media_keys:
        vk, msg = media_keys[norm]
        try:
            _press_vk(vk)
            return msg
        except Exception as exc:
            return f"Error sending media key: {exc}"

    volume_actions = {
        "mute",
        "unmute",
        "toggle_mute",
        "set_volume",
        "volume_up",
        "volume_down",
        "get_volume",
    }
    if norm not in volume_actions:
        return (
            f"Error: Unknown action '{action}'. Valid actions: set_volume, volume_up, "
            "volume_down, get_volume, mute, unmute, toggle_mute, play_pause, next_track, "
            "prev_track, stop."
        )

    # Prefer pycaw for exact Windows Core Audio control
    comtypes_mod = None
    try:
        comtypes_mod, endpoint, _speakers = _get_pycaw_volume_interface()
        current_scalar = float(endpoint.GetMasterVolumeLevelScalar())
        current_pct = round(current_scalar * 100)
        muted = bool(endpoint.GetMute())

        if norm == "get_volume":
            state = "muted" if muted else "unmuted"
            return f"Master volume is {current_pct}% ({state})."
        if norm == "mute":
            endpoint.SetMute(1, None)
            return "Audio muted."
        if norm == "unmute":
            endpoint.SetMute(0, None)
            return "Audio unmuted."
        if norm == "toggle_mute":
            new_state = 0 if muted else 1
            endpoint.SetMute(new_state, None)
            return "Audio muted." if new_state else "Audio unmuted."
        if norm == "set_volume":
            if level is None:
                return "Error: 'level' (0-100) is required for set_volume."
            target_pct = max(0, min(100, int(level)))
            endpoint.SetMasterVolumeLevelScalar(target_pct / 100.0, None)
            if target_pct > 0 and muted:
                endpoint.SetMute(0, None)
            return f"Volume set to {target_pct}%."
        if norm == "volume_up":
            step = max(1, min(50, int(level))) if level is not None else 10
            target_pct = min(100, current_pct + step)
            endpoint.SetMasterVolumeLevelScalar(target_pct / 100.0, None)
            return f"Volume increased to {target_pct}%."
        if norm == "volume_down":
            step = max(1, min(50, int(level))) if level is not None else 10
            target_pct = max(0, current_pct - step)
            endpoint.SetMasterVolumeLevelScalar(target_pct / 100.0, None)
            return f"Volume decreased to {target_pct}%."
    except Exception:
        # Fallback to Windows virtual volume keys when pycaw isn't installed or fails
        try:
            if norm in {"mute", "unmute", "toggle_mute"}:
                _press_vk(_VK_VOLUME_MUTE)
                return f"Sent mute toggle key (pycaw unavailable for exact '{norm}' state)."
            if norm == "volume_up":
                step = max(1, min(50, int(level))) if level is not None else 10
                _press_vk(_VK_VOLUME_UP, repeats=max(1, round(step / 2)))
                return f"Increased volume by roughly {step}%."
            if norm == "volume_down":
                step = max(1, min(50, int(level))) if level is not None else 10
                _press_vk(_VK_VOLUME_DOWN, repeats=max(1, round(step / 2)))
                return f"Decreased volume by roughly {step}%."
            return "Error: Install 'pycaw' and 'comtypes' for exact volume level queries and set_volume."
        except Exception as fallback_exc:
            return f"Error adjusting volume: {fallback_exc}"
    finally:
        if comtypes_mod is not None:
            try:
                comtypes_mod.CoUninitialize()
            except Exception:
                pass

    return "No volume action performed."


def _resolve_workspace_path(rel_path: str) -> Path:
    """Resolve a path strictly inside config.WORKSPACE_DIR, preventing traversal and symlink escapes."""
    workspace = config.WORKSPACE_DIR.resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    cleaned = rel_path.strip()
    if cleaned in {"", "."}:
        return workspace

    candidate = Path(cleaned)
    if candidate.is_absolute():
        resolved = candidate.resolve()
    else:
        resolved = (workspace / candidate).resolve()

    if not resolved.is_relative_to(workspace):
        raise ValueError(f"Access denied: '{rel_path}' resolves outside the sandboxed workspace.")
    return resolved


def file_action(action: str, path: str = "", content: str = "") -> str:
    """Create, write, append, read, list, or delete files inside ./nova_workspace only."""
    norm = action.strip().lower()
    if norm not in {"create", "write", "append", "read", "list", "delete"}:
        return (
            f"Error: Unknown file action '{action}'. Valid actions: list, read, create, "
            "write, append, delete."
        )

    try:
        target = _resolve_workspace_path(path)
    except ValueError as exc:
        return f"Error: {exc}"

    workspace = config.WORKSPACE_DIR.resolve()

    if norm == "list":
        if not target.exists():
            return f"Error: Directory '{path or '.'}' does not exist in workspace."
        if not target.is_dir():
            return f"Error: '{path}' is a file, not a directory."
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        if not entries:
            return "The workspace folder is currently empty."
        items = [f"{e.name}/" if e.is_dir() else e.name for e in entries[:50]]
        suffix = f" (and {len(entries) - 50} more)" if len(entries) > 50 else ""
        return "Workspace files: " + ", ".join(items) + suffix

    if target == workspace:
        return "Error: Please specify a file path inside the workspace."

    if norm == "read":
        if not target.exists() or not target.is_file():
            return f"Error: File '{path}' not found in workspace."
        size = target.stat().st_size
        if size > config.MAX_FILE_READ_BYTES:
            with target.open("r", encoding="utf-8", errors="replace") as fh:
                data = fh.read(config.MAX_FILE_READ_BYTES)
            return f"Contents of {path} (truncated to {config.MAX_FILE_READ_BYTES} bytes):\n{data}"
        data = target.read_text(encoding="utf-8", errors="replace")
        return f"Contents of {path}:\n{data}" if data else f"File '{path}' is empty."

    if norm in {"create", "write"}:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Saved '{target.relative_to(workspace)}' ({len(content)} characters)."

    if norm == "append":
        target.parent.mkdir(parents=True, exist_ok=True)
        prefix = "\n" if target.exists() and target.stat().st_size > 0 and not content.startswith("\n") else ""
        with target.open("a", encoding="utf-8") as fh:
            fh.write(prefix + content)
        return f"Appended {len(content)} characters to '{target.relative_to(workspace)}'."

    if norm == "delete":
        if not target.exists():
            return f"Error: '{path}' does not exist in workspace."
        rel = target.relative_to(workspace)
        if target.is_dir():
            shutil.rmtree(target)
            return f"Deleted folder '{rel}' from workspace."
        target.unlink()
        return f"Deleted file '{rel}' from workspace."

    return "No file action performed."


def system_control(action: str, target: str = "") -> str:
    """Perform sensitive Windows control actions (confirmation-gated by tool registry)."""
    norm = action.strip().lower().replace("-", "_").replace(" ", "_")

    if norm == "lock":
        if sys.platform != "win32":
            return "Error: Workstation lock is only supported on Windows."
        ctypes.windll.user32.LockWorkStation()
        return "Workstation locked."

    if norm == "shutdown":
        if sys.platform != "win32":
            return "Error: Shutdown command is only configured for Windows."
        subprocess.run(["shutdown", "/s", "/t", "10"], shell=False, check=False)
        return "System shutdown scheduled in 10 seconds."

    if norm == "restart":
        if sys.platform != "win32":
            return "Error: Restart command is only configured for Windows."
        subprocess.run(["shutdown", "/r", "/t", "10"], shell=False, check=False)
        return "System restart scheduled in 10 seconds."

    if norm == "sleep":
        if sys.platform != "win32":
            return "Error: Sleep command is only configured for Windows."
        subprocess.run(
            ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            shell=False,
            check=False,
        )
        return "Putting the system to sleep."

    if norm == "kill_process":
        raw = target.strip()
        if not raw:
            return "Error: Specify a process name or PID to terminate."
        try:
            import psutil
        except ImportError:
            return "Error: psutil is not installed."

        terminated: list[str] = []
        if raw.isdigit():
            pid = int(raw)
            try:
                proc = psutil.Process(pid)
                pname = proc.name()
                if pname.lower() in _PROTECTED_PROCESSES:
                    return f"Error: Refusing to terminate critical system process '{pname}'."
                proc.terminate()
                terminated.append(f"{pname} (PID {pid})")
            except psutil.NoSuchProcess:
                return f"Error: No process found with PID {pid}."
            except psutil.AccessDenied:
                return f"Error: Access denied terminating PID {pid}."
        else:
            target_lower = raw.lower()
            if target_lower in _PROTECTED_PROCESSES or f"{target_lower}.exe" in _PROTECTED_PROCESSES:
                return f"Error: Refusing to terminate critical system process '{raw}'."
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    pname = proc.info["name"] or ""
                    if pname.lower() in {target_lower, f"{target_lower}.exe"}:
                        if pname.lower() in _PROTECTED_PROCESSES:
                            continue
                        proc.terminate()
                        terminated.append(f"{pname} (PID {proc.info['pid']})")
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue

        if not terminated:
            return f"No matching process found for '{raw}'."
        return "Terminated: " + ", ".join(terminated[:10]) + "."

    return (
        f"Error: Unknown system_control action '{action}'. Valid actions: "
        "kill_process, shutdown, restart, sleep, lock."
    )


def run_shell_command(command: str) -> str:
    """Execute a PowerShell command (always confirmation-gated by tool registry)."""
    cmd = command.strip()
    if not cmd:
        return "Error: Empty command."

    shell_exe = shutil.which("pwsh") or shutil.which("powershell.exe") or "powershell.exe"
    try:
        completed = subprocess.run(
            [shell_exe, "-NoProfile", "-Command", cmd],
            capture_output=True,
            text=True,
            timeout=config.SHELL_TIMEOUT_SECONDS,
            shell=False,
        )
    except subprocess.TimeoutExpired:
        return f"Error: Command timed out after {config.SHELL_TIMEOUT_SECONDS} seconds."
    except Exception as exc:
        return f"Error running shell command: {exc}"

    output = (completed.stdout or "").strip()
    err = (completed.stderr or "").strip()
    combined = output
    if err:
        combined = f"{combined}\nSTDERR: {err}".strip()
    if not combined:
        combined = f"(no output, exit code {completed.returncode})"
    if len(combined) > 3000:
        combined = combined[:3000] + "\n... [output truncated]"
    return f"Exit code {completed.returncode}: {combined}"
