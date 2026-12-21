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
    """Production S3 / S3-compatible (Neon Object Storage) adapter backed by boto3."""

    def __init__(
        self,
        bucket_name: str,
        *,
        region_name: str | None = None,
        endpoint_url: str | None = None,
        aws_access_key_id: str | None = None,
        aws_secret_access_key: str | None = None,
        config: Any | None = None,
        sse: str | None = "AES256",
        client: Any | None = None,
    ) -> None:
        if client is None:
            try:
                import boto3  # type: ignore[import-untyped]
            except ImportError as exc:
                raise ExternalServiceError(
                    "boto3 is required for BotoS3Store; install repopilot[aws] or repopilot[free]"
                ) from exc
            kwargs: dict[str, Any] = {}
            if region_name:
                kwargs["region_name"] = region_name
            if endpoint_url:
                kwargs["endpoint_url"] = endpoint_url
            if aws_access_key_id:
                kwargs["aws_access_key_id"] = aws_access_key_id
            if aws_secret_access_key:
                kwargs["aws_secret_access_key"] = aws_secret_access_key
            if config is not None:
                kwargs["config"] = config
            client = boto3.client("s3", **kwargs)
        self._bucket = bucket_name
        self._sse = sse
        self._client = client

    @classmethod
    def for_neon(
        cls,
        *,
        bucket_name: str,
        endpoint_url: str,
        access_key_id: str,
        secret_access_key: str,
        region_name: str,
        client: Any | None = None,
    ) -> BotoS3Store:
        """Construct an S3-compatible store configured for Neon Object Storage."""
        required = {
            "OBJECT_STORAGE_BUCKET_NAME": bucket_name,
            "AWS_ENDPOINT_URL_S3": endpoint_url,
            "AWS_ACCESS_KEY_ID": access_key_id,
            "AWS_SECRET_ACCESS_KEY": secret_access_key,
            "AWS_REGION": region_name,
        }
        missing = [name for name, val in required.items() if not str(val).strip()]
        if missing:
            raise ExternalServiceError(
                f"Neon Object Storage configuration missing: {', '.join(missing)}"
            )
        config: Any | None = None
        if client is None:
            try:
                from botocore.config import Config  # type: ignore[import-untyped]
            except ImportError as exc:
                raise ExternalServiceError(
                    "botocore is required for BotoS3Store; "
                    "install repopilot[aws] or repopilot[free]"
                ) from exc
            config = Config(
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
            )
        return cls(
            bucket_name.strip(),
            region_name=region_name.strip(),
            endpoint_url=endpoint_url.strip(),
            aws_access_key_id=access_key_id.strip(),
            aws_secret_access_key=secret_access_key.strip(),
            config=config,
            sse=None,
            client=client,
        )

    def put_text(self, key: str, content: str, *, content_type: str = "text/plain") -> None:
        self.put_bytes(key, content.encode("utf-8"), content_type=content_type)

    def get_text(self, key: str) -> str | None:
        data = self.get_bytes(key)
        return None if data is None else data.decode("utf-8")

    def put_bytes(
        self, key: str, content: bytes, *, content_type: str = "application/octet-stream"
    ) -> None:
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket,
            "Key": key,
            "Body": content,
            "ContentType": content_type,
        }
        if self._sse:
            kwargs["ServerSideEncryption"] = self._sse
        try:
            self._client.put_object(**kwargs)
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
