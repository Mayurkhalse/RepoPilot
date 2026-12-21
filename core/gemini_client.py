"""Google Gemini REST client implementing the `BedrockClient` / LLM protocol.

Uses `httpx` and `tenacity` (already core dependencies) with:
- Separate configurable `model_id` (generation) and `embedding_model_id` (embeddings).
- API key sent via `x-goog-api-key` header (never in URL query parameters or error logs).
- Strict JSON object parsing for agent workflow nodes.
- Bounded timeouts and retries on transient HTTP 429 / 5xx responses.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from core.errors import ExternalServiceError

_DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"


class _RetryableGeminiError(Exception):
    """Internal marker for transient Gemini HTTP 429 / 5xx failures."""


class GeminiLLMClient:
    """Production Google Gemini API client matching RepoPilot's LLM/embedding protocol."""

    def __init__(
        self,
        *,
        api_key: str,
        model_id: str,
        embedding_model_id: str = "",
        base_url: str = _DEFAULT_BASE_URL,
        timeout_seconds: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ExternalServiceError("GEMINI_API_KEY must be configured")
        if not model_id or not model_id.strip():
            raise ExternalServiceError("GEMINI_CHAT_MODEL must be configured")
        self.model_id = model_id.strip()
        self.embedding_model_id = embedding_model_id.strip()
        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=timeout_seconds,
            headers={
                "x-goog-api-key": self._api_key,
                "content-type": "application/json",
            },
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def _post_json(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        @retry(
            retry=retry_if_exception_type(_RetryableGeminiError),
            stop=stop_after_attempt(3),
            wait=wait_exponential(multiplier=0.5, min=0.5, max=4.0),
            reraise=True,
        )
        def _send() -> dict[str, Any]:
            try:
                resp = self._client.post(path, json=body)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise _RetryableGeminiError(
                    f"Gemini transport error: {type(exc).__name__}"
                ) from exc
            if resp.status_code == 429 or resp.status_code >= 500:
                raise _RetryableGeminiError(f"Gemini transient HTTP {resp.status_code}")
            if resp.status_code >= 400:
                raise ExternalServiceError(f"Gemini API rejected request (HTTP {resp.status_code})")
            try:
                data = resp.json()
            except ValueError as exc:
                raise ExternalServiceError("Gemini API returned invalid JSON response") from exc
            if not isinstance(data, dict):
                raise ExternalServiceError("Gemini API response must be a JSON object")
            return data

        try:
            return _send()
        except _RetryableGeminiError as exc:
            raise ExternalServiceError(str(exc)) from exc

    def invoke_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        """Call Gemini generateContent with JSON output mode and strict object validation."""
        body: dict[str, Any] = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 1024,
                "responseMimeType": "application/json",
            },
        }
        data = self._post_json(f"/models/{self.model_id}:generateContent", body)
        try:
            candidates = data["candidates"]
            parts = candidates[0]["content"]["parts"]
            raw_text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict)).strip()
        except (KeyError, IndexError, TypeError) as exc:
            raise ExternalServiceError(
                "Gemini generateContent response missing text content"
            ) from exc
        if not raw_text:
            raise ExternalServiceError("Gemini generateContent returned empty text")
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise ExternalServiceError("Gemini returned non-JSON output") from exc
        if not isinstance(parsed, dict):
            raise ExternalServiceError("Gemini JSON output must be an object")
        return parsed

    def embed(self, text: str) -> list[float]:
        """Generate an embedding vector using the configured Gemini embedding model."""
        if not self.embedding_model_id:
            raise ExternalServiceError("GEMINI_EMBEDDING_MODEL must be configured")
        body = {
            "model": f"models/{self.embedding_model_id}",
            "content": {"parts": [{"text": text}]},
        }
        data = self._post_json(f"/models/{self.embedding_model_id}:embedContent", body)
        embedding = (data.get("embedding") or {}).get("values")
        if not isinstance(embedding, list) or not embedding:
            raise ExternalServiceError("Gemini embedding response missing 'embedding.values' list")
        try:
            return [float(x) for x in embedding]
        except (TypeError, ValueError) as exc:
            raise ExternalServiceError(
                "Gemini embedding response contained non-numeric values"
            ) from exc

    def apply_guardrail(self, text: str, *, source: str = "INPUT") -> dict[str, Any]:
        """Gemini adapter does not provide AWS Bedrock Guardrails."""
        _ = (text, source)
        raise ExternalServiceError("apply_guardrail is not supported by GeminiLLMClient")
