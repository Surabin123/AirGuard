"""Read-only explanations from persisted AirGuard alert evidence.

This module never re-runs a rule with today's configuration. A historical
threshold is reported only when the detector saved it with the alert.
"""

from __future__ import annotations

from typing import Any

from app.models import AircraftAssessment, AircraftState, Alert

RULES = {
    "position_jump": ("rule_position_jump", "Position displacement"),
    "duplicate_icao": ("rule_duplicate_icao", "Duplicate ICAO"),
    "climb_rate": ("rule_climb_rate", "Vertical rate"),
    "alt_vel_mismatch": ("rule_alt_vel_mismatch", "Altitude / velocity consistency"),
    "low_signal_confidence": (
        "rule_low_signal_confidence",
        "Navigation integrity and displacement",
    ),
    "trajectory_turn": ("rule_trajectory_turn", "Trajectory turn rate"),
}


def _time(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _number(value: Any) -> int | float | None:
    return (
        value
        if isinstance(value, (int, float)) and not isinstance(value, bool)
        else None
    )


def _measurement(
    field: str,
    value: Any,
    unit: str,
    operator: str,
    threshold: Any,
    inferred: bool = False,
) -> dict[str, Any]:
    return {
        "field": field,
        "observed_value": _number(value),
        "value_state": (
            "UNAVAILABLE"
            if _number(value) is None
            else "INFERRED" if inferred else "OBSERVED"
        ),
        "unit": unit,
        "operator": operator,
        "threshold": _number(threshold),
        "threshold_state": (
            "OBSERVED" if _number(threshold) is not None else "UNAVAILABLE"
        ),
    }


def _rule_measurements(
    name: str,
    state: AircraftState | None,
    evidence: dict[str, Any],
    config: dict[str, Any],
) -> list[dict[str, Any]]:
    observed = (
        set((state.data_quality or {}).get("observed_fields") or [])
        if state is not None
        else set()
    )
    if name == "position_jump":
        return [
            _measurement(
                "implied_speed_kmh",
                evidence.get("implied_speed_kmh"),
                "km/h",
                ">",
                config.get("max_implied_speed_kmh"),
                inferred=True,
            )
        ]
    if name == "trajectory_turn":
        return [
            _measurement(
                "turn_rate_deg_s",
                evidence.get("turn_rate_deg_s"),
                "deg/s",
                ">",
                config.get("max_turn_rate_deg_s"),
                inferred=True,
            )
        ]
    if name == "duplicate_icao":
        return [
            _measurement(
                "distance_km",
                evidence.get("distance_km"),
                "km",
                ">",
                config.get("duplicate_icao_dist_km"),
                inferred=True,
            )
        ]
    if name == "climb_rate":
        value = (
            evidence.get("abs_vertical_rate_ms")
            if "vertical_rate" in observed
            else None
        )
        if (
            value is None
            and state is not None
            and "vertical_rate" in observed
            and state.vertical_rate_ms is not None
        ):
            value = abs(state.vertical_rate_ms)
        return [
            _measurement(
                "abs_vertical_rate_ms",
                value,
                "m/s",
                ">",
                config.get("max_vertical_rate_ms"),
            )
        ]
    if name == "low_signal_confidence":
        return [
            _measurement(
                "reported_nic",
                evidence.get("reported_nic"),
                "NIC",
                "<",
                config.get("min_reliable_nic"),
            ),
            _measurement(
                "distance_km",
                evidence.get("distance_km"),
                "km",
                ">",
                config.get("min_confidence_jump_km"),
                inferred=True,
            ),
        ]
    if name == "alt_vel_mismatch" and state is not None:
        if state.on_ground:
            return [
                _measurement(
                    "altitude_m",
                    state.altitude_m if "altitude" in observed else None,
                    "m",
                    ">",
                    config.get("max_ground_altitude_m"),
                ),
                _measurement(
                    "velocity_ms",
                    state.velocity_ms if "velocity" in observed else None,
                    "m/s",
                    ">",
                    config.get("max_ground_speed_ms"),
                ),
            ]
        return [
            _measurement(
                "altitude_m",
                state.altitude_m if "altitude" in observed else None,
                "m",
                "<=",
                0,
            ),
            _measurement(
                "velocity_ms",
                state.velocity_ms if "velocity" in observed else None,
                "m/s",
                "<",
                config.get("min_flight_speed_ms"),
            ),
        ]
    return []


def _crosses_boundary(
    name: str, measurements: list[dict[str, Any]], state: AircraftState | None
) -> bool | None:
    outcomes = []
    for item in measurements:
        value, threshold = item["observed_value"], item["threshold"]
        if value is None or threshold is None:
            return None
        outcomes.append(
            {">": value > threshold, "<": value < threshold, "<=": value <= threshold}[
                item["operator"]
            ]
        )
    if not outcomes:
        return None
    if name == "alt_vel_mismatch" and state is not None and state.on_ground:
        return any(outcomes)
    return all(outcomes)


def _observation(row: AircraftState, trigger_id: int) -> dict[str, Any]:
    quality = row.data_quality or {}
    return {
        "id": row.id,
        "timestamp": _time(row.received_at),
        "role": "TRIGGER" if row.id == trigger_id else "CONTEXT",
        "source": row.source,
        "is_synthetic": row.is_synthetic,
        "icao24": row.icao24,
        "callsign": row.callsign,
        "latitude": row.latitude,
        "longitude": row.longitude,
        "altitude_m": (
            row.altitude_m if "altitude" in quality.get("observed_fields", []) else None
        ),
        "velocity_ms": (
            row.velocity_ms
            if "velocity" in quality.get("observed_fields", [])
            else None
        ),
        "vertical_rate_ms": (
            row.vertical_rate_ms
            if "vertical_rate" in quality.get("observed_fields", [])
            else None
        ),
        "on_ground": (
            row.on_ground if "on_ground" in quality.get("observed_fields", []) else None
        ),
        "observed_fields": quality.get("observed_fields", []),
        "missing_fields": quality.get("missing_fields", []),
        "reference": f"aircraft_states:{row.id}",
    }


def explain_alert(
    alert: Alert,
    state: AircraftState | None,
    assessment: AircraftAssessment | None,
    observations: list[AircraftState],
    replay_run_ids: list[int] | None = None,
    case_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Explain one persisted alert without mutating or embellishing source data."""
    wrapper = alert.shap_explanation if isinstance(alert.shap_explanation, dict) else {}
    saved = wrapper.get("evidence") if isinstance(wrapper.get("evidence"), dict) else {}
    rule_evidence = (
        saved.get("rule_flags") if isinstance(saved.get("rule_flags"), dict) else {}
    )
    config = (
        saved.get("rule_config") if isinstance(saved.get("rule_config"), dict) else {}
    )
    signals = (
        assessment.signals
        if assessment and isinstance(assessment.signals, dict)
        else {}
    )
    assessed_flags = (
        signals.get("rule_flags") if isinstance(signals.get("rule_flags"), dict) else {}
    )
    flagged = set(alert.rule_flags or [])
    quality = (
        state.data_quality if state and isinstance(state.data_quality, dict) else {}
    )
    observed_fields = set(quality.get("observed_fields") or [])
    missing_fields = set(quality.get("missing_fields") or [])
    rules = []
    supporting = []
    conflicting = []
    unavailable = []
    if state is None:
        unavailable.append("The referenced aircraft observation is unavailable.")
    if assessment is None:
        unavailable.append(
            "The detector assessment for this observation is unavailable."
        )
    if not config:
        unavailable.append(
            "Historical rule thresholds were not saved with this alert; current settings cannot establish the thresholds used then."
        )

    for name, (rule_id, title) in RULES.items():
        evidence = (
            rule_evidence.get(name) if isinstance(rule_evidence.get(name), dict) else {}
        )
        measurements = _rule_measurements(name, state, evidence, config)
        persisted_flag = assessed_flags.get(name)
        triggered = rule_id in flagged
        crossed = _crosses_boundary(name, measurements, state)
        if triggered and (persisted_flag is False or crossed is False):
            evidence_state = "CONFLICTING_EVIDENCE"
            outcome = "CONFLICTING"
            conflicting.append(
                f"{title}: stored alert flag disagrees with the persisted assessment or saved measurements and threshold."
            )
        elif not triggered and persisted_flag is False and crossed is True:
            evidence_state = "CONFLICTING_EVIDENCE"
            outcome = "CONFLICTING"
            conflicting.append(
                f"{title}: saved measurements cross the historical boundary, but the persisted assessment says this check passed."
            )
        elif triggered:
            evidence_state = "OBSERVED" if crossed is True else "INSUFFICIENT_EVIDENCE"
            outcome = "FLAG"
            supporting.append(f"{title} has a stored alert rule flag.")
        elif persisted_flag is False:
            evidence_state = "OBSERVED" if crossed is False else "INSUFFICIENT_EVIDENCE"
            outcome = "PASS"
            conflicting.append(
                f"{title} did not cross its assessed rule boundary. This does not disprove another anomaly."
            )
        else:
            evidence_state = "UNAVAILABLE"
            outcome = "UNAVAILABLE"

        if name == "position_jump" and not evidence:
            unavailable.append(
                "Position displacement cannot be explained without a previous usable report."
            )
        if name == "trajectory_turn" and not evidence:
            unavailable.append(
                "A trajectory turn estimate requires three comparable moving positions."
            )
        if name == "duplicate_icao":
            unavailable.append(
                "Independent same-time receiver reports are not stored for duplicate-ICAO verification."
            )
        if name == "low_signal_confidence" and (
            state is None or state.reported_nic is None
        ):
            unavailable.append(
                "Documented navigation-integrity (NIC) evidence is absent from this observation."
            )
        if name == "climb_rate" and "vertical_rate" not in observed_fields:
            unavailable.append(
                "Vertical rate was not observed; a stored placeholder must not be interpreted as a measured rate."
            )
        if name == "alt_vel_mismatch" and not {
            "altitude",
            "velocity",
            "on_ground",
        }.issubset(observed_fields):
            unavailable.append(
                "Altitude, velocity, or ground state was not observed for a complete consistency assessment."
            )
        if triggered and any(m["threshold"] is None for m in measurements):
            unavailable.append(
                f"{title}: the historical comparison threshold is unavailable."
            )
        rules.append(
            {
                "rule_id": rule_id,
                "title": title,
                "outcome": outcome,
                "evidence_state": evidence_state,
                "measurements": measurements,
                "persisted_evidence": evidence,
                "observation_id": state.id if state else None,
                "interpretation": (
                    "A heuristic boundary was crossed; the cause cannot be determined from this rule alone."
                    if triggered
                    else (
                        "This check did not flag the observation; it is not proof of normal behavior."
                        if outcome == "PASS"
                        else "This rule cannot be assessed from the persisted evidence."
                    )
                ),
            }
        )

    unsupported = sorted(flagged - {rule_id for rule_id, _ in RULES.values()})
    for rule_id in unsupported:
        unavailable.append(
            f"Unsupported alert flag {rule_id}; no rule-specific explanation is available."
        )
    if not flagged:
        unavailable.append(
            "No deterministic rule flag is stored; the alert may have come from a combined detector signal."
        )
    if alert.ensemble_score is None:
        unavailable.append("Ensemble score is unavailable for this alert.")
    if alert.autoencoder_score is None:
        unavailable.append("Autoencoder score is unavailable for this alert.")
    unavailable.append(
        "Calibrated receiver timing and independent source corroboration are not available in this record."
    )
    for field in sorted(missing_fields):
        unavailable.append(
            f"Source field {field} was missing from the triggering observation."
        )

    ordered = sorted(observations, key=lambda row: (row.received_at, row.id))
    if state and all(row.id != state.id for row in ordered):
        ordered.append(state)
        ordered.sort(key=lambda row: (row.received_at, row.id))
    timeline = [_observation(row, alert.aircraft_state_id) for row in ordered]
    severity = (
        "HIGH"
        if alert.combined_risk_score >= 0.8
        else "MEDIUM" if alert.combined_risk_score >= 0.65 else "LOW"
    )
    return {
        "alert_id": alert.id,
        "icao24": alert.icao24,
        "callsign": state.callsign if state else None,
        "detected_at": _time(alert.detected_at),
        "observation_timestamp": _time(state.received_at) if state else None,
        "trigger_observation_id": alert.aircraft_state_id,
        "is_synthetic": alert.is_synthetic,
        "source": state.source if state else None,
        "detector_version": saved.get("detector_version")
        or (assessment.detector_version if assessment else None),
        "heuristic_risk_index": alert.combined_risk_score,
        "severity": severity,
        "severity_basis": "Triage category from the stored heuristic risk index; not a calibrated probability or attack classification.",
        "assessment_status": saved.get("assessment_status")
        or (assessment.status if assessment else None),
        "summary": alert.reason_text,
        "evidence_state": (
            "INSUFFICIENT_EVIDENCE"
            if state is None
            else (
                "CONFLICTING_EVIDENCE"
                if any(rule["outcome"] == "CONFLICTING" for rule in rules)
                else "OBSERVED" if supporting else "INSUFFICIENT_EVIDENCE"
            )
        ),
        "rules": rules,
        "supporting_evidence": supporting,
        "conflicting_evidence": conflicting,
        "unavailable_evidence": list(dict.fromkeys(unavailable)),
        "timeline": timeline,
        "replay_run_ids": replay_run_ids or [],
        "case_ids": case_ids or [],
        "interpretation": "These observations support a heuristic review. They cannot distinguish spoofing from feed errors, unusual operation, or other benign causes without independent evidence.",
        "additional_evidence_needed": [
            "Independent time-aligned receiver reports",
            "Documented source integrity fields where available",
            "Corroborated flight route or operational context",
        ],
        "provenance": {
            "alert_reference": f"alerts:{alert.id}",
            "observation_reference": f"aircraft_states:{alert.aircraft_state_id}",
            "assessment_reference": (
                f"aircraft_assessments:{assessment.id}" if assessment else None
            ),
        },
    }
