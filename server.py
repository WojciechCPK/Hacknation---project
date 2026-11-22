# Uruchomienie:  uv run uvicorn server:app --reload   ->  http://localhost:8000
#
# Przepływ analizy:
#   strona (index/indexadv) -> wykresy.html -> GET /api/analiza
#   -> data_extractor.przetworz_ankiete()  (pobiera wszystkie dane, zapisuje do analizy.db)
#   -> algorytmDEC.WaterDecisionEngine     (ocena, rekomendacje, ograniczenia)
#   -> JSON dla wykresy.html
import re
import time
from datetime import date
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException, Request as HttpRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from shapely import wkt
from shapely.geometry import mapping

from algorytmDEC import SPECIES_TO_GROUP, WaterDecisionEngine
from data_extractor import Dane_Dzialki, DzialkaNieIstnieje, przetworz_ankiete
from databases import Dane_Z_Ankiet, waliduj_date_analizy
from limiters import SlidingWindowLogLimiter
from model import RateLimiterConfig, Request

app = FastAPI(title="Asystent wody na działce")
limiter = SlidingWindowLogLimiter(RateLimiterConfig(limit=5, okno_s=10.0))
FOLDER = Path(__file__).parent
WZOR_TERYT = re.compile(r"^\d{6}_\d\.\d{4}\.\S+$")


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


# ---------- Limiter (tylko ciężka analiza) ----------

@app.middleware("http")
async def rate_limit(http_req: HttpRequest, call_next):
    if http_req.url.path != "/api/analiza":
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

def dopasuj_profil(uprawa: str) -> tuple[str, bool]:
    """Nazwa gatunku z COBORU -> (nazwa grupy upraw z algorytmDEC, czy gatunek jest w bazie)."""
    profil = WaterDecisionEngine.get_crop_profile(uprawa)
    return profil["nazwa"], uprawa.lower().strip() in SPECIES_TO_GROUP


def blad_dzialki(err: Exception, opis: str) -> Exception:
    """Błąd pobierania działki -> 404 (nie istnieje) albo 502 (usługi GUGiK nie odpowiadają / blokada)."""
    tekst = str(err)
    if isinstance(err, DzialkaNieIstnieje):
        return DzialkaNieZnaleziona(tekst)
    if "zaślepk" in tekst:
        return ZrodloNiedostepne(
            "Usługi GUGiK (ULDK) chwilowo blokują zapytania z tego adresu IP (limit zapytań). "
            "Spróbuj za kilka minut albo wybierz działkę, która była już analizowana.")
    if "nie zna działki" in tekst or "Brak działki" in tekst:
        return DzialkaNieZnaleziona(f"Nie znaleziono działki {opis}. Sprawdź numer albo wskaż działkę na mapie.")
    return ZrodloNiedostepne(f"Nie udało się pobrać działki {opis}: {tekst[:300]}")


def liczba(v):
    """Wartość do JSON: NaN/inf -> None."""
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return None
    return v


# ---------- Strony ----------

# "no-store": po strzałce "wstecz" przeglądarka wczyta stronę od nowa, z aktualną listą
BEZ_CACHE = {"Cache-Control": "no-store"}


@app.get("/")
def strona():
    return FileResponse(FOLDER / "index.html", headers=BEZ_CACHE)


@app.get("/indexadv.html")
def strona_adv():
    return FileResponse(FOLDER / "indexadv.html", headers=BEZ_CACHE)


@app.get("/wykresy.html")
def strona_raportu():
    return FileResponse(FOLDER / "wykresy.html", headers=BEZ_CACHE)


# ---------- API ----------

@app.get("/api/uldk/punkt", response_class=PlainTextResponse)
def uldk_punkt(lat: float, lon: float):
    """Numer działki dla punktu z mapy, w formacie odpowiedzi ULDK ("0" + "id|woj|pow|gm|obr|nr").
    Przeglądarka pyta nasz serwer, a serwer ULDK; przy blokadzie ULDK - zapasowo WFS EGiB."""
    if not (48.5 <= lat <= 55.5 and 13.5 <= lon <= 24.5):
        raise HTTPException(400, "Punkt leży poza Polską")
    params = {
        "request": "GetParcelByXY",
        "xy": f"{lon},{lat},4326",
        "result": "id,voivodeship,county,commune,region,parcel",
    }
    try:
        r = requests.get(Dane_Dzialki.ULDK_URL, params=params, headers=Dane_Dzialki.HEADERS, timeout=10)
        r.raise_for_status()
        linie = [l.strip() for l in r.text.strip().splitlines() if l.strip()]
        if len(linie) >= 2 and linie[0].startswith("0") and WZOR_TERYT.match(linie[1].split("|")[0]):
            return PlainTextResponse(r.text)
        if linie and not linie[0].startswith("0"):
            return PlainTextResponse(r.text)  # ULDK: w tym miejscu nie ma działki
        # w innym przypadku to zaślepka anty-botowa -> zapas poniżej
    except requests.RequestException:
        pass

    try:
        wynik = Dane_Dzialki(None, (lat, lon))._pobierz_z_wfs_by_xy(lat, lon)
    except Exception:
        raise ZrodloNiedostepne("Usługi GUGiK (ULDK i WFS EGiB) nie odpowiadają, spróbuj ponownie za chwilę")
    return PlainTextResponse(f"0\n{wynik['teryt']}|||||")


