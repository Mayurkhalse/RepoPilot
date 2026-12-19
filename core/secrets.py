"""AWS Secrets Manager helper with lazy boto3 import."""

from __future__ import annotations

from typing import Any

from core.errors import ExternalServiceError


def get_secret_string(
    secret_id: str,
    *,
    region_name: str | None = None,
    endpoint_url: str | None = None,
    client: Any | None = None,
) -> str:
    """Fetch a secret string from AWS Secrets Manager without logging its value."""
    if not secret_id:
        raise ExternalServiceError("Secret ID must not be empty")
    if client is None:
        try:
            import boto3  # type: ignore[import-untyped]
        except ImportError as exc:
            raise ExternalServiceError(
                "boto3 is required for Secrets Manager access; install repopilot[aws]"
            ) from exc
        kwargs: dict[str, Any] = {}
        if region_name:
            kwargs["region_name"] = region_name
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        client = boto3.client("secretsmanager", **kwargs)
    try:
        resp = client.get_secret_value(SecretId=secret_id)
        secret_value = resp.get("SecretString")
        if not isinstance(secret_value, str) or not secret_value:
            raise ExternalServiceError(f"Secret '{secret_id}' is missing SecretString value")
        return secret_value
    except ExternalServiceError:
        raise
    except Exception as exc:
        raise ExternalServiceError(f"Secrets Manager lookup failed for '{secret_id}'") from exc
