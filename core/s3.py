"""S3 object store abstraction (README §8.3)."""

from __future__ import annotations

from typing import Any, Protocol

from core.errors import ExternalServiceError


class ObjectStore(Protocol):
    def put_text(self, key: str, content: str, *, content_type: str = "text/plain") -> None: ...

    def get_text(self, key: str) -> str | None: ...

    def put_bytes(
        self, key: str, content: bytes, *, content_type: str = "application/octet-stream"
    ) -> None: ...

    def get_bytes(self, key: str) -> bytes | None: ...


class BotoS3Store:
    """Production S3 adapter backed by boto3."""

    def __init__(
        self,
        bucket_name: str,
        *,
        region_name: str | None = None,
        endpoint_url: str | None = None,
        client: Any | None = None,
    ) -> None:
        if client is None:
            try:
                import boto3  # type: ignore[import-untyped]
            except ImportError as exc:
                raise ExternalServiceError(
                    "boto3 is required for BotoS3Store; install repopilot[aws]"
                ) from exc
            kwargs: dict[str, Any] = {}
            if region_name:
                kwargs["region_name"] = region_name
            if endpoint_url:
                kwargs["endpoint_url"] = endpoint_url
            client = boto3.client("s3", **kwargs)
        self._bucket = bucket_name
        self._client = client

    def put_text(self, key: str, content: str, *, content_type: str = "text/plain") -> None:
        self.put_bytes(key, content.encode("utf-8"), content_type=content_type)

    def get_text(self, key: str) -> str | None:
        data = self.get_bytes(key)
        return None if data is None else data.decode("utf-8")

    def put_bytes(
        self, key: str, content: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType=content_type,
                ServerSideEncryption="AES256",
            )
        except Exception as exc:
            raise ExternalServiceError(f"S3 put_object failed for {key}: {exc}") from exc

    def get_bytes(self, key: str) -> bytes | None:
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=key)
            return bytes(resp["Body"].read())
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if code in {"NoSuchKey", "404"}:
                return None
            raise ExternalServiceError(f"S3 get_object failed for {key}: {exc}") from exc


class InMemoryObjectStore:
    """In-memory object store test adapter for unit/integration tests."""

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}

    def put_text(self, key: str, content: str, *, content_type: str = "text/plain") -> None:
        self._objects[key] = content.encode("utf-8")

    def get_text(self, key: str) -> str | None:
        raw = self._objects.get(key)
        return None if raw is None else raw.decode("utf-8")

    def put_bytes(
        self, key: str, content: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        self._objects[key] = bytes(content)

    def get_bytes(self, key: str) -> bytes | None:
        return self._objects.get(key)
