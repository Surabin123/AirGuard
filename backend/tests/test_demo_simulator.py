import asyncio
from datetime import datetime, timezone

import pytest

from app.detection import demo_simulator
from app.detection.demo_simulator import build_demo_records


def test_demo_records_include_normal_and_varied_anomalies():
    now = datetime.now(timezone.utc)
    normal = build_demo_records(0, now)
    jump = build_demo_records(1, now)
    climb = build_demo_records(2, now)
    speed = build_demo_records(3, now)

    assert len(normal) == 4
    assert all(row["metadata"]["is_synthetic"] for row in normal)
    assert all(row["source"] == "airguard_demo_simulator" for row in normal)
    assert jump[1]["latitude"] > normal[1]["latitude"] + 0.24
    assert climb[2]["vertical_rate_ms"] == 75.0
    assert speed[3]["velocity_ms"] == 520.0
    assert speed[3]["longitude"] < normal[3]["longitude"]


@pytest.mark.asyncio
async def test_demo_publisher_queues_records_into_detection_stream(monkeypatch):
    queued = []

    class Pipeline:
        def xadd(self, stream, payload, **kwargs):
            queued.append((stream, payload))

        async def execute(self):
            return []

    async def stop_after_one_batch(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setenv("ENABLE_DEMO_SIMULATOR", "true")
    monkeypatch.setattr(demo_simulator.redis_client, "pipeline", lambda **_: Pipeline())
    monkeypatch.setattr(demo_simulator.asyncio, "sleep", stop_after_one_batch)
    with pytest.raises(asyncio.CancelledError):
        await demo_simulator.run_demo_simulator()

    assert len(queued) == 4
    assert all(stream == "airguard:telemetry" for stream, _ in queued)
    assert all('"is_synthetic": true' in payload["payload"] for _, payload in queued)
