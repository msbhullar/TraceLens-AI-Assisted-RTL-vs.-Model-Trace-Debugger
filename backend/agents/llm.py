"""
Provider-neutral LLM interface for the agents.

The agent loop keeps its own transcript of plain dicts:

    {"role": "user", "content": str}
    {"role": "assistant", "text": str, "tool_calls": [ToolCall, ...], "raw": provider data}
    {"role": "tool", "tool_call_id": str, "name": str, "content": str, "is_error": bool}

and each provider converts it to its own API format. Providers:

    scripted   - replays a fixed script; for tests (no network)
    openai     - OpenAI Chat Completions with function calling
    anthropic  - Claude via the Anthropic Messages API with tool use

Pick one with make_provider(name, model) or the TRACELENS_PROVIDER /
TRACELENS_MODEL environment variables.
"""

import json
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: Dict[str, Any]  # JSON schema


@dataclass
class ToolCall:
    id: str
    name: str
    args: Dict[str, Any]


@dataclass
class AssistantTurn:
    text: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    stop_reason: str = ""
    raw: Any = None  # provider-specific payload needed to replay this turn


class LLMProvider(Protocol):
    name: str
    model: str

    def complete(
        self, system: str, transcript: List[Dict[str, Any]], tools: List[ToolSpec]
    ) -> AssistantTurn: ...


# --------------------------------------------------------------------------- #


class ScriptedProvider:
    """
    Test double. Each step is a function (transcript, tools) -> AssistantTurn,
    so a test can react to tool results it has seen.
    """

    name = "scripted"

    def __init__(self, steps: List[Callable[[List[Dict[str, Any]], List[ToolSpec]], AssistantTurn]]):
        self.model = "scripted"
        self._steps = list(steps)
        self.calls = 0

    def complete(self, system, transcript, tools) -> AssistantTurn:
        self.calls += 1
        if not self._steps:
            return AssistantTurn(text="(script exhausted)", stop_reason="end_turn")
        return self._steps.pop(0)(transcript, tools)


class OpenAIProvider:
    """OpenAI Chat Completions with function calling."""

    name = "openai"

    def __init__(self, model: Optional[str] = None, client: Any = None):
        self.model = model or os.environ.get("TRACELENS_MODEL", "gpt-4o-mini")
        if client is None:
            from openai import OpenAI

            if not os.environ.get("OPENAI_API_KEY"):
                raise RuntimeError("OPENAI_API_KEY is not set")
            client = OpenAI()
        self._client = client

    @staticmethod
    def _messages(system: str, transcript: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = [{"role": "system", "content": system}]
        for m in transcript:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                msg: Dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.args)},
                        }
                        for c in m["tool_calls"]
                    ]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
        return out

    def complete(self, system, transcript, tools) -> AssistantTurn:
        response = self._client.chat.completions.create(
            model=self.model,
            messages=self._messages(system, transcript),
            tools=[
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.parameters},
                }
                for t in tools
            ],
            tool_choice="auto",
        )
        choice = response.choices[0]
        calls = []
        for tc in choice.message.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"__invalid_json__": tc.function.arguments}
            calls.append(ToolCall(tc.id, tc.function.name, args))
        usage = response.usage
        return AssistantTurn(
            text=choice.message.content or "",
            tool_calls=calls,
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            stop_reason=choice.finish_reason or "",
        )


class AnthropicProvider:
    """
    Claude via the Anthropic Messages API with tool use.

    Adaptive thinking is on by default for current Claude models; thinking and
    tool_use blocks are replayed unchanged on the next request, as the API
    requires. Server-side refusal fallbacks are enabled, so a declined request
    is retried on a fallback model inside the same call.
    """

    name = "anthropic"
    FALLBACK_BETA = "server-side-fallback-2026-07-01"

    def __init__(self, model: Optional[str] = None, client: Any = None, effort: Optional[str] = None):
        self.model = model or os.environ.get("TRACELENS_MODEL", "claude-opus-5-5")
        self.effort = effort or os.environ.get("TRACELENS_EFFORT", "medium")
        if client is None:
            import anthropic

            # Resolves ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile.
            client = anthropic.Anthropic()
        self._client = client

    @staticmethod
    def _messages(transcript: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        pending_results: List[Dict[str, Any]] = []

        def flush() -> None:
            if pending_results:
                # All tool results for one assistant turn go in a single user message.
                out.append({"role": "user", "content": list(pending_results)})
                pending_results.clear()

        for m in transcript:
            if m["role"] == "tool":
                block: Dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": m["tool_call_id"],
                    "content": m["content"],
                }
                if m.get("is_error"):
                    block["is_error"] = True
                pending_results.append(block)
                continue
            flush()
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                if m.get("raw") is not None:
                    out.append({"role": "assistant", "content": m["raw"]})
                else:
                    content: List[Dict[str, Any]] = []
                    if m.get("text"):
                        content.append({"type": "text", "text": m["text"]})
                    for c in m.get("tool_calls", []):
                        content.append({"type": "tool_use", "id": c.id, "name": c.name, "input": c.args})
                    out.append({"role": "assistant", "content": content})
        flush()
        return out

    def complete(self, system, transcript, tools) -> AssistantTurn:
        response = self._client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=system,
            messages=self._messages(transcript),
            tools=[{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in tools],
            output_config={"effort": self.effort},
            betas=[self.FALLBACK_BETA],
            fallbacks="default",
        )
        text_parts, calls = [], []
        for block in response.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                calls.append(ToolCall(block.id, block.name, dict(block.input or {})))
        usage = response.usage
        return AssistantTurn(
            text="\n".join(text_parts),
            tool_calls=calls,
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            stop_reason=response.stop_reason or "",
            raw=response.content,
        )


PROVIDERS = {"openai": OpenAIProvider, "anthropic": AnthropicProvider}


def make_provider(name: Optional[str] = None, model: Optional[str] = None) -> LLMProvider:
    """Build a provider by name ("openai" or "anthropic"), defaulting to $TRACELENS_PROVIDER or openai."""
    name = (name or os.environ.get("TRACELENS_PROVIDER", "openai")).lower()
    if name in ("claude",):
        name = "anthropic"
    if name not in PROVIDERS:
        raise ValueError(f"Unknown provider {name!r}; available: {sorted(PROVIDERS)}")
    return PROVIDERS[name](model)
