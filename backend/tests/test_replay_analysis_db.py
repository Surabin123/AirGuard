"""Read-only report integration on disposable PostgreSQL schema; all data synthetic."""

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.deps import require_viewer
from app.api.v1.evidence_replay import get_run_analysis, get_run_report
from app.core.database import get_db
from app.evidence_replay import ExperimentConfig, run_experiment
from app.main import app
from app.models import AircraftState, Alert, EvidenceReplayRun


@pytest.mark.asyncio
async def test_saved_analysis_and_report_do_not_touch_live_tables(
    isolated_postgres_schema,
):
    _, sessions = isolated_postgres_schema
    config = ExperimentConfig(scenario="position_jump")
    rows = [
        {
            "id": i + 1,
            "icao24": "a1b2c3",
            "source": "synthetic_test_fixture",
            "is_synthetic": True,
            "received_at": f"2026-09-01T00:00:{i * 10:02d}+00:00",
            "latitude": 20 + i * 0.001,
            "longitude": 77 + i * 0.001,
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
    result = run_experiment(rows, config)
    async with sessions() as db:
        saved = EvidenceReplayRun(
            icao24="a1b2c3",
            source_kind="synthetic_test_fixture",
            input_hash=result["input_hash"],
            experiment_hash=result["experiment_hash"],
            configuration=config.model_dump(),
            result=result,
        )
        db.add(saved)
        await db.commit()
        analysis = await get_run_analysis(saved.id, 120, 12, 5, 1200, db, None)
        report = await get_run_report(saved.id, db, None)
        assert analysis["experiment_hash"] == result["experiment_hash"]
        assert report["simulated_changes"]
        assert await db.scalar(select(func.count()).select_from(AircraftState)) == 0
        assert await db.scalar(select(func.count()).select_from(Alert)) == 0

        async def database_override():
            yield db

        app.dependency_overrides[get_db] = database_override
        app.dependency_overrides[require_viewer] = lambda: object()
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                response = await client.get(
                    f"/api/v1/evidence-replay/runs/{saved.id}/analysis?max_implied_speed_kmh=900"
                )
                assert response.status_code == 200
                assert response.json()["detectors"][0]["detector"] == "position_jump"
                report_response = await client.get(
                    f"/api/v1/evidence-replay/runs/{saved.id}/report"
                )
                assert report_response.status_code == 200
                assert report_response.json()["trajectory_comparison"]
                invalid_response = await client.get(
                    f"/api/v1/evidence-replay/runs/{saved.id}/analysis?max_gap_seconds=-1"
                )
                assert invalid_response.status_code == 422
        finally:
            app.dependency_overrides.clear()
        assert await db.scalar(select(func.count()).select_from(AircraftState)) == 0
        assert await db.scalar(select(func.count()).select_from(Alert)) == 0
