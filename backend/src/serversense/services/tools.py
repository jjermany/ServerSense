from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import case, desc, func, select
from sqlalchemy.orm import Session

from serversense.config import get_settings
from serversense.models import (
    Alert,
    DiskSample,
    DockerSample,
    Integration,
    MediaActivity,
    MediaInventoryChange,
    MediaInventorySnapshot,
    MediaSchedule,
    MetricSample,
    Setting,
)
from serversense.services.media_libraries import library_contents
from serversense.services.metrics import calculate_network_rates
from serversense.services.permissions import ActionRequest, ActionRisk, policy
from serversense.services.share_usage import download_cleanup_tool, share_usage
from serversense.services.snapshots import latest_inventory
from serversense.services.storage import (
    current_storage_forecasts,
    current_storage_reading,
    storage_scope,
    storage_window_summary,
)
from serversense.services.timezones import format_local_datetime, local_time, time_zone_details

ToolHandler = Callable[[Session, dict[str, Any]], dict[str, Any]]
STORAGE_HISTORY_TOOL_LIMIT = 500
UPGRADE_PAIR_WINDOW = timedelta(minutes=10)
UPGRADE_GRAB_LOOKBACK = timedelta(days=30)
MEDIA_EVIDENCE_LIMIT = 5000


def _elapsed_since(value: datetime | None) -> int | None:
    if value is None:
        return None
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value
    return max(0, int((datetime.now(UTC) - aware).total_seconds()))


def _signed_bytes_display(value: int) -> str:
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    amount = abs(float(value))
    index = 0
    while amount >= 1000 and index < len(units) - 1:
        amount /= 1000
        index += 1
    sign = "+" if value > 0 else "-" if value < 0 else ""
    return f"{sign}{amount:.1f} {units[index]}"


def _is_size_key(key: str) -> bool:
    words = key.split("_")
    return "bytes" in words and "second" not in words and "count" not in words


def model_view(value: Any) -> Any:
    """Prepare a tool result for a model: readable sizes, local times only.

    Small models misread raw byte counts by factors of 1,000, so every size becomes a
    display string such as "+8.7 GB". A UTC timestamp is dropped when a local display
    field accompanies it, which also keeps the prompt smaller.
    """
    if isinstance(value, list):
        return [model_view(item) for item in value]
    if not isinstance(value, dict):
        return value
    result: dict[str, Any] = {}
    for key, item in value.items():
        if f"{key}_local_display" in value or (
            key.endswith("_local") and f"{key}_display" in value
        ):
            continue
        displays = {f"{key}_display", str(key).replace("_bytes", "") + "_display"}
        if _is_size_key(str(key)) and any(name in value for name in displays):
            continue
        if _is_size_key(str(key)) and isinstance(item, (int, float)) and not isinstance(item, bool):
            signed = any(word in str(key) for word in ("net", "change", "delta", "per_day"))
            display = _signed_bytes_display(int(item))
            result[key] = display if signed or item < 0 else display.lstrip("+")
            continue
        result[key] = model_view(item)
    return result


def server_overview(db: Session, _: dict[str, Any]) -> dict[str, Any]:
    storage = current_storage_reading(db)
    metrics = list(db.scalars(select(MetricSample).order_by(desc(MetricSample.timestamp)).limit(2)))
    metric = metrics[0] if metrics else None
    network = calculate_network_rates(metrics[1] if len(metrics) > 1 else None, metric)
    state = db.get(Setting, "monitoring_state")
    platform_state = (
        {key: value for key, value in state.value.items() if key != "pools"} if state else {}
    )
    return {
        "array_status": state.value.get("array_status")
        if state
        else "started"
        if storage
        else "unknown",
        "platform_state": platform_state,
        "storage": {
            "total_bytes": storage.total_bytes,
            "used_bytes": storage.used_bytes,
            "free_bytes": storage.free_bytes,
            "sampled_at": storage.timestamp.isoformat(),
            "sampled_at_local_display": format_local_datetime(db, storage.timestamp),
            **storage_scope(storage),
        }
        if storage
        else None,
        "resources": {
            "cpu_percent": metric.cpu_percent,
            "memory_percent": metric.memory_percent,
            "load_1m": metric.load_1m,
            "uptime_seconds": metric.uptime_seconds,
            "network_rx_bytes_per_second": network["rx_bytes_per_second"],
            "network_tx_bytes_per_second": network["tx_bytes_per_second"],
            "network_sample_interval_seconds": network["sample_interval_seconds"],
        }
        if metric
        else None,
    }


def array_capacity(db: Session, _: dict[str, Any]) -> dict[str, Any]:
    return {"storage": server_overview(db, {})["storage"]}


def array_status(db: Session, _: dict[str, Any]) -> dict[str, Any]:
    overview = server_overview(db, {})
    return {
        "array_status": overview["array_status"],
        "platform_state": overview["platform_state"],
        "storage": overview["storage"],
    }


def system_resources(db: Session, _: dict[str, Any]) -> dict[str, Any]:
    return {"resources": server_overview(db, {})["resources"]}


def pools(db: Session, _: dict[str, Any]) -> dict[str, Any]:
    state = db.get(Setting, "monitoring_state")
    value = state.value.get("pools", []) if state else []
    return {
        "scope": "named_pools_separate_from_array_capacity",
        "included_in_array_capacity": False,
        "pools": value if isinstance(value, list) else [],
    }


