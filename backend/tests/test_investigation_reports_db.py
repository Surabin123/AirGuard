"""Aircraft and alert reports from synthetic persisted fixtures in an isolated schema."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.deps import require_viewer
from app.core.database import get_db
from app.main import app
from app.models import AircraftAssessment, AircraftState, Alert


@pytest.mark.asyncio
async def test_aircraft_and_alert_reports_export_persisted_evidence_without_mutation(
    isolated_postgres_schema,
):
    _, sessions = isolated_postgres_schema
    async with sessions() as db:
        start = datetime(2026, 9, 1, tzinfo=timezone.utc)
        states = [
            AircraftState(
                icao24="a1b2c3",
                callsign="SYNTEST",
                source="synthetic_test",
                is_synthetic=True,
                latitude=20 + i * 0.001,
                longitude=77 + i * 0.001,
                altitude_m=9000,
                velocity_ms=200,
                vertical_rate_ms=60 if i == 2 else 0,
                heading_deg=45,
                on_ground=False,
                received_at=start + timedelta(seconds=i * 10),
                data_quality={
                    "observed_fields": [
                        "altitude",
                        "velocity",
                        "vertical_rate",
                        "on_ground",
                    ],
                    "missing_fields": ["heading"],
                },
            )
            for i in range(3)
        ]
        db.add_all(states)
        await db.flush()
        db.add(
            AircraftAssessment(
                aircraft_state_id=states[2].id,
                icao24="a1b2c3",
                combined_risk_score=0.85,
                rule_assessment_coverage=0.5,
                status="REVIEW_REQUIRED",
                signals={"rule_flags": {"climb_rate": True}},
                detector_version="rules-v3",
                assessed_at=start + timedelta(seconds=20),
            )
        )
        alert = Alert(
            icao24="a1b2c3",
            aircraft_state_id=states[2].id,
            rule_flags=["rule_climb_rate"],
            combined_risk_score=0.85,
            reason_text="Synthetic vertical rate boundary",
            ensemble_score=None,
            autoencoder_score=None,
            shap_explanation={
                "evidence": {
                    "rule_config": {"max_vertical_rate_ms": 50},
                    "rule_flags": {"climb_rate": {"abs_vertical_rate_ms": 60}},
                }
            },
            detected_at=start + timedelta(seconds=21),
            is_synthetic=True,
            acknowledged=False,
        )
        db.add(alert)
        await db.commit()
        state_ids = [state.id for state in states]
        alert_id = alert.id

    async def database_override():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = database_override
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (
                await client.get("/api/v1/investigation-reports/aircraft/a1b2c3")
            ).status_code == 401
            app.dependency_overrides[require_viewer] = lambda: SimpleNamespace(id=None)
            aircraft = await client.get("/api/v1/investigation-reports/aircraft/a1b2c3")
            assert aircraft.status_code == 200, aircraft.text
            body = aircraft.json()
            assert body["observation_range"]["count"] == 3
            assert body["triggered_rules"] == ["rule_climb_rate"]
            assert (
                body["evidence_timeline"][2]["measurements"]["vertical_rate_ms"] == 60
            )
            assert "heading" in body["missing_evidence"][0]
            alert_response = await client.get(
                f"/api/v1/investigation-reports/alerts/{alert_id}"
            )
            assert alert_response.status_code == 200, alert_response.text
            alert_body = alert_response.json()
            assert (
                alert_body["triggered_rules"][0]["measurements"][0]["threshold"] == 50
            )
            assert alert_body["alert"]["is_synthetic"] is True
            assert (
                await client.get("/api/v1/investigation-reports/aircraft/ffffff")
            ).status_code == 404
            assert (
                await client.get("/api/v1/investigation-reports/alerts/999999")
            ).status_code == 404
    finally:
        app.dependency_overrides.clear()
    async with sessions() as db:
        assert [
            row.id
            for row in (
                await db.execute(select(AircraftState).order_by(AircraftState.id))
            ).scalars()
        ] == state_ids
        assert await db.scalar(select(func.count()).select_from(Alert)) == 1
