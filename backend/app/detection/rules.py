import math
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

# --- Aviation Reference Threshold Config ---


class RuleConfig(BaseModel):
    # 1. Implied Speed Check
    # Citation: Cruising speeds of commercial jetliners (e.g. Boeing 777, Airbus A350) typically range
    # between 850 km/h and 950 km/h. Supersonic flight is restricted over civil land.
    # 1200 km/h (~Mach 0.98) serves as a conservative upper bound for non-military flight dynamics.
    max_implied_speed_kmh: float = Field(
        default=1200.0,
        gt=0,
        description="Maximum physical ground speed allowed between successive updates in km/h",
    )

    # 2. Duplicate ICAO Check
    # Citation: Signal range of ADS-B ground stations is typically ~150-250 nautical miles (~270-460 km).
    # Since an aircraft cannot teleport, receiving identical ICAO codes in different locations
    # >50 km apart within the same second indicates address cloning or transmitter spoofing.
    duplicate_icao_dist_km: float = Field(
        default=50.0,
        gt=0,
        description="Minimum distance separation in km to classify reports in the same second as duplicate",
    )

    # 3. Impossible Climb Rate Check
    # Citation: Maximum climb rates for civil aircraft (e.g. Boeing 737) are usually 15-20 m/s (~3000-4000 ft/min).
    # Fighter jets can climb at up to 250 m/s. An absolute boundary limit of ±50 m/s (~9840 ft/min)
    # is set to flag anomalous jumps in altitude telemetry for normal civilian trackers.
    max_vertical_rate_ms: float = Field(
        default=50.0,
        gt=0,
        description="Maximum absolute vertical climb or descent speed in m/s",
    )

    # 4. Altitude/Velocity Mismatch
    # Citation: Ground roll take-off decision speed (V1) rarely exceeds 150 knots (~77 m/s) on runway.
    # Ground height checks require a compatible local elevation reference.
    max_ground_altitude_m: float = Field(
        default=100.0,
        ge=0,
        description="Maximum height above known local ground elevation when on_ground is True",
    )
    max_ground_speed_ms: float = Field(
        default=77.0,
        gt=0,
        description="Maximum velocity allowed when on_ground is True",
    )
    min_flight_speed_ms: float = Field(
        default=20.0,
        ge=0,
        description="Minimum flight speed threshold required when airborne (on_ground is False)",
    )

    # 5. Optional navigation-integrity input + spatial displacement.
    # The configured OpenSky REST state-vector feed does not provide NIC, so this
    # rule remains unassessed for that source unless an adapter supplies a
    # documented, provenance-preserving measurement.
    min_reliable_nic: int = Field(
        default=7,
        description="Optional minimum NIC threshold when a configured source provides documented NIC evidence.",
    )
    min_confidence_jump_km: float = Field(
        default=10.0,
        description="Minimum displacement required alongside an available low-NIC observation to trigger the optional rule.",
    )
    max_turn_rate_deg_s: float = Field(
        default=3.0,
        gt=0,
        le=180,
        description="Maximum observed three-position turn rate in degrees per second",
    )
    min_turn_step_km: float = Field(
        default=0.2,
        ge=0,
        le=100,
        description="Minimum displacement for each leg of a three-position turn",
    )


