from sqlalchemy import text

from serversense.db import engine


def test_sqlite_uses_wal_with_a_bounded_busy_timeout() -> None:
    assert engine.hide_parameters is True
    with engine.connect() as connection:
        assert connection.scalar(text("PRAGMA journal_mode")) == "wal"
        busy_timeout = connection.scalar(text("PRAGMA busy_timeout"))

    assert isinstance(busy_timeout, int)
    assert busy_timeout == 15_000


def test_application_engine_enforces_declared_foreign_key_actions() -> None:
    from datetime import UTC, datetime

    from serversense.db import SessionLocal
    from serversense.models import Integration, MediaActivity

    with engine.connect() as connection:
        assert connection.scalar(text("PRAGMA foreign_keys")) == 1

    with SessionLocal() as db:
        integration = Integration(provider="radarr", name="FK cascade", enabled=True, config={})
        db.add(integration)
        db.flush()
        db.add(
            MediaActivity(
                integration_id=integration.id,
                external_id="fk-cascade",
                occurred_at=datetime.now(UTC),
                provider="radarr",
                instance_name="FK cascade",
                event_type="imported",
                media_type="movie",
                title="Cascade",
                is_upgrade=False,
            )
        )
        db.commit()
        integration_id = integration.id
        db.execute(text("DELETE FROM integrations WHERE id = :id"), {"id": integration_id})
        db.commit()
        remaining = db.scalar(
            text("SELECT COUNT(*) FROM media_activities WHERE integration_id = :id"),
            {"id": integration_id},
        )
        assert remaining == 0
