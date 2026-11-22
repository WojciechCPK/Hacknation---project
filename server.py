# Uruchomienie:  uv run uvicorn server:app --reload   ->  http://localhost:8000
#
# Przepływ analizy:
#   strona (index/indexadv) -> wykresy.html -> GET /api/analiza/strumien  (postęp na żywo + raport)
#   -> data_extractor.przetworz_ankiete()  (pobiera wszystkie dane, zapisuje do analizy.db)
#   -> algorytmDEC.WaterDecisionEngine     (ocena, rekomendacje, ograniczenia)
#   -> JSON dla wykresy.html
# GET /api/analiza      - to samo jednym JSON-em (bez postępu)
# GET /api/przelicz     - tylko silnik na danych z pamięci (przełącznik nawadniania)
# GET /api/przygotuj    - pobieranie danych w tle zaraz po wybraniu działki
import json
import queue
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException, Request as HttpRequest
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from shapely import wkt
from shapely.geometry import mapping

from algorytmDEC import SPECIES_TO_GROUP, WaterDecisionEngine
from data_extractor import (
    WZOR_ID_DZIALKI,
    Dane_Dzialki,
    Dane_Meteorologiczne,
    DzialkaNieIstnieje,
    przetworz_ankiete,
)
from gis_extractors import Dane_Glebowe, Dane_Hydrologiczne, Dane_RzezbyTerenu, Dane_Satelitarne
from databases import Dane_Z_Ankiet, waliduj_date_analizy
from limiters import SlidingWindowLogLimiter
from model import RateLimiterConfig, Request

app = FastAPI(title="Asystent wody na działce")
# kompresja HTML i JSON (strumień postępu text/event-stream Starlette pomija, więc nie jest buforowany)
app.add_middleware(GZipMiddleware, minimum_size=1000)
# aplikacja mobilna (Capacitor) ładuje strony lokalnie i pyta to API z innego adresu - potrzebny CORS
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
limiter = SlidingWindowLogLimiter(RateLimiterConfig(limit=5, okno_s=10.0))
limiter_przygotuj = SlidingWindowLogLimiter(RateLimiterConfig(limit=10, okno_s=60.0))
FOLDER = Path(__file__).parent
app.mount("/czcionki", StaticFiles(directory=FOLDER / "czcionki"), name="czcionki")
app.mount("/grafika", StaticFiles(directory=FOLDER / "grafika"), name="grafika")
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

LIMITOWANE = ("/api/analiza", "/api/analiza/strumien")


@app.middleware("http")
async def rate_limit(http_req: HttpRequest, call_next):
    if http_req.url.path not in LIMITOWANE:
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

# "no-cache": przeglądarka zawsze sprawdza, czy strona się zmieniła (ETag), ale może trzymać ją
# w pamięci cofania - strzałka "wstecz" działa od razu, a listę odświeża zdarzenie `pageshow`.
# ("no-store" wyłączał tę pamięć i każdy powrót ładował stronę od zera.)
BEZ_CACHE = {"Cache-Control": "no-cache"}


@app.get("/")
def strona():
    return FileResponse(FOLDER / "index.html", headers=BEZ_CACHE)


@app.get("/indexadv.html")
def strona_adv():
    return FileResponse(FOLDER / "indexadv.html", headers=BEZ_CACHE)


@app.get("/wykresy.html")
def strona_raportu():
    return FileResponse(FOLDER / "wykresy.html", headers=BEZ_CACHE)


@app.get("/config.js")
def konfiguracja():
    """Adres API dla stron. Na stronie www pusty (ten sam serwer); aplikacja mobilna ma własny config.js."""
    return FileResponse(FOLDER / "config.js", media_type="application/javascript", headers=BEZ_CACHE)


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
        # geometria od razu: zapisujemy ją do cache, więc /api/analiza nie pyta ULDK drugi raz
        "result": "id,voivodeship,county,commune,region,parcel,geom_wkt",
        "srid": 2180,
    }
    try:
        r = requests.get(Dane_Dzialki.ULDK_URL, params=params, headers=Dane_Dzialki.HEADERS,
                         timeout=Dane_Dzialki.TIMEOUT_ULDK)
        r.raise_for_status()
        linie = [l.strip() for l in r.text.strip().splitlines() if l.strip()]
        if len(linie) >= 2 and linie[0].startswith("0") and WZOR_TERYT.match(linie[1].split("|")[0]):
            pola = linie[1].split("|")
            if len(pola) >= 7:
                try:
                    Dane_Dzialki.zapisz_z_uldk_do_cache(pola[0], pola[6])
                except Exception:
                    pass  # cache to tylko przyspieszenie - błąd nie może zepsuć odpowiedzi
            # przeglądarka dostaje ten sam format co wcześniej: "0" + "id|woj|pow|gm|obr|nr"
            return PlainTextResponse("0\n" + "|".join(pola[:6]))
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


