"""One-off verification against disposable AirGuard databases only.

Source stage reads live-ingested observations and exports a signed recording.
Offline stage imports that recording into a separate, empty database.
"""

import asyncio
import hashlib
import json
import sys
from pathlib import Path

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from app.api.deps import require_analyst, require_viewer
from app.core.database import async_session_maker
from app.main import app
from app.models import AircraftState, Alert, EvidenceReplayRun, User


ROOT = "/api/v1/evidence-replay"


async def snapshot():
    async with async_session_maker() as db:
        states = (await db.execute(select(AircraftState).order_by(AircraftState.id))).scalars().all()
        alerts = (await db.execute(select(Alert).order_by(Alert.id))).scalars().all()
        values = {
            "states": [
                {key: getattr(row, key) for key in AircraftState.__table__.columns.keys()}
                for row in states
            ],
            "alerts": [
                {key: getattr(row, key) for key in Alert.__table__.columns.keys()}
                for row in alerts
            ],
        }
        return {
            "states": len(states),
            "alerts": len(alerts),
            "digest": hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest(),
            "runs": (await db.execute(select(EvidenceReplayRun.id))).scalars().all(),
        }


async def main():
    stage, path = sys.argv[1], Path(sys.argv[2])
    user = User(email="verification@local.invalid", role="admin", hashed_password="unused")
    app.dependency_overrides[require_viewer] = lambda: user
    app.dependency_overrides[require_analyst] = lambda: user
    before = await snapshot()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://airguard.local") as client:
        if stage == "source":
            listed = await client.get(f"{ROOT}/recordings")
            listed.raise_for_status()
            assert listed.json(), "No real recorded trajectory has three observations yet"
            icao = listed.json()[0]["icao24"]
            exported = await client.get(f"{ROOT}/recordings/{icao}")
            exported.raise_for_status()
            pack = exported.json()
            assert len(pack["observations"]) >= 3
            assert all(row["source"].endswith("live") and row["is_synthetic"] is False for row in pack["observations"])
            path.write_text(json.dumps(pack, indent=2), encoding="utf-8")
            print(f"source export: {icao}, {len(pack['observations'])} persisted observations, signature {pack['signature'][:12]}...")
        elif stage == "offline":
            assert before["states"] == before["alerts"] == 0, "Offline database must be empty"
            empty = await client.get(f"{ROOT}/recordings")
            assert empty.status_code == 200 and empty.json() == []
            pack = json.loads(path.read_text(encoding="utf-8"))
            icao = pack["icao24"]
            print(f"offline import: {icao}, {len(pack['observations'])} observations")
        else:
            raise ValueError(stage)

        config = {"scenario": "position_jump", "start_index": 2, "duration": 1, "intensity": 1, "seed": 42}
        request = {"icao24": icao, "recording": pack, "config": config}
        created = await client.post(f"{ROOT}/runs", json=request)
        assert created.status_code == 201, (created.status_code, created.text[:1000])
        run = created.json()
        assert run["result"]["simulated"] is True
        assert run["result"]["original"] == pack["observations"]
        assert any(row.get("counterfactual") is True for row in run["result"]["modified"])
        got = await client.get(f"{ROOT}/runs/{run['id']}")
        assert got.status_code == 200 and got.json()["result"] == run["result"]
        reproduction = await client.post(f"{ROOT}/runs/{run['id']}/reproduce")
        if reproduction.status_code == 200 and reproduction.json()["reproduced"] is False:
            import difflib
            saved = json.dumps(run["result"], sort_keys=True, indent=2).splitlines()
            replayed = json.dumps(reproduction.json()["result"], sort_keys=True, indent=2).splitlines()
            print("reproduction difference:", *list(difflib.unified_diff(saved, replayed))[:30], sep="\n")
            print("hashes:", run["result"]["experiment_hash"], reproduction.json()["experiment_hash"])
        assert reproduction.status_code == 200 and reproduction.json()["reproduced"] is True
        print(f"saved and reproduced: run {run['id']}, hash {run['result']['experiment_hash']}")

        corrupted = json.loads(json.dumps(pack))
        corrupted["observations"][0]["latitude"] += 1
        bad_import = await client.post(f"{ROOT}/runs", json={**request, "recording": corrupted})
        assert bad_import.status_code == 422, (bad_import.status_code, bad_import.text)
        bad_config = await client.post(f"{ROOT}/runs", json={**request, "config": {**config, "start_index": len(pack["observations"])}})
        assert bad_config.status_code == 422, (bad_config.status_code, bad_config.text)
        missing = await client.post(f"{ROOT}/runs", json={"icao24": "000000", "config": config})
        assert missing.status_code == 404, (missing.status_code, missing.text)
        invalid_path = await client.get(f"{ROOT}/recordings/not-an-icao")
        assert invalid_path.status_code == 422 and isinstance(invalid_path.json()["detail"], list)
        evaluation = await client.get(f"{ROOT}/evaluation")
        assert evaluation.status_code == 200 and evaluation.json()["run_count"] >= 1
        print("validation: corrupt import 422, invalid config 422, empty trajectory 404, invalid ICAO 422")

        if stage == "source":
            aircraft = await client.get("/api/v1/aircraft")
            alerts = await client.get("/api/v1/alerts")
            print(f"live aircraft API: HTTP {aircraft.status_code}; alerts API: HTTP {alerts.status_code}")
            assert aircraft.status_code == alerts.status_code == 200

    after = await snapshot()
    assert after["digest"] == before["digest"], "Aircraft observations or alerts changed"
    assert len(after["runs"]) == len(before["runs"]) + 1, "Failed requests created runs"
    print(f"isolation: {before['states']} original observations and {before['alerts']} alerts unchanged; one experiment added")
    if stage == "source":
        Path(str(path) + ".result.json").write_text(json.dumps(run["result"], sort_keys=True), encoding="utf-8")
    else:
        source_result = json.loads(Path(str(path) + ".result.json").read_text(encoding="utf-8"))
        assert source_result == run["result"], "Offline replay differs from source run"
        print("offline replay: result matches source run exactly")


if __name__ == "__main__":
    asyncio.run(main())
