"""Single-table DynamoDB access layer (README §8.1).

Provides:
- `DynamoDBStore` protocol for dependency injection and testability.
- `BotoDynamoDBStore` backed by real AWS DynamoDB (via lazy-imported boto3).
- `InMemoryDynamoDBStore` clearly labelled test adapter for local/unit tests.
"""

from __future__ import annotations

import time
from typing import Any, Protocol

from core.errors import ExternalServiceError


class DynamoDBStore(Protocol):
    def get_item(
        self, pk: str, sk: str, *, consistent_read: bool = False
    ) -> dict[str, Any] | None: ...

    def put_item(
        self,
        item: dict[str, Any],
        *,
        if_not_exists: bool = False,
    ) -> bool: ...

    def delete_item(self, pk: str, sk: str, *, expected_job_id: str | None = None) -> None: ...

    def query_prefix(
        self, pk: str, sk_prefix: str, *, consistent_read: bool = False
    ) -> list[dict[str, Any]]: ...

    def increment_counter(self, pk: str, sk: str, ttl_seconds: int) -> int: ...


class BotoDynamoDBStore:
    """Production DynamoDB single-table adapter using boto3."""

    def __init__(
        self,
        table_name: str,
        *,
        region_name: str | None = None,
        endpoint_url: str | None = None,
        resource: Any | None = None,
    ) -> None:
        if resource is None:
            try:
                import boto3  # type: ignore[import-untyped]
            except ImportError as exc:
                raise ExternalServiceError(
                    "boto3 is required for BotoDynamoDBStore; install repopilot[aws]"
                ) from exc
            kwargs: dict[str, Any] = {}
            if region_name:
                kwargs["region_name"] = region_name
            if endpoint_url:
                kwargs["endpoint_url"] = endpoint_url
            resource = boto3.resource("dynamodb", **kwargs)
        self._table = resource.Table(table_name)

    def get_item(self, pk: str, sk: str, *, consistent_read: bool = False) -> dict[str, Any] | None:
        try:
            resp = self._table.get_item(
                Key={"PK": pk, "SK": sk},
                ConsistentRead=consistent_read,
            )
            item: dict[str, Any] | None = resp.get("Item")
            return item
        except Exception as exc:
            raise ExternalServiceError(f"DynamoDB get_item failed: {exc}") from exc

    def put_item(self, item: dict[str, Any], *, if_not_exists: bool = False) -> bool:
        kwargs: dict[str, Any] = {"Item": item}
        if if_not_exists:
            kwargs["ConditionExpression"] = "attribute_not_exists(PK) AND attribute_not_exists(SK)"
        try:
            self._table.put_item(**kwargs)
            return True
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if if_not_exists and code == "ConditionalCheckFailedException":
                return False
            raise ExternalServiceError(f"DynamoDB put_item failed: {exc}") from exc

    def delete_item(self, pk: str, sk: str, *, expected_job_id: str | None = None) -> None:
        kwargs: dict[str, Any] = {"Key": {"PK": pk, "SK": sk}}
        if expected_job_id is not None:
            kwargs["ConditionExpression"] = "job_id = :expected_job_id"
            kwargs["ExpressionAttributeValues"] = {":expected_job_id": expected_job_id}
        try:
            self._table.delete_item(**kwargs)
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if expected_job_id is not None and code == "ConditionalCheckFailedException":
                raise ExternalServiceError(
                    "DynamoDB conditional delete failed: lock owner mismatch"
                ) from exc
            raise ExternalServiceError(f"DynamoDB delete_item failed: {exc}") from exc

    def query_prefix(
        self, pk: str, sk_prefix: str, *, consistent_read: bool = False
    ) -> list[dict[str, Any]]:
        try:
            from boto3.dynamodb.conditions import Key  # type: ignore[import-untyped]

            resp = self._table.query(
                KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix),
                ConsistentRead=consistent_read,
            )
            items: list[dict[str, Any]] = list(resp.get("Items", []))
            while "LastEvaluatedKey" in resp:
                resp = self._table.query(
                    KeyConditionExpression=Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix),
                    ConsistentRead=consistent_read,
                    ExclusiveStartKey=resp["LastEvaluatedKey"],
                )
                items.extend(resp.get("Items", []))
            return items
        except Exception as exc:
            raise ExternalServiceError(f"DynamoDB query_prefix failed: {exc}") from exc

    def increment_counter(self, pk: str, sk: str, ttl_seconds: int) -> int:
        expires_at = int(time.time()) + ttl_seconds
        try:
            resp = self._table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression="ADD #c :inc SET #ttl = if_not_exists(#ttl, :ttl)",
                ExpressionAttributeNames={"#c": "count", "#ttl": "ttl"},
                ExpressionAttributeValues={":inc": 1, ":ttl": expires_at},
                ReturnValues="UPDATED_NEW",
            )
            return int(resp["Attributes"]["count"])
        except Exception as exc:
            raise ExternalServiceError(f"DynamoDB increment_counter failed: {exc}") from exc


