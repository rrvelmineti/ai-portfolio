"""Google Gemini adapter, through Gemini's OpenAI-compatible endpoint.

``https://generativelanguage.googleapis.com/v1beta/openai/`` accepts the API key as
``Authorization: Bearer <key>``. That makes it work with a credential-injecting proxy
that only sets bearer tokens, and lets Gemini share the gateway's Chat Completions and
embeddings helpers (and their error mapping) with OpenAI, Azure OpenAI and Groq.
The native ``google-genai`` SDK (``x-goog-api-key`` header) is no longer used.
"""

from __future__ import annotations

import openai
from ai_platform_common.config import get_env

from ai_platform_gateway.providers.base import (
    BaseProvider,
    CompletionRequest,
    EmbeddingRequest,
    ProviderCompletion,
    ProviderEmbedding,
)
from ai_platform_gateway.providers.openai import chat_completion, embeddings

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"


class GeminiProvider(BaseProvider):
    """Gemini chat + embeddings (``GEMINI_API_KEY``), OpenAI-compatible endpoint."""

    name = "gemini"
    required_env = ("GEMINI_API_KEY",)

    def __init__(self, client: openai.OpenAI | None = None) -> None:
        self._client = client

    def client(self) -> openai.OpenAI:
        """Lazily build the SDK client with SDK retries disabled (the gateway retries)."""
        if self._client is None:
            self._client = openai.OpenAI(
                api_key=get_env("GEMINI_API_KEY"), base_url=BASE_URL, max_retries=0
            )
        return self._client

    def complete(self, request: CompletionRequest) -> ProviderCompletion:
        return chat_completion(self.client(), request, self.name, openai)

    def embed(self, request: EmbeddingRequest) -> ProviderEmbedding:
        return embeddings(self.client(), request, self.name, openai)
