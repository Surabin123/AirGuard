"""Provider cross-check fixtures are mocked; they are not real aircraft data."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.ingestion.sources import AdsbLolSource
from app.provider_corroboration import compare_provider_positions

NOW = datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc)


def provider_payload(*, hex_code="a1b2c3", seen_pos=2, lat=20.0, lon=77.0):
    return {
        "now": int(NOW.timestamp() * 1000),
        "ac": [
            {
                "hex": hex_code,
                "seen_pos": seen_pos,
                "lat": lat,
                "lon": lon,
                "alt_baro": 10000,
            }
        ],
    }


def local_position(timestamp=NOW - timedelta(seconds=2), lat=20.0, lon=77.0):
    return {
        "icao24": "a1b2c3",
        "source": "opensky_live",
        "timestamp": timestamp,
        "latitude": lat,
        "longitude": lon,
    }


def test_adsb_lol_decoder_normalizes_position_time_and_altitude():
    decoded = AdsbLolSource.decode(provider_payload(), "A1B2C3")
    assert decoded is not None
    assert decoded["provider"] == "adsb.lol"
    assert decoded["timestamp"] == NOW - timedelta(seconds=2)
    assert decoded["altitude_m"] == pytest.approx(3048)


def test_adsb_lol_decoder_rejects_wrong_shape_and_skips_missing_position():
    with pytest.raises(ValueError, match="non-object"):
        AdsbLolSource.decode([], "a1b2c3")
    assert (
        AdsbLolSource.decode({"now": int(NOW.timestamp() * 1000), "ac": []}, "a1b2c3")
        is None
    )
    assert AdsbLolSource.decode(provider_payload(hex_code="d4e5f6"), "a1b2c3") is None
    assert AdsbLolSource.decode(provider_payload(lat=100), "a1b2c3") is None


def test_provider_cross_check_reports_consistency_conflict_and_unavailable():
    aligned = AdsbLolSource.decode(provider_payload(), "a1b2c3")
    assert (
        compare_provider_positions(local_position(), aligned, now=NOW)["status"]
        == "CONSISTENT"
    )

    distant = AdsbLolSource.decode(provider_payload(lat=21), "a1b2c3")
    assert (
        compare_provider_positions(local_position(), distant, now=NOW)["status"]
        == "CONFLICT"
    )

    stale_local = local_position(timestamp=NOW - timedelta(minutes=10))
    assert (
        compare_provider_positions(stale_local, aligned, now=NOW)["status"]
        == "UNAVAILABLE"
    )
    assert (
        compare_provider_positions(local_position(), None, now=NOW)["status"]
        == "UNAVAILABLE"
    )


@pytest.mark.asyncio
async def test_adsb_lol_source_uses_hex_endpoint_and_parses_response():
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=provider_payload())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await AdsbLolSource().fetch(client, "A1B2C3")

    assert seen == ["https://api.adsb.lol/v2/hex/a1b2c3"]
    assert result is not None and result["icao24"] == "a1b2c3"
