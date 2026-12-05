"""HTTP checks on synthetic rows in a rollback-only PostgreSQL schema."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.deps import require_analyst, require_viewer
from app.api.v1 import telemetry_integrity as integrity_api
from app.core.database import get_db
from app.evidence_replay import ExperimentConfig, run_experiment
from app.main import app
from app.models import AircraftAssessment, AircraftState, Alert, EvidenceReplayRun


@pytest.mark.asyncio
async def test_integrity_and_labeled_evaluation_http_is_read_only(
    isolated_postgres_schema,
):
    _, sessions = isolated_postgres_schema
    now = datetime.now(timezone.utc)
    async with sessions() as db:
        states = [
            AircraftState(
                icao24=icao,
                callsign="SYNTEST",
                latitude=20 + i * 0.001,
                longitude=77,
                altitude_m=9000,
                velocity_ms=200,
                heading_deg=45,
                vertical_rate_ms=0,
                on_ground=False,
                received_at=now + timedelta(seconds=i),
                source="synthetic_test",
                is_synthetic=True,
                data_quality={
                    "observed_fields": ["altitude", "velocity"],
                    "missing_fields": [],
                },
            )
            for i, icao in enumerate(("a1b2c3", "d4e5f6"))
        ]
        db.add_all(states)
        await db.flush()
        for state in states:
            db.add(
                AircraftAssessment(
                    aircraft_state_id=state.id,
                    icao24=state.icao24,
                    combined_risk_score=0.8,
                    rule_assessment_coverage=0.5,
                    status="REVIEW_REQUIRED",
                    signals={"rule_flags": {"trajectory_turn": True}},
                    detector_version="synthetic_test",
                    assessed_at=now,
                )
            )
        start = datetime(2026, 9, 1, tzinfo=timezone.utc)
        rows = [
            {
                "id": i + 1,
                "icao24": "abcdef",
                "source": "synthetic_test",
                "is_synthetic": True,
                "received_at": (start + timedelta(seconds=10 * i)).isoformat(),
                "latitude": 20 + 0.001 * i,
                "longitude": 77 + 0.001 * i,
                "altitude_m": 9000,
                "velocity_ms": 200,
                "vertical_rate_ms": 0,
                "on_ground": False,
                "data_quality": {
                    "observed_fields": [
                        "altitude",
                        "velocity",
                        "vertical_rate",
                        "on_ground",
                    ],
                    "missing_fields": [],
                },
            }
            for i in range(6)
        ]
        config = ExperimentConfig(scenario="position_jump")
        result = run_experiment(rows, config)
        run = EvidenceReplayRun(
            icao24="abcdef",
            source_kind="synthetic_test_fixture",
            input_hash=result["input_hash"],
            experiment_hash=result["experiment_hash"],
            configuration=config.model_dump(),
            result=result,
        )
        db.add(run)
        await db.commit()
        counts_before = (
            await db.scalar(select(func.count()).select_from(AircraftState)),
            await db.scalar(select(func.count()).select_from(Alert)),
        )

        async def database_override():
            yield db

        app.dependency_overrides[get_db] = database_override
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                assert (
                    await client.get("/api/v1/integrity/capabilities")
                ).status_code == 401
                app.dependency_overrides[require_viewer] = lambda: SimpleNamespace(
                    id=None
                )
                app.dependency_overrides[require_analyst] = lambda: SimpleNamespace(
                    id=None
                )
                capabilities = await client.get("/api/v1/integrity/capabilities")
                assert capabilities.json()["calibrated_receiver_feed"] == "UNAVAILABLE"
                assert (
                    await client.get("/api/v1/integrity/regional-cooccurrence")
                ).json()["events"] == []
                regional = await client.get(
                    "/api/v1/integrity/regional-cooccurrence?include_synthetic=true"
                )
                assert regional.status_code == 200
                assert len(regional.json()["events"]) == 1
                assert regional.json()["contains_synthetic"] is True
                assert regional.json()["gnss_interference_status"] == "UNAVAILABLE"
                position = {
                    "icao24": "a1b2c3",
                    "timestamp": now.isoformat(),
                    "latitude": 20,
                    "longitude": 77,
                    "altitude_m": 10000,
                    "source_id": "synthetic_source",
                    "independence_group": "one",
                    "provenance": "synthetic test evidence",
                }
                source = await client.post(
                    "/api/v1/integrity/source-consistency",
                    json={
                        "observations": [
                            position,
                            {
                                **position,
                                "source_id": "other",
                                "independence_group": "two",
                                "latitude": 21,
                            },
                        ]
                    },
                )
                assert source.status_code == 200
                assert source.json()["status"] == "CONFLICT"
                evaluation = await client.post(
                    "/api/v1/evidence-replay/labeled-evaluation",
                    json={
                        "label_origin": "controlled_synthetic",
                        "dataset_reference": "synthetic test fixture",
                        "labels": [
                            {
                                "run_id": run.id,
                                "track": "original",
                                "index": 0,
                                "anomalous": False,
                                "rationale": "synthetic baseline row",
                            },
                            {
                                "run_id": run.id,
                                "track": "modified",
                                "index": 2,
                                "anomalous": True,
                                "rationale": "synthetic changed row",
                            },
                        ],
                    },
                )
                assert evaluation.status_code == 200, evaluation.text
                assert evaluation.json()["sample_count"] == 2
                assert evaluation.json()["label_origin"] == "controlled_synthetic"
                invalid = await client.post(
                    "/api/v1/evidence-replay/labeled-evaluation",
                    json={
                        "label_origin": "independent_external_review",
                        "dataset_reference": "synthetic test fixture",
                        "labels": [
                            {
                                "run_id": run.id,
                                "track": "modified",
                                "index": 2,
                                "anomalous": True,
                                "rationale": "synthetic changed row",
                            }
                        ],
                    },
                )
                assert invalid.status_code == 422
        finally:
            app.dependency_overrides.clear()
        counts_after = (
            await db.scalar(select(func.count()).select_from(AircraftState)),
            await db.scalar(select(func.count()).select_from(Alert)),
        )
        assert counts_before == counts_after == (2, 0)


@pytest.mark.asyncio
async def test_integrity_api_rejects_naive_and_duplicate_evidence_without_database():
    previous = dict(app.dependency_overrides)
    app.dependency_overrides[require_analyst] = lambda: SimpleNamespace(id=1)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            base = {
                "icao24": "a1b2c3",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "latitude": 20,
                "longitude": 77,
                "altitude_m": 10000,
                "source_id": "source-a",
                "independence_group": "group-a",
                "provenance": "caller supplied test evidence",
            }
            naive = {**base, "timestamp": "2026-09-01T00:00:00"}
            response = await client.post(
                "/api/v1/integrity/source-consistency", json={"observations": [naive]}
            )
            assert response.status_code == 422

            duplicate = await client.post(
                "/api/v1/integrity/source-consistency",
                json={
                    "observations": [base, {**base, "independence_group": "group-b"}],
                },
            )
            assert duplicate.status_code == 422
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


@pytest.mark.asyncio
async def test_optional_provider_cross_check_is_read_only(
    isolated_postgres_schema, monkeypatch
):
    _, sessions = isolated_postgres_schema
    now = datetime.now(timezone.utc)
    async with sessions() as db:
        state = AircraftState(
            icao24="a1b2c3",
            source="opensky_live",
            is_synthetic=False,
            latitude=20.0,
            longitude=77.0,
            altitude_m=10000,
            velocity_ms=200,
            heading_deg=45,
            vertical_rate_ms=0,
            on_ground=False,
            received_at=now,
            data_quality={
                "observed_fields": ["latitude", "longitude"],
                "missing_fields": [],
            },
        )
        db.add(state)
        await db.commit()

        async def override_db():
            yield db

        async def fake_provider(_client, _icao24):
            return {
                "icao24": "a1b2c3",
                "provider": "adsb.lol",
                "timestamp": now,
                "latitude": 20.001,
                "longitude": 77.0,
                "altitude_m": 3048,
                "position_age_seconds": 0,
                "provider_now_ms": int(now.timestamp() * 1000),
            }

        monkeypatch.setattr(
            integrity_api.settings, "ENABLE_ADSBLOL_CORROBORATION", True
        )
        monkeypatch.setattr(integrity_api.adsb_lol_source, "fetch", fake_provider)
        prior = dict(app.dependency_overrides)
        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[require_viewer] = lambda: SimpleNamespace(id=1)
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get(
                    "/api/v1/integrity/provider-corroboration/a1b2c3"
                )
            assert response.status_code == 200, response.text
            assert response.json()["provider"]["provider"] == "adsb.lol"
            assert response.json()["status"] == "CONSISTENT"
            assert "does not change alerts" in response.json()["interpretation"]
        finally:
            app.dependency_overrides.clear()
            app.dependency_overrides.update(prior)
        assert await db.scalar(select(func.count()).select_from(AircraftState)) == 1
        assert await db.scalar(select(func.count()).select_from(Alert)) == 0


@pytest.mark.asyncio
async def test_gnss_signal_evidence_api_is_analyst_only_and_read_only():
    prior = dict(app.dependency_overrides)
    app.dependency_overrides[require_analyst] = lambda: SimpleNamespace(id=1)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            payload = {
                "sensors": [
                    {
                        "sensor_id": "synthetic-sensor-a",
                        "independence_group": "synthetic-group-a",
                        "calibration_reference": "synthetic fixture calibration",
                        "frequency_band": "L1",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "latitude": 20,
                        "longitude": 77,
                        "observed_cn0_db_hz": 44,
                        "baseline_cn0_db_hz": 45,
                        "allowed_drop_db": 5,
                        "sample_count": 10,
                    },
                    {
                        "sensor_id": "synthetic-sensor-b",
                        "independence_group": "synthetic-group-b",
                        "calibration_reference": "synthetic fixture calibration",
                        "frequency_band": "L1",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "latitude": 20.01,
                        "longitude": 77,
                        "observed_cn0_db_hz": 30,
                        "baseline_cn0_db_hz": 45,
                        "allowed_drop_db": 5,
                        "sample_count": 10,
                    },
                ]
            }
            response = await client.post(
                "/api/v1/integrity/gnss-signal-consistency", json=payload
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["status"] == "DEGRADED"
            assert "does not establish GNSS interference" in body["interpretation"]
            assert (
                await client.post(
                    "/api/v1/integrity/gnss-signal-consistency", json={"sensors": []}
                )
            ).status_code == 422
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prior)


@pytest.mark.asyncio
async def test_unsigned_external_evaluation_is_rejected_before_database_access():
    prior = dict(app.dependency_overrides)
    app.dependency_overrides[require_analyst] = lambda: SimpleNamespace(id=1)

    async def unused_db():
        yield None

    app.dependency_overrides[get_db] = unused_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/api/v1/evidence-replay/labeled-evaluation",
                json={
                    "label_origin": "independent_external_review",
                    "dataset_reference": "external review manifest fixture",
                    "labels": [
                        {
                            "run_id": 1,
                            "track": "original",
                            "index": 0,
                            "anomalous": True,
                            "rationale": "synthetic validation fixture",
                        }
                    ],
                },
            )
        assert response.status_code == 422
        assert "signature" in str(response.json())
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prior)
