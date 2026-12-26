"""Claude access for the RFC brain.

Design notes that matter for cost and correctness:

* **Schema-constrained emission.** Grammar rules are emitted through
  ``output_config.format`` with a JSON schema, not parsed out of prose. A rule
  that does not fit the schema never reaches the grammar loader.
* **Prompt caching.** The RFC corpus is tens of thousands of tokens and is
  identical across every synthesis call in a session, so it goes in a cached
  system block with a 1h TTL. The volatile part of the request -- the specific
  ask, the oracle feedback -- goes in ``messages``, after the cached prefix.
  Caching is a prefix match, so nothing per-request may appear before it.
* **Refusal handling.** ``stop_reason`` is checked before ``content`` is read,
  and server-side fallback is on, so a classifier false positive on
  security-adjacent text degrades to another model instead of crashing a run.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Any

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "high"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class BrainError(RuntimeError):
    pass


class BrainOffline(BrainError):
    """Raised when a call is attempted with CHIMERA_BRAIN_OFFLINE=1."""


@dataclass
class BrainUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    calls: int = 0

    def add(self, usage: Any) -> None:
        self.calls += 1
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        self.cache_read += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.cache_write += getattr(usage, "cache_creation_input_tokens", 0) or 0

    def as_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read": self.cache_read,
            "cache_write": self.cache_write,
        }

    @property
    def cache_hit_ratio(self) -> float:
        total = self.cache_read + self.input_tokens
        return self.cache_read / total if total else 0.0


@dataclass
class Brain:
    """Thin wrapper over the Anthropic SDK, specialised for grammar emission."""

    model: str = field(default_factory=lambda: os.environ.get("CHIMERA_BRAIN_MODEL", DEFAULT_MODEL))
    effort: str = field(default_factory=lambda: os.environ.get("CHIMERA_BRAIN_EFFORT", DEFAULT_EFFORT))
    max_tokens: int = 32000
    offline: bool = field(
        default_factory=lambda: os.environ.get("CHIMERA_BRAIN_OFFLINE", "0") == "1"
    )
    usage: BrainUsage = field(default_factory=BrainUsage)
    _client: Any = field(default=None, repr=False)

    def client(self) -> Any:
        if self.offline:
            raise BrainOffline(
                "CHIMERA_BRAIN_OFFLINE=1 -- refusing to call the API. "
                "Unset it to let the brain synthesise, or use a cached pack "
                "from grammars/generated/."
            )
        if self._client is None:
            try:
                import anthropic
            except ImportError as exc:  # pragma: no cover
                raise BrainError(
                    "the anthropic SDK is not installed -- `uv pip install -e .`"
                ) from exc
            # Zero-arg constructor resolves ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN,
            # or an `ant auth login` profile, in that order.
            self._client = anthropic.Anthropic()
        return self._client

    def emit_json(
        self,
        system_blocks: list[dict[str, Any]],
        user_content: str,
        schema: dict[str, Any],
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """One schema-constrained call. Returns the parsed object.

        ``system_blocks`` carries the stable, cached prefix (the RFC corpus and
        the standing instructions). ``user_content`` is the volatile ask.
        """
        client = self.client()
        response = client.beta.messages.create(
            model=self.model,
            max_tokens=max_tokens or self.max_tokens,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            thinking={"type": "adaptive"},
            output_config={
                "effort": self.effort,
                "format": {"type": "json_schema", "schema": schema},
            },
            system=system_blocks,
            messages=[{"role": "user", "content": user_content}],
        )

        self.usage.add(response.usage)

        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            category = getattr(details, "category", None) if details else None
            raise BrainError(
                "the model declined this request"
                + (f" (category: {category})" if category else "")
                + ". The RFC corpus and the grammar task are benign; if this "
                "recurs, narrow the ask to one RFC section at a time."
            )
        if response.stop_reason == "max_tokens":
            raise BrainError(
                f"response hit max_tokens ({max_tokens or self.max_tokens}). "
                "Ask for fewer rules per call."
            )

        text = next((b.text for b in response.content if b.type == "text"), None)
        if not text:
            raise BrainError(f"no text block in response (stop_reason={response.stop_reason})")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise BrainError(f"schema-constrained output was not valid JSON: {exc}") from exc


def cached_system(text: str, ttl: str = "1h") -> dict[str, Any]:
    """A system block that should be cached across calls.

    The 1h TTL is chosen for the shape of this workload: a synthesis session
    makes a handful of calls over minutes against the same corpus, and a refine
    loop may come back to it later in the same run.
    """
    return {"type": "text", "text": text, "cache_control": {"type": "ephemeral", "ttl": ttl}}


def plain_system(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]
