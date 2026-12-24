from datetime import datetime, timezone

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
