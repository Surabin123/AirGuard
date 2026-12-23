"""Live provider normalization keeps source and units explicit."""

import httpx
import pytest

from app.ingestion.sources import AdsbLolAreaSource


@pytest.mark.asyncio
async def test_adsb_lol_area_source_converts_live_observations(monkeypatch):
    async def no_wait(_seconds):
        return None

    monkeypatch.setattr("app.ingestion.sources.asyncio.sleep", no_wait)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.adsb.lol"
        return httpx.Response(
            200,
            json={
                "now": 1798030000000,
                "ac": [
                    {
                        "hex": "801234",
                        "flight": "IGO123",
                        "lat": 28.6,
                        "lon": 77.2,
                        "alt_baro": 10000,
                        "gs": 200,
                        "track": 90,
                        "baro_rate": 500,
                        "seen": 2,
                        "seen_pos": 3,
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        response, records = await AdsbLolAreaSource().fetch(client, "", {})

    assert response.status_code == 200
    assert len(records) == 1
    assert records[0]["source"] == "adsb.lol"
    assert records[0]["baro_altitude"] == pytest.approx(3048)
    assert records[0]["velocity"] == pytest.approx(102.8888)
    assert records[0]["last_contact"] == 1798029998
