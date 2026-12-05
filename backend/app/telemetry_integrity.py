"""Independent-evidence checks and regional co-occurrence over explicit inputs.

No OpenSky sensor ID is treated as a calibrated range or independent provider.
"""

import math
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from app.detection.rules import haversine_distance


class PositionEvidence(BaseModel):
    icao24: str = Field(pattern=r"^[0-9a-fA-F]{6}$")
    timestamp: datetime
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    altitude_m: float | None = None
    source_id: str = Field(min_length=1, max_length=100)
    independence_group: str = Field(min_length=1, max_length=100)
    provenance: str = Field(min_length=8, max_length=500)

    @field_validator("timestamp")
    @classmethod
    def timestamp_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone offset")
        return value


class ReceiverRangeEvidence(BaseModel):
    receiver_id: str = Field(min_length=1, max_length=100)
    independence_group: str = Field(min_length=1, max_length=100)
    calibration_reference: str = Field(min_length=8, max_length=500)
    timestamp: datetime
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    altitude_m: float
    measured_slant_range_km: float = Field(gt=0)
    uncertainty_km: float = Field(gt=0, le=100)

    @field_validator("timestamp")
    @classmethod
    def timestamp_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone offset")
        return value


class ReceiverCheckRequest(BaseModel):
    aircraft: PositionEvidence
    receivers: list[ReceiverRangeEvidence] = Field(max_length=32)
    max_age_seconds: float = Field(default=2, gt=0, le=60)
    tolerance_multiplier: float = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def receiver_ids_must_be_unique(self):
        receiver_ids = [receiver.receiver_id.casefold() for receiver in self.receivers]
        if len(receiver_ids) != len(set(receiver_ids)):
            raise ValueError("Each receiver may appear only once in a comparison")
        return self


class SourceCheckRequest(BaseModel):
    observations: list[PositionEvidence] = Field(min_length=1, max_length=100)
    max_age_seconds: float = Field(default=5, gt=0, le=120)
    max_separation_km: float = Field(default=2, gt=0, le=100)

    @model_validator(mode="after")
    def one_aircraft(self):
        if len({item.icao24.lower() for item in self.observations}) != 1:
            raise ValueError("Source comparison requires one ICAO address")
        source_ids = [item.source_id.casefold() for item in self.observations]
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("Each source may appear only once in a comparison")
        return self


class GnssSignalEvidence(BaseModel):
    sensor_id: str = Field(min_length=1, max_length=100)
    independence_group: str = Field(min_length=1, max_length=100)
    calibration_reference: str = Field(min_length=8, max_length=500)
    frequency_band: str = Field(min_length=1, max_length=20)
    timestamp: datetime
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    observed_cn0_db_hz: float = Field(ge=0, le=100, allow_inf_nan=False)
    baseline_cn0_db_hz: float = Field(ge=0, le=100, allow_inf_nan=False)
    allowed_drop_db: float = Field(gt=0, le=50, allow_inf_nan=False)
    sample_count: int = Field(ge=1, le=1_000_000)

    @field_validator("timestamp")
    @classmethod
    def timestamp_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.utcoffset() is None:
            raise ValueError("timestamp must include a timezone offset")
        return value


class GnssEvidenceRequest(BaseModel):
    sensors: list[GnssSignalEvidence] = Field(min_length=1, max_length=64)
    max_age_seconds: float = Field(default=60, gt=0, le=600)
    max_time_difference_seconds: float = Field(default=60, gt=0, le=600)
    max_sensor_distance_km: float = Field(default=100, gt=0, le=1000)

    @model_validator(mode="after")
    def sensor_ids_must_be_unique(self):
        sensor_ids = [sensor.sensor_id.casefold() for sensor in self.sensors]
        if len(sensor_ids) != len(set(sensor_ids)):
            raise ValueError("Each GNSS sensor may appear only once in a comparison")
        return self


