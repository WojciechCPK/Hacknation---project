# Uruchomienie:  uv run uvicorn server:app --reload   ->  http://localhost:8000
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException, Request as HttpRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from shapely import wkt
from shapely.geometry import mapping

from algorytmDEC import ParcelInputData, WaterDecisionEngine
from data_extractor import Dane_Dzialki, Dane_Meteorologiczne
from databases import AnalizaDzialki, zapisz_do_bazy
from gis_extractors import (Dane_Glebowe, Dane_Hydrologiczne,
                            Dane_RzezbyTerenu, Dane_Satelitarne)
from limiters import SlidingWindowLogLimiter
from model import RateLimiterConfig, Request

app = FastAPI(title="Asystent wody na działce")
limiter = SlidingWindowLogLimiter(RateLimiterConfig(limit=5, okno_s=10.0))
FOLDER = Path(__file__).parent

# Przybliżona pojemność wodna użyteczna (AWC, mm w strefie korzeniowej) dla kategorii gleby.
# Wartości orientacyjne - zapisane jako ograniczenie w raporcie.
AWC_DLA_KATEGORII = {"bardzo lekka": 70.0, "lekka": 105.0, "średnia": 170.0, "ciężka": 160.0}


# ---------- Błędy z czytelnym komunikatem po polsku ----------

class DzialkaNieZnaleziona(Exception):
    pass


class ZrodloNiedostepne(Exception):
    pass


@app.exception_handler(DzialkaNieZnaleziona)
async def _404(request, exc):
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(ZrodloNiedostepne)
async def _502(request, exc):
    return JSONResponse(status_code=502, content={"detail": str(exc)})


@app.exception_handler(RequestValidationError)
async def _400(request, exc):
    return JSONResponse(status_code=400, content={
        "detail": "Nieprawidłowe dane wejściowe (data w formacie RRRR-MM-DD, współrzędne jako liczby)"})


# ---------- Limiter (tylko API, żeby nie blokował strony) ----------

@app.middleware("http")
async def rate_limit(http_req: HttpRequest, call_next):
    if not http_req.url.path.startswith("/api/"):
        return await call_next(http_req)

    client_id = http_req.client.host if http_req.client else "unknown"
    teraz = time.monotonic()
    if not limiter.czy_dozwolone(Request(client_id, teraz, http_req.url.path)):
        return JSONResponse(
            status_code=429,
            content={"detail": "Za dużo zapytań, odczekaj kilka sekund"},
            headers={"X-RateLimit-Remaining": "0"},
        )
    response = await call_next(http_req)
    response.headers["X-RateLimit-Remaining"] = str(limiter.pozostalo(client_id, teraz))
    return response


# ---------- Pomocnicze ----------

def teryt_z_punktu(lat: float, lon: float) -> str:
    """Numer działki z ULDK dla punktu klikniętego na mapie."""
    try:
        r = requests.get(Dane_Dzialki.ULDK_URL, timeout=15, params={
            "request": "GetParcelByXY", "xy": f"{lon},{lat},4326", "result": "teryt"})
        r.raise_for_status()
    except requests.RequestException:
        raise ZrodloNiedostepne("Usługa ULDK (GUGiK) nie odpowiada, spróbuj ponownie")
    linie = r.text.strip().splitlines()
    if len(linie) < 2 or not linie[0].startswith("0"):
        raise DzialkaNieZnaleziona("W tym miejscu nie ma działki ewidencyjnej")
    return linie[1].strip()


def dopasuj_profil(uprawa: str) -> tuple[str, bool]:
    """Nazwa z formularza (np. 'Burak pastewny') -> klucz CROP_PROFILES. Zwraca (klucz, czy_dopasowano)."""
    u = uprawa.lower().strip()
    if u.replace(" ", "_") in WaterDecisionEngine.CROP_PROFILES:
        return u.replace(" ", "_"), True
    for fragment, klucz in [("kukurydz", "kukurydza"), ("ziemniak", "ziemniak"),
                            ("pszenica ozima", "pszenica_ozima"), ("burak", "burak_cukrowy")]:
        if fragment in u:
            return klucz, True
    return "default", False


def bezpiecznie(nazwa: str, funkcja, ograniczenia: list[str]):
    """Uruchamia pobieranie; przy błędzie zwraca None i zapisuje brak w ograniczeniach."""
    try:
        return funkcja()
    except Exception:
        ograniczenia.append(f"Brak danych: {nazwa} (źródło nie odpowiedziało) – wynik bez tego czynnika.")
        return None


