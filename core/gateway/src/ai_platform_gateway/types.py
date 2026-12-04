"""Public data types for the model gateway."""

from __future__ import annotations

import base64
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class TextPart(BaseModel):
    """A plain-text content part."""

    model_config = ConfigDict(frozen=True)

    type: Literal["text"] = "text"
    text: str


class ImagePart(BaseModel):
    """An inline image, base64-encoded (no ``data:`` prefix)."""

    model_config = ConfigDict(frozen=True)

    type: Literal["image"] = "image"
    data: str
    media_type: Literal["image/png", "image/jpeg", "image/gif", "image/webp"]

    @classmethod
    def from_bytes(cls, raw: bytes, media_type: str) -> ImagePart:
        """Build an image part from raw bytes."""
        return cls.model_validate(
            {"data": base64.b64encode(raw).decode("ascii"), "media_type": media_type}
        )

    def raw_bytes(self) -> bytes:
        """Return the decoded image bytes."""
        return base64.b64decode(self.data)


ContentPart = Annotated[TextPart | ImagePart, Field(discriminator="type")]


class ToolSpec(BaseModel):
    """A function the model may call. ``parameters`` is a JSON Schema object."""

    model_config = ConfigDict(frozen=True)

    name: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$")
    description: str
    parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class ToolCall(BaseModel):
    """A tool call the model asked for.

    ``raw_arguments`` is exactly what the model sent and is what goes back to the same
    provider. ``extras`` is opaque provider data that must be echoed on the next turn
    (Gemini's thought signatures); it is tagged with the ``provider`` that produced it
    and is never sent to a different provider or shown to a user.
    """

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    raw_arguments: str = "{}"
    argument_error: str | None = None  # the arguments were not a JSON object
    provider: str | None = None
    extras: dict[str, Any] | None = Field(default=None, repr=False)


class Message(BaseModel):
    """One conversation turn. System instructions go in ``complete(system=...)``.

    ``role="tool"`` carries one tool result (``tool_call_id`` says which call); an
    assistant turn that asked for tools carries ``tool_calls``.
    """

    model_config = ConfigDict(frozen=True)

    role: Literal["user", "assistant", "tool"]
    content: str | list[ContentPart]
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_call_id: str | None = None

    def parts(self) -> list[TextPart | ImagePart]:
        """Return the content as a list of parts."""
        if isinstance(self.content, str):
            return [TextPart(text=self.content)]
        return list(self.content)

    def text(self) -> str:
        """Concatenate the text parts."""
        return "".join(p.text for p in self.parts() if isinstance(p, TextPart))

    def has_images(self) -> bool:
        """Whether any part is an image."""
        return any(isinstance(p, ImagePart) for p in self.parts())


class AttemptRecord(BaseModel):
    """What happened with one entry of an alias's fallback chain.

    ``reason`` is written by the gateway (never copied from provider error text) so it
    is safe to log.
    """

    provider: str
    model: str
    outcome: Literal["ok", "failed", "skipped"]
    error_type: str | None = None
    reason: str | None = None
    attempts: int = 0


class CompletionResult(BaseModel):
    """Result of :func:`ai_platform_gateway.complete`."""

    text: str
    parsed: Any = None
    provider: str
    model: str
    alias: str
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    latency_ms: float
    request_id: str
    fallback_used: bool
    attempts: int
    finish_reason: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    attempt_records: list[AttemptRecord] = Field(default_factory=list)
    # Guardrails (counts and codes only; never values)
    pii_mode: str = "mask"
    mapping_id: str | None = None  # for unmask() within the same request
    pii_entities: dict[str, int] = Field(default_factory=dict)
    injection_score: float | None = None
    guard_flags: list[str] = Field(default_factory=list)  # input side, e.g. untrusted content
    output_flags: list[str] = Field(default_factory=list)  # e.g. output_pii:PERSON


class EmbeddingResult(BaseModel):
    """Result of :func:`ai_platform_gateway.embed`."""

    vectors: list[list[float]]
    provider: str
    model: str
    alias: str
    dimensions: int
    tokens: int | None
    cost_usd: float | None
    latency_ms: float
    request_id: str
    fallback_used: bool = False
    attempts: int = 1
    attempt_records: list[AttemptRecord] = Field(default_factory=list)
    pii_mode: str = "mask"
    mapping_id: str | None = None
    pii_entities: dict[str, int] = Field(default_factory=dict)