def receiver_consistency(request: ReceiverCheckRequest) -> dict[str, Any]:
    aircraft = request.aircraft
    details = []
    for receiver in request.receivers:
        age = abs((receiver.timestamp - aircraft.timestamp).total_seconds())
        if age > request.max_age_seconds:
            details.append(
                {
                    "receiver_id": receiver.receiver_id,
                    "status": "UNAVAILABLE",
                    "reason": "Receiver observation is not time aligned",
                    "age_seconds": age,
                }
            )
            continue
        horizontal = haversine_distance(
            aircraft.latitude, aircraft.longitude, receiver.latitude, receiver.longitude
        )
        vertical = (
            ((aircraft.altitude_m or 0) - receiver.altitude_m) / 1000
            if aircraft.altitude_m is not None
            else None
        )
        if vertical is None:
            details.append(
                {
                    "receiver_id": receiver.receiver_id,
                    "status": "UNAVAILABLE",
                    "reason": "Aircraft altitude is required for slant-range comparison",
                }
            )
            continue
        expected = math.hypot(horizontal, vertical)
        residual = abs(expected - receiver.measured_slant_range_km)
        tolerance = request.tolerance_multiplier * receiver.uncertainty_km
        details.append(
            {
                "receiver_id": receiver.receiver_id,
                "independence_group": receiver.independence_group,
                "calibration_reference": receiver.calibration_reference,
                "status": "CONFLICT" if residual > tolerance else "CONSISTENT",
                "expected_slant_range_km": expected,
                "measured_slant_range_km": receiver.measured_slant_range_km,
                "residual_km": residual,
                "tolerance_km": tolerance,
                "age_seconds": age,
            }
        )
    usable = [item for item in details if item["status"] != "UNAVAILABLE"]
    groups = {item["independence_group"].casefold() for item in usable}
    status = (
        "UNAVAILABLE"
        if len(groups) < 2
        else (
            "CONFLICT"
            if any(item["status"] == "CONFLICT" for item in usable)
            else "CONSISTENT"
        )
    )
    return {
        "status": status,
        "aircraft": aircraft.model_dump(mode="json"),
        "receivers": details,
        "independent_group_count": len(groups),
        "interpretation": "Caller-supplied calibrated ranges are checked against the reported position. This does not prove aircraft identity, GNSS integrity, or true multilateration.",
        "missing_evidence": (
            [
                "At least two time-aligned independently calibrated receiver groups are required"
            ]
            if len(groups) < 2
            else []
        ),
    }


def evaluate_gnss_signal_evidence(
    request: GnssEvidenceRequest, *, now: datetime | None = None
) -> dict[str, Any]:
    """Compare sensor observations against their documented sensor baselines.

    A drop is reported as signal degradation only. The values do not identify
    its cause and the inputs' calibration/provenance are not authenticated.
    """
    current = now or datetime.now(timezone.utc)
    anchor = request.sensors[0]
    records = []
    for sensor in request.sensors:
        measurement_age = (current - sensor.timestamp).total_seconds()
        if (
            measurement_age < -request.max_age_seconds
            or measurement_age > request.max_age_seconds
        ):
            records.append(
                {
                    "sensor_id": sensor.sensor_id,
                    "status": "UNAVAILABLE",
                    "reason": "Sensor measurement is outside the freshness window",
                    "measurement_age_seconds": measurement_age,
                }
            )
            continue
        time_difference = abs((sensor.timestamp - anchor.timestamp).total_seconds())
        distance = haversine_distance(
            anchor.latitude, anchor.longitude, sensor.latitude, sensor.longitude
        )
        if time_difference > request.max_time_difference_seconds:
            records.append(
                {
                    "sensor_id": sensor.sensor_id,
                    "status": "UNAVAILABLE",
                    "reason": "Sensor measurement is not time-aligned",
                    "time_difference_seconds": time_difference,
                }
            )
            continue
        if distance > request.max_sensor_distance_km:
            records.append(
                {
                    "sensor_id": sensor.sensor_id,
                    "status": "UNAVAILABLE",
                    "reason": "Sensor is outside the regional comparison radius",
                    "distance_from_anchor_km": distance,
                }
            )
            continue
        drop = sensor.baseline_cn0_db_hz - sensor.observed_cn0_db_hz
        records.append(
            {
                "sensor_id": sensor.sensor_id,
                "independence_group": sensor.independence_group,
                "calibration_reference": sensor.calibration_reference,
                "frequency_band": sensor.frequency_band,
                "timestamp": sensor.timestamp.isoformat(),
                "measurement_age_seconds": measurement_age,
                "observed_cn0_db_hz": sensor.observed_cn0_db_hz,
                "baseline_cn0_db_hz": sensor.baseline_cn0_db_hz,
                "observed_drop_db": drop,
                "allowed_drop_db": sensor.allowed_drop_db,
                "sample_count": sensor.sample_count,
                "status": (
                    "DEGRADED"
                    if drop > sensor.allowed_drop_db
                    else "WITHIN_SENSOR_BASELINE"
                ),
            }
        )
    usable = [record for record in records if record["status"] != "UNAVAILABLE"]
    groups = {record["independence_group"].casefold() for record in usable}
    if len(groups) < 2:
        status = "UNAVAILABLE"
        reason = "At least two time-aligned, nearby, independently calibrated sensor groups are required"
    elif any(record["status"] == "DEGRADED" for record in usable):
        status = "DEGRADED"
        reason = "One or more sensors exceeded their supplied C/N0 drop bound"
    else:
        status = "NO_DEGRADATION_OBSERVED"
        reason = (
            "No supplied sensor exceeded its own C/N0 drop bound during this comparison"
        )
    return {
        "status": status,
        "reason": reason,
        "usable_sensor_count": len(usable),
        "independent_group_count": len(groups),
        "measurements": records,
        "interpretation": "Measured signal degradation only; this does not establish GNSS interference, spoofing, cause, or aircraft impact.",
        "limitations": [
            "Sensor independence, calibration, baselines, and provenance are caller-supplied and are not authenticated by AirGuard.",
            "A healthy measurement does not rule out GNSS interference outside the sensor's band, location, or time window.",
        ],
    }


