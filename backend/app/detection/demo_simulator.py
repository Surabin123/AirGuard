"""Background DEMO telemetry publisher for the normal detection stream."""

import asyncio
import json
import logging
import math
import os
from datetime import datetime, timedelta, timezone

from app.core.redis import redis_client

logger = logging.getLogger("airguard.demo_simulator")

_AIRCRAFT = [
    ("d3e0a1", "DEMO-NORMAL", 12.97, 77.59),
    ("d3e0a2", "DEMO-JUMP", 13.02, 77.64),
    ("d3e0a3", "DEMO-CLIMB", 12.92, 77.54),
    ("d3e0a4", "DEMO-SPEED", 13.07, 77.49),
]


def build_demo_records(tick: int, now: datetime) -> list[dict]:
    """Build one normally varied DEMO observation per synthetic aircraft."""
    records = []
    for index, (icao, callsign, base_lat, base_lon) in enumerate(_AIRCRAFT):
        phase = tick * 0.0005
        latitude = base_lat + math.sin(phase + index) * 0.02
        longitude = base_lon + math.cos(phase + index) * 0.02
        altitude = 9000.0 + 200.0 * math.sin(phase)
        velocity = 220.0 + 3.0 * math.cos(phase)
        vertical_rate = 0.3 * math.sin(phase)
        if tick % 4 == 1 and index == 1:
            latitude += 0.25
            longitude += 0.25
        elif tick % 4 == 2 and index == 2:
            vertical_rate = 75.0
        elif tick % 4 == 3 and index == 3:
            velocity = 520.0
            latitude += 0.25
            longitude -= 0.25

        records.append(
            {
                "icao24": icao,
                "callsign": callsign,
                "latitude": latitude,
                "longitude": longitude,
                "altitude_m": altitude,
                "velocity_ms": velocity,
                "heading_deg": (45.0 + tick * 2.0 + index * 15.0) % 360,
                "vertical_rate_ms": vertical_rate,
                "on_ground": False,
                "received_at": (now + timedelta(milliseconds=index)).isoformat(),
                "source": "airguard_demo_simulator",
                "reported_nic": None,
                "data_quality": {
                    "observed_fields": [
                        "latitude",
                        "longitude",
                        "altitude",
                        "velocity",
                        "heading",
                        "vertical_rate",
                        "on_ground",
                    ]
                },
                "metadata": {"is_synthetic": True, "demo": True},
            }
        )
    return records


async def run_demo_simulator() -> None:
    """Publish varied synthetic observations to the real detection consumer."""
    if os.getenv("ENABLE_DEMO_SIMULATOR", "false").lower() != "true":
        return
    tick = 0
    logger.info("Background DEMO telemetry simulator started")
    while True:
        now = datetime.now(timezone.utc)
        pipe = redis_client.pipeline(transaction=True)
        for record in build_demo_records(tick, now):
            pipe.xadd(
                "airguard:telemetry",
                {"payload": json.dumps({"record": record, "trace_carrier": {}})},
                maxlen=10000,
                approximate=True,
            )
        try:
            await pipe.execute()
        except Exception:
            logger.exception("Could not publish background DEMO telemetry")
        tick += 1
        await asyncio.sleep(15)