# ---------- Analiza: wspólne części ----------

class Zapytanie:
    """Sprawdzone parametry analizy (te same dla /api/analiza, strumienia i przeliczenia)."""

    def __init__(self, uprawa: str, teryt: str | None, lat: float | None, lon: float | None, data: str | None):
        if not teryt and (lat is None or lon is None):
            raise HTTPException(400, "Podaj numer działki albo wskaż punkt na mapie")
        if not uprawa.strip():
            raise HTTPException(400, "Wybierz uprawę")
        try:
            self.data_analizy = waliduj_date_analizy(data)
        except (ValueError, TypeError) as err:
            raise HTTPException(400, str(err))
        self.uprawa = uprawa
        self.teryt = teryt.strip() if teryt else None
        self.lat, self.lon = lat, lon
        self.opis = teryt or f"w punkcie {lat}, {lon}"
        miejsce = self.teryt or f"{lat:.5f},{lon:.5f}"
        self.klucz = (miejsce, self.data_analizy.isoformat(), uprawa.strip().lower())

    def ankieta(self) -> Dane_Z_Ankiet:
        return Dane_Z_Ankiet(
            plon=self.uprawa.strip(),
            id_dzialki=self.teryt,
            wspolrzedne=(self.lat, self.lon) if not self.teryt and self.lat is not None and self.lon is not None else None,
            data_analizy=self.data_analizy,
        )


# Pamięć ostatnich pełnych analiz: przełączenie "Mam instalację nawadniającą" przelicza tylko silnik.
# Trzymamy tylko analizy kompletne (żaden moduł nie wypadł przez limit czasu) - niepełnej nie powielamy.
PAMIEC_ANALIZ: "OrderedDict[tuple, tuple[float, object]]" = OrderedDict()
PAMIEC_MAX = 100
PAMIEC_WAZNOSC_S = 3600.0
_pamiec_lock = threading.Lock()


def _z_pamieci(klucz: tuple):
    with _pamiec_lock:
        wpis = PAMIEC_ANALIZ.get(klucz)
        if wpis is None:
            return None
        kiedy, dane = wpis
        if time.monotonic() - kiedy > PAMIEC_WAZNOSC_S:
            del PAMIEC_ANALIZ[klucz]
            return None
        PAMIEC_ANALIZ.move_to_end(klucz)
        return dane


def _do_pamieci(klucz: tuple, dane) -> None:
    if any("limicie czasu" in str(o) for o in (dane.ostrzezenia_i_braki or [])):
        return
    with _pamiec_lock:
        PAMIEC_ANALIZ[klucz] = (time.monotonic(), dane)
        PAMIEC_ANALIZ.move_to_end(klucz)
        while len(PAMIEC_ANALIZ) > PAMIEC_MAX:
            PAMIEC_ANALIZ.popitem(last=False)


def pobierz_dane(z: Zapytanie, na_postep=None):
    """Dane działki: z pamięci albo pełne pobranie (przetworz_ankiete). Błędy -> 404 / 502."""
    dane = _z_pamieci(z.klucz)
    if dane is not None:
        return dane
    try:
        dane = przetworz_ankiete(z.ankieta(), z.data_analizy, na_postep=na_postep)
    except (RuntimeError, ValueError) as err:
        raise blad_dzialki(err, z.opis)
    except requests.RequestException:
        raise ZrodloNiedostepne("Usługi z danymi nie odpowiadają, spróbuj ponownie za chwilę")
    if dane.opady_30_60d is None or dane.et0_30_60d is None:
        raise ZrodloNiedostepne("Brak danych meteorologicznych (Open-Meteo / NASA POWER) – nie można ocenić działki")
    _do_pamieci(z.klucz, dane)
    return dane


