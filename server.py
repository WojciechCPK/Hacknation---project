# Uruchomienie:  uv run uvicorn server:app --reload
import time
from fastapi.responses import JSONResponse
#from dane import DzialkaNieZnaleziona, ZrodloNiedostepne


from fastapi import FastAPI, Request as HttpRequest
from fastapi.responses import JSONResponse

from limiters import SlidingWindowLogLimiter
from model import RateLimiterConfig, Request

app = FastAPI()
limiter = SlidingWindowLogLimiter(RateLimiterConfig(limit=5, okno_s=10.0))


@app.middleware("http")
async def rate_limit(http_req: HttpRequest, call_next):
    client_id = http_req.client.host if http_req.client else "unknown"
    teraz = time.monotonic()
    req = Request(client_id, teraz, http_req.url.path)

    if not limiter.czy_dozwolone(req):
        return JSONResponse(
            status_code=429,
            content={"detail": "Too Many Requests"},
            headers={"X-RateLimit-Remaining": "0"},
        )

    response = await call_next(http_req)
    response.headers["X-RateLimit-Remaining"] = str(limiter.pozostalo(client_id, teraz))
    return response



from datetime import date, timedelta
from fastapi import HTTPException
from algorytmDEC import WaterDecisionEngine


@app.get("/api/analiza")
async def analiza(uprawa: str, teryt: str | None = None,
                  lat: float | None = None, lon: float | None = None,
                  data: date | None = None, nawadnianie: bool = False):
    dzis = date.today()
    data = data or dzis

    if not teryt and (lat is None or lon is None):
        raise HTTPException(400, "Podaj numer działki albo wskaż punkt na mapie")
    if uprawa not in WaterDecisionEngine.CROP_PROFILES:
        raise HTTPException(400, f"Nieznana uprawa: {uprawa}")
    if data > dzis:
        raise HTTPException(400, "Data analizy nie może być z przyszłości")
    if data < dzis - timedelta(days=3650):
        raise HTTPException(400, "Data analizy musi mieścić się w ostatnich 10 latach")

    # # dopiero tu pobieranie danych i silnik
    #     # --- 2. Działka z ULDK (najpierw, bo reszta potrzebuje jej współrzędnych) ---
    # geom, teryt_found = await pobierz_dzialke(app.state.http, teryt, lat, lon)
    # srodek = geom.centroid          # punkt (lon, lat), dla którego pytamy o dane

    # # --- 3. Pozostałe dane naraz (równolegle) ---
    # meteo, gleba, teren, cieki, satelita = await asyncio.gather(
    #     pobierz_meteo(app.state.http, srodek.y, srodek.x, data),
    #     pobierz_glebe(app.state.http, srodek.y, srodek.x),
    #     pobierz_teren(app.state.http, geom),
    #     pobierz_cieki(app.state.http, geom),
    #     pobierz_satelite(geom, data),
    # )

    # # --- 4. Wypełnienie danych wejściowych silnika ---
    # wejscie = ParcelInputData(
    #     parcel_id=teryt_found,
    #     analysis_date=data,
    #     crop_type=uprawa,
    #     precip_30d_mm=meteo["opad_30d"],
    #     et0_30d_mm=meteo["et0_30d"],
    #     precip_10yr_avg_mm=meteo["opad_10lat"],
    #     forecast_precip_7d_mm=meteo["opad_7d"],
    #     soil_awc_mm=gleba,                # None, jeśli SoilGrids nie odpowiedział
    #     slope_deg=teren,
    #     distance_to_ditch_m=cieki,
    #     ndvi_current=satelita["ndvi"],
    #     ndwi_current=satelita["ndwi"],
    #     ndvi_10yr_mean=satelita["ndvi_10lat"],
    #     has_irrigation_infra=nawadnianie,
    # )

    # # --- 5. Silnik decyzyjny (twój algorytmDEC.py) ---
    # raport = WaterDecisionEngine().evaluate_parcel(wejscie)

    # # --- 6. Odpowiedź dla strony ---
    # return JSONResponse(
    #     status_code=200,
    #     content={
    #         "dzialka": {"teryt": teryt_found, "geometria": mapping(geom)},
    #         "uprawa": uprawa,
    #         "data_analizy": data.isoformat(),
    #         "ocena": {
    #             "ryzyko_suszy": raport.drought_risk_level,
    #             "bilans_wodny_30d_mm": raport.water_balance_30d_mm,
    #             "podatnosc_historyczna": raport.historical_vulnerability,
    #             "uzasadnienie": raport.status_justifications,
    #         },
    #         "rekomendacje": {
    #             "retencyjne": raport.retention_recommendations,
    #             "agrotechniczne": raport.agrotech_recommendations,
    #             "nawadnianie": raport.irrigation_recommendation,
    #         },
    #         "zrodla": raport.data_sources_used,
    #         "ograniczenia": raport.limitations_and_uncertainty,
    #     },
    # )


# @app.exception_handler(DzialkaNieZnaleziona)
# async def _404(request, exc):
#     return JSONResponse(status_code=404, content={"detail": str(exc)})


# @app.exception_handler(ZrodloNiedostepne)
# async def _502(request, exc):
#     return JSONResponse(status_code=502, content={"detail": str(exc)})

