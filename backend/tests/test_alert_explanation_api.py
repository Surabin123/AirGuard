"""API checks in a rollback-only PostgreSQL schema with synthetic test rows."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException, Request
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.deps import get_current_user
from app.api.v1 import alert_explanation as explanation_api
from app.core.database import get_db
from app.main import app
from app.models import AircraftAssessment, AircraftState, Alert, User


def test_replay_link_requires_matching_source_observation():
    state = SimpleNamespace(
        id=11,
        icao24="a1b2c3",
        received_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
        latitude=20.0,
        longitude=77.0,
        source="opensky_live",
        is_synthetic=False,
    )
    item = {
        "id": 11,
        "icao24": "a1b2c3",
        "received_at": state.received_at.isoformat(),
        "latitude": 20.0,
        "longitude": 77.0,
        "source": "opensky_live",
        "is_synthetic": False,
    }
    assert explanation_api._matches_replay_observation(state, item)
    assert not explanation_api._matches_replay_observation(
        state, {**item, "latitude": 35.0}
    )
    assert not explanation_api._matches_replay_observation(
        state, {**item, "is_synthetic": True}
    )


@pytest.mark.asyncio
async def test_explanation_api_auth_contract_and_read_only_behavior(
    isolated_postgres_schema,
):
    _, sessions = isolated_postgres_schema
    async with sessions() as db:
        user = User(
            email="explanation-test@local.invalid",
            hashed_password="unused",
            role="viewer",
        )
        state = AircraftState(
            icao24="a1b2c3",
            callsign="TEST",
            source="test_synthetic",
            is_synthetic=True,
            latitude=20.0,
            longitude=77.0,
            altitude_m=1000.0,
            velocity_ms=200.0,
            heading_deg=90.0,
            vertical_rate_ms=60.0,
            on_ground=False,
            received_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
            data_quality={
                "observed_fields": [
                    "altitude",
                    "velocity",
                    "vertical_rate",
                    "on_ground",
                ],
                "missing_fields": [],
            },
        )
        db.add_all([user, state])
        await db.flush()
        assessment = AircraftAssessment(
            aircraft_state_id=state.id,
            icao24=state.icao24,
            combined_risk_score=0.85,
            rule_assessment_coverage=0.6,
            status="REVIEW_REQUIRED",
            signals={"rule_flags": {"climb_rate": True}},
            detector_version="rules-v2",
            assessed_at=datetime.now(timezone.utc),
        )
        alert = Alert(
            icao24=state.icao24,
            aircraft_state_id=state.id,
            rule_flags=["rule_climb_rate"],
            ensemble_score=None,
            autoencoder_score=None,
            combined_risk_score=0.85,
            reason_text="Synthetic test vertical rate exceeds rule boundary",
            shap_explanation={
                "evidence": {
                    "rule_config": {"max_vertical_rate_ms": 50.0},
                    "rule_flags": {"climb_rate": {"abs_vertical_rate_ms": 60.0}},
                }
            },
            detected_at=datetime.now(timezone.utc),
            is_synthetic=True,
            acknowledged=False,
        )
        db.add_all([assessment, alert])
        await db.commit()
        alert_id = alert.id
        state_before = (
            state.latitude,
            state.longitude,
            state.vertical_rate_ms,
            dict(state.data_quality),
        )
        alert_before = (
            list(alert.rule_flags),
            alert.reason_text,
            alert.combined_risk_score,
        )

    async def override_db():
        async with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            unauthorized = await client.get(f"/api/v1/alerts/{alert_id}/explanation")
            assert unauthorized.status_code == 401

            app.dependency_overrides[get_current_user] = lambda: user
            response = await client.get(f"/api/v1/alerts/{alert_id}/explanation")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["alert_id"] == alert_id
            assert body["trigger_observation_id"] == state.id
            assert body["rules"][2]["measurements"][0]["observed_value"] == 60.0
            assert body["rules"][2]["measurements"][0]["threshold"] == 50.0
            assert body["timeline"][0]["reference"] == f"aircraft_states:{state.id}"
            assert (await client.get("/api/v1/alerts/0/explanation")).status_code == 404
            assert (
                await client.get("/api/v1/alerts/not-an-id/explanation")
            ).status_code == 422
            assert (
                await client.post(f"/api/v1/alerts/{alert_id}/explanation/cases/1")
            ).status_code == 403

        async with sessions() as db:
            saved_state = await db.get(AircraftState, state.id)
            saved_alert = await db.get(Alert, alert_id)
            assert (
                saved_state.latitude,
                saved_state.longitude,
                saved_state.vertical_rate_ms,
                saved_state.data_quality,
            ) == state_before
            assert (
                saved_alert.rule_flags,
                saved_alert.reason_text,
                saved_alert.combined_risk_score,
            ) == alert_before
            assert await db.scalar(select(func.count()).select_from(Alert)) == 1
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.asyncio
async def test_case_attachment_appends_snapshot_without_changing_alert(monkeypatch):
    """The positive case path uses a mocked existing real-alert result, not fabricated telemetry."""
    explanation = {"is_synthetic": False, "alert_id": 7, "timeline": []}
    monkeypatch.setattr(
        explanation_api, "_explanation", AsyncMock(return_value=explanation)
    )
    case = SimpleNamespace(
        id=3,
        status="OPEN",
        disposition=None,
        evidence_snapshot={"alert_ids": [7]},
        updated_at=None,
    )
    db = SimpleNamespace(
        get=AsyncMock(return_value=case), add=lambda row: None, commit=AsyncMock()
    )
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [],
            "client": ("test", 123),
        }
    )
    response = await explanation_api.attach_alert_explanation(
        7, 3, request, db=db, user=SimpleNamespace(id=1)
    )
    assert response["case_id"] == 3
    assert case.evidence_snapshot["alert_ids"] == [7]
    assert (
        case.evidence_snapshot["alert_explanations"]["7"]["explanation"] == explanation
    )
    db.commit.assert_awaited_once()
    with pytest.raises(HTTPException) as duplicate:
        await explanation_api.attach_alert_explanation(
            7, 3, request, db=db, user=SimpleNamespace(id=1)
        )
    assert duplicate.value.status_code == 409