def zbuduj_raport(z: Zapytanie, dane, nawadnianie: bool, start: float) -> dict:
    """Silnik decyzyjny (algorytmDEC) + odpowiedź JSON dla wykresy.html."""
    uprawa = z.uprawa
    ograniczenia: list[str] = []
    profil, dopasowano = dopasuj_profil(uprawa)
    if not dopasowano:
        ograniczenia.append(f"Brak gatunku „{uprawa}” w bazie upraw – użyto profilu domyślnego ({profil}).")

    wejscie = WaterDecisionEngine.from_analiza_dzialki(dane, has_irrigation_infra=nawadnianie)
    raport = WaterDecisionEngine().evaluate_parcel(wejscie)

    if wejscie.estimated_awc_mm is not None:
        ograniczenia.append(f"Pojemność wodna gleby oszacowana z kategorii „{dane.kategoria_gleby}” "
                            f"(ok. {wejscie.estimated_awc_mm:.0f} mm) – wartość orientacyjna.")
    # brak opadów po dacie zgłasza już silnik (algorytmDEC) - bez powtórzenia

    # silnik łączy już ostrzeżenia i źródła z ekstraktora ze swoimi - usuwamy tylko powtórzenia
    wszystkie_ograniczenia: list[str] = []
    for o in raport.ostrzezenia_i_braki + ograniczenia:
        if o and o not in wszystkie_ograniczenia:
            wszystkie_ograniczenia.append(o)
    zrodla: list[str] = []
    for zr in raport.zrodla_danych:
        if zr and zr not in zrodla:
            zrodla.append(zr)

    geometria = None
    if dane.geometria:
        try:
            geometria = mapping(wkt.loads(str(dane.geometria)))
        except Exception:
            geometria = None
    wsp = dane.wspolrzedne or (None, None)

    return {
        "dzialka": {
            "teryt": dane.teryt or z.opis,
            "geometria": geometria,
            "srodek": {"lat": wsp[0], "lon": wsp[1]},
            "powierzchnia_ha": liczba(dane.powierzchnia_ha),
        },
        "uprawa": uprawa,
        "profil_uprawy": profil,
        "data_analizy": z.data_analizy.isoformat(),
        "nawadnianie": nawadnianie,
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
            "miesiace_najwiekszego_deficytu": ", ".join(dane.miesiace_najwiekszego_deficytu or []) or None,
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
    }


# ---------- Analiza: endpointy ----------

@app.get("/api/analiza")
def analiza(uprawa: str, teryt: str | None = None, lat: float | None = None, lon: float | None = None,
            data: str | None = None, nawadnianie: bool = False):
    # zwykłe `def`: moduły używają `requests` (blokujące) - FastAPI uruchomi to w osobnym wątku
    start = time.monotonic()
    z = Zapytanie(uprawa, teryt, lat, lon, data)
    dane = pobierz_dane(z)
    return JSONResponse(status_code=200, content=zbuduj_raport(z, dane, nawadnianie, start))


