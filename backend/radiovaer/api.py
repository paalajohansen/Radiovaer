"""HTTP-API og statisk frontend for Radiovær."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles

from . import model
from .geocode import Geocoder, to_locator
from .swpc import SwpcClient

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


def create_app(swpc: SwpcClient | None = None, geocoder: Geocoder | None = None) -> FastAPI:
    app = FastAPI(title="Radiovær", version="0.1.0")
    swpc = swpc or SwpcClient()
    geocoder = geocoder or Geocoder()

    @app.get("/api/indices")
    def indices():
        idx = swpc.get()
        data = idx.to_json()
        data["ssn"] = round(model.ssn_from_sfi(idx.sfi))
        return data

    @app.get("/api/search")
    def search(q: str = Query(..., min_length=1, max_length=100)):
        try:
            return {"results": geocoder.search(q)}
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"Stedsoppslag feilet: {e}") from e

    @app.get("/api/forecast")
    def forecast(
        lat: float = Query(..., ge=-90, le=90),
        lon: float = Query(..., ge=-180, le=180),
        hours: int = Query(48, ge=1, le=72),
        sfi: float | None = Query(None, ge=60, le=400, description="Overstyr solfluks (hva-hvis)"),
        kp: float | None = Query(None, ge=0, le=9, description="Overstyr Kp for hele perioden"),
    ):
        idx = swpc.get()
        use_sfi = sfi if sfi is not None else idx.sfi
        kp_at = (lambda _t: kp) if kp is not None else idx.kp_at
        now = datetime.now(timezone.utc)
        return {
            "location": {
                "lat": lat, "lon": lon,
                "locator": to_locator(lat, lon),
                "geomag_lat": round(model.geomag_lat(lat, lon), 1),
            },
            "indices": {
                "sfi": use_sfi,
                "ssn": round(model.ssn_from_sfi(use_sfi)),
                "kp_now": kp if kp is not None else idx.kp_now,
                "overridden": sfi is not None or kp is not None,
                "source": idx.source,
                "fetched_at": idx.fetched_at,
            },
            "bands": [{"name": b.name, "mhz": b.mhz} for b in model.BANDS],
            "paths": [{"id": p.id, "name": p.name} for p in model.PATHS],
            "hours": model.forecast(lat, lon, now, hours, use_sfi, kp_at),
        }

    @app.get("/data/indices.json", include_in_schema=False)
    def static_indices():
        # Samme fil som GitHub Actions skriver når siden publiseres statisk.
        return indices()

    if FRONTEND.is_dir():
        app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")

    return app


app = create_app()
