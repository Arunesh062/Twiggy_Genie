"""Configurable LLM provider adapter (Gemini default + OpenAI-compatible).

Features:
- Streaming text deltas + tool calls + token usage metadata.
- Exponential backoff retries on transient rate limits (HTTP 429 / 503).
- Clear LLMQuotaError when quota/rate limit is exhausted.
- Clean Protocol interface so tests can plug in a scripted FakeLLMProvider.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx2

from app.config import get_settings

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """Base error for LLM provider failures."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LLMQuotaError(LLMError):
    """Raised when provider quota or rate limit is exhausted after retries."""

    def __init__(self, message: str) -> None:
        super().__init__("llm_quota_exhausted", message)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolCallRequest:
    id: str
    name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class UsageInfo:
    prompt_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0


@dataclass(frozen=True)
class LLMMessage:
    role: str  # "user" | "assistant" | "tool"
    content: str | None = None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None
    # Preserves Gemini thought signatures / raw Content parts across multi-step tool loops.
    raw_model_content: Any | None = None


@dataclass(frozen=True)
class LLMStreamEvent:
    kind: str  # "text" | "done"
    text_delta: str = ""
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    usage: UsageInfo = field(default_factory=UsageInfo)
    raw_model_content: Any | None = None


class LLMProvider(Protocol):
    provider_name: str
    model_name: str

    def stream_chat(
        self,
        *,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec],
    ) -> AsyncIterator[LLMStreamEvent]: ...


def _classify_llm_error(exc: Exception) -> tuple[str, str, bool]:
    """Classify provider exceptions into (error_code, user_message, is_retryable)."""
    msg = str(exc).lower()
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)

    is_auth = code in (401, 403) or any(
        phrase in msg
        for phrase in ("api_key_invalid", "invalid api key", "permission denied", "unauthenticated", "api key not valid")
    )
    if is_auth:
        return (
            "llm_auth_error",
            "The AI model rejected the server's API key (authentication failed). Please check LLM_API_KEY.",
            False,
        )

    is_not_found = code == 404 or any(
        phrase in msg for phrase in ("not found", "model_not_found", "is not supported")
    )
    if is_not_found:
        return (
            "llm_model_not_found",
            f"The configured AI model was not found ({exc}). Please check LLM_MODEL.",
            False,
        )

    is_hard_quota = any(
        phrase in msg
        for phrase in (
            "quota exceeded",
            "billing",
            "insufficient_quota",
            "free_tier_requests",
            "per day",
        )
    )
    is_rate_limit = code in (429, 503, 504) or any(
        phrase in msg
        for phrase in ("429", "resource_exhausted", "rate limit", "too many requests", "overloaded", "unavailable")
    )
    if is_hard_quota:
        return (
            "llm_quota_exhausted",
            "The AI model is out of quota. Please wait or check your billing/quota limits.",
            False,
        )
    if code in (503, 504) or "unavailable" in msg or "overloaded" in msg:
        return (
            "llm_unavailable",
            "The AI model is temporarily unavailable due to high demand. Please retry in a moment.",
            True,
        )
    if is_rate_limit:
        return (
            "llm_quota_exhausted",
            "The AI model is currently rate-limited. Please wait a moment and try again.",
            True,
        )
    return ("llm_error", f"LLM request failed: {exc}", False)


def _clean_json_schema_for_gemini(schema: dict[str, Any]) -> dict[str, Any]:
    """Pass JSON Schema through while removing optional unsupported root keys if needed."""
    cleaned = dict(schema)
    cleaned.pop("title", None)
    return cleaned