def storage_history(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    days = min(max(int(args.get("days", 30)), 1), 3650)
    local_today = bool(args.get("today", False))
    cutoff = (
        local_time(db).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        if local_today
        else datetime.now(UTC) - timedelta(days=days)
    )
    sample_count, first, rows = storage_window_summary(
        db, since=cutoff, limit=STORAGE_HISTORY_TOOL_LIMIT
    )
    last = rows[-1] if rows else None
    used_bytes_change = last.used_bytes - first.used_bytes if first and last else None
    return {
        "days": days,
        "period": "configured_timezone_today" if local_today else "rolling_days",
        "window_start_utc": cutoff.isoformat(),
        "storage_scope": storage_scope(rows[-1]) if rows else None,
        "sample_count": sample_count,
        "returned_sample_count": len(rows),
        "samples_truncated": sample_count > len(rows),
        "first_sampled_at_local_display": format_local_datetime(db, first.timestamp)
        if first
        else None,
        "last_sampled_at_local_display": format_local_datetime(db, last.timestamp)
        if last
        else None,
        "first_used_bytes": first.used_bytes if first else None,
        "last_used_bytes": last.used_bytes if last else None,
        "used_bytes_change": used_bytes_change,
        "used_bytes_change_display": _signed_bytes_display(used_bytes_change)
        if used_bytes_change is not None
        else None,
        "change_note": (
            "used_bytes_change is the canonical measured change for this window. Report it once; "
            "do not recalculate it from rounded capacity values or media event sizes."
        ),
        "samples": [
            {
                "timestamp": x.timestamp.isoformat(),
                "timestamp_local_display": format_local_datetime(db, x.timestamp),
                "total_bytes": x.total_bytes,
                "used_bytes": x.used_bytes,
                "free_bytes": x.free_bytes,
            }
            for x in rows
        ],
    }


def storage_forecast(db: Session, _: dict[str, Any]) -> dict[str, Any]:
    forecasts = current_storage_forecasts(db)[1]
    latest = current_storage_reading(db)
    return {
        "current": {
            "total_bytes": latest.total_bytes,
            "used_bytes": latest.used_bytes,
            "free_bytes": latest.free_bytes,
            "sampled_at": latest.timestamp.isoformat(),
            "sampled_at_local_display": format_local_datetime(db, latest.timestamp),
            **storage_scope(latest),
        }
        if latest
        else None,
        "forecasts": [
            item.__dict__
            | {
                "exhaustion_date": item.exhaustion_date.isoformat()
                if item.exhaustion_date
                else None
            }
            for item in forecasts
        ],
    }


def disks(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    rows = latest_inventory(db, DiskSample)
    disk_id = args.get("disk_id")
    if disk_id:
        rows = [row for row in rows if row.disk_id == disk_id]
    return {
        "disks": [
            {
                "id": x.disk_id,
                "scope": "physical_device",
                "included_in_array_capacity": x.role == "data",
                "name": x.name,
                "role": x.role,
                "manufacturer": x.manufacturer,
                "model": x.model,
                "interface": x.interface,
                "total_bytes": x.total_bytes,
                "used_bytes": x.used_bytes,
                "temperature_c": x.temperature_c,
                "smart_status": x.smart_status,
                "smart_attributes": x.smart_attributes,
            }
            for x in rows
        ]
    }


def containers(db: Session, _: dict[str, Any]) -> dict[str, Any]:
    rows = latest_inventory(db, DockerSample)
    return {
        "state_change_note": (
            "state_changed_at records a status, health, restart-count change, or first observation. "
            "It does not identify the cause and must not be described as a restart by itself. "
            "restart_count is the current Docker-reported cumulative count, not a count for today."
        ),
        "containers": [
            {
                "name": x.name,
                "image": x.image,
                "status": x.status,
                "health": x.health,
                "state_changed_at": x.state_changed_at.isoformat() if x.state_changed_at else None,
                "state_changed_at_local_display": format_local_datetime(db, x.state_changed_at)
                if x.state_changed_at
                else None,
                "uptime_seconds": _elapsed_since(x.started_at),
                "cpu_percent": x.cpu_percent,
                "memory_bytes": x.memory_bytes,
                "restart_count": x.restart_count,
                "state_change_cause": "unknown_from_current_snapshot"
                if x.state_changed_at
                else None,
            }
            for x in rows
        ],
    }


def recent_alerts(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    limit = min(max(int(args.get("limit", 20)), 1), 100)
    query = select(Alert).where(Alert.dismissed_at.is_(None))
    local_today = bool(args.get("today", False))
    cutoff: datetime | None = None
    if local_today:
        cutoff = local_time(db).replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff = cutoff.astimezone(UTC)
        query = query.where(Alert.created_at >= cutoff)
    rows = list(db.scalars(query.order_by(desc(Alert.created_at)).limit(limit)))
    return {
        "period": "configured_timezone_today" if local_today else "recent",
        "window_start_utc": cutoff.isoformat() if cutoff else None,
        "alerts": [
            {
                "severity": x.severity,
                "title": x.title,
                "message": x.message,
                "active": x.active,
                "timestamp": x.created_at.isoformat(),
                "timestamp_local_display": format_local_datetime(db, x.created_at),
            }
            for x in rows
        ],
    }


@dataclass(frozen=True)
class _MediaEvidence:
    days: int
    cutoff: datetime
    rows: list[MediaActivity]
    truncated: bool


def _media_filters(args: dict[str, Any]) -> list[Any]:
    conditions: list[Any] = []
    if args.get("provider"):
        conditions.append(MediaActivity.provider == args["provider"])
    if args.get("instance"):
        conditions.append(MediaActivity.instance_name == args["instance"])
    return conditions


def _media_rows(db: Session, args: dict[str, Any]) -> _MediaEvidence:
    days = min(max(int(args.get("days", 30)), 1), 365)
    local_today = bool(args.get("today", False))
    cutoff = (
        local_time(db).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        if local_today
        else datetime.now(UTC) - timedelta(days=days)
    )
    # Load bounded precursor evidence before applying the requested reporting
    # period or event filter. Otherwise an import-only request hides the grab
    # and Upgrade deletion needed to classify that import.
    # The newest MEDIA_EVIDENCE_LIMIT rows are kept, so truncation drops the
    # oldest precursor evidence first and is always reported explicitly.
    query = select(MediaActivity).where(
        MediaActivity.occurred_at >= cutoff - UPGRADE_GRAB_LOOKBACK, *_media_filters(args)
    )
    rows = list(
        db.scalars(
            query.order_by(desc(MediaActivity.occurred_at), desc(MediaActivity.id)).limit(
                MEDIA_EVIDENCE_LIMIT + 1
            )
        )
    )
    return _MediaEvidence(
        days, cutoff, rows[:MEDIA_EVIDENCE_LIMIT], len(rows) > MEDIA_EVIDENCE_LIMIT
    )


def _media_identity(row: MediaActivity) -> tuple[Any, ...]:
    return (
        row.integration_id,
        row.media_type,
        row.parent_title,
        row.title,
        row.season_number,
        row.episode_number,
    )


def _same_media(left: MediaActivity, right: MediaActivity) -> bool:
    if left.integration_id != right.integration_id or left.media_type != right.media_type:
        return False
    if left.provider_media_id is not None and right.provider_media_id is not None:
        return left.provider_media_id == right.provider_media_id
    return _media_identity(left) == _media_identity(right)


def _same_quality(left: MediaActivity, right: MediaActivity) -> bool:
    return (
        left.quality is None
        or right.quality is None
        or left.quality.casefold() == right.quality.casefold()
    )


@dataclass(frozen=True)
class _UpgradeChain:
    deleted: MediaActivity
    grabbed: MediaActivity | None


def _upgrade_pairs(rows: list[MediaActivity]) -> dict[int, _UpgradeChain]:
    """Pair each provider Upgrade deletion with one replacement import.

    Evidence is evaluated chronologically and one-to-one within the same
    integration and media identity. A deletion may only pair with an import
    that follows it within the pairing window and before the next Upgrade
    deletion of the same item. An import corroborated by an earlier matching
    grab (grab -> Upgrade deletion -> import) is preferred; otherwise the
    nearest following import is used, so a later plain re-import cannot take
    the replacement's place.
    """
    # Same-instant events follow the provider's causal order: grab, deletion, import.
    rank = {"grabbed": 0, "file_deleted": 1, "imported": 2}
    ordered = sorted(
        rows,
        key=lambda row: (_aware_datetime(row.occurred_at), rank.get(row.event_type, 3), row.id),
    )
    position = {row.id: index for index, row in enumerate(ordered)}
    deletions = [row for row in ordered if row.event_type == "file_deleted" and row.is_upgrade]
    imports = [row for row in ordered if row.event_type == "imported"]
    grabs = [row for row in ordered if row.event_type == "grabbed"]
    pairs: dict[int, _UpgradeChain] = {}
    used_imports: set[int] = set()
    used_grabs: set[int] = set()

    def matching_grab(deleted: MediaActivity, imported: MediaActivity) -> MediaActivity | None:
        deleted_at = _aware_datetime(deleted.occurred_at)
        candidates = [
            grabbed
            for grabbed in grabs
            if grabbed.id not in used_grabs
            and position[grabbed.id] < position[deleted.id]
            and _same_media(imported, grabbed)
            and grabbed.download_id_hash is not None
            and grabbed.download_id_hash == imported.download_id_hash
            and _same_quality(imported, grabbed)
            and deleted_at - _aware_datetime(grabbed.occurred_at) <= UPGRADE_GRAB_LOOKBACK
        ]
        # Candidates are chronological, so the last one is the nearest grab.
        return candidates[-1] if candidates else None

    for index, deleted in enumerate(deletions):
        deleted_at = _aware_datetime(deleted.occurred_at)
        next_deletion = next(
            (later for later in deletions[index + 1 :] if _same_media(deleted, later)),
            None,
        )
        boundary = position[next_deletion.id] if next_deletion is not None else len(ordered)
        candidates = [
            imported
            for imported in imports
            if imported.id not in used_imports
            and position[deleted.id] < position[imported.id] < boundary
            and _same_media(imported, deleted)
            and timedelta(0)
            <= _aware_datetime(imported.occurred_at) - deleted_at
            <= UPGRADE_PAIR_WINDOW
        ]
        if not candidates:
            continue
        chosen = candidates[0]
        grabbed = None
        for imported in candidates:
            corroborating = matching_grab(deleted, imported)
            if corroborating is not None:
                chosen, grabbed = imported, corroborating
                break
        pairs[chosen.id] = _UpgradeChain(deleted=deleted, grabbed=grabbed)
        used_imports.add(chosen.id)
        if grabbed is not None:
            used_grabs.add(grabbed.id)
    return pairs


def _upgrade_evidence(chain: _UpgradeChain) -> tuple[str, list[str]]:
    if chain.grabbed is not None:
        return (
            "provider grab followed by deletion reason Upgrade and import",
            ["grabbed", "file_deleted", "imported"],
        )
    return (
        "provider deletion reason Upgrade followed by import",
        ["file_deleted", "imported"],
    )


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def media_activity_summary(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    evidence = _media_rows(db, args)
    days, cutoff, evidence_rows = evidence.days, evidence.cutoff, evidence.rows
    rows = [row for row in evidence_rows if _aware_datetime(row.occurred_at) >= cutoff]
    upgrade_pairs = _upgrade_pairs(evidence_rows)
    paired_deletions = {chain.deleted.id for chain in upgrade_pairs.values()}
    instances: dict[str, dict[str, Any]] = {}
    for row in rows:
        group = instances.setdefault(
            row.instance_name,
            {
                "provider": row.provider,
                "events": {},
                "known_import_bytes": 0,
                "confirmed_quality_upgrades": 0,
                "known_upgrade_net_bytes": 0,
                "upgrade_unknown_size_count": 0,
                "explicit_upgrade_deletions": 0,
                "upgrade_deletions_without_matching_import": 0,
            },
        )
        events: dict[str, int] = group["events"]
        events[row.event_type] = events.get(row.event_type, 0) + 1
        if row.event_type == "imported" and row.bytes is not None:
            group["known_import_bytes"] += row.bytes
        if row.event_type == "imported" and row.id in upgrade_pairs:
            group["confirmed_quality_upgrades"] += 1
            deleted = upgrade_pairs[row.id].deleted
            if row.bytes is not None and deleted.bytes is not None:
                group["known_upgrade_net_bytes"] += row.bytes - deleted.bytes
            else:
                group["upgrade_unknown_size_count"] += 1
        elif row.event_type == "file_deleted" and row.is_upgrade:
            group["explicit_upgrade_deletions"] += 1
            if row.id not in paired_deletions:
                group["upgrade_deletions_without_matching_import"] += 1
    if evidence.truncated:
        _apply_exact_media_totals(db, args, cutoff, instances, paired_deletions, rows)
    for group in instances.values():
        group["known_upgrade_net_display"] = _signed_bytes_display(group["known_upgrade_net_bytes"])
    confirmed = [row for row in rows if row.event_type == "imported" and row.id in upgrade_pairs]
    upgrade_titles = [
        {
            "provider": row.provider,
            "instance": row.instance_name,
            "media_type": row.media_type,
            "title": row.title,
            "series": row.parent_title,
            "season": row.season_number,
            "episode": row.episode_number,
        }
        for row in confirmed[:100]
    ]
    storage_count, storage_first, storage_newest = storage_window_summary(db, since=cutoff, limit=1)
    measured_change = (
        storage_newest[-1].used_bytes - storage_first.used_bytes
        if storage_count >= 2 and storage_first is not None and storage_newest
        else None
    )
    return {
        "days": days,
        "period": "configured_timezone_today" if args.get("today", False) else "rolling_days",
        "instances": instances,
        "confirmed_upgrade_titles": upgrade_titles,
        "upgrade_titles_truncated": len(confirmed) > len(upgrade_titles),
        "upgrade_evidence_truncated": evidence.truncated,
        "upgrade_evidence_truncation_note": (
            f"Only the newest {MEDIA_EVIDENCE_LIMIT} history records were paired. Event counts, "
            "known_import_bytes and explicit_upgrade_deletions cover the whole period; confirmed "
            "upgrade counts and net sizes are lower bounds."
        )
        if evidence.truncated
        else None,
        "measured_storage_change_bytes": measured_change,
        "quality_upgrade_definition": (
            "confirmed_quality_upgrades counts imports paired one-to-one with a provider deletion "
            "whose explicit reason is Upgrade. A matching grab corroborates the replacement. "
            "A grab, import, rename, quality difference, or ordinary deletion alone is not a "
            "quality upgrade. upgrade_deletions_without_matching_import is incomplete evidence, "
            "not a confirmed replacement."
        ),
        "evidence_note": (
            "known_import_bytes totals gross media import events; hardlinks, replacements, "
            "deletions, and incomplete size fields mean those totals do not prove net growth. "
            "known_upgrade_net_bytes sums imported minus deleted sizes for confirmed pairs with "
            "both sizes known; upgrade_unknown_size_count counts pairs excluded from this sum. "
            "These are per-instance logical size changes, not measured array usage; never sum "
            "overlapping instances or subtract them from array usage to invent a residual. "
            "measured_storage_change_bytes is a separate net combined-array measurement. "
            "The values may correlate, but telemetry does not prove media activity caused the "
            "measured storage change. "
            "Quality upgrades are confirmed by a provider deletion event whose reason is Upgrade, "
            "paired with a nearby import. A matching prior grab is included as corroborating "
            "evidence when available; a grab or import alone is not upgrade evidence. They are "
            "not video conversions."
        ),
    }


def _apply_exact_media_totals(
    db: Session,
    args: dict[str, Any],
    cutoff: datetime,
    instances: dict[str, dict[str, Any]],
    paired_deletions: set[int],
    rows: list[MediaActivity],
) -> None:
    """Replace event totals with exact aggregates when row evidence was bounded.

    Event counts, gross import bytes and explicit Upgrade deletions are
    independent of pairing, so they are computed in SQL over the whole
    reporting period. Paired upgrade values cover only the bounded evidence and
    are labeled through upgrade_evidence_truncated.
    """
    is_upgrade_deletion = (
        MediaActivity.event_type == "file_deleted"
    ) & MediaActivity.is_upgrade.is_(True)
    aggregates = db.execute(
        select(
            MediaActivity.instance_name,
            MediaActivity.provider,
            MediaActivity.event_type,
            func.count(MediaActivity.id),
            func.coalesce(func.sum(MediaActivity.bytes), 0),
            func.coalesce(func.sum(case((is_upgrade_deletion, 1), else_=0)), 0),
        )
        .where(MediaActivity.occurred_at >= cutoff, *_media_filters(args))
        .group_by(MediaActivity.instance_name, MediaActivity.provider, MediaActivity.event_type)
    ).all()
    for group in instances.values():
        group["events"] = {}
        group["known_import_bytes"] = 0
        group["explicit_upgrade_deletions"] = 0
    for aggregate in aggregates:
        # SQLAlchemy 2.1 types aggregate columns as object; normalize explicitly.
        instance_name = str(aggregate[0])
        provider = aggregate[1]
        event_type = str(aggregate[2])
        count = int(aggregate[3] or 0)
        total_bytes = int(aggregate[4] or 0)
        upgrade_deletions = int(aggregate[5] or 0)
        group = instances.setdefault(
            instance_name,
            {
                "provider": provider,
                "events": {},
                "known_import_bytes": 0,
                "confirmed_quality_upgrades": 0,
                "known_upgrade_net_bytes": 0,
                "upgrade_unknown_size_count": 0,
                "explicit_upgrade_deletions": 0,
                "upgrade_deletions_without_matching_import": 0,
            },
        )
        group["events"][event_type] = group["events"].get(event_type, 0) + count
        if event_type == "imported":
            group["known_import_bytes"] += total_bytes
        group["explicit_upgrade_deletions"] += upgrade_deletions
    paired_by_instance: dict[str, int] = {}
    for row in rows:
        if row.id in paired_deletions:
            paired_by_instance[row.instance_name] = paired_by_instance.get(row.instance_name, 0) + 1
    for name, group in instances.items():
        group["upgrade_deletions_without_matching_import"] = max(
            0, group["explicit_upgrade_deletions"] - paired_by_instance.get(name, 0)
        )


def media_activity_items(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    media_evidence = _media_rows(db, args)
    days, cutoff, rows = media_evidence.days, media_evidence.cutoff, media_evidence.rows
    limit = min(max(int(args.get("limit", 25)), 1), 100)
    upgrade_pairs = _upgrade_pairs(rows)
    paired_deletions = {chain.deleted.id for chain in upgrade_pairs.values()}
    requested_event = args.get("event_type") if not args.get("upgrades_only", False) else None
    activities: list[dict[str, Any]] = []
    for row in rows:
        if _aware_datetime(row.occurred_at) < cutoff:
            continue
        if requested_event and row.event_type != requested_event:
            continue
        chain = upgrade_pairs.get(row.id)
        deleted = chain.deleted if chain else None
        evidence, evidence_events = _upgrade_evidence(chain) if chain else (None, None)
        if args.get("upgrades_only", False):
            if deleted is not None:
                activities.append(
                    {
                        "timestamp": _aware_datetime(row.occurred_at).isoformat(),
                        "timestamp_local_display": format_local_datetime(db, row.occurred_at),
                        "provider": row.provider,
                        "instance": row.instance_name,
                        "event_type": "quality_upgraded",
                        "media_type": row.media_type,
                        "title": row.title,
                        "series": row.parent_title,
                        "season": row.season_number,
                        "episode": row.episode_number,
                        "previous_quality": deleted.quality,
                        "quality": row.quality,
                        "bytes": row.bytes,
                        "previous_bytes": deleted.bytes,
                        "replacement_bytes": row.bytes,
                        "net_bytes_change": row.bytes - deleted.bytes
                        if row.bytes is not None and deleted.bytes is not None
                        else None,
                        "evidence": evidence,
                        "evidence_events": evidence_events,
                    }
                )
            elif (
                row.event_type == "file_deleted"
                and row.is_upgrade
                and row.id not in paired_deletions
            ):
                activities.append(
                    {
                        "timestamp": _aware_datetime(row.occurred_at).isoformat(),
                        "timestamp_local_display": format_local_datetime(db, row.occurred_at),
                        "provider": row.provider,
                        "instance": row.instance_name,
                        "event_type": "quality_upgrade",
                        "media_type": row.media_type,
                        "title": row.title,
                        "series": row.parent_title,
                        "season": row.season_number,
                        "episode": row.episode_number,
                        "previous_quality": row.quality,
                        "quality": None,
                        "bytes": None,
                        "previous_bytes": row.bytes,
                        "replacement_bytes": None,
                        "net_bytes_change": None,
                        "evidence": (
                            "provider deletion reason Upgrade; no matching import was found "
                            "in the bounded evidence window"
                        ),
                        "evidence_events": ["file_deleted"],
                    }
                )
            continue
        if row.id in paired_deletions and requested_event != "file_deleted":
            continue
        activities.append(
            {
                "timestamp": _aware_datetime(row.occurred_at).isoformat(),
                "timestamp_local_display": format_local_datetime(db, row.occurred_at),
                "provider": row.provider,
                "instance": row.instance_name,
                "event_type": "quality_upgraded"
                if row.event_type == "imported" and deleted is not None
                else row.event_type,
                "classification": "confirmed_quality_upgrade"
                if row.event_type == "imported" and deleted is not None
                else "unclassified_import"
                if row.event_type == "imported"
                else row.event_type,
                "media_type": row.media_type,
                "title": row.title,
                "series": row.parent_title,
                "season": row.season_number,
                "episode": row.episode_number,
                "previous_quality": deleted.quality if deleted else None,
                "quality": row.quality,
                "bytes": row.bytes,
                "previous_bytes": deleted.bytes if deleted else None,
                "replacement_bytes": row.bytes
                if row.event_type == "imported" and deleted is not None
                else None,
                "net_bytes_change": row.bytes - deleted.bytes
                if row.bytes is not None and deleted is not None and deleted.bytes is not None
                else None,
                "explicit_upgrade": deleted is not None
                or (row.event_type == "file_deleted" and row.is_upgrade),
                "upgrade_evidence": evidence,
                "upgrade_evidence_events": evidence_events,
            }
        )
    selected_activities = activities[:limit]
    result: dict[str, Any] = {
        "days": days,
        "period": "configured_timezone_today" if args.get("today", False) else "rolling_days",
        "activities": selected_activities,
        "matched_count": len(activities),
        "returned_count": len(selected_activities),
        "truncated": len(activities) > len(selected_activities),
        "evidence_truncated": media_evidence.truncated,
    }
    if media_evidence.truncated:
        result["evidence_truncation_note"] = (
            f"Only the newest {MEDIA_EVIDENCE_LIMIT} history records in the evidence window were "
            "examined; matched_count is a lower bound and older events or pairings may be missing."
        )
    if args.get("upgrades_only", False):
        # Totals cover every matched upgrade, not only the returned sample, so a model
        # never has to add up sizes or count rows itself.
        integrations = db.scalars(
            select(Integration).where(
                Integration.enabled.is_(True),
                Integration.provider.in_(("sonarr", "radarr")),
                *([Integration.provider == args["provider"]] if args.get("provider") else []),
                *([Integration.name == args["instance"]] if args.get("instance") else []),
            )
        )
        totals: dict[str, dict[str, Any]] = {
            source.name: {
                "provider": source.provider,
                "confirmed_upgrades": 0,
                "known_net_bytes_change": 0,
                "unknown_size_count": 0,
                "upgrade_deletions_without_matching_import": 0,
            }
            for source in integrations
        }
        for item in activities:
            group = totals.setdefault(
                item["instance"],
                {
                    "provider": item["provider"],
                    "confirmed_upgrades": 0,
                    "known_net_bytes_change": 0,
                    "unknown_size_count": 0,
                    "upgrade_deletions_without_matching_import": 0,
                },
            )
            if item["event_type"] != "quality_upgraded":
                group["upgrade_deletions_without_matching_import"] += 1
            elif item["net_bytes_change"] is None:
                group["confirmed_upgrades"] += 1
                group["unknown_size_count"] += 1
            else:
                group["confirmed_upgrades"] += 1
                group["known_net_bytes_change"] += item["net_bytes_change"]
        with_upgrades = [group for group in totals.values() if group["confirmed_upgrades"]]
        providers = [group["provider"] for group in with_upgrades]
        combined = None
        if len(with_upgrades) > 1 and len(set(providers)) == len(providers):
            # Sonarr and Radarr never hold the same files, so one of each can be combined.
            combined = {
                key: sum(group[key] for group in with_upgrades)
                for key in (
                    "confirmed_upgrades",
                    "known_net_bytes_change",
                    "unknown_size_count",
                )
            }
        result = {
            "totals_by_instance": totals,
            "combined_total": combined,
            "totals_note": (
                "Totals cover every matched upgrade in the period, including any not listed "
                "in activities. Use them for counts and total size; never add activities. "
                "Sizes are net file-size changes from replacements, not storage or array "
                "usage changes. "
                + (
                    "Instances of the same provider may overlap, so never combine them."
                    if len(set(providers)) != len(providers)
                    else ""
                )
            ),
        } | result
        known_changes = [
            item["net_bytes_change"]
            for item in selected_activities
            if item["net_bytes_change"] is not None
        ]
        result.update(
            {
                "known_net_bytes_change": sum(known_changes),
                "net_change_known_count": len(known_changes),
                "net_change_unknown_count": len(selected_activities) - len(known_changes),
                "net_change_evidence_note": (
                    "Each known net change is replacement_bytes minus previous_bytes. This is "
                    "the logical media-file size difference, not a measured array-storage change. "
                    "Upgrades missing either provider-reported size are excluded from the known sum."
                ),
            }
        )
    return result


def upcoming_media(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    days = min(max(int(args.get("days", 1)), 1), 30)
    limit = min(max(int(args.get("limit", 50)), 1), 100)
    now = datetime.now(UTC)
    query = (
        select(MediaSchedule)
        .join(Integration, MediaSchedule.integration_id == Integration.id)
        .where(
            Integration.enabled.is_(True),
            MediaSchedule.monitored.is_(True),
            MediaSchedule.scheduled_at >= now,
            MediaSchedule.scheduled_at <= now + timedelta(days=days),
        )
    )
    if args.get("provider"):
        query = query.where(MediaSchedule.provider == args["provider"])
    if args.get("instance"):
        query = query.where(MediaSchedule.instance_name == args["instance"])
    if not args.get("include_acquired", False):
        query = query.where(MediaSchedule.has_file.is_(False))
    rows = list(db.scalars(query.order_by(MediaSchedule.scheduled_at).limit(limit)))
    timezone = time_zone_details(db)
    return {
        "display_timezone": timezone.name,
        "window_start_utc": now.isoformat(),
        "window_end_utc": (now + timedelta(days=days)).isoformat(),
        "items": [
            {
                "scheduled_at": _aware_datetime(row.scheduled_at).isoformat(),
                "scheduled_at_local": local_time(db, row.scheduled_at).isoformat(),
                "scheduled_at_local_display": format_local_datetime(db, row.scheduled_at),
                "provider": row.provider,
                "instance": row.instance_name,
                "media_type": row.media_type,
                "title": row.title,
                "series": row.parent_title,
                "season": row.season_number,
                "episode": row.episode_number,
                "calendar_event": row.release_type,
                "already_has_file": row.has_file,
            }
            for row in rows
        ],
        "terminology_note": (
            "These are monitored Sonarr/Radarr calendar entries in a rolling UTC window, not "
            "guaranteed scheduled downloads. Sonarr/Radarr may grab them when an eligible "
            "release becomes available; use grabbed history to confirm an actual download."
        ),
    }


def quality_upgrades(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    return media_activity_items(db, args | {"upgrades_only": True})


def media_inventory_changes(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    """Bound titles independently of SQL totals; never reconcile unlike storage scopes."""
    now = datetime.now(UTC)
    days = min(max(int(args.get("days", 7)), 1), 365)
    cutoff = (
        local_time(db).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        if args.get("today")
        else now - timedelta(days=days)
    )
    limit = min(max(int(args.get("limit", 50)), 1), 100)
    sources = select(Integration).where(
        Integration.enabled.is_(True), Integration.provider.in_(("sonarr", "radarr"))
    )
    if args.get("provider"):
        sources = sources.where(Integration.provider == args["provider"])
    if args.get("instance"):
        sources = sources.where(Integration.name == args["instance"])
    integrations = list(db.scalars(sources.order_by(Integration.id)))
    source_ids = [source.id for source in integrations]
    snapshots = {
        row.integration_id: row
        for row in db.execute(
            select(
                MediaInventorySnapshot.integration_id,
                MediaInventorySnapshot.baseline_at,
                MediaInventorySnapshot.captured_at,
            ).where(MediaInventorySnapshot.integration_id.in_(source_ids))
        )
    }
    conditions = (
        MediaInventoryChange.integration_id.in_(source_ids),
        MediaInventoryChange.observed_at >= cutoff,
        MediaInventoryChange.observed_at <= now,
    )
    totals: dict[int, dict[str, Any]] = {}
    for source_id, kind, count, known_count, net in db.execute(
        select(
            MediaInventoryChange.integration_id,
            MediaInventoryChange.change_type,
            func.count(),
            func.count(MediaInventoryChange.net_bytes),
            func.sum(MediaInventoryChange.net_bytes),
        )
        .where(*conditions, MediaInventoryChange.previous_at >= cutoff)
        .group_by(MediaInventoryChange.integration_id, MediaInventoryChange.change_type)
    ):
        totals.setdefault(source_id, {})[kind] = {
            "count": count,
            "unknown_size_count": count - known_count,
            "known_logical_net_bytes": net or 0,
            "known_logical_net_display": _signed_bytes_display(net or 0),
        }
    boundary_counts: dict[int, int] = {
        source_id: count
        for source_id, count in db.execute(
            select(MediaInventoryChange.integration_id, func.count())
            .where(*conditions, MediaInventoryChange.previous_at < cutoff)
            .group_by(MediaInventoryChange.integration_id)
        )
    }
    rows = list(
        db.scalars(
            select(MediaInventoryChange)
            .where(*conditions)
            .order_by(MediaInventoryChange.observed_at.desc(), MediaInventoryChange.id.desc())
            .limit(limit + 1)
        )
    )
    names = {source.id: source.name for source in integrations}
    # Correlate only these bounded identities, retaining precursor events before the window.
    media_ids = {
        media_id
        for row in rows[:limit]
        for item in (row.before, row.after)
        if item
        for media_id in item["media_ids"]
    }
    earliest = min((_aware_datetime(row.previous_at) for row in rows[:limit]), default=cutoff)
    history = (
        list(
            db.scalars(
                select(MediaActivity)
                .where(
                    MediaActivity.integration_id.in_(source_ids),
                    MediaActivity.provider_media_id.in_(media_ids),
                    MediaActivity.occurred_at >= earliest - UPGRADE_GRAB_LOOKBACK,
                    MediaActivity.occurred_at <= now,
                )
                .order_by(MediaActivity.occurred_at.desc(), MediaActivity.id.desc())
                .limit(5001)
            )
        )
        if media_ids
        else []
    )
    history_truncated = len(history) > 5000
    pairs = _upgrade_pairs(history) if not history_truncated else {}
    imports_by_id = {item.id: item for item in history}
    history_by_media: dict[tuple[int, int | None], list[MediaActivity]] = {}
    for activity in history:
        history_by_media.setdefault(
            (activity.integration_id, activity.provider_media_id), []
        ).append(activity)
    evidence_by_media: dict[tuple[int, int | None], list[tuple[MediaActivity, _UpgradeChain]]] = {}
    for import_id, chain in pairs.items():
        imported = imports_by_id[import_id]
        evidence_by_media.setdefault(
            (imported.integration_id, imported.provider_media_id), []
        ).append((imported, chain))
    items = []
    for row in rows[:limit]:
        evidence = []
        deletion_evidence = []
        if row.before and not history_truncated:
            for media_id in row.before["media_ids"]:
                if any(
                    activity.event_type == "file_deleted"
                    and _aware_datetime(row.previous_at)
                    < _aware_datetime(activity.occurred_at)
                    <= _aware_datetime(row.observed_at)
                    and (activity.bytes is None or activity.bytes == row.before["bytes"])
                    for activity in history_by_media.get((row.integration_id, media_id), [])
                ):
                    deletion_evidence.append(media_id)
        if row.before and row.after and row.change_type == "replaced":
            for media_id in row.after["media_ids"]:
                matches = [
                    chain
                    for imported, chain in evidence_by_media.get((row.integration_id, media_id), [])
                    if _aware_datetime(row.previous_at)
                    < _aware_datetime(imported.occurred_at)
                    <= _aware_datetime(row.observed_at)
                    and (
                        row.before["quality"] is None
                        or chain.deleted.quality == row.before["quality"]
                    )
                    and (row.after["quality"] is None or imported.quality == row.after["quality"])
                    and (chain.deleted.bytes is None or chain.deleted.bytes == row.before["bytes"])
                    and (imported.bytes is None or imported.bytes == row.after["bytes"])
                ]
                if len(matches) == 1:
                    evidence.append(media_id)
        items.append(
            {
                "instance": names[row.integration_id],
                "change_type": row.change_type,
                "previous_at": _aware_datetime(row.previous_at).isoformat(),
                "previous_at_local_display": format_local_datetime(db, row.previous_at),
                "observed_at": _aware_datetime(row.observed_at).isoformat(),
                "observed_at_local_display": format_local_datetime(db, row.observed_at),
                "crosses_requested_window": _aware_datetime(row.previous_at) < cutoff,
                "before": row.before,
                "after": row.after,
                "logical_net_bytes": row.net_bytes,
                "logical_net_display": _signed_bytes_display(row.net_bytes)
                if row.net_bytes is not None
                else None,
                "provider_reported_deletion": bool(deletion_evidence)
                and len(deletion_evidence) == len(row.before["media_ids"])
                if row.before
                else False,
                "confirmed_upgrade_history": bool(evidence)
                and len(evidence) == len(row.after["media_ids"])
                if row.after
                else False,
            }
        )
    return {
        "window_start_local_display": format_local_datetime(db, cutoff),
        "window_end_local_display": format_local_datetime(db, now),
        "retention_days": get_settings().retention_days,
        "requested_window_exceeds_retention": cutoff
        < now - timedelta(days=get_settings().retention_days),
        "instances": [
            {
                "instance": source.name,
                "provider": source.provider,
                "status": source.config.get("inventory_status", "pending"),
                "baseline_at_local_display": format_local_datetime(
                    db, snapshots[source.id].baseline_at
                )
                if source.id in snapshots
                else None,
                "captured_at_local_display": format_local_datetime(
                    db, snapshots[source.id].captured_at
                )
                if source.id in snapshots
                else None,
                "file_count": source.config.get("inventory_file_count"),
                "baseline_covers_requested_start": _aware_datetime(snapshots[source.id].baseline_at)
                <= cutoff
                if source.id in snapshots
                else False,
                "known_logical_net_bytes": sum(
                    group["known_logical_net_bytes"] for group in totals.get(source.id, {}).values()
                ),
                "known_logical_net_display": _signed_bytes_display(
                    sum(
                        group["known_logical_net_bytes"]
                        for group in totals.get(source.id, {}).values()
                    )
                ),
                "unknown_size_count": sum(
                    group["unknown_size_count"] for group in totals.get(source.id, {}).values()
                ),
                "changes": totals.get(source.id, {}),
                "boundary_crossing_changes_excluded_from_totals": boundary_counts.get(source.id, 0),
            }
            for source in integrations
        ],
        "items": items,
        "items_truncated": len(rows) > limit,
        "history_evidence_truncated": history_truncated,
        "evidence_note": (
            "Snapshots show provider inventory differences between observation times, not exact event times. "
            "The first complete inventory is a baseline, not an addition. Totals exclude intervals crossing "
            "the requested start and changes with unknown sizes from byte sums. Removed means absent from "
            "the provider inventory, not proven disk deletion. Replaced does not prove a quality upgrade; "
            "confirmed_upgrade_history requires matching provider Upgrade deletion/import evidence. "
            "Logical file-size changes are not measured array usage. Storage scope and hardlinks are "
            "unknown; libraries may overlap, so do not sum instances or subtract these totals from array "
            "growth to invent an unexplained residual. Changes between polls may be missed, and history "
            "older than retention is unavailable. file_changed is a provider-reported size change, "
            "which may be a metadata correction."
        ),
    }


def _display_bytes(value: object) -> str | None:
    return _signed_bytes_display(int(value)).lstrip("+") if isinstance(value, int) else None


def media_library_contents(db: Session, args: dict[str, Any]) -> dict[str, Any]:
    result = library_contents(db, args)
    current = result.get("current_bytes")
    net = result.get("known_logical_net_bytes")
    result["current_display"] = _display_bytes(current)
    result["known_logical_net_display"] = (
        _signed_bytes_display(int(net)) if isinstance(net, int) else None
    )
    for library in result.get("libraries", []):
        library["current_display"] = _display_bytes(library.get("current_bytes"))
        for category in library.get("categories", {}).values():
            if isinstance(category, dict):
                category["display"] = _display_bytes(category.get("bytes"))
    for category in result.get("categories", {}).values():
        if isinstance(category, dict):
            category["display"] = _display_bytes(category.get("bytes"))
    for title in result.get("titles", []):
        title["display"] = _display_bytes(title.get("bytes"))
        for category in title.get("categories", {}).values():
            if isinstance(category, dict):
                category["display"] = _display_bytes(category.get("bytes"))
        for folder in title.get("folders", []):
            if isinstance(folder, dict):
                folder["display"] = _display_bytes(folder.get("bytes"))
    for group in result.get("changes", {}).values():
        group["net_display"] = _signed_bytes_display(int(group.get("net_bytes") or 0))
    for item in result.get("items", []):
        change = item.get("logical_net_bytes")
        item["logical_net_display"] = (
            _signed_bytes_display(int(change)) if isinstance(change, int) else None
        )
    return result


TOOLS: dict[str, tuple[str, dict[str, Any], ToolHandler]] = {
    "get_download_cleanup": (
        "Get completed downloads that can be removed safely, with reclaimable size, seed time, ratio and library checks, leftovers no connected app knows that the user may choose to remove, and those needing review with reasons. Use for what to delete or free up; name looks up one download.",
        {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "name": {"type": "string", "maxLength": 120},
            },
            "additionalProperties": False,
        },
        download_cleanup_tool,
    ),
    "get_share_usage": (
        "Get measured disk usage per share and top-level folder, hardlink sharing between shares, files held without a hardlink, possible duplicate copies and the largest files. Use to explain what occupies storage space or why usage exceeds the media libraries.",
        {
            "type": "object",
            "properties": {
                "share": {"type": "string", "maxLength": 120},
                "limit": {"type": "integer", "minimum": 1, "maximum": 21},
            },
            "additionalProperties": False,
        },
        share_usage,
    ),
    "get_media_library_contents": (
        "Get movie, TV and music library folder sizes, title folders, subfolders, file categories, and size changes. Use for questions about files inside media libraries. Library sizes are not array usage.",
        {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 365},
                "today": {"type": "boolean"},
                "library": {"type": "string", "maxLength": 80},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
        media_library_contents,
    ),
    "get_media_inventory_changes": (
        "Get Sonarr/Radarr snapshot additions, removals, replacements, old/new sizes and per-instance totals. Use for storage-change evidence; logical sizes are not array usage or proven deletion causes.",
        {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 365},
                "today": {"type": "boolean"},
                "provider": {"type": "string", "enum": ["sonarr", "radarr"]},
                "instance": {"type": "string", "maxLength": 160},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
        media_inventory_changes,
    ),
    "get_server_overview": (
        "Get current combined Unraid array capacity (data disks only, excluding named pools), array status, and resource summary.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        server_overview,
    ),
    "get_array_status": (
        "Get current array status and combined data-disk capacity, excluding named pools.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        array_status,
    ),
    "get_array_capacity": (
        "Get combined Unraid array data-disk capacity. Never substitute a physical disk or named pool value.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        array_capacity,
    ),
    "get_storage_history": (
        "Get measured combined-array history and its canonical used_bytes_change. Report used_bytes_change_display once instead of recalculating from rounded values.",
        {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 3650},
                "today": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        storage_history,
    ),
    "get_storage_growth_rate": (
        "Get deterministic combined-array 7/30/90-day storage rates, excluding named pools.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        storage_forecast,
    ),
    "get_storage_forecast": (
        "Get deterministic combined-array storage exhaustion forecasts, excluding named pools.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        storage_forecast,
    ),
    "get_pool_status": (
        "Get named Unraid pool capacity, devices, and status separately from combined array capacity.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        pools,
    ),
    "get_disk_list": (
        "List individual physical disks and health. Per-device capacity is not combined array capacity.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        disks,
    ),
    "get_disk_details": (
        "Get one disk's details.",
        {
            "type": "object",
            "properties": {"disk_id": {"type": "string", "maxLength": 120}},
            "required": ["disk_id"],
            "additionalProperties": False,
        },
        disks,
    ),
    "get_disk_smart_health": (
        "Get SMART health for disks.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        disks,
    ),
    "get_disk_temperature_history": (
        "Get available disk temperatures.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        disks,
    ),
    "get_container_status": (
        "Get current Docker states. state_changed_at alone does not prove a restart; restart_count is cumulative, not today-only.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        containers,
    ),
    "get_recent_alerts": (
        "Get recent ServerSense alerts.",
        {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "today": {"type": "boolean"},
            },
            "additionalProperties": False,
        },
        recent_alerts,
    ),
    "get_system_resources": (
        "Get current CPU, memory, load, and measured network transfer rates.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        system_resources,
    ),
    "get_media_activity_summary": (
        "Summarize Sonarr/Radarr activity by instance. confirmed_quality_upgrades are paired Upgrade deletions/imports; unmatched upgrade deletions are incomplete evidence. Heed the definition and evidence notes.",
        {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 365},
                "today": {"type": "boolean"},
                "provider": {"type": "string", "enum": ["sonarr", "radarr"]},
                "instance": {"type": "string", "maxLength": 160},
            },
            "additionalProperties": False,
        },
        media_activity_summary,
    ),
    "get_media_activity_items": (
        "List bounded Sonarr/Radarr activity. Correlation runs before event filtering. confirmed_quality_upgrade requires an Upgrade deletion plus import and may include a matched grab. unclassified_import means unknown, not regular or new. Renames are not evidence. Set upgrades_only=true for confirmed upgrades.",
        {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 365},
                "today": {"type": "boolean"},
                "provider": {"type": "string", "enum": ["sonarr", "radarr"]},
                "instance": {"type": "string", "maxLength": 160},
                "event_type": {
                    "type": "string",
                    "enum": [
                        "grabbed",
                        "imported",
                        "download_failed",
                        "file_deleted",
                        "file_renamed",
                    ],
                },
                "upgrades_only": {"type": "boolean"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
        media_activity_items,
    ),
    "get_upcoming_media": (
        "Get monitored upcoming Sonarr/Radarr calendar entries. Use for questions about what is coming today or may download soon, but describe them as upcoming/eligible rather than guaranteed scheduled downloads.",
        {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 30},
                "provider": {"type": "string", "enum": ["sonarr", "radarr"]},
                "instance": {"type": "string", "maxLength": 160},
                "include_acquired": {"type": "boolean"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
        upcoming_media,
    ),
    "get_quality_upgrades": (
        "List provider-confirmed Sonarr/Radarr replacements from Upgrade deletion/import evidence, plus a matched grab when available. Includes provider-reported old/new sizes and logical net change. Never estimate missing sizes or call this measured array growth.",
        {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 365},
                "today": {"type": "boolean"},
                "provider": {"type": "string", "enum": ["sonarr", "radarr"]},
                "instance": {"type": "string", "maxLength": 160},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
        quality_upgrades,
    ),
}


def tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {"name": name, "description": value[0], "parameters": value[1]},
        }
        for name, value in TOOLS.items()
    ]


def _validate_arguments(name: str, arguments: dict[str, Any]) -> None:
    schema = TOOLS[name][1]
    properties = schema.get("properties", {})
    unknown = set(arguments) - set(properties)
    if unknown:
        raise ValueError(f"Unexpected argument for {name}: {sorted(unknown)[0]}")
    for required in schema.get("required", []):
        if required not in arguments:
            raise ValueError(f"Missing required argument for {name}: {required}")
    for key, value in arguments.items():
        rule = properties[key]
        if rule.get("type") == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"Argument must be an integer: {key}")
            if value < rule.get("minimum", value) or value > rule.get("maximum", value):
                raise ValueError(f"Argument is outside the permitted range: {key}")
        if rule.get("type") == "string":
            if not isinstance(value, str):
                raise ValueError(f"Argument must be a string: {key}")
            if len(value) > rule.get("maxLength", len(value)):
                raise ValueError(f"Argument is too long: {key}")
            if "enum" in rule and value not in rule["enum"]:
                raise ValueError(f"Argument is not an allowed value: {key}")
        if rule.get("type") == "boolean" and not isinstance(value, bool):
            raise ValueError(f"Argument must be a boolean: {key}")


def execute_tool(db: Session, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name not in TOOLS:
        raise ValueError(f"Tool is not permitted: {name}")
    _validate_arguments(name, arguments)
    policy.authorize(ActionRequest(principal="sense", action=name, risk=ActionRisk.READ_ONLY))
    return TOOLS[name][2](db, arguments)