# --- Helper Math Functions ---


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate the great-circle distance between two points in kilometers."""
    R = 6371.0  # Earth's radius in km

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (math.sin(delta_phi / 2.0) ** 2) + (
        math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2)
    )

    # Safely bound 'a' value due to float precision limits
    a = min(1.0, max(0.0, a))

    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return R * c


def check_trajectory_turn(
    earlier: dict[str, Any] | None,
    previous: dict[str, Any] | None,
    current: dict[str, Any],
    config: RuleConfig,
) -> tuple[bool | None, str | None, dict[str, Any]]:
    """Flag an observed motion anomaly; three usable positions are required."""
    if earlier is None or previous is None:
        return None, "Three observations are required", {}
    try:
        points = (earlier, previous, current)
        times = [
            (
                p["received_at"]
                if isinstance(p["received_at"], datetime)
                else datetime.fromisoformat(p["received_at"].replace("Z", "+00:00"))
            )
            for p in points
        ]
        dt1, dt2 = (times[1] - times[0]).total_seconds(), (
            times[2] - times[1]
        ).total_seconds()
        if not (0 < dt1 <= 120 and 0 < dt2 <= 120):
            return (
                None,
                "Adjacent observation intervals must be between 0 and 120 seconds",
                {"first_interval_seconds": dt1, "second_interval_seconds": dt2},
            )
        distances = [
            haversine_distance(
                points[i]["latitude"],
                points[i]["longitude"],
                points[i + 1]["latitude"],
                points[i + 1]["longitude"],
            )
            for i in (0, 1)
        ]
        if min(distances) < config.min_turn_step_km:
            return (
                None,
                "Displacement is too small for a reliable turn estimate",
                {"leg_distances_km": distances},
            )

        def bearing(a: dict[str, Any], b: dict[str, Any]) -> float:
            lat1, lat2 = math.radians(a["latitude"]), math.radians(b["latitude"])
            dlon = math.radians(b["longitude"] - a["longitude"])
            y = math.sin(dlon) * math.cos(lat2)
            x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(
                lat2
            ) * math.cos(dlon)
            return math.degrees(math.atan2(y, x)) % 360

        turn = abs(
            (bearing(previous, current) - bearing(earlier, previous) + 180) % 360 - 180
        )
        rate = turn / dt2
        evidence = {
            "turn_degrees": turn,
            "turn_rate_deg_s": rate,
            "threshold_deg_s": config.max_turn_rate_deg_s,
            "leg_distances_km": distances,
            "observation_ids": [p.get("id") for p in points],
            "first_interval_seconds": dt1,
            "second_interval_seconds": dt2,
        }
        flagged = rate > config.max_turn_rate_deg_s
        return (
            flagged,
            (
                "Observed trajectory turn rate exceeds configured behavior boundary"
                if flagged
                else None
            ),
            evidence,
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, "Required position or timestamp is unavailable", {}


# --- Ingestion Rule Checks ---


def check_position_jump(
    current_lat: float,
    current_lon: float,
    current_time: datetime,
    prev_lat: float,
    prev_lon: float,
    prev_time: datetime,
    config: RuleConfig = RuleConfig(),
) -> tuple[bool, str | None, dict[str, Any]]:
    """Compute haversine distance and implied speed. Flags values exceeding limits."""
    dt = (current_time - prev_time).total_seconds()

    # Ignore out-of-order, simultaneous updates, or stale contacts (>120s gap)
    if dt <= 0.0 or dt > 120.0:
        return False, None, {}

    dist = haversine_distance(prev_lat, prev_lon, current_lat, current_lon)
    implied_speed_kmh = dist / (dt / 3600.0)

    evidence = {
        "prev_coords": (prev_lat, prev_lon),
        "current_coords": (current_lat, current_lon),
        "distance_km": dist,
        "time_delta_sec": dt,
        "implied_speed_kmh": implied_speed_kmh,
    }

    if implied_speed_kmh > config.max_implied_speed_kmh:
        reason = (
            f"Implied speed of {implied_speed_kmh:.1f} km/h between reports "
            f"(dt={dt:.1f}s) exceeds realistic civil aviation threshold of {config.max_implied_speed_kmh:.1f} km/h."
        )
        return True, reason, evidence

    return False, None, evidence


def check_duplicate_icao(
    lat_a: float,
    lon_a: float,
    time_a: datetime,
    lat_b: float,
    lon_b: float,
    time_b: datetime,
    config: RuleConfig = RuleConfig(),
) -> tuple[bool, str | None, dict[str, Any]]:
    """Flags if the same address reports locations >50 km apart in the same second."""
    dt = abs((time_a - time_b).total_seconds())

    # We restrict this check to telemetry reported within the same second
    if dt > 1.0:
        return False, None, {}

    dist = haversine_distance(lat_a, lon_a, lat_b, lon_b)

    evidence = {
        "coords_a": (lat_a, lon_a),
        "coords_b": (lat_b, lon_b),
        "distance_km": dist,
        "time_delta_sec": dt,
    }

    if dist > config.duplicate_icao_dist_km:
        reason = (
            f"Duplicate ICAO address reported at positions {dist:.1f} km apart "
            f"within same second (dt={dt:.2f}s). Indicates clone transmitter."
        )
        return True, reason, evidence

    return False, None, evidence


def check_impossible_climb_rate(
    vertical_rate_ms: float, config: RuleConfig = RuleConfig()
) -> tuple[bool, str | None, dict[str, Any]]:
    """Flags telemetry where vertical rate climbs/descends faster than envelope limits."""
    abs_rate = abs(vertical_rate_ms)

    evidence = {"vertical_rate_ms": vertical_rate_ms, "abs_vertical_rate_ms": abs_rate}

    if abs_rate > config.max_vertical_rate_ms:
        reason = (
            f"Vertical rate of {vertical_rate_ms:.1f} m/s exceeds performance envelope "
            f"limit of ±{config.max_vertical_rate_ms:.1f} m/s (~9840 ft/min)."
        )
        return True, reason, evidence

    return False, None, evidence


def check_altitude_velocity_mismatch(
    altitude_m: float,
    velocity_ms: float,
    on_ground: bool,
    config: RuleConfig = RuleConfig(),
    *,
    ground_elevation_m: float | None = None,
) -> tuple[bool, str | None, dict[str, Any]]:
    """Validates physical consistency of speed, height, and land/airborne status flags."""
    evidence = {
        "altitude_m": altitude_m,
        "velocity_ms": velocity_ms,
        "on_ground": on_ground,
        "ground_elevation_m": ground_elevation_m,
    }

    if on_ground:
        # Provider altitude is relative to sea level, which can be far below
        # an airport. Compare height above ground only with a known elevation
        # in a compatible altitude reference.
        if (
            ground_elevation_m is not None
            and altitude_m - ground_elevation_m > config.max_ground_altitude_m
        ):
            reason = (
                f"Reported on ground but estimated height above ground is "
                f"{altitude_m - ground_elevation_m:.1f}m (limit {config.max_ground_altitude_m:.1f}m)."
            )
            return True, reason, evidence

        # Check if taxiing vehicle speed exceeds take-off boundary
        if velocity_ms > config.max_ground_speed_ms:
            reason = (
                f"Physical inconsistency: Target reports on_ground=True but has speed "
                f"of {velocity_ms:.1f} m/s (exceeds runway velocity limit of {config.max_ground_speed_ms:.1f} m/s)."
            )
            return True, reason, evidence

    else:  # Airborne (on_ground is False)
        # Check if airborne target has zero altitude and speed below stall limits
        if (
            ground_elevation_m is not None
            and altitude_m <= ground_elevation_m
            and velocity_ms < config.min_flight_speed_ms
        ):
            reason = (
                f"Physical inconsistency: Target reports on_ground=False (airborne) but has zero altitude "
                f"and speed below flight stall threshold ({velocity_ms:.1f} m/s < {config.min_flight_speed_ms:.1f} m/s)."
            )
            return True, reason, evidence

    return False, None, evidence


def check_low_signal_confidence(
    reported_nic: int | None,
    current_lat: float,
    current_lon: float,
    prev_lat: float | None = None,
    prev_lon: float | None = None,
    config: RuleConfig = RuleConfig(),
) -> tuple[bool, str | None, dict[str, Any]]:
    """Flags when self-reported navigation accuracy is below threshold combined with significant position jump.

    A low confidence signal alone is not sufficient to flag spoofing (satellite banking or poor GDOP
    can transiently lower NIC). However, degraded confidence paired with significant spatial displacement
    is a strong indicator of spoofing/jamming telemetry (as demonstrated by GPSJam.org).
    """
    evidence = {
        "reported_nic": reported_nic,
        "min_reliable_nic": config.min_reliable_nic,
        "distance_km": None,
        "min_confidence_jump_km": config.min_confidence_jump_km,
    }

    if reported_nic is None:
        return False, None, evidence

    if reported_nic >= config.min_reliable_nic:
        return False, None, evidence

    # reported_nic < config.min_reliable_nic
    if prev_lat is not None and prev_lon is not None:
        dist = haversine_distance(prev_lat, prev_lon, current_lat, current_lon)
        evidence["distance_km"] = dist

        if dist > config.min_confidence_jump_km:
            reason = (
                f"Low signal confidence anomaly: self-reported NIC {reported_nic} is below reliable "
                f"threshold ({config.min_reliable_nic}) combined with significant position displacement "
                f"of {dist:.1f} km (threshold: {config.min_confidence_jump_km:.1f} km)."
            )
            return True, reason, evidence

    return False, None, evidence