@app.get("/api/analiza")
def analiza(uprawa: str, teryt: str | None = None, lat: float | None = None, lon: float | None = None,
            data: str | None = None, nawadnianie: bool = False):
    # zwykłe `def`: moduły używają `requests` (blokujące) - FastAPI uruchomi to w osobnym wątku
    start = time.monotonic()

    # --- 1. Walidacja ---
    if not teryt and (lat is None or lon is None):
        raise HTTPException(400, "Podaj numer działki albo wskaż punkt na mapie")
    if not uprawa.strip():
        raise HTTPException(400, "Wybierz uprawę")
    try:
        data_analizy = waliduj_date_analizy(data)
    except (ValueError, TypeError) as err:
        raise HTTPException(400, str(err))

    ograniczenia: list[str] = []
    profil, dopasowano = dopasuj_profil(uprawa)
    if not dopasowano:
        ograniczenia.append(f"Brak gatunku „{uprawa}” w bazie upraw – użyto profilu domyślnego ({profil}).")

    # --- 2. Wszystkie dane (moduł zespołu: data_extractor.przetworz_ankiete) ---
    ankieta = Dane_Z_Ankiet(
        plon=uprawa.strip(),
        id_dzialki=teryt.strip() if teryt else None,
        wspolrzedne=(lat, lon) if not teryt and lat is not None and lon is not None else None,
        data_analizy=data_analizy,
    )
    opis = teryt or f"w punkcie {lat}, {lon}"
    try:
        dane = przetworz_ankiete(ankieta, data_analizy)
    except (RuntimeError, ValueError) as err:
        raise blad_dzialki(err, opis)
    except requests.RequestException:
        raise ZrodloNiedostepne("Usługi z danymi nie odpowiadają, spróbuj ponownie za chwilę")

    if dane.opady_30_60d is None or dane.et0_30_60d is None:
        raise ZrodloNiedostepne("Brak danych meteorologicznych (Open-Meteo / NASA POWER) – nie można ocenić działki")

    # --- 3. Silnik decyzyjny (algorytmDEC) ---
    wejscie = WaterDecisionEngine.from_analiza_dzialki(dane, has_irrigation_infra=nawadnianie)
    raport = WaterDecisionEngine().evaluate_parcel(wejscie)

    if wejscie.estimated_awc_mm is not None:
        ograniczenia.append(f"Pojemność wodna gleby oszacowana z kategorii „{dane.kategoria_gleby}” "
                            f"(ok. {wejscie.estimated_awc_mm:.0f} mm) – wartość orientacyjna.")
    if dane.prognoza_opadow_7_14d is None:
        ograniczenia.append("Prognoza opadów niedostępna (np. dla daty historycznej) – "
                            "rekomendacja nawadniania nie uwzględnia opadów w kolejnych 14 dniach.")

    # silnik łączy już ostrzeżenia i źródła z ekstraktora ze swoimi - usuwamy tylko powtórzenia
    wszystkie_ograniczenia: list[str] = []
    for o in raport.ostrzezenia_i_braki + ograniczenia:
        if o and o not in wszystkie_ograniczenia:
            wszystkie_ograniczenia.append(o)
    zrodla: list[str] = []
    for z in raport.zrodla_danych:
        if z and z not in zrodla:
            zrodla.append(z)

    geometria = None
    if dane.geometria:
        try:
            geometria = mapping(wkt.loads(str(dane.geometria)))
        except Exception:
            geometria = None
    wsp = dane.wspolrzedne or (None, None)

    # --- 4. Odpowiedź dla wykresy.html ---
    return JSONResponse(
        status_code=200,
        content={
            "dzialka": {
                "teryt": dane.teryt or opis,
                "geometria": geometria,
                "srodek": {"lat": wsp[0], "lon": wsp[1]},
                "powierzchnia_ha": liczba(dane.powierzchnia_ha),
            },
            "uprawa": uprawa,
            "profil_uprawy": profil,
            "data_analizy": data_analizy.isoformat(),
            "ocena": {
                "ryzyko_suszy": raport.drought_risk_level,
                "bilans_wodny_60d_mm": liczba(raport.water_balance_60d_mm),
                "roznica_wzgledem_10lat_mm": liczba(raport.historical_balance_diff_mm),
                "podatnosc_historyczna": raport.historical_vulnerability,
                "uzasadnienie": raport.status_justifications,
            },
            "rekomendacje": {
                "retencyjne": raport.retention_recommendations,
                "agrotechniczne": raport.agrotech_recommendations,
                "nawadnianie": raport.irrigation_recommendation,
            },
            "dane_wejsciowe": {
                "opad_60d_mm": liczba(dane.opady_30_60d),
                "et0_60d_mm": liczba(dane.et0_30_60d),
                "opad_60d_srednia_10lat_mm": liczba(dane.opady_sr_10l),
                "et0_60d_srednia_10lat_mm": liczba(dane.et0_sr_10l),
                "lata_z_deficytem_10l": dane.lata_z_deficytem_10l,
                "miesiace_najwiekszego_deficytu": ", ".join(dane.miesiace_najwiekszego_deficytu) or None,
                "opad_14d_po_dacie_mm": liczba(dane.prognoza_opadow_7_14d),
                "ndvi": liczba(dane.ndvi),
                "ndmi": liczba(dane.ndwi_ndmi),
                "data_sceny_satelitarnej": dane.data_sceny_satelitarnej,
                "kategoria_gleby": dane.kategoria_gleby,
                "prochnica_proc": liczba(dane.prochnica_proc),
                "pojemnosc_wodna_gleby_mm": liczba(wejscie.estimated_awc_mm),
                "nachylenie_deg": liczba(dane.nachylenie_sr),
                "ekspozycja": dane.ekspozycja,
                "odleglosc_od_wody_m": liczba(dane.odl_od_wody_m),
            },
            "zrodla": zrodla,
            "ograniczenia": wszystkie_ograniczenia,
            "czas_analizy_s": round(time.monotonic() - start, 1),
        },
    )






### APLIKACJA MOBILNA 
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(title="Asystent wody na działce")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)