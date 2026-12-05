"""Provider adapters for live surveillance feeds.

Adapters own provider-specific transport and wire-format handling. The
ingestion service can consume any adapter that returns canonical observations.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Protocol

import httpx

from app.ingestion.opensky_auth import opensky_auth


class SurveillanceSource(Protocol):
    name: str

    async def fetch(
        self, client: httpx.AsyncClient, url: str, params: dict[str, Any]
    ) -> tuple[httpx.Response, list[dict[str, Any]]]:
        """Return the raw response for telemetry and canonical observations."""


class OpenSkyStateVectorSource:
    """Translate OpenSky's indexed state vectors into named observations."""

    name = "opensky"
    FIELDS = (
        "icao24",
        "callsign",
        "origin_country",
        "time_position",
        "last_contact",
        "longitude",
        "latitude",
        "baro_altitude",
        "on_ground",
        "velocity",
        "true_track",
        "vertical_rate",
        "sensors",
        "geo_altitude",
        "squawk",
        "spi",
        "position_source",
        "category",
    )

    @classmethod
    def decode(cls, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, Mapping):
            raise ValueError("OpenSky returned a non-object response")
        if "states" not in payload:
            raise ValueError("OpenSky response is missing the required states field")
        vectors = payload["states"]
        if vectors is None:
            return []
        if not isinstance(vectors, Sequence) or isinstance(vectors, (str, bytes)):
            raise ValueError("OpenSky returned an unexpected states shape")
        result = []
        for vector in vectors:
            if not isinstance(vector, Sequence) or isinstance(vector, (str, bytes)):
                continue
            result.append(
                {
                    field: vector[i] if i < len(vector) else None
                    for i, field in enumerate(cls.FIELDS)
                }
            )
        return result

    async def fetch(
        self, client: httpx.AsyncClient, url: str, params: dict[str, Any]
    ) -> tuple[httpx.Response, list[dict[str, Any]]]:
        response = await opensky_auth.request(client, "GET", url, params=params)
        records = self.decode(response.json()) if response.status_code == 200 else []
        return response, records


class AdsbLolSource:
    """On-demand ADSB.lol lookup normalized to an AirGuard position record.

    This provider cross-check is not assumed to be statistically independent
    from OpenSky because receiver coverage may overlap.
    """

    name = "adsb.lol"
    BASE_URL = "https://api.adsb.lol/v2/hex"

    @classmethod
    def decode(cls, payload: Any, requested_icao24: str) -> dict[str, Any] | None:
        if not isinstance(payload, Mapping):
            raise ValueError("ADSB.lol returned a non-object response")
        aircraft = payload.get("ac")
        if not isinstance(aircraft, Sequence) or isinstance(aircraft, (str, bytes)):
            raise ValueError("ADSB.lol response is missing its aircraft list")
        try:
            provider_now_ms = float(payload["now"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(
                "ADSB.lol response is missing a valid provider timestamp"
            ) from exc
        if not math.isfinite(provider_now_ms) or provider_now_ms <= 0:
            raise ValueError("ADSB.lol provider timestamp is invalid")

        wanted = requested_icao24.lower()
        candidates: list[tuple[float, Mapping[str, Any]]] = []
        for row in aircraft:
            if (
                not isinstance(row, Mapping)
                or str(row.get("hex", "")).strip().lower() != wanted
            ):
                continue
            try:
                seen_position_seconds = float(row["seen_pos"])
                latitude = float(row["lat"])
                longitude = float(row["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            if (
                not all(
                    math.isfinite(value)
                    for value in (seen_position_seconds, latitude, longitude)
                )
                or seen_position_seconds < 0
                or not -90 <= latitude <= 90
                or not -180 <= longitude <= 180
            ):
                continue
            candidates.append((seen_position_seconds, row))
        if not candidates:
            return None

        seen_position_seconds, row = min(candidates, key=lambda item: item[0])
        timestamp = datetime.fromtimestamp(
            provider_now_ms / 1000 - seen_position_seconds, timezone.utc
        )
        altitude = row.get("alt_baro")
        try:
            altitude_m = (
                float(altitude) * 0.3048 if altitude not in (None, "ground") else None
            )
        except (TypeError, ValueError):
            altitude_m = None
        return {
            "icao24": wanted,
            "provider": cls.name,
            "timestamp": timestamp,
            "latitude": float(row["lat"]),
            "longitude": float(row["lon"]),
            "altitude_m": altitude_m,
            "position_age_seconds": seen_position_seconds,
            "provider_now_ms": int(provider_now_ms),
        }

    async def fetch(
        self, client: httpx.AsyncClient, icao24: str
    ) -> dict[str, Any] | None:
        response = await client.get(f"{self.BASE_URL}/{icao24.lower()}")
        response.raise_for_status()
        return self.decode(response.json(), icao24)
