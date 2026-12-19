"""Incident operating-level manager (README §16.1)."""

from __future__ import annotations

from core.ddb import DynamoDBStore, active_incident_key, incident_key
from core.ids import new_ulid
from core.models import IncidentRecord, utc_now


def set_incident_level(
    store: DynamoDBStore,
    *,
    repo_id: str,
    level: int,
    trigger: str,
    backlog_size: int = 0,
) -> IncidentRecord:
    """Persist an incident record and update INCIDENT#ACTIVE atomically."""
    if level < 0 or level > 3:
        raise ValueError("Incident level must be between 0 and 3")
    incident_id = new_ulid()
    record = IncidentRecord(
        incident_id=incident_id,
        repo_id=repo_id,
        trigger=trigger,
        level=level,
        backlog_size=backlog_size,
    )
    i_pk, i_sk = incident_key(repo_id, incident_id)
    store.put_item({"PK": i_pk, "SK": i_sk, **record.model_dump(mode="json")})

    a_pk, a_sk = active_incident_key(repo_id)
    store.put_item(
        {
            "PK": a_pk,
            "SK": a_sk,
            "level": level,
            "incident_id": incident_id,
            "since": utc_now().isoformat(),
        }
    )
    return record
