"""Talking to the team's own AI provider: text in, streamed text out.

Eltmo has no model of its own. It uses the two official open-source SDKs, `anthropic` and `openai`; the second also
speaks to every service with an OpenAI-compatible address (Gemini, Azure OpenAI, Ollama, vLLM, OpenRouter, Databricks,
Snowflake Cortex, a company gateway).

The address may come from an admin of a single project, so it gets the checks of netguard: never a link-local address,
the private network only with ELTMO_ALLOW_PRIVATE_URLS=true, no redirects, and the connection goes to the IP address
that was checked.
"""
from __future__ import annotations

import asyncio
import re
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from typing import Any

import anthropic
import httpx2
import openai

from . import netguard

# What the settings page offers. `address`: the admin types it. `place`: the one extra thing that makes the address.
PROVIDERS: dict[str, dict[str, Any]] = {
    "anthropic": {"label": "Anthropic", "suggested": "claude-opus-5-6", "key_url": "https://platform.claude.com/settings/keys"},
    "openai": {"label": "OpenAI", "key_url": "https://platform.openai.com/api-keys"},
    "google": {"label": "Google Gemini", "key_url": "https://aistudio.google.com/apikey"},
    "azure": {"label": "Azure OpenAI", "place": "Resource name", "place_hint": "my-company, from https://my-company.openai.azure.com",
              "model_hint": "The name of your deployment"},
    "bedrock": {"label": "Amazon Bedrock (Claude)", "place": "AWS region", "place_hint": "us-east-1", "lists_models": False,
                "suggested": "global.anthropic.claude-opus-5-6", "model_hint": "A Claude model or inference profile id"},
    "custom": {"label": "Other (OpenAI-compatible)", "address": True, "key_optional": True,
               "address_hint": "https://llm.example.com/v1. Ollama, vLLM, OpenRouter, Databricks, Snowflake Cortex or your own gateway"},
}
_BASE = {"anthropic": "https://api.anthropic.com", "openai": "https://api.openai.com/v1",
         "google": "https://generativelanguage.googleapis.com/v1beta/openai/"}
MAX_TOKENS = 32_000  # room for a whole file, and for the thinking that newer models count as output
TIMEOUT = httpx2.Timeout(300, connect=15)


class ProviderError(ValueError):
    """The provider could not answer; the message says why and never holds the key."""


@dataclass(frozen=True)
class Connection:
    provider: str
    model: str
    key: str = field(default="", repr=False)
    base_url: str = ""  # custom only
    place: str = ""     # Azure resource or AWS region


class Thought(str):
    """A piece of what the model says about its thinking, as far as its provider shares that. Not part of the answer."""


@dataclass
class Done:
    """The end of an answer."""
    input_tokens: int = 0
    output_tokens: int = 0
    stopped: str = ""  # "" finished, "length" ran out of room, "refused" the provider declined


def address(conn: Connection) -> str:
    if conn.provider == "azure":
        return f"https://{conn.place}.openai.azure.com/openai/v1/"
    if conn.provider == "bedrock":
        return f"https://bedrock-runtime.{conn.place}.amazonaws.com"
    return conn.base_url if conn.provider == "custom" else _BASE[conn.provider]


def host(conn: Connection) -> str:
    return urllib.parse.urlsplit(address(conn)).hostname or ""


# ---- the network ----------------------------------------------------------------------------------

