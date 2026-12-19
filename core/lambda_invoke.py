"""Typed AWS Lambda JSON invocation helper with lazy boto3 import."""

from __future__ import annotations

import json
from typing import Any

from core.errors import ExternalServiceError


def invoke_json_lambda(
    function_name: str,
    payload: dict[str, Any],
    *,
    region_name: str | None = None,
    endpoint_url: str | None = None,
    client: Any | None = None,
) -> dict[str, Any]:
    """Synchronously invoke an internal Lambda function and validate its JSON response.

    Raises ExternalServiceError on missing function name, AWS errors, FunctionError,
    or malformed/non-object JSON responses (fail closed).
    """
    if not function_name or not function_name.strip():
        raise ExternalServiceError("Target Lambda function_name must not be empty")
    if client is None:
        try:
            import boto3  # type: ignore[import-untyped]
        except ImportError as exc:
            raise ExternalServiceError(
                "boto3 is required for Lambda invocation; install repopilot[aws]"
            ) from exc
        kwargs: dict[str, Any] = {}
        if region_name:
            kwargs["region_name"] = region_name
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        client = boto3.client("lambda", **kwargs)
    try:
        resp = client.invoke(
            FunctionName=function_name,
            InvocationType="RequestResponse",
            Payload=json.dumps(payload).encode("utf-8"),
        )
        if resp.get("FunctionError"):
            raise ExternalServiceError(
                f"Lambda '{function_name}' returned FunctionError={resp['FunctionError']}"
            )
        raw = resp["Payload"].read()
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if not isinstance(data, dict):
            raise ExternalServiceError(f"Lambda '{function_name}' returned non-object JSON payload")
        return data
    except ExternalServiceError:
        raise
    except Exception as exc:
        raise ExternalServiceError(
            f"Lambda invocation failed for '{function_name}': {exc}"
        ) from exc
