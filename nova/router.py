"""Offline-first hybrid LLM router: local Ollama default + optional Gemini Search grounding."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

import config
from memory import MemoryStore
from tools import (
    TOOL_SCHEMAS,
    ConfirmationCallback,
    execute_tool,
    get_gemini_function_declarations,
)

# Explicit live-web / current-events / deep-research triggers for Gemini routing.
# Everyday OS, app, cursor, file, and offline chat commands always remain local on Ollama.
_GEMINI_TRIGGER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(search|look\s+up|check|browse|find)\s+(the\s+)?(web|internet|online|google)\b", re.I),
    re.compile(r"\b(google|web\s+search|deep\s+research|research\s+online|live\s+search)\b", re.I),
    re.compile(r"\b(latest|breaking|current)\s+(news|events|headlines|updates|score|scores|price|prices|weather)\b", re.I),
    re.compile(r"\b(today'?s|current)\s+(weather|news|stock|price|score|headlines)\b", re.I),
    re.compile(r"\b(who\s+won|stock\s+price|live\s+score|exchange\s+rate|weather\s+in)\b", re.I),
    re.compile(r"\bright\s+now\s+in\b", re.I),
    re.compile(r"\b(use|ask)\s+gemini\b", re.I),
    re.compile(r"\bfrom\s+the\s+(web|internet)\b", re.I),
)

_EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F5FF"  # symbols & pictographs
    "\U0001F600-\U0001F64F"  # emoticons
    "\U0001F680-\U0001F6FF"  # transport & map
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FAFF"
    "\U00002600-\U000027BF"  # misc symbols & dingbats
    "\U0000FE0F"
    "]+",
    flags=re.UNICODE,
)


def sanitize_for_speech(text: str) -> str:
    """Strip thinking tags, markdown, bullets, URLs, and emojis so TTS reads cleanly."""
    if not text:
        return ""

    # Remove <think>...</think> blocks emitted by reasoning models (including truncated tail)
    cleaned = re.sub(r"<think>.*?</think>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<think>.*$", " ", cleaned, flags=re.DOTALL | re.IGNORECASE)

    # Remove fenced code blocks and inline backticks
    cleaned = re.sub(r"```.*?```", " ", cleaned, flags=re.DOTALL)
    cleaned = cleaned.replace("`", "")

    # Convert markdown links [text](url) -> text, then remove bare URLs
    cleaned = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1", cleaned)
    cleaned = re.sub(r"https?://\S+", "", cleaned)

    # Strip markdown headers, bullet prefixes, and numbered list markers per line
    lines: list[str] = []
    for raw_line in cleaned.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^(?:[-*•]+|\d+[.)])\s+", "", line)
        lines.append(line)
    cleaned = " ".join(lines)

    # Strip bold/italic emphasis markers without touching underscores inside identifiers
    cleaned = cleaned.replace("**", "").replace("__", "")
    cleaned = re.sub(r"(?<!\w)[*_](?!\s)|(?<!\s)[*_](?!\w)", "", cleaned)

    # Remove emojis and pictographs
    cleaned = _EMOJI_RE.sub("", cleaned)

    # Collapse whitespace
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def should_route_to_gemini(user_text: str) -> bool:
    """Return True only for explicit live-web/current-events/deep-research requests."""
    if not config.ENABLE_GEMINI_ROUTER or not config.GEMINI_API_KEY:
        return False
    return any(pattern.search(user_text) for pattern in _GEMINI_TRIGGER_PATTERNS)


@dataclass
class RouterResult:
    text: str
    source: str
    model: str
    tool_events: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)


class HybridRouter:
    """Routes everyday requests to local Ollama and optional live web queries to Gemini."""

    def __init__(
        self,
        memory: MemoryStore,
        model_override: str | None = None,
        on_tool_event: Callable[[str], None] | None = None,
    ) -> None:
        self.memory = memory
        self.ollama_model = model_override or config.OLLAMA_MODEL
        self.gemini_model = config.GEMINI_MODEL
        self.on_tool_event = on_tool_event
        self._ollama_client: Any = None
        self._gemini_client: Any = None

    def _emit_tool_event(self, message: str, bucket: list[str]) -> None:
        bucket.append(message)
        if self.on_tool_event is not None:
            self.on_tool_event(message)

    def _build_system_prompt(self) -> str:
        return config.SYSTEM_PROMPT + self.memory.format_preferences_for_prompt()

    def _get_ollama_client(self) -> Any:
        if self._ollama_client is None:
            import ollama

            self._ollama_client = ollama.Client(
                host=config.OLLAMA_HOST,
                timeout=config.OLLAMA_TIMEOUT,
            )
        return self._ollama_client

    def _get_gemini_client(self) -> Any:
        if self._gemini_client is None:
            from google import genai

            self._gemini_client = genai.Client(api_key=config.GEMINI_API_KEY)
        return self._gemini_client

    def _ollama_chat(
        self,
        messages: list[dict[str, Any]],
        use_tools: bool = True,
    ) -> Any:
        client = self._get_ollama_client()
        kwargs: dict[str, Any] = {
            "model": self.ollama_model,
            "messages": messages,
        }
        if use_tools:
            kwargs["tools"] = TOOL_SCHEMAS

        # Pass think=False when supported (recommended for qwen3.5:2b low-latency voice replies)
        try:
            return client.chat(**kwargs, think=config.OLLAMA_THINK)
        except TypeError:
            return client.chat(**kwargs)

    def _call_ollama(
        self,
        user_text: str,
        confirm_callback: ConfirmationCallback | None,
        fallback_note: str = "",
    ) -> RouterResult:
        tool_events: list[str] = []
        system_prompt = self._build_system_prompt()
        if fallback_note:
            system_prompt += f" Note: {fallback_note}"

        history = self.memory.get_recent_messages()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            *history,
            {"role": "user", "content": user_text},
        ]

        try:
            for _ in range(config.MAX_TOOL_ITERATIONS):
                try:
                    response = self._ollama_chat(messages, use_tools=True)
                except Exception as exc:
                    err_text = str(exc).lower()
                    # Some local models do not support tool schemas; retry plain chat gracefully
                    if "does not support tools" in err_text or "tool" in err_text and "400" in err_text:
                        response = self._ollama_chat(messages, use_tools=False)
                    else:
                        raise

                msg = response.message
                tool_calls = getattr(msg, "tool_calls", None) or []
                if not tool_calls:
                    reply = sanitize_for_speech(getattr(msg, "content", "") or "")
                    if not reply:
                        reply = "Done, sir." if tool_events else "I did not catch a response from the local model, sir."
                    source_tag = "local-fallback" if fallback_note else "local"
                    return RouterResult(
                        text=reply,
                        source=source_tag,
                        model=self.ollama_model,
                        tool_events=tool_events,
                    )

                messages.append(msg)
                for call in tool_calls:
                    fn_name = str(call.function.name)
                    fn_args = dict(call.function.arguments or {})
                    self._emit_tool_event(f"tool:{fn_name}({fn_args})", tool_events)
                    tool_output = execute_tool(fn_name, fn_args, confirm_callback=confirm_callback)
                    self._emit_tool_event(f"result:{fn_name} -> {tool_output[:160]}", tool_events)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_name": fn_name,
                            "content": tool_output,
                        }
                    )

            # Max tool iterations reached — request one final plain summary
            final = self._ollama_chat(messages, use_tools=False)
            reply = sanitize_for_speech(getattr(final.message, "content", "") or "")
            if not reply:
                reply = "Completed the requested steps, sir."
            return RouterResult(
                text=reply,
                source="local-fallback" if fallback_note else "local",
                model=self.ollama_model,
                tool_events=tool_events,
            )
        except ImportError:
            return RouterResult(
                text="The ollama Python package is not installed. Please install requirements first, sir.",
                source="error",
                model=self.ollama_model,
                tool_events=tool_events,
            )
        except Exception as exc:
            err = str(exc)
            if "connection" in err.lower() or "refused" in err.lower() or "failed to connect" in err.lower():
                friendly = (
                    f"I cannot reach Ollama at {config.OLLAMA_HOST}, sir. "
                    "Please make sure Ollama is running and the model is pulled."
                )
            elif "not found" in err.lower() and self.ollama_model.lower() in err.lower():
                friendly = (
                    f"The local model {self.ollama_model} is not pulled yet, sir. "
                    f"Run ollama pull {self.ollama_model} to install it."
                )
            else:
                friendly = f"I ran into a local model error, sir: {err}"
            return RouterResult(
                text=sanitize_for_speech(friendly),
                source="error",
                model=self.ollama_model,
                tool_events=tool_events,
            )

    def _call_gemini_search(self, user_text: str) -> RouterResult:
        """Query Gemini with Google Search grounding for live web/current-events requests."""
        from google.genai import types

        client = self._get_gemini_client()
        history = self.memory.get_recent_messages(limit=6)
        contents: list[Any] = [
            types.Content(
                role="user" if m["role"] == "user" else "model",
                parts=[types.Part.from_text(text=m["content"])],
            )
            for m in history
        ]
        contents.append(
            types.Content(
                role="user",
                parts=[types.Part.from_text(text=user_text)],
            )
        )

        response = client.models.generate_content(
            model=self.gemini_model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=self._build_system_prompt(),
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.2,
            ),
        )

        grounding_sources: list[str] = []
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            meta = getattr(candidates[0], "grounding_metadata", None)
            chunks = getattr(meta, "grounding_chunks", None) or [] if meta else []
            for chunk in chunks[:5]:
                web = getattr(chunk, "web", None)
                if web and getattr(web, "title", None):
                    grounding_sources.append(str(web.title))

        reply = sanitize_for_speech(getattr(response, "text", "") or "")
        if not reply:
            raise RuntimeError("Gemini returned an empty response.")

        return RouterResult(
            text=reply,
            source="gemini",
            model=self.gemini_model,
            sources=grounding_sources,
        )

    def _call_gemini_tools(
        self,
        user_text: str,
        confirm_callback: ConfirmationCallback | None,
    ) -> RouterResult:
        """Run Gemini function-calling against the shared local tools/ registry."""
        from google.genai import types

        tool_events: list[str] = []
        client = self._get_gemini_client()
        tool = types.Tool(function_declarations=get_gemini_function_declarations())
        gen_config = types.GenerateContentConfig(
            system_instruction=self._build_system_prompt(),
            tools=[tool],
            temperature=0.2,
        )

        contents: list[Any] = [
            types.Content(role="user", parts=[types.Part.from_text(text=user_text)])
        ]

        for _ in range(config.MAX_TOOL_ITERATIONS):
            response = client.models.generate_content(
                model=self.gemini_model,
                contents=contents,
                config=gen_config,
            )
            calls = getattr(response, "function_calls", None) or []
            if not calls:
                reply = sanitize_for_speech(getattr(response, "text", "") or "")
                if not reply:
                    reply = "Done, sir." if tool_events else "No reply received from Gemini, sir."
                return RouterResult(
                    text=reply,
                    source="gemini-tools",
                    model=self.gemini_model,
                    tool_events=tool_events,
                )

            contents.append(response.candidates[0].content)
            response_parts: list[Any] = []
            for call in calls:
                fn_name = str(call.name)
                fn_args = dict(call.args or {})
                self._emit_tool_event(f"tool:{fn_name}({fn_args})", tool_events)
                output = execute_tool(fn_name, fn_args, confirm_callback=confirm_callback)
                self._emit_tool_event(f"result:{fn_name} -> {output[:160]}", tool_events)
                response_parts.append(
                    types.Part.from_function_response(
                        name=fn_name,
                        response={"result": output},
                    )
                )
            contents.append(types.Content(role="tool", parts=response_parts))

        return RouterResult(
            text="Completed the requested steps, sir.",
            source="gemini-tools",
            model=self.gemini_model,
            tool_events=tool_events,
        )

    def respond(
        self,
        user_text: str,
        confirm_callback: ConfirmationCallback | None = None,
        force_mode: str | None = None,
    ) -> RouterResult:
        """Process a user prompt using offline-first routing and persist the turn in SQLite."""
        cleaned_prompt = user_text.strip()
        if not cleaned_prompt:
            return RouterResult(text="I didn't catch that, sir.", source="local", model=self.ollama_model)

        want_web = force_mode == "web" or (force_mode is None and should_route_to_gemini(cleaned_prompt))
        want_gemini_tools = force_mode == "gemini_tools"

        result: RouterResult
        if want_web or want_gemini_tools:
            if not config.GEMINI_API_KEY:
                result = self._call_ollama(
                    cleaned_prompt,
                    confirm_callback=confirm_callback,
                    fallback_note=(
                        "Live web search via Gemini is unavailable because GEMINI_API_KEY is not set. "
                        "Answer concisely from local knowledge and mention you are offline."
                    ),
                )
            else:
                try:
                    if want_gemini_tools:
                        result = self._call_gemini_tools(cleaned_prompt, confirm_callback)
                    else:
                        result = self._call_gemini_search(cleaned_prompt)
                except Exception as exc:
                    result = self._call_ollama(
                        cleaned_prompt,
                        confirm_callback=confirm_callback,
                        fallback_note=(
                            f"Live Gemini lookup failed ({type(exc).__name__}), so you are answering offline. "
                            "Briefly mention live web access was unavailable."
                        ),
                    )
        else:
            result = self._call_ollama(cleaned_prompt, confirm_callback=confirm_callback)

        # Persist conversation turns for continuity across restarts
        self.memory.add_message("user", cleaned_prompt, source="user")
        if result.source != "error":
            self.memory.add_message("assistant", result.text, source=result.source)

        return result