class GeminiProvider:
    """Official google-genai SDK streaming adapter with retry/backoff and usage tracking."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        max_retries: int = 3,
        retry_base_seconds: float = 1.0,
    ) -> None:
        from google import genai

        self.provider_name = "gemini"
        self.model_name = model
        self._max_retries = max_retries
        self._retry_base = retry_base_seconds
        self._client = genai.Client(api_key=api_key)

    def _build_contents(self, messages: list[LLMMessage]) -> list[Any]:
        from google.genai import types

        contents: list[Any] = []
        for msg in messages:
            if msg.role == "user":
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_text(text=msg.content or "")],
                    )
                )
            elif msg.role == "assistant":
                if msg.raw_model_content is not None:
                    contents.append(msg.raw_model_content)
                else:
                    parts: list[Any] = []
                    if msg.content:
                        parts.append(types.Part.from_text(text=msg.content))
                    for tc in msg.tool_calls:
                        parts.append(
                            types.Part.from_function_call(name=tc.name, args=tc.args)
                        )
                    if parts:
                        contents.append(types.Content(role="model", parts=parts))
            elif msg.role == "tool":
                payload = {"result": msg.content or ""}
                contents.append(
                    types.Content(
                        role="user",
                        parts=[
                            types.Part.from_function_response(
                                name=msg.tool_name or "tool",
                                response=payload,
                            )
                        ],
                    )
                )
        return contents

    def _build_tools(self, tools: list[ToolSpec]) -> list[Any]:
        from google.genai import types

        decls = [
            types.FunctionDeclaration(
                name=t.name,
                description=t.description,
                parameters_json_schema=_clean_json_schema_for_gemini(t.input_schema),
            )
            for t in tools
        ]
        return [types.Tool(function_declarations=decls)] if decls else []

    async def stream_chat(
        self,
        *,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec],
    ) -> AsyncIterator[LLMStreamEvent]:
        from google.genai import types

        config = types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=self._build_tools(tools) or None,
            temperature=0.2,
        )
        contents = self._build_contents(messages)

        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            emitted_any = False
            try:
                stream = await self._client.aio.models.generate_content_stream(
                    model=self.model_name,
                    contents=contents,
                    config=config,
                )
                tool_calls: list[ToolCallRequest] = []
                model_parts: list[Any] = []
                prompt_tokens = 0
                output_tokens = 0
                total_tokens = 0

                async for chunk in stream:
                    if chunk.usage_metadata is not None:
                        u = chunk.usage_metadata
                        prompt_tokens = int(getattr(u, "prompt_token_count", 0) or 0)
                        output_tokens = int(getattr(u, "candidates_token_count", 0) or 0)
                        total_tokens = int(
                            getattr(u, "total_token_count", 0) or (prompt_tokens + output_tokens)
                        )

                    candidates = getattr(chunk, "candidates", None) or []
                    if candidates and getattr(candidates[0], "content", None):
                        parts = getattr(candidates[0].content, "parts", None) or []
                        for part in parts:
                            model_parts.append(part)
                            fc = getattr(part, "function_call", None)
                            if fc is not None and fc.name:
                                call_id = getattr(fc, "id", None) or f"call_{len(tool_calls) + 1}"
                                args = dict(fc.args) if fc.args else {}
                                tool_calls.append(
                                    ToolCallRequest(id=str(call_id), name=str(fc.name), args=args)
                                )
                            txt = getattr(part, "text", None)
                            if txt and not getattr(part, "thought", False):
                                emitted_any = True
                                yield LLMStreamEvent(kind="text", text_delta=str(txt))

                raw_content = types.Content(role="model", parts=model_parts) if model_parts else None
                yield LLMStreamEvent(
                    kind="done",
                    tool_calls=tool_calls,
                    usage=UsageInfo(
                        prompt_tokens=prompt_tokens,
                        output_tokens=output_tokens,
                        total_tokens=total_tokens,
                    ),
                    raw_model_content=raw_content,
                )
                return
            except Exception as exc:
                last_exc = exc
                err_code, err_msg, is_retryable = _classify_llm_error(exc)
                if emitted_any:
                    if is_retryable:
                        raise LLMError(err_code, err_msg) from exc
                    raise LLMError("llm_stream_interrupted", f"LLM stream failed: {exc}") from exc
                if is_retryable and attempt < self._max_retries:
                    delay = self._retry_base * (2**attempt) + random.uniform(0, 0.25)
                    await asyncio.sleep(delay)
                    continue
                if err_code == "llm_quota_exhausted":
                    raise LLMQuotaError(err_msg) from exc
                raise LLMError(err_code, err_msg) from exc

        raise LLMQuotaError(
            f"The AI model rate limit persisted after retries: {last_exc}"
        )


class OpenAICompatibleProvider:
    """OpenAI-compatible Chat Completions adapter (configurable via LLM_PROVIDER=openai)."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://api.openai.com/v1",
        max_retries: int = 3,
        retry_base_seconds: float = 1.0,
    ) -> None:
        self.provider_name = "openai"
        self.model_name = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._retry_base = retry_base_seconds

    def _build_messages(self, system_prompt: str, messages: list[LLMMessage]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in messages:
            if msg.role == "user":
                out.append({"role": "user", "content": msg.content or ""})
            elif msg.role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
                if msg.tool_calls:
                    entry["tool_calls"] = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": json.dumps(tc.args)},
                        }
                        for tc in msg.tool_calls
                    ]
                out.append(entry)
            elif msg.role == "tool":
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": msg.tool_call_id or "call_1",
                        "content": msg.content or "",
                    }
                )
        return out

    async def stream_chat(
        self,
        *,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec],
    ) -> AsyncIterator[LLMStreamEvent]:
        body: dict[str, Any] = {
            "model": self.model_name,
            "messages": self._build_messages(system_prompt, messages),
            "temperature": 0.2,
            "stream": False,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in tools
            ]

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        for attempt in range(self._max_retries + 1):
            try:
                async with httpx2.AsyncClient(timeout=httpx2.Timeout(60.0)) as client:
                    resp = await client.post(
                        f"{self._base_url}/chat/completions", headers=headers, json=body
                    )
                if resp.status_code in (429, 503, 504):
                    if attempt < self._max_retries:
                        delay = self._retry_base * (2**attempt) + random.uniform(0, 0.25)
                        await asyncio.sleep(delay)
                        continue
                    raise LLMQuotaError(
                        "The AI model is currently rate-limited or out of quota. "
                        "Please wait a moment and try again."
                    )
                if resp.status_code >= 400:
                    raise LLMError("llm_error", f"LLM HTTP {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                choice = data["choices"][0]["message"]
                text = choice.get("content") or ""
                if text:
                    yield LLMStreamEvent(kind="text", text_delta=text)
                tcs: list[ToolCallRequest] = []
                for raw_tc in choice.get("tool_calls") or []:
                    fn = raw_tc.get("function", {})
                    args_str = fn.get("arguments") or "{}"
                    try:
                        args = json.loads(args_str) if isinstance(args_str, str) else dict(args_str)
                    except json.JSONDecodeError:
                        args = {}
                    tcs.append(
                        ToolCallRequest(
                            id=str(raw_tc.get("id") or f"call_{len(tcs) + 1}"),
                            name=str(fn.get("name") or ""),
                            args=args,
                        )
                    )
                u = data.get("usage") or {}
                yield LLMStreamEvent(
                    kind="done",
                    tool_calls=tcs,
                    usage=UsageInfo(
                        prompt_tokens=int(u.get("prompt_tokens", 0) or 0),
                        output_tokens=int(u.get("completion_tokens", 0) or 0),
                        total_tokens=int(u.get("total_tokens", 0) or 0),
                    ),
                )
                return
            except LLMError:
                raise
            except Exception as exc:
                if attempt < self._max_retries:
                    await asyncio.sleep(self._retry_base * (2**attempt))
                    continue
                raise LLMError("llm_error", f"LLM request failed: {exc}") from exc


class FallbackLLMProvider:
    """Wraps a primary LLM provider and switches automatically to a fallback on quota/503."""

    def __init__(self, primary: LLMProvider, fallback: LLMProvider) -> None:
        self._primary = primary
        self._fallback = fallback
        self.provider_name = primary.provider_name
        self.model_name = primary.model_name
        self.used_fallback = False

    async def stream_chat(
        self,
        *,
        system_prompt: str,
        messages: list[LLMMessage],
        tools: list[ToolSpec],
    ) -> AsyncIterator[LLMStreamEvent]:
        emitted_any = False
        try:
            async for evt in self._primary.stream_chat(
                system_prompt=system_prompt,
                messages=messages,
                tools=tools,
            ):
                if evt.kind == "text" and evt.text_delta:
                    emitted_any = True
                yield evt
            return
        except LLMError as exc:
            should_fallback = (
                not emitted_any
                and exc.code in ("llm_quota_exhausted", "llm_unavailable")
            )
            if not should_fallback:
                raise
            logger.warning(
                "Primary LLM (%s/%s) failed with %s; switching to fallback (%s/%s).",
                self._primary.provider_name,
                self._primary.model_name,
                exc.code,
                self._fallback.provider_name,
                self._fallback.model_name,
            )

        self.used_fallback = True
        self.provider_name = self._fallback.provider_name
        self.model_name = self._fallback.model_name
        async for evt in self._fallback.stream_chat(
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
        ):
            yield evt


def build_default_llm_provider(*, api_key_override: str | None = None) -> LLMProvider:
    """Create the configured LLM provider (plus optional OpenAI-compatible fallback)."""
    settings = get_settings()
    provider = settings.llm_provider.strip().lower()
    primary_key = api_key_override if api_key_override is not None else settings.llm_api_key
    if not primary_key:
        raise LLMError("llm_not_configured", "LLM_API_KEY is not configured.")

    primary: LLMProvider
    if provider == "gemini":
        primary = GeminiProvider(
            api_key=primary_key,
            model=settings.llm_model,
            max_retries=settings.llm_max_retries,
            retry_base_seconds=settings.llm_retry_base_seconds,
        )
    elif provider in ("openai", "openai_compatible"):
        primary = OpenAICompatibleProvider(
            api_key=primary_key,
            model=settings.llm_model,
            base_url=settings.llm_base_url or "https://api.openai.com/v1",
            max_retries=settings.llm_max_retries,
            retry_base_seconds=settings.llm_retry_base_seconds,
        )
    else:
        raise LLMError(
            "llm_unsupported_provider", f"Unsupported LLM_PROVIDER: '{settings.llm_provider}'."
        )

    fb_key = (settings.fallback_llm_api_key or "").strip()
    fb_model = (settings.fallback_llm_model or "").strip()
    if fb_key and fb_model:
        fb_provider = OpenAICompatibleProvider(
            api_key=fb_key,
            model=fb_model,
            base_url=(settings.fallback_llm_base_url or "https://api.openai.com/v1").strip(),
            max_retries=settings.llm_max_retries,
            retry_base_seconds=settings.llm_retry_base_seconds,
        )
        return FallbackLLMProvider(primary, fb_provider)
    return primary