@app.get("/api/analiza/strumien")
def analiza_strumien(uprawa: str, teryt: str | None = None, lat: float | None = None, lon: float | None = None,
                     data: str | None = None, nawadnianie: bool = False):
    """Ta sama analiza, ale strona dostaje na bieżąco, który moduł skończył (Server-Sent Events),
    a na końcu cały raport. Zdarzenia: {"typ": "postep"|"wynik"|"blad", ...}."""
    start = time.monotonic()
    z = Zapytanie(uprawa, teryt, lat, lon, data)  # błędne parametry -> zwykły błąd 400, przed strumieniem
    zdarzenia: "queue.Queue[dict]" = queue.Queue()

    def praca():
        try:
            dane = pobierz_dane(z, na_postep=lambda klucz, status: zdarzenia.put(
                {"typ": "postep", "modul": klucz, "status": status}))
            zdarzenia.put({"typ": "wynik", "raport": zbuduj_raport(z, dane, nawadnianie, start)})
        except HTTPException as err:
            zdarzenia.put({"typ": "blad", "status": err.status_code, "detail": err.detail})
        except DzialkaNieZnaleziona as err:
            zdarzenia.put({"typ": "blad", "status": 404, "detail": str(err)})
        except ZrodloNiedostepne as err:
            zdarzenia.put({"typ": "blad", "status": 502, "detail": str(err)})
        except Exception as err:
            zdarzenia.put({"typ": "blad", "status": 500, "detail": f"Błąd serwera: {err}"})

    threading.Thread(target=praca, daemon=True).start()

    def strumien():
        yield ": start\n\n"  # od razu coś wysyłamy, żeby przeglądarka wiedziała, że serwer pracuje
        while True:
            try:
                zd = zdarzenia.get(timeout=15)
            except queue.Empty:
                yield ": czekam\n\n"  # podtrzymanie połączenia
                continue
            yield "data: " + json.dumps(zd, ensure_ascii=False) + "\n\n"
            if zd["typ"] in ("wynik", "blad"):
                return

    return StreamingResponse(strumien(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/przelicz")
def przelicz(uprawa: str, teryt: str | None = None, lat: float | None = None, lon: float | None = None,
             data: str | None = None, nawadnianie: bool = False):
    """Szybkie przeliczenie (np. przełącznik nawadniania): tylko silnik, na danych z pamięci serwera.
    Gdy analizy nie ma w pamięci -> 404 i strona robi pełną analizę."""
    start = time.monotonic()
    z = Zapytanie(uprawa, teryt, lat, lon, data)
    dane = _z_pamieci(z.klucz)
    if dane is None:
        raise HTTPException(404, "Brak analizy w pamięci serwera")
    return JSONResponse(status_code=200, content=zbuduj_raport(z, dane, nawadnianie, start))


# ---------- Pobieranie w tle po wybraniu działki ----------

_przygotowanie = ThreadPoolExecutor(max_workers=2, thread_name_prefix="przygotuj")
_przygotowane: dict[tuple, float] = {}
_przygotowane_lock = threading.Lock()
PRZYGOTOWANIE_WAZNOSC_S = 900.0


def _bez_bledu(funkcja) -> None:
    try:
        funkcja()
    except Exception:
        pass  # to tylko rozgrzanie cache - błędy obsłuży właściwa analiza


def _przygotuj(teryt: str, data_analizy: date | None) -> None:
    """Pobiera do cache to, czego potem użyje analiza: działkę, rzeźbę, glebę, hydrologię,
    a gdy znana jest data - także pogodę i satelitę. Te same klucze cache co w przetworz_ankiete."""
    try:
        dzialka = Dane_Dzialki(teryt).pobierz_dane_dzialki()
    except Exception:
        return
    wsp = dzialka["wspolrzedne"]
    zadania = [
        Dane_RzezbyTerenu(wsp).pobierz_nachylenie_i_ekspozycje,
        Dane_Glebowe(wsp).pobierz_glebe,
        Dane_Hydrologiczne(wsp, dzialka.get("geometria")).pobierz_odleglosc_od_wody,
    ]
    if data_analizy is not None:
        meteo = Dane_Meteorologiczne(wsp, data_analizy=data_analizy)
        zadania += [
            lambda: meteo.pobierz_okno_i_prognoze(60, 14),
            lambda: meteo.pobierz_wieloletnie_10_lat(60),
            Dane_Satelitarne(wsp, data_analizy).pobierz_ndvi_i_ndmi,
        ]
    with ThreadPoolExecutor(max_workers=len(zadania)) as pula:
        list(pula.map(_bez_bledu, zadania))


@app.get("/api/przygotuj", status_code=202)
def przygotuj(http_req: HttpRequest, teryt: str, data: str | None = None):
    """Strona woła to po wybraniu działki; odpowiedź od razu, pobieranie idzie w tle."""
    teryt = teryt.strip()
    if not WZOR_ID_DZIALKI.match(teryt):
        raise HTTPException(400, "Niepoprawny numer działki")
    data_analizy = None
    if data:
        try:
            data_analizy = waliduj_date_analizy(data)
        except (ValueError, TypeError):
            raise HTTPException(400, "Niepoprawna data")

    klucz = (teryt, data_analizy.isoformat() if data_analizy else None)
    teraz = time.monotonic()
    with _przygotowane_lock:
        if teraz - _przygotowane.get(klucz, -1e9) < PRZYGOTOWANIE_WAZNOSC_S:
            return {"status": "juz_przygotowane"}
        klient = http_req.client.host if http_req.client else "unknown"
        if not limiter_przygotuj.czy_dozwolone(Request(klient, teraz, "/api/przygotuj")):
            return {"status": "pominieto_limit"}
        _przygotowane[klucz] = teraz
        if len(_przygotowane) > 1000:
            for k in [k for k, t in _przygotowane.items() if teraz - t > PRZYGOTOWANIE_WAZNOSC_S]:
                del _przygotowane[k]
    _przygotowanie.submit(_przygotuj, teryt, data_analizy)
    return {"status": "w_tle"}
