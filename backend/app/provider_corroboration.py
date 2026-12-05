"""Read-only comparison of persisted AirGuard positions and a second provider."""

from datetime import datetime, timezone
from typing import Any

from app.detection.rules import haversine_distance


def compare_provider_positions(
    local: dict[str, Any],
    provider: dict[str, Any] | None,
    *,
    now: datetime | None = None,
    max_position_age_seconds: float = 15,
    max_time_difference_seconds: float = 10,
    max_separation_km: float = 5,
) -> dict[str, Any]:
    """Compare positions only when both reports are fresh and time-aligned."""
    current = now or datetime.now(timezone.utc)
    local_timestamp = local["timestamp"]
    if local_timestamp.utcoffset() is None:
        raise ValueError("Persisted position timestamp must be timezone-aware")
    local_age = max(0.0, (current - local_timestamp).total_seconds())
    base = {
        "icao24": str(local["icao24"]).lower(),
        "local": {
            "provider": local.get("source", "AirGuard persisted feed"),
            "timestamp": local_timestamp.isoformat(),
            "latitude": local["latitude"],
            "longitude": local["longitude"],
            "age_seconds": local_age,
        },
        "provider": provider,
        "interpretation": (
            "Cross-provider position comparison only. Providers can share receiver coverage; "
            "agreement is not independent ground truth, and this result does not change alerts."
        ),
    }
    if provider is None:
        return {
            **base,
            "status": "UNAVAILABLE",
            "reason": "The provider returned no fresh positioned observation",
        }
    provider_timestamp = provider["timestamp"]
    if provider_timestamp.utcoffset() is None:
        raise ValueError("Provider position timestamp must be timezone-aware")
    provider_age = max(0.0, (current - provider_timestamp).total_seconds())
    time_difference = abs((local_timestamp - provider_timestamp).total_seconds())
    if local_age > max_position_age_seconds or provider_age > max_position_age_seconds:
        return {
            **base,
            "status": "UNAVAILABLE",
            "reason": "One or both positions are stale",
            "provider_age_seconds": provider_age,
            "time_difference_seconds": time_difference,
        }
    if time_difference > max_time_difference_seconds:
        return {
            **base,
            "status": "UNAVAILABLE",
            "reason": "Positions are not time-aligned",
            "provider_age_seconds": provider_age,
            "time_difference_seconds": time_difference,
        }
    distance = haversine_distance(
        local["latitude"],
        local["longitude"],
        provider["latitude"],
        provider["longitude"],
    )
    return {
        **base,
        "status": "CONFLICT" if distance > max_separation_km else "CONSISTENT",
        "distance_km": distance,
        "max_separation_km": max_separation_km,
        "provider_age_seconds": provider_age,
        "time_difference_seconds": time_difference,
    }
