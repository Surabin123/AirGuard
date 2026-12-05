"""Complete offline demo flow on a rolled-back PostgreSQL schema."""

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.deps import require_analyst, require_viewer
from app.core.database import get_db
from app.main import app
from app.models import AircraftState, Alert, EvidenceReplayRun


@pytest.mark.asyncio
async def test_synthetic_demo_can_run_report_reproduce_and_reimport_offline(
    isolated_postgres_schema,
):
    _, sessions = isolated_postgres_schema
    async with sessions() as db:

        async def database_override():
            yield db

        app.dependency_overrides[get_db] = database_override
        app.dependency_overrides[require_viewer] = lambda: SimpleNamespace(id=None)
        app.dependency_overrides[require_analyst] = lambda: SimpleNamespace(id=None)
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                demo = await client.get("/api/v1/evidence-replay/demo-recording")
                assert demo.status_code == 200
                recording = demo.json()
                assert all(
                    item["is_synthetic"] is True for item in recording["observations"]
                )
                assert "SYNTHETIC DEMO" in recording["provenance"]
                payload = {
                    "icao24": recording["icao24"],
                    "recording": recording,
                    "config": {"scenario": "position_jump", "start_index": 2},
                }
                created = await client.post(
                    "/api/v1/evidence-replay/runs", json=payload
                )
                assert created.status_code == 201, created.text
                run = created.json()
                assert run["source_kind"] == "synthetic_demo"
                assert run["result"]["modified"][2]["counterfactual"] is True
                comparison = await client.get(
                    f"/api/v1/evidence-replay/runs/{run['id']}/analysis"
                )
                assert comparison.status_code == 200
                assert "synthetic demonstration" in comparison.json()["scope"]
                report = await client.get(
                    f"/api/v1/evidence-replay/runs/{run['id']}/report"
                )
                assert report.status_code == 200
                assert report.json()["original_data_kind"] == "synthetic_demo"
                assert all(
                    item["is_simulated"] for item in report.json()["evidence_timeline"]
                )
                reproduced = await client.post(
                    f"/api/v1/evidence-replay/runs/{run['id']}/reproduce"
                )
                assert reproduced.status_code == 200
                assert reproduced.json()["reproduced"] is True
                imported = await client.post(
                    "/api/v1/evidence-replay/runs", json=payload
                )
                assert imported.status_code == 201
                invalid = dict(recording, provenance="Unverified real flight")
                rejected = await client.post(
                    "/api/v1/evidence-replay/runs",
                    json={**payload, "recording": invalid},
                )
                assert rejected.status_code == 422
        finally:
            app.dependency_overrides.clear()
        assert await db.scalar(select(func.count()).select_from(EvidenceReplayRun)) == 2
        assert await db.scalar(select(func.count()).select_from(AircraftState)) == 0
        assert await db.scalar(select(func.count()).select_from(Alert)) == 0
