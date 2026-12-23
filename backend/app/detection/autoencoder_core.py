from typing import Any

# --- Trilateration Plausibility Check ---


def check_trilateration_plausibility(
    aircraft_lat: float, aircraft_lon: float, sensors: list[str]
) -> tuple[None, str, dict[str, Any]]:
    """Return unavailable until calibrated, time-synchronized receiver observations exist.

    OpenSky's public state vector may include sensor identifiers, but AirGuard does not
    have an authorized station registry or per-receiver timing/range observations. A
    location-only station lookup cannot establish multilateration or receiver consistency.
    """
    return (
        None,
        "unavailable",
        {
            "reason": "No calibrated receiver observations are configured.",
            "receiver_ids_supplied": len(sensors or []),
            "receiver_geometry_available": False,
        },
    )


# --- Combined Scoring Logic ---


def combine_scores(
    rule_flags: list[bool | None],
    ensemble_score: float | None,
    autoencoder_score: float | None,
    trilateration_consistency: float | None,
    threshold: float = 0.7,
) -> tuple[float | None, bool]:
    """Fuse only available evidence; missing models/receivers contribute no fabricated pass."""
    assessed_rules = [flag for flag in rule_flags if flag is not None]
    weighted_signals = []
    if assessed_rules:
        weighted_signals.append((0.40, 1.0 if any(assessed_rules) else 0.0))
    if ensemble_score is not None:
        weighted_signals.append((0.30, float(ensemble_score)))
    if autoencoder_score is not None:
        weighted_signals.append((0.20, float(autoencoder_score)))
    if trilateration_consistency is not None:
        weighted_signals.append((0.10, 1.0 - float(trilateration_consistency)))

    if not weighted_signals:
        return None, False
    total_weight = sum(weight for weight, _ in weighted_signals)
    combined_risk = (
        sum(weight * score for weight, score in weighted_signals) / total_weight
    )
    combined_risk = min(1.0, max(0.0, combined_risk))
    return combined_risk, combined_risk >= threshold


def compute_evidence_confidence(
    rule_flags: list[bool | None],
    ensemble_score: float | None,
    autoencoder_score: float | None,
    trilateration_consistency: float | None,
) -> tuple[float, list[str]]:
    """Computes evidence confidence/coverage as the proportion of the intended evidence stack available."""
    assessed_rules = [flag for flag in rule_flags if flag is not None]
    available_weight = 0.0
    unavailable_reasons: list[str] = []

    if assessed_rules:
        available_weight += 0.40

    if ensemble_score is not None:
        available_weight += 0.30
    else:
        unavailable_reasons.append("Ensemble model features not fully available")

    if autoencoder_score is not None:
        available_weight += 0.30
    else:
        unavailable_reasons.append(
            "Autoencoder history accumulating (< 5 observations)"
        )

    if trilateration_consistency is not None:
        pass
    else:
        unavailable_reasons.append("Independent receiver observations unavailable")

    confidence = round(min(1.0, max(0.0, available_weight)), 2)
    if (
        assessed_rules
        and ensemble_score is not None
        and autoencoder_score is not None
        and trilateration_consistency is not None
    ):
        confidence = 1.0
        unavailable_reasons = []

    return confidence, unavailable_reasons
