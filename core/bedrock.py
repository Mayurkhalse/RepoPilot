"""Amazon Bedrock integration and embedding utilities (README §5.4, §5.9, §12)."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from typing import Any, Protocol

from core.errors import ExternalServiceError


class BedrockClient(Protocol):
    """Protocol for LLM generation, embeddings, and Guardrail screening."""

    model_id: str
    embedding_model_id: str

    def invoke_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]: ...

    def embed(self, text: str) -> list[float]: ...

    def apply_guardrail(self, text: str, *, source: str = "INPUT") -> dict[str, Any]: ...


def pack_float32_vector(vector: list[float]) -> bytes:
    """Pack a float vector into compact little-endian float32 bytes for DynamoDB."""
    return struct.pack(f"<{len(vector)}f", *vector)


def unpack_float32_vector(blob: bytes) -> list[float]:
    """Unpack little-endian float32 bytes back into a list of floats."""
    if not blob or len(blob) % 4 != 0:
        raise ValueError("Invalid float32 vector byte length")
    count = len(blob) // 4
    return list(struct.unpack(f"<{count}f", blob))


def text_sha256(text: str) -> str:
    """Deterministic SHA-256 hash used to cache embeddings by content."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two equal-length vectors."""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


class BotoBedrockClient:
    """Production Amazon Bedrock runtime client using lazy-imported boto3."""

    def __init__(
        self,
        *,
        model_id: str,
        embedding_model_id: str = "",
        guardrail_id: str = "",
        guardrail_version: str = "DRAFT",
        region_name: str = "us-east-1",
        client: Any | None = None,
    ) -> None:
        if not model_id:
            raise ExternalServiceError("REPOPILOT_BEDROCK_MODEL_ID must be configured")
        if client is None:
            try:
                import boto3  # type: ignore[import-untyped]
            except ImportError as exc:
                raise ExternalServiceError(
                    "boto3 is required for BotoBedrockClient; install repopilot[aws]"
                ) from exc
            client = boto3.client("bedrock-runtime", region_name=region_name)
        self.model_id = model_id
        self.embedding_model_id = embedding_model_id
        self.guardrail_id = guardrail_id
        self.guardrail_version = guardrail_version
        self._client = client

    def invoke_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        """Invoke Bedrock Converse API and strictly parse JSON output."""
        try:
            resp = self._client.converse(
                modelId=self.model_id,
                system=[{"text": system_prompt}],
                messages=[{"role": "user", "content": [{"text": user_prompt}]}],
                inferenceConfig={"temperature": 0.0, "maxTokens": 1024},
            )
            blocks = resp["output"]["message"]["content"]
            raw_text = "".join(b.get("text", "") for b in blocks).strip()
            parsed = json.loads(raw_text)
            if not isinstance(parsed, dict):
                raise ValueError("Model response JSON must be an object")
            return parsed
        except json.JSONDecodeError as exc:
            raise ExternalServiceError(f"Bedrock returned non-JSON output: {exc}") from exc
        except Exception as exc:
            raise ExternalServiceError(f"Bedrock converse failed: {exc}") from exc

    def embed(self, text: str) -> list[float]:
        """Generate an embedding vector using the configured Bedrock embedding model."""
        if not self.embedding_model_id:
            raise ExternalServiceError("REPOPILOT_BEDROCK_EMBEDDING_MODEL_ID must be configured")
        try:
            body = json.dumps({"inputText": text})
            resp = self._client.invoke_model(
                modelId=self.embedding_model_id,
                contentType="application/json",
                accept="application/json",
                body=body,
            )
            payload = json.loads(resp["body"].read())
            embedding = payload.get("embedding")
            if not isinstance(embedding, list):
                raise ValueError("Bedrock embedding response missing 'embedding' list")
            return [float(x) for x in embedding]
        except Exception as exc:
            raise ExternalServiceError(f"Bedrock embed failed: {exc}") from exc

    def apply_guardrail(self, text: str, *, source: str = "INPUT") -> dict[str, Any]:
        """Invoke Amazon Bedrock Guardrails ApplyGuardrail API."""
        if not self.guardrail_id:
            raise ExternalServiceError("REPOPILOT_BEDROCK_GUARDRAIL_ID is not configured")
        try:
            resp = self._client.apply_guardrail(
                guardrailIdentifier=self.guardrail_id,
                guardrailVersion=self.guardrail_version,
                source=source,
                content=[{"text": {"text": text}}],
            )
            return dict(resp)
        except Exception as exc:
            raise ExternalServiceError(f"Bedrock apply_guardrail failed: {exc}") from exc