class _CheckedNetwork:
    """Resolves the host once, checks every address, and connects to one that was checked (no DNS rebinding)."""

    def __init__(self, inner: Any):
        self._inner = inner

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None, local_address: str | None = None,
                          socket_options: Iterable[Any] | None = None) -> Any:
        ips = await asyncio.to_thread(netguard.checked_addresses, host, port)
        last: Exception | None = None
        for ip in ips:
            try:
                return await self._inner.connect_tcp(ip, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
            except Exception as exc:  # noqa: BLE001 - try the next address
                last = exc
        raise last or OSError(f"Could not connect to {host}")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _http(url: str) -> httpx2.AsyncClient:
    parts = urllib.parse.urlsplit(url)
    if urllib.request.getproxies().get(parts.scheme) and not urllib.request.proxy_bypass(parts.netloc):
        # an outbound proxy does the lookup and the connection; only the check before the call applies
        return httpx2.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    transport = httpx2.AsyncHTTPTransport()
    transport._pool._network_backend = _CheckedNetwork(transport._pool._network_backend)
    return httpx2.AsyncClient(transport=transport, timeout=TIMEOUT, follow_redirects=False)


async def _client(conn: Connection) -> Any:
    url = address(conn)
    try:
        await asyncio.to_thread(netguard.check, url)
    except netguard.BlockedURL as exc:
        raise ProviderError(str(exc)) from exc
    common: dict[str, Any] = {"base_url": url, "http_client": _http(url), "max_retries": 1}
    if conn.provider == "anthropic":
        return anthropic.AsyncAnthropic(api_key=conn.key, **common)
    if conn.provider == "bedrock":
        return anthropic.AsyncAnthropicBedrock(api_key=conn.key, aws_region=conn.place, **common)
    return openai.AsyncOpenAI(api_key=conn.key or "none", **common)


# ---- errors, in words an admin can act on -----------------------------------------------------------

def _detail(exc: Any, conn: Connection) -> str:
    body = getattr(exc, "body", None)
    text = ""
    if isinstance(body, dict):
        inner = body.get("error")
        inner = inner if isinstance(inner, dict) else body
        text = str(inner.get("message") or "")
    text = " ".join((text or str(getattr(exc, "message", "") or exc)).split())[:300]
    if conn.key:
        text = text.replace(conn.key, "***")
    return re.sub(r"\b(?:sk|key|AIza)[-_][\w*.-]{6,}", "***", text)


def _explain(exc: Exception, conn: Connection) -> ProviderError:
    who = PROVIDERS[conn.provider]["label"] if conn.provider != "custom" else host(conn)
    blocked = exc
    while blocked is not None and not isinstance(blocked, netguard.BlockedURL):
        blocked = blocked.__cause__ or blocked.__context__
    if blocked is not None:
        return ProviderError(str(blocked))
    if isinstance(exc, (anthropic.AuthenticationError, openai.AuthenticationError)):
        return ProviderError(f"{who} did not accept the API key. An admin can enter a new one on the AI page.")
    if isinstance(exc, (anthropic.PermissionDeniedError, openai.PermissionDeniedError)):
        return ProviderError(f"{who} does not allow this key to use {conn.model or 'this service'}: {_detail(exc, conn)}")
    if isinstance(exc, (anthropic.NotFoundError, openai.NotFoundError)):
        return ProviderError(f"{who} has no model called {conn.model}, or the address is wrong: {_detail(exc, conn)}")
    if isinstance(exc, (anthropic.RateLimitError, openai.RateLimitError)):
        return ProviderError(f"{who} says the limit or the credit of this key is used up: {_detail(exc, conn)}")
    if isinstance(exc, (anthropic.APITimeoutError, openai.APITimeoutError)):
        return ProviderError(f"{who} took too long to answer. Try again.")
    if isinstance(exc, (anthropic.APIConnectionError, openai.APIConnectionError, httpx2.HTTPError, OSError)):
        return ProviderError(f"Could not reach {who} at {host(conn)}. Check the address and that this server may call it.")
    if isinstance(exc, (anthropic.APIStatusError, openai.APIStatusError)):
        if 300 <= exc.status_code < 400:
            return ProviderError(f"{who} answered with a redirect, which is not followed. Enter the final address.")
        if exc.status_code >= 500:
            return ProviderError(f"{who} has a problem right now ({exc.status_code}). Try again in a moment.")
        return ProviderError(f"{who} refused the request: {_detail(exc, conn)}")
    return ProviderError(f"{who} gave an answer that could not be read: {_detail(exc, conn)}")


# ---- asking ------------------------------------------------------------------------------------------

# Models that refused to be asked for their thinking, so that it is not tried again on every question
_SILENT: set[tuple[str, str, str]] = set()
_NO_THANKS = (anthropic.BadRequestError, openai.BadRequestError, openai.UnprocessableEntityError, openai.NotFoundError, openai.PermissionDeniedError)
_ABOUT_THINKING = re.compile(r"thinking|thought|reasoning|summar|verified|responses", re.I)


async def stream(conn: Connection, system: str, prompt: str, max_tokens: int = MAX_TOKENS, thoughts: bool = True) -> AsyncIterator[str | Done]:
    """Pieces of the answer as they arrive (a Thought is about the thinking), then one Done."""
    client = await _client(conn)
    try:
        async with client:
            me = (conn.provider, address(conn), conn.model)
            shared = thoughts and me not in _SILENT
            began = False
            try:
                async for part in _ask(client, conn, system, prompt, max_tokens, shared):
                    began = True
                    yield part
            except _NO_THANKS as exc:
                # not every model has thinking to share, and not every account may see it: ask for the answer alone
                if began or not shared or conn.provider == "custom":
                    raise
                if _ABOUT_THINKING.search(_detail(exc, conn)):
                    _SILENT.add(me)
                async for part in _ask(client, conn, system, prompt, max_tokens, False):
                    yield part
    except ProviderError:
        raise
    except Exception as exc:  # noqa: BLE001 - everything the network and the SDKs can raise becomes one readable error
        raise _explain(exc, conn) from exc


def _ask(client: Any, conn: Connection, system: str, prompt: str, max_tokens: int, thoughts: bool) -> AsyncIterator[str | Done]:
    if conn.provider in ("anthropic", "bedrock"):
        return _claude(client, conn, system, prompt, max_tokens, thoughts)
    if thoughts and conn.provider in ("openai", "azure"):
        return _responses(client, conn, system, prompt)
    return _openai(client, conn, system, prompt, thoughts)


async def _claude(client: Any, conn: Connection, system: str, prompt: str, max_tokens: int, thoughts: bool) -> AsyncIterator[str | Done]:
    more: dict[str, Any] = {"thinking": {"type": "adaptive", "display": "summarized"}} if thoughts else {}
    async with client.messages.stream(model=conn.model, max_tokens=max_tokens, system=system,
                                      messages=[{"role": "user", "content": prompt}], **more) as answer:
        thought = False
        async for event in answer:
            if event.type == "content_block_start" and event.content_block.type == "thinking" and thought:
                yield Thought("\n\n")
            elif event.type == "thinking" and event.thinking:
                thought = True
                yield Thought(event.thinking)
            elif event.type == "text" and event.text:
                yield event.text
        final = await answer.get_final_message()
    usage = final.usage
    read = usage.input_tokens + (usage.cache_read_input_tokens or 0) + (usage.cache_creation_input_tokens or 0)
    yield Done(read, usage.output_tokens, {"refusal": "refused", "max_tokens": "length"}.get(final.stop_reason or "", ""))


async def _responses(client: Any, conn: Connection, system: str, prompt: str) -> AsyncIterator[str | Done]:
    """OpenAI shares a summary of the thinking only here. `store` is off: otherwise OpenAI would keep the question and the answer."""
    done, thought = Done(), False
    answer = await client.responses.create(model=conn.model, instructions=system, input=prompt, stream=True, store=False,
                                           reasoning={"summary": "auto"})
    async for event in answer:
        if event.type == "response.output_text.delta":
            yield event.delta
        elif event.type == "response.reasoning_summary_part.added" and thought:
            yield Thought("\n\n")
        elif event.type == "response.reasoning_summary_text.delta":
            thought = True
            yield Thought(event.delta)
        elif event.type == "response.refusal.delta":
            done.stopped = "refused"
        elif event.type in ("response.completed", "response.incomplete"):
            if event.response.usage:
                done.input_tokens, done.output_tokens = event.response.usage.input_tokens, event.response.usage.output_tokens
            why = event.response.incomplete_details.reason if event.response.incomplete_details else None
            done.stopped = {"max_output_tokens": "length", "content_filter": "refused"}.get(why or "", done.stopped)
        elif event.type in ("response.failed", "error"):
            said = event.response.error if event.type == "response.failed" else event
            raise ProviderError(f"{PROVIDERS[conn.provider]['label']} could not finish the answer: {(getattr(said, 'message', '') or 'no reason given')[:300]}")
    yield done


class _Tags:
    """Some models write their thinking into the answer itself, between tags at its start. This tells the two apart."""
    NAMES = ("think", "thinking", "thought")

    def __init__(self) -> None:
        self.held, self.inside, self.answering = "", "", False

    def feed(self, text: str) -> list[str]:
        if self.answering:
            return [text]
        self.held += text
        out: list[str] = []
        while self.held:
            if self.inside:
                end = f"</{self.inside}>"
                at = self.held.find(end)
                if at < 0:
                    keep = next((n for n in range(len(end) - 1, 0, -1) if self.held.endswith(end[:n])), 0)
                    out.append(Thought(self.held[:len(self.held) - keep]))
                    self.held = self.held[len(self.held) - keep:]
                    break
                out.append(Thought(self.held[:at]))
                self.held, self.inside = self.held[at + len(end):], ""
                continue
            start = self.held.lstrip()
            name = next((n for n in self.NAMES if start.startswith(f"<{n}>")), None)
            if name:
                self.held, self.inside = start[len(name) + 2:], name
                continue
            if not start or any(f"<{n}>".startswith(start) for n in self.NAMES):
                break  # it can still become a tag
            self.answering = True
            out.append(self.held)
            self.held = ""
        return [p for p in out if p]

    def end(self) -> list[str]:
        rest, self.held = self.held, ""
        return [Thought(rest) if self.inside else rest] if rest else []


async def _openai(client: Any, conn: Connection, system: str, prompt: str, thoughts: bool = False) -> AsyncIterator[str | Done]:
    # no maximum is sent: the name of that setting differs between models, and the provider's own applies
    ask: dict[str, Any] = {"model": conn.model, "stream": True,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]}
    if thoughts and conn.provider == "google":
        ask["extra_body"] = {"extra_body": {"google": {"thinking_config": {"include_thoughts": True}}}}
    try:
        answer = await client.chat.completions.create(**ask, stream_options={"include_usage": True})
    except (openai.BadRequestError, openai.UnprocessableEntityError):  # an older server that does not know stream_options
        if "extra_body" in ask:
            raise
        answer = await client.chat.completions.create(**ask)
    done, wrote, tags = Done(), 0, _Tags()
    async for chunk in answer:
        if chunk.usage:
            done.input_tokens, done.output_tokens = chunk.usage.prompt_tokens or 0, chunk.usage.completion_tokens or 0
        for choice in chunk.choices or []:
            text = (choice.delta.content if choice.delta else None) or ""
            # servers of open models put the thinking next to the answer, under one of these two names
            aside = (getattr(choice.delta, "reasoning", None) or getattr(choice.delta, "reasoning_content", None)) if choice.delta else None
            if isinstance(aside, str) and aside:
                wrote += len(aside)
                yield Thought(aside)
            if text:
                wrote += len(text)
                for piece in tags.feed(text):
                    yield piece
            if (choice.delta and getattr(choice.delta, "refusal", None)) or choice.finish_reason == "content_filter":
                done.stopped = "refused"
            elif choice.finish_reason == "length":
                done.stopped = "length"
    for piece in tags.end():
        yield piece
    if not done.output_tokens:  # not every server counts
        done.input_tokens, done.output_tokens = estimate(system + prompt), wrote // 4 + 1
    yield done


def estimate(text: str) -> int:
    return len(text) // 4 + 1


async def models(conn: Connection) -> list[str]:
    """The models this key may use, as far as the provider lists them."""
    if PROVIDERS[conn.provider].get("lists_models") is False:
        return []
    client = await _client(conn)
    try:
        async with client:
            names = []
            async for m in client.models.list():
                names.append(str(m.id).removeprefix("models/"))
                if len(names) >= 500:
                    break
            return names if conn.provider == "anthropic" else sorted(names)  # Anthropic lists the newest first
    except Exception as exc:  # noqa: BLE001
        raise _explain(exc, conn) from exc
