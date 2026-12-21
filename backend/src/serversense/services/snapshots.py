from datetime import UTC, datetime
from typing import cast

from sqlalchemy import select
from sqlalchemy.orm import Session

from serversense.models import DiskSample, DockerSample, Setting

DOCKER_INVENTORY_KEY = "docker_inventory"


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def _docker_inventory_timestamp(db: Session) -> datetime | None:
    row = db.get(Setting, DOCKER_INVENTORY_KEY)
    raw = row.value.get("timestamp") if row and isinstance(row.value, dict) else None
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return _aware(parsed)


def latest_inventory[InventorySample: (DiskSample, DockerSample)](
    db: Session, model: type[InventorySample]
) -> list[InventorySample]:
    """Load only the newest collected inventory, independent of retained history."""
    if model is DockerSample:
        collected_at = _docker_inventory_timestamp(db)
        if collected_at is not None:
            rows = list(
                db.scalars(select(DockerSample).where(DockerSample.timestamp == collected_at))
            )
            if rows:
                return cast(list[InventorySample], rows)
            # SQLite may persist naive timestamps; match on the stored sample clock.
            newest = db.scalar(
                select(DockerSample.timestamp).order_by(DockerSample.timestamp.desc()).limit(1)
            )
            if newest is not None and _aware(newest) == collected_at:
                return cast(
                    list[InventorySample],
                    list(db.scalars(select(DockerSample).where(DockerSample.timestamp == newest))),
                )
            return []
    timestamp = db.scalar(select(model.timestamp).order_by(model.timestamp.desc()).limit(1))
    if timestamp is None:
        return []
    return list(db.scalars(select(model).where(model.timestamp == timestamp)))