class InMemoryDynamoDBStore:
    """In-memory test adapter mirroring single-table DynamoDB semantics.

    Intended strictly for unit/integration tests and local development without AWS.
    """

    def __init__(self) -> None:
        self._items: dict[tuple[str, str], dict[str, Any]] = {}

    def _is_expired(self, item: dict[str, Any]) -> bool:
        ttl = item.get("ttl")
        return ttl is not None and int(ttl) <= int(time.time())

    def get_item(self, pk: str, sk: str, *, consistent_read: bool = False) -> dict[str, Any] | None:
        item = self._items.get((pk, sk))
        if item is None:
            return None
        if self._is_expired(item):
            del self._items[(pk, sk)]
            return None
        return dict(item)

    def put_item(self, item: dict[str, Any], *, if_not_exists: bool = False) -> bool:
        key = (str(item["PK"]), str(item["SK"]))
        if if_not_exists and key in self._items and not self._is_expired(self._items[key]):
            return False
        self._items[key] = dict(item)
        return True

    def delete_item(self, pk: str, sk: str, *, expected_job_id: str | None = None) -> None:
        if expected_job_id is not None:
            existing = self._items.get((pk, sk))
            if existing is None or self._is_expired(existing):
                raise ExternalServiceError(
                    "DynamoDB conditional delete failed: lock owner mismatch"
                )
            if existing.get("job_id") != expected_job_id:
                raise ExternalServiceError(
                    "DynamoDB conditional delete failed: lock owner mismatch"
                )
        self._items.pop((pk, sk), None)

    def query_prefix(
        self, pk: str, sk_prefix: str, *, consistent_read: bool = False
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for (item_pk, item_sk), item in sorted(self._items.items()):
            if item_pk == pk and item_sk.startswith(sk_prefix):
                if self._is_expired(item):
                    continue
                results.append(dict(item))
        return results

    def increment_counter(self, pk: str, sk: str, ttl_seconds: int) -> int:
        key = (pk, sk)
        existing = self._items.get(key)
        if existing is None or self._is_expired(existing):
            count = 1
            self._items[key] = {
                "PK": pk,
                "SK": sk,
                "count": count,
                "ttl": int(time.time()) + ttl_seconds,
            }
            return count
        existing["count"] = int(existing.get("count", 0)) + 1
        return int(existing["count"])


# Key builder helpers matching README §8.1
def repo_meta_key(repo_id: str) -> tuple[str, str]:
    return f"REPO#{repo_id}", "META"


def active_session_key(repo_id: str) -> tuple[str, str]:
    return f"REPO#{repo_id}", "ACTIVE_SESSION"


def session_key(repo_id: str, session_id: str) -> tuple[str, str]:
    return f"REPO#{repo_id}", f"SESSION#{session_id}"


def item_key(repo_id: str, item_type: str, number: int) -> tuple[str, str]:
    return f"REPO#{repo_id}", f"ITEM#{item_type}#{number}"


def delivery_key(delivery_id: str) -> tuple[str, str]:
    return f"DELIVERY#{delivery_id}", "DELIVERY"


def activity_key(session_id: str, event_id: str) -> tuple[str, str]:
    return f"SESSION#{session_id}", f"EVT#{event_id}"


def verdict_key(repo_id: str, item_type: str, number: int, verdict_id: str) -> tuple[str, str]:
    # Canonical partition key uses uppercase "PR" for pull requests to match ack_key/merge_job_key.
    canonical_type = "PR" if item_type.lower() == "pr" else item_type
    return f"ITEM#{repo_id}#{canonical_type}#{number}", f"VERDICT#{verdict_id}"


def verification_key(repo_id: str, pr_number: int, kind: str, head_sha: str) -> tuple[str, str]:
    return f"ITEM#{repo_id}#PR#{pr_number}", f"VERIFY#{kind}#{head_sha}"


def ack_key(repo_id: str, pr_number: int, user: str) -> tuple[str, str]:
    return f"ITEM#{repo_id}#PR#{pr_number}", f"ACK#{user}"


def merge_job_key(repo_id: str, pr_number: int, job_id: str) -> tuple[str, str]:
    return f"ITEM#{repo_id}#PR#{pr_number}", f"MERGEJOB#{job_id}"


def embedding_key(repo_id: str, issue_number: int) -> tuple[str, str]:
    return f"REPO#{repo_id}", f"EMB#ISSUE#{issue_number}"


def breaker_key(repo_id: str) -> tuple[str, str]:
    return f"REPO#{repo_id}", "BREAKER"


def active_incident_key(repo_id: str) -> tuple[str, str]:
    return f"REPO#{repo_id}", "INCIDENT#ACTIVE"


def incident_key(repo_id: str, incident_id: str) -> tuple[str, str]:
    return f"REPO#{repo_id}", f"INCIDENT#{incident_id}"


def verify_repo_installation_binding(
    store: DynamoDBStore,
    repo_id: str,
    installation_id: int,
) -> None:
    """Verify that `installation_id` matches the trusted `REPO#{repo_id} / META` record.

    Fails closed by raising AuthorizationError if the repo metadata is missing,
    lacks an installation_id, does not match, or cannot be verified.
    """
    from core.errors import AuthorizationError

    if not repo_id or not str(repo_id).strip():
        raise AuthorizationError("Missing repo_id for installation binding check")
    if isinstance(installation_id, bool) or not isinstance(installation_id, int):
        raise AuthorizationError("Invalid installation_id type for installation binding check")
    if installation_id <= 0:
        raise AuthorizationError("Invalid installation_id for installation binding check")

    pk, sk = repo_meta_key(str(repo_id))
    meta = store.get_item(pk, sk, consistent_read=True)
    if meta is None:
        raise AuthorizationError(
            f"Repository metadata not found for repo_id='{repo_id}' (fail closed)"
        )
    stored_raw = meta.get("installation_id")
    if isinstance(stored_raw, bool) or stored_raw is None or str(stored_raw).strip() == "":
        raise AuthorizationError(
            f"Repository metadata missing installation_id for repo_id='{repo_id}'"
        )
    try:
        stored_id = int(stored_raw)
    except (TypeError, ValueError) as exc:
        raise AuthorizationError(
            f"Malformed stored installation_id for repo_id='{repo_id}'"
        ) from exc
    if stored_id != installation_id:
        raise AuthorizationError(f"Installation ID mismatch for repo_id='{repo_id}' (fail closed)")


def persist_installation_binding(
    store: DynamoDBStore,
    *,
    repo_id: str,
    full_name: str,
    installation_id: int,
    default_branch: str = "main",
    event_ts: int = 0,
) -> bool:
    """Persist or update `REPO#{repo_id} / META` ignoring stale out-of-order events."""
    if not repo_id or not str(repo_id).strip():
        return False
    if isinstance(installation_id, bool) or installation_id <= 0:
        return False
    pk, sk = repo_meta_key(str(repo_id))
    existing = store.get_item(pk, sk, consistent_read=True)
    if existing and event_ts > 0:
        prev_ts = int(existing.get("installation_event_ts") or 0)
        if event_ts < prev_ts:
            return False
    store.put_item(
        {
            "PK": pk,
            "SK": sk,
            "repo_id": str(repo_id),
            "full_name": full_name,
            "installation_id": int(installation_id),
            "default_branch": default_branch or "main",
            "status": "active",
            "installation_event_ts": event_ts,
        }
    )
    return True


def revoke_installation_binding(
    store: DynamoDBStore,
    *,
    repo_id: str,
    installation_id: int,
) -> bool:
    """Delete `REPO#{repo_id} / META` only if owned by the given `installation_id`."""
    if not repo_id or isinstance(installation_id, bool) or installation_id <= 0:
        return False
    pk, sk = repo_meta_key(str(repo_id))
    existing = store.get_item(pk, sk, consistent_read=True)
    if existing is None:
        return False
    stored_raw = existing.get("installation_id")
    if isinstance(stored_raw, bool) or stored_raw is None:
        return False
    try:
        stored_id = int(stored_raw)
    except (TypeError, ValueError):
        return False
    if stored_id != int(installation_id):
        return False
    store.delete_item(pk, sk)
    return True