def source_consistency(request: SourceCheckRequest) -> dict[str, Any]:
    rows = request.observations
    base = rows[0]
    comparisons = []
    for row in rows[1:]:
        age = abs((row.timestamp - base.timestamp).total_seconds())
        if age > request.max_age_seconds:
            comparisons.append(
                {
                    "source_id": row.source_id,
                    "status": "UNAVAILABLE",
                    "reason": "Observation is not time aligned",
                    "age_seconds": age,
                }
            )
            continue
        distance = haversine_distance(
            base.latitude, base.longitude, row.latitude, row.longitude
        )
        comparisons.append(
            {
                "source_id": row.source_id,
                "independence_group": row.independence_group,
                "status": (
                    "CONFLICT" if distance > request.max_separation_km else "CONSISTENT"
                ),
                "distance_km": distance,
                "threshold_km": request.max_separation_km,
                "age_seconds": age,
            }
        )
    aligned_groups = {base.independence_group.casefold()} | {
        item["independence_group"].casefold()
        for item in comparisons
        if item["status"] != "UNAVAILABLE"
    }
    independent = len(aligned_groups) >= 2
    return {
        "status": (
            "UNAVAILABLE"
            if not independent
            else (
                "CONFLICT"
                if any(item["status"] == "CONFLICT" for item in comparisons)
                else "CONSISTENT"
            )
        ),
        "icao24": base.icao24.lower(),
        "baseline": base.model_dump(mode="json"),
        "comparisons": comparisons,
        "independent_group_count": len(aligned_groups),
        "interpretation": "Agreement between self-declared source groups is corroboration only when their provenance and independence are externally established; this API does not certify either.",
        "missing_evidence": (
            ["At least two time-aligned independent source groups are required"]
            if not independent
            else []
        ),
    }


def regional_cooccurrence(
    rows: list[dict[str, Any]],
    radius_km: float = 100,
    window_seconds: float = 120,
    minimum_aircraft: int = 2,
) -> dict[str, Any]:
    """Group flagged observations across aircraft; no causal GNSS inference."""
    flagged = [
        row
        for row in rows
        if row.get("rule_flags")
        and any(value is True for value in row["rule_flags"].values())
    ]
    events = []
    seen: set[tuple[str, ...]] = set()
    for anchor in flagged:
        nearby = [
            row
            for row in flagged
            if row["icao24"] != anchor["icao24"]
            and abs((row["timestamp"] - anchor["timestamp"]).total_seconds())
            <= window_seconds
            and haversine_distance(
                row["latitude"],
                row["longitude"],
                anchor["latitude"],
                anchor["longitude"],
            )
            <= radius_km
        ]
        members = [anchor] + nearby
        aircraft = tuple(sorted({row["icao24"] for row in members}))
        if len(aircraft) < minimum_aircraft or aircraft in seen:
            continue
        seen.add(aircraft)
        events.append(
            {
                "aircraft": list(aircraft),
                "observation_ids": [row["observation_id"] for row in members],
                "start": min(row["timestamp"] for row in members).isoformat(),
                "end": max(row["timestamp"] for row in members).isoformat(),
                "center": {
                    "latitude": anchor["latitude"],
                    "longitude": anchor["longitude"],
                },
                "rule_flags": sorted(
                    {
                        name
                        for row in members
                        for name, flag in row["rule_flags"].items()
                        if flag is True
                    }
                ),
                "interpretation": "Co-occurring behavior anomalies; shared cause is unverified",
            }
        )
    return {
        "events": events,
        "flagged_observation_count": len(flagged),
        "gnss_interference_status": "UNAVAILABLE",
        "gnss_interference_reason": "No independent GNSS interference measurements or receiver-level telemetry are present",
        "limitations": [
            "Co-occurrence can arise from feed outages, shared processing errors, or ordinary traffic patterns; it is not proof of a coordinated attack."
        ],
    }