# ---------- Endpointy ----------

@app.get("/")
def strona():
    return FileResponse(FOLDER / "index.html")

@app.get("/indexadv.html")
def strona_adv():
    return FileResponse(FOLDER / "indexadv.html")


@app.get("/api/analiza")
def analiza(uprawa: str, teryt: str | None = None, lat: float | None = None, lon: float | None = None, data: date | None = None, nawadnianie: bool = False):
    # zwykłe `def`: biblioteki używają `requests` (blokujące), FastAPI uruchomi to w osobnym wątku
    start = time.monotonic()
    dzis = date.today()
    data = data or dzis

    # --- 1. Walidacja ---
    if not teryt and (lat is None or lon is None):
        raise HTTPException(400, "Podaj numer działki albo wskaż punkt na mapie")
    if not uprawa.strip():
        raise HTTPException(400, "Wybierz uprawę")
    if data > dzis:
        raise HTTPException(400, "Data analizy nie może być z przyszłości")
    if data < dzis - timedelta(days=3650):
        raise HTTPException(400, "Data analizy musi mieścić się w ostatnich 10 latach")

    ograniczenia: list[str] = []
    profil, dopasowano = dopasuj_profil(uprawa)
    if not dopasowano:
        ograniczenia.append(f"Brak profilu wodnego dla uprawy „{uprawa}” – użyto profilu ogólnego.")

    # --- 2. Działka (ULDK) ---
    if not teryt:
        if lat is None or lon is None:  # dla Pylance; walidacja wyżej już to sprawdziła
            raise HTTPException(400, "Podaj numer działki albo wskaż punkt na mapie")
        teryt = teryt_z_punktu(lat, lon)
    try:
        geom_wkt, wspolrzedne, powierzchnia_ha = Dane_Dzialki(teryt).pobierz_geometrie_i_powierzchnie()
    except ValueError:
        raise DzialkaNieZnaleziona(f"Nie znaleziono działki o numerze {teryt}")
    except requests.RequestException:
        raise ZrodloNiedostepne("Usługa ULDK (GUGiK) nie odpowiada, spróbuj ponownie")

    # --- 3. Pozostałe dane równolegle ---
    meteo = Dane_Meteorologiczne(wspolrzedne, data_analizy=data)
    with ThreadPoolExecutor(max_workers=6) as pula:
        f_biezace = pula.submit(meteo.pobierz_okno_i_prognoze, 30, 7)
        f_10lat = pula.submit(meteo.pobierz_srednia_10_lat, 30)
        f_teren = pula.submit(bezpiecznie, "ukształtowanie terenu (NMT)",
                              Dane_RzezbyTerenu(wspolrzedne).pobierz_nachylenie_i_ekspozycje, ograniczenia)
        f_sat = pula.submit(bezpiecznie, "zobrazowania satelitarne (Sentinel-2)",
                            Dane_Satelitarne(wspolrzedne, data_analizy=data).pobierz_ndvi_i_ndmi, ograniczenia)
        f_gleba = pula.submit(bezpiecznie, "dane glebowe (SoilGrids)",
                              Dane_Glebowe(wspolrzedne).pobierz_glebe, ograniczenia)
        f_woda = pula.submit(bezpiecznie, "odległość od cieków (OSM)",
                             Dane_Hydrologiczne(wspolrzedne).pobierz_odleglosc_od_wody, ograniczenia)

        try:  # meteo jest niezbędne - bez niego nie ma oceny
            biezace = f_biezace.result()
        except Exception:
            raise ZrodloNiedostepne("Brak danych meteorologicznych (Open-Meteo) – nie można ocenić działki")
        wieloletnie = bezpiecznie("średnia wieloletnia opadów", f_10lat.result, ograniczenia)
        teren, sat, gleba, odl_wody = f_teren.result(), f_sat.result(), f_gleba.result(), f_woda.result()

    sat = sat or {"ndvi": None, "ndwi_ndmi": None}
    kategoria = gleba["kategoria_gleby"] if gleba else None
    awc = AWC_DLA_KATEGORII.get(kategoria) if kategoria else None
    if awc is not None:
        ograniczenia.append(f"Pojemność wodna gleby oszacowana z kategorii „{kategoria}” "
                            f"(ok. {awc:.0f} mm) – wartość orientacyjna.")
    if (dzis - data).days > 5:
        ograniczenia.append("Dla daty historycznej w miejsce prognozy użyto rzeczywistych opadów "
                            "z 7 dni po dacie analizy.")
    ograniczenia.append("Brak średniej wieloletniej NDVI – nie oceniono anomalii wegetacji.")

    # --- 4. Dane wejściowe silnika ---
    wejscie = ParcelInputData(
        parcel_id=teryt,
        analysis_date=data,
        crop_type=profil,
        ndvi_current=sat["ndvi"],
        ndwi_current=sat["ndwi_ndmi"],
        ndvi_10yr_mean=None,
        precip_30d_mm=biezace["opady_30_60d"],
        et0_30d_mm=biezace["et0_30_60d"],
        precip_10yr_avg_mm=wieloletnie["opady_sr_10l"] if wieloletnie else None,
        forecast_precip_7d_mm=biezace["prognoza_opadow_7_14d"],
        soil_awc_mm=awc,
        slope_deg=teren["nachylenie_sr"] if teren else None,
        distance_to_ditch_m=odl_wody,
        has_irrigation_infra=nawadnianie,
    )

    # --- 5. Silnik decyzyjny ---
    raport = WaterDecisionEngine().evaluate_parcel(wejscie)

    # zapis w systemie (pkt 3.3.6) - błąd zapisu nie psuje analizy
    try:
        zapisz_do_bazy(AnalizaDzialki(
            teryt=teryt, wspolrzedne=wspolrzedne, data_analizy=data, uprawa=uprawa,
            geometria=geom_wkt, powierzchnia_ha=powierzchnia_ha,
            nachylenie_sr=teren["nachylenie_sr"] if teren else 0.0,
            ekspozycja=teren["ekspozycja"] if teren else "",
            opady_30_60d=biezace["opady_30_60d"], et0_30_60d=biezace["et0_30_60d"],
            opady_sr_10l=wieloletnie["opady_sr_10l"] if wieloletnie else 0.0,
            et0_sr_10l=wieloletnie["et0_sr_10l"] if wieloletnie else 0.0,
            prognoza_opadow_7_14d=biezace["prognoza_opadow_7_14d"],
            ndvi=sat["ndvi"], ndwi_ndmi=sat["ndwi_ndmi"],
            kategoria_gleby=kategoria or "", prochnica_proc=gleba["prochnica_proc"] if gleba else 0.0,
            odl_od_wody_m=odl_wody or 0.0,
        ))
    except Exception:
        pass

    # --- 6. Odpowiedź ---
    return JSONResponse(
        status_code=200,
        content={
            "dzialka": {
                "teryt": teryt,
                "geometria": mapping(wkt.loads(geom_wkt)),
                "srodek": {"lat": wspolrzedne[0], "lon": wspolrzedne[1]},
                "powierzchnia_ha": powierzchnia_ha,
            },
            "uprawa": uprawa,
            "profil_uprawy": profil,
            "data_analizy": data.isoformat(),
            "ocena": {
                "ryzyko_suszy": raport.drought_risk_level,
                "bilans_wodny_30d_mm": raport.water_balance_30d_mm,
                "podatnosc_historyczna": raport.historical_vulnerability,
                "uzasadnienie": raport.status_justifications,
            },
            "rekomendacje": {
                "retencyjne": raport.retention_recommendations,
                "agrotechniczne": raport.agrotech_recommendations,
                "nawadnianie": raport.irrigation_recommendation,
            },
            "dane_wejsciowe": {
                "opad_30d_mm": biezace["opady_30_60d"],
                "et0_30d_mm": biezace["et0_30_60d"],
                "opad_30d_srednia_10lat_mm": wejscie.precip_10yr_avg_mm,
                "opad_7d_po_dacie_mm": biezace["prognoza_opadow_7_14d"],
                "ndvi": sat["ndvi"],
                "ndmi": sat["ndwi_ndmi"],
                "kategoria_gleby": kategoria,
                "prochnica_proc": gleba["prochnica_proc"] if gleba else None,
                "nachylenie_deg": wejscie.slope_deg,
                "ekspozycja": teren["ekspozycja"] if teren else None,
                "odleglosc_od_wody_m": odl_wody,
            },
            "zrodla": raport.data_sources_used,
            "ograniczenia": raport.limitations_and_uncertainty + ograniczenia,
            "czas_analizy_s": round(time.monotonic() - start, 1),
        },
    )