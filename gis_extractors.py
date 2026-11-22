from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from typing import Tuple, Dict, Optional, Any
import functools
import json
import math
import os
import re
import threading
import time
import requests
import rasterio
from pyproj import Transformer
from shapely import wkt as shapely_wkt
from shapely.geometry import Point, LineString
from shapely.ops import transform as shapely_transform


class _BezpiecznyCache:
    """Wielowątkowy cache JSON na dysku."""
    _locks: Dict[str, threading.Lock] = {}
    _meta_lock = threading.Lock()

    @classmethod
    def _get_lock(cls, sciezka: str) -> threading.Lock:
        with cls._meta_lock:
            if sciezka not in cls._locks:
                cls._locks[sciezka] = threading.Lock()
            return cls._locks[sciezka]

    @classmethod
    def wczytaj(cls, sciezka: str, klucz: str) -> Any:
        lock = cls._get_lock(sciezka)
        with lock:
            if not os.path.exists(sciezka):
                return None
            try:
                with open(sciezka, "r", encoding="utf-8") as f:
                    return json.load(f).get(klucz)
            except (OSError, json.JSONDecodeError):
                return None

    @classmethod
    def zapisz(cls, sciezka: str, klucz: str, wartosc: Any) -> None:
        lock = cls._get_lock(sciezka)
        with lock:
            dane = {}
            if os.path.exists(sciezka):
                try:
                    with open(sciezka, "r", encoding="utf-8") as f:
                        dane = json.load(f)
                except (OSError, json.JSONDecodeError):
                    dane = {}
            dane[klucz] = wartosc
            with open(sciezka, "w", encoding="utf-8") as f:
                json.dump(dane, f, ensure_ascii=False, indent=2)


def krotki_blad(err: Exception) -> str:
    """Komunikat błędu dla raportu: bez adresów URL i zapytań, które rolnikowi nic nie mówią."""
    if isinstance(err, requests.HTTPError) and err.response is not None:
        return f"błąd serwera {err.response.status_code}"
    if isinstance(err, requests.Timeout):
        return "serwer nie odpowiedział w czasie"
    if isinstance(err, requests.ConnectionError):
        return "brak połączenia z serwerem"
    tekst = re.sub(r"\s*(for url:\s*)?https?://\S+", "", str(err)).strip(" :")
    return (tekst[:120] + "…") if len(tekst) > 120 else (tekst or type(err).__name__)


_blokady_pobierania: Dict[tuple, threading.Lock] = {}
_blokady_meta = threading.Lock()


def blokada_pobierania(klucz: tuple) -> threading.Lock:
    """Jedna blokada na dane jednej działki/daty: drugi chętny czeka, aż pierwszy skończy i zapisze cache."""
    with _blokady_meta:
        return _blokady_pobierania.setdefault(klucz, threading.Lock())


def jedno_pobranie_naraz(metoda):
    """Gdy pobieranie w tle (/api/przygotuj) i analiza chcą tych samych danych jednocześnie, pobiera tylko
    pierwszy wątek. Drugi czeka na blokadzie, a potem bierze gotowy wynik z cache (metody sprawdzają cache na
    początku) zamiast ściągać te same pliki drugi raz i dzielić się łączem."""
    @functools.wraps(metoda)
    def opakowanie(self, *args, **kwargs):
        klucz = (type(self).__name__, metoda.__name__, round(self.lat, 5), round(self.lon, 5),
                 str(getattr(self, "data_analizy", "")), args, tuple(sorted(kwargs.items())))
        with blokada_pobierania(klucz):
            return metoda(self, *args, **kwargs)
    return opakowanie


class Dane_RzezbyTerenu:
    """Pobiera wysokości z NMT GUGiK (1 m), a w razie blokady z EU-DEM (25 m) lub Open-Meteo (90 m)."""
    GUGIK_NMT_URL = "https://services.gugik.gov.pl/nmt/"
    OPEN_TOPO_URL = "https://api.opentopodata.org/v1/eudem25m"
    OPEN_METEO_ELEV_URL = "https://api.open-meteo.com/v1/elevation"
    CACHE_FILE = "rzezba_cache.json"

    def __init__(self, wspolrzedne: Tuple[float, float]):
        self.lat, self.lon = wspolrzedne
        self.to_2180 = Transformer.from_crs("EPSG:4326", "EPSG:2180", always_xy=True)
        self.to_4326 = Transformer.from_crs("EPSG:2180", "EPSG:4326", always_xy=True)

    def _pobierz_wysokosci_gugik(self, punkty_2180) -> list[float]:
        # GUGiK oczekuje "x y" w konwencji geodezyjnej: x = northing, y = easting
        lista_str = ",".join(f"{n:.2f} {e:.2f}" for e, n in punkty_2180)
        resp = requests.get(
            self.GUGIK_NMT_URL,
            params={"request": "GetHByPointList", "list": lista_str},
            timeout=(3, 6),
        )
        resp.raise_for_status()
        wysokosci = []
        for rekord in resp.text.strip().split(","):
            czesci = rekord.strip().split()
            if len(czesci) >= 3:
                h = float(czesci[2])
                if h > -500:
                    wysokosci.append(h)
        if len(wysokosci) != 9:
            raise RuntimeError(f"NMT GUGiK zwróciło niepełną siatkę ({len(wysokosci)}/9)")
        return wysokosci

    def _pobierz_wysokosci_opentopodata(self, punkty_2180) -> list[float]:
        lokalizacje = []
        for e, n in punkty_2180:
            lon, lat = self.to_4326.transform(e, n)
            lokalizacje.append(f"{lat:.6f},{lon:.6f}")
        resp = requests.get(
            self.OPEN_TOPO_URL,
            params={"locations": "|".join(lokalizacje)},
            timeout=(3, 8),
        )
        resp.raise_for_status()
        wyniki = resp.json().get("results", [])
        wysokosci = [float(r["elevation"]) for r in wyniki if r.get("elevation") is not None]
        if len(wysokosci) != 9:
            raise RuntimeError("OpenTopoData EU-DEM nie zwróciło 9 punktów")
        return wysokosci

    def _pobierz_wysokosci_open_meteo(self, punkty_2180) -> list[float]:
        lats, lons = [], []
        for e, n in punkty_2180:
            lon, lat = self.to_4326.transform(e, n)
            lats.append(f"{lat:.6f}")
            lons.append(f"{lon:.6f}")
        resp = requests.get(
            self.OPEN_METEO_ELEV_URL,
            params={"latitude": ",".join(lats), "longitude": ",".join(lons)},
            timeout=(3, 6),
        )
        resp.raise_for_status()
        elev = resp.json().get("elevation", [])
        if len(elev) != 9:
            raise RuntimeError("Open-Meteo Elevation nie zwróciło 9 punktów")
        return [float(x) for x in elev]

    @jedno_pobranie_naraz
    def pobierz_nachylenie_i_ekspozycje(self, krok_m: float = 25.0) -> Dict[str, Any]:
        klucz = f"v3_{round(self.lat, 4)}_{round(self.lon, 4)}_{krok_m}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
        if z_cache is not None:
            return z_cache

        e0, n0 = self.to_2180.transform(self.lon, self.lat)
        punkty = [
            (e0 - krok_m, n0 + krok_m), (e0, n0 + krok_m), (e0 + krok_m, n0 + krok_m),
            (e0 - krok_m, n0),          (e0, n0),          (e0 + krok_m, n0),
            (e0 - krok_m, n0 - krok_m), (e0, n0 - krok_m), (e0 + krok_m, n0 - krok_m),
        ]

        zrodlo = None
        ostrzezenie = None
        wysokosci = None

        kolejnosc = [
            (
                self._pobierz_wysokosci_gugik,
                "GUGiK NMT (siatka 1 m, obliczenia metodą Horna)",
                None,
            ),
            (
                self._pobierz_wysokosci_opentopodata,
                "OpenTopoData EU-DEM v1.1 (25 m — zapasowe)",
                "NMT GUGiK chwilowo niedostępne — nachylenie wyliczono z europejskiego modelu EU-DEM (rozdzielczość 25 m).",
            ),
            (
                self._pobierz_wysokosci_open_meteo,
                "Open-Meteo Elevation (Copernicus DEM 90 m — zapasowe)",
                "NMT GUGiK i EU-DEM niedostępne — nachylenie wyliczono z modelu Copernicus DEM (rozdzielczość 90 m).",
            ),
        ]

        for funkcja, opis_zrodla, opis_ostrz in kolejnosc:
            try:
                wysokosci = funkcja(punkty)
                zrodlo = opis_zrodla
                ostrzezenie = opis_ostrz
                break
            except Exception:
                continue

        if wysokosci is None:
            return {
                "nachylenie_sr": None,
                "ekspozycja": None,
                "zrodlo": "brak danych",
                "ostrzezenie": "Brak danych o rzeźbie terenu (wszystkie serwery wysokościowe chwilowo niedostępne).",
            }

        a, b, c, d, e, f, g, h, i = wysokosci
        dz_dx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * krok_m)
        dz_dy = ((a + 2 * b + c) - (g + 2 * h + i)) / (8.0 * krok_m)

        nachylenie_st = round(math.degrees(math.atan(math.hypot(dz_dx, dz_dy))), 2)
        if nachylenie_st < 0.5:
            ekspozycja = "Płaski"
        else:
            azymut = math.degrees(math.atan2(-dz_dx, -dz_dy)) % 360.0
            kierunki = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
            ekspozycja = kierunki[int((azymut + 22.5) // 45) % 8]

        wynik = {
            "nachylenie_sr": nachylenie_st,
            "ekspozycja": ekspozycja,
            "zrodlo": zrodlo,
            "ostrzezenie": ostrzezenie,
        }
        _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
        return wynik


class Dane_Satelitarne:
    """Pobiera bezchmurną scenę Sentinel-2 (do 10 lat wstecz) z Earth Search i liczy NDVI oraz NDMI."""
    STAC_SEARCH_URL = "https://earth-search.aws.element84.com/v1/search"
    CACHE_FILE = "satelita_cache.json"
    # 3 kanały (red, nir, swir16) naraz albo po kolei. Naraz zwykle szybciej przy dalekim serwerze,
    # po kolei - gdy łącze jest wąskie i równoległe pobieranie tylko się dzieli przepustowością.
    # Zmienna środowiskowa SATELITA_KANALY_NARAZ=0 włącza pobieranie po kolei.
    KANALY_NARAZ = os.environ.get("SATELITA_KANALY_NARAZ", "1").strip() != "0"
    DNI_NA_NOWE_SCENY = 7      # dla nowszych dat nie zapisujemy "brak sceny", bo sceny mogą jeszcze dojść
    # Limity GDAL/libcurl. Odczyt piksela ściąga cały kafelek (ok. 1-2 MB) z serwera w USA.
    # Wolne, ale płynące pobieranie ma się dokończyć; zawieszone (poniżej 20 KB/s przez 5 s) - zostać ucięte
    # i ponowione raz. Sprawdzone na lokalnym serwerze: 2 MB przy 120 KB/s kończy się po 17 s, zawieszony
    # transfer zostaje przerwany po ok. 11 s (5 s + jedna ponowna próba).
    GDAL_OPCJE: Dict[str, Any] = {
        "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
        "AWS_NO_SIGN_REQUEST": "YES",
        "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif",
        "GDAL_HTTP_CONNECTTIMEOUT": "3",
        "GDAL_HTTP_TIMEOUT": "20",
        "GDAL_HTTP_LOW_SPEED_TIME": "5",
        "GDAL_HTTP_LOW_SPEED_LIMIT": "20000",
        "GDAL_HTTP_MAX_RETRY": "1",
        "GDAL_HTTP_RETRY_DELAY": "0.5",
        "GDAL_HTTP_MULTIPLEX": "YES",
        "VSI_CACHE": "TRUE",
    }

    def __init__(self, wspolrzedne: Tuple[float, float], data_analizy: Optional[date] = None):
        self.lat, self.lon = wspolrzedne
        self.data_analizy = data_analizy or date.today()

    def _wyszukaj_sceny(self, kolekcja: str, dni_wstecz: int, max_chmury: int) -> list:
        start = (self.data_analizy - timedelta(days=dni_wstecz)).isoformat()
        koniec = self.data_analizy.isoformat()
        payload = {
            "collections": [kolekcja],
            "intersects": {"type": "Point", "coordinates": [self.lon, self.lat]},
            "datetime": f"{start}T00:00:00Z/{koniec}T23:59:59Z",
            "query": {"eo:cloud_cover": {"lt": max_chmury}},
            "sortby": [{"field": "properties.datetime", "direction": "desc"}],
            "limit": 2,
        }
        resp = requests.post(self.STAC_SEARCH_URL, json=payload, timeout=(3, 8))
        resp.raise_for_status()
        return resp.json().get("features", [])

    def _odczytaj_piksel_odbicia(self, asset: dict, uzyj_offsetu: bool = True) -> Optional[float]:
        href = asset["href"]
        band_meta = (asset.get("raster:bands") or [{}])[0]
        scale = band_meta.get("scale", 0.0001)
        offset = band_meta.get("offset", -0.1) if uzyj_offsetu else 0.0

        with rasterio.Env(**self.GDAL_OPCJE):
            with rasterio.open(href) as src:
                transformer = Transformer.from_crs("EPSG:4326", src.crs, always_xy=True)
                x, y = transformer.transform(self.lon, self.lat)
                val = float(next(src.sample([(x, y)]))[0])

        if val == 0:
            return None
        return max(0.0, val * scale + offset)

    @jedno_pobranie_naraz
    def pobierz_ndvi_i_ndmi(self) -> Dict[str, Any]:
        klucz = f"v2_{round(self.lat, 4)}_{round(self.lon, 4)}_{self.data_analizy.isoformat()}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
        if z_cache is not None:
            return z_cache

        kolekcje = [
            ("sentinel-2-c1-l2a", True),
            ("sentinel-2-l2a", False),
        ]

        # Czy któreś zapytanie padło przez sieć/serwer. Tylko gdy NIE padło, "brak sceny"
        # jest pewną odpowiedzią i można ją zapisać do cache.
        blad_sieci = False

        for kolekcja, uzyj_offsetu in kolekcje:
            t_szukaj = time.perf_counter()
            try:
                sceny = self._wyszukaj_sceny(kolekcja, dni_wstecz=60, max_chmury=30)
                rozszerzone_okno = False
                if not sceny:
                    sceny = self._wyszukaj_sceny(kolekcja, dni_wstecz=120, max_chmury=60)
                    rozszerzone_okno = True
            except Exception as err:
                print(f"      satelita: wyszukiwanie {kolekcja} – błąd po {time.perf_counter() - t_szukaj:.1f} s ({err})")
                blad_sieci = True
                continue
            print(f"      satelita: wyszukiwanie {kolekcja} {time.perf_counter() - t_szukaj:.1f} s, scen: {len(sceny)}")

            for scena in sceny:
                assets = scena.get("assets", {})
                if not all(k in assets for k in ("red", "nir", "swir16")):
                    continue
                t_odczyt = time.perf_counter()
                try:
                    czytaj = lambda k: self._odczytaj_piksel_odbicia(assets[k], uzyj_offsetu=uzyj_offsetu)  # noqa: E731
                    if self.KANALY_NARAZ:
                        # każdy kanał to osobny plik na S3
                        with ThreadPoolExecutor(max_workers=3) as pula:
                            red, nir, swir16 = pula.map(czytaj, ("red", "nir", "swir16"))
                    else:
                        red, nir, swir16 = (czytaj(k) for k in ("red", "nir", "swir16"))
                except Exception as err:
                    przyczyna = err.__cause__ or err.__context__  # rasterio: "Read failed. See previous exception"
                    print(f"      satelita: odczyt sceny – błąd po {time.perf_counter() - t_odczyt:.1f} s "
                          f"({err}{' | przyczyna: ' + str(przyczyna)[:200] if przyczyna else ''})")
                    blad_sieci = True
                    continue
                print(f"      satelita: odczyt 3 kanałów ({'naraz' if self.KANALY_NARAZ else 'po kolei'}) sceny "
                      f"{scena['properties'].get('datetime', '')[:10]} {time.perf_counter() - t_odczyt:.1f} s")

                if red is None or nir is None or swir16 is None:
                    continue
                if (nir + red) == 0 or (nir + swir16) == 0:
                    continue

                data_sceny = scena["properties"].get("datetime", "")[:10]
                chmury = round(float(scena["properties"].get("eo:cloud_cover", 0.0)), 1)
                ostrzezenie = None
                if rozszerzone_okno:
                    ostrzezenie = (
                        f"Duże zachmurzenie przed {self.data_analizy} — użyto starszej sceny Sentinel-2 "
                        f"z dnia {data_sceny} (zachmurzenie sceny {chmury}%)."
                    )

                wynik = {
                    "ndvi": round((nir - red) / (nir + red), 3),
                    "ndwi_ndmi": round((nir - swir16) / (nir + swir16), 3),
                    "data_sceny": data_sceny,
                    "zrodlo": f"Sentinel-2 Earth Search ({kolekcja}, scena z {data_sceny}, chmury {chmury}%)",
                    "ostrzezenie": ostrzezenie,
                }
                _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
                return wynik
            if sceny:
                break  # sceny były, ale nie dało się ich odczytać - druga kolekcja to te same pliki, szkoda czasu

        brak = {
            "ndvi": None,
            "ndwi_ndmi": None,
            "data_sceny": None,
            "zrodlo": "brak danych",
            "ostrzezenie": f"Brak bezchmurnego zdjęcia satelitarnego Sentinel-2 w oknie 120 dni przed {self.data_analizy}.",
        }
        # Zapis "brak sceny" tylko gdy serwery odpowiedziały poprawnie i data jest na tyle stara,
        # że nowe sceny już się nie pojawią (Earth Search dodaje sceny z kilkudniowym opóźnieniem)
        if not blad_sieci and self.data_analizy <= date.today() - timedelta(days=self.DNI_NA_NOWE_SCENY):
            _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, brak)
        return brak


class Dane_Glebowe:
    """Uziarnienie (ił, piasek) i węgiel organiczny 0–30 cm z ISRIC SoilGrids v2.0 (250 m), bez fałszywych zer.
    Kolejność źródeł:
      1. lokalny plik dla Polski (dane/gleba_polska.tif, tworzy go skrypt przygotuj_glebe_polska.py) - ms, offline;
      2. REST API SoilGrids (rest.isric.org) - w wersji beta, bywa wolne i zwraca błędy 5xx;
      3. pliki SoilGrids czytane bezpośrednio z files.isric.org (inna infrastruktura niż REST API)."""
    SOILGRIDS_URL = "https://rest.isric.org/soilgrids/v2.0/properties/query"
    PLIKI_URL = os.environ.get("SOILGRIDS_PLIKI_URL", "https://files.isric.org/soilgrids/latest/data").rstrip("/")
    PLIK_VRT = PLIKI_URL + "/{wlasciwosc}/{wlasciwosc}_{glebokosc}_mean.vrt"
    PLIK_LOKALNY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dane", "gleba_polska.tif")
    UKLAD_IGH = "+proj=igh +lat_0=0 +lon_0=0 +datum=WGS84 +units=m +no_defs"  # układ plików SoilGrids
    CACHE_FILE = "gleba_cache.json"
    WLASCIWOSCI = ("clay", "sand", "soc")
    GLEBOKOSCI = ("0-5cm", "5-15cm", "15-30cm")
    NODATA = -32768
    ZRODLO = "ISRIC SoilGrids v2.0 (0–30 cm, rozdzielczość 250 m)"

    def __init__(self, wspolrzedne: Tuple[float, float]):
        self.lat, self.lon = wspolrzedne

    # --- źródła; każde zwraca {"clay": %, "sand": %, "soc": g/kg} (średnia z 0-30 cm) albo rzuca wyjątek

    def _z_pliku_lokalnego(self) -> Dict[str, float]:
        """Pasma pliku: 1 = ił, 2 = piasek, 3 = węgiel organiczny - surowe wartości SoilGrids (x10)."""
        with rasterio.open(self.PLIK_LOKALNY) as src:
            x, y = Transformer.from_crs("EPSG:4326", src.crs, always_xy=True).transform(self.lon, self.lat)
            wartosci = [float(v) for v in next(src.sample([(x, y)]))]
            nodata = src.nodata
        wyniki = {}
        for nazwa, v in zip(self.WLASCIWOSCI, wartosci):
            if v != v or (nodata is not None and v == nodata) or v <= self.NODATA:
                continue
            wyniki[nazwa] = v / 10.0
        return wyniki

    def _z_rest_api(self) -> Dict[str, float]:
        params = [("lon", self.lon), ("lat", self.lat)]
        params += [("property", w) for w in self.WLASCIWOSCI]
        params += [("depth", g) for g in self.GLEBOKOSCI]
        params += [("value", "mean")]
        resp = requests.get(self.SOILGRIDS_URL, params=params, timeout=(3, 7))
        resp.raise_for_status()
        wyniki = {}
        for layer in resp.json().get("properties", {}).get("layers", []):
            d_factor = layer["unit_measure"]["d_factor"]
            wartosci = [d["values"]["mean"] / d_factor for d in layer["depths"]
                        if d["values"].get("mean") is not None]
            if wartosci:
                wyniki[layer["name"]] = sum(wartosci) / len(wartosci)
        return wyniki

    def _z_plikow_isric(self) -> Dict[str, float]:
        """Ten sam piksel co REST API, ale prosto z plików SoilGrids (VRT/GeoTIFF, odczyt fragmentu przez HTTP)."""
        x, y = Transformer.from_crs("EPSG:4326", self.UKLAD_IGH, always_xy=True).transform(self.lon, self.lat)

        def czytaj(wl_gl: Tuple[str, str]) -> Optional[float]:
            url = self.PLIK_VRT.format(wlasciwosc=wl_gl[0], glebokosc=wl_gl[1])
            with rasterio.Env(**{**Dane_Satelitarne.GDAL_OPCJE, "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".vrt,.tif"}):
                with rasterio.open(url) as src:
                    v = float(next(src.sample([(x, y)]))[0])
            return None if v <= self.NODATA or v == src.nodata else v / 10.0

        zadania = [(w, g) for w in self.WLASCIWOSCI for g in self.GLEBOKOSCI]
        with ThreadPoolExecutor(max_workers=len(zadania)) as pula:
            odczyty = list(pula.map(czytaj, zadania))
        wyniki = {}
        for w in self.WLASCIWOSCI:
            wartosci = [v for (wl, _), v in zip(zadania, odczyty) if wl == w and v is not None]
            if wartosci:
                wyniki[w] = sum(wartosci) / len(wartosci)
        return wyniki

    # --- wynik

    def _opisz(self, wyniki: Dict[str, float], zrodlo: str) -> Dict[str, Any]:
        if "clay" not in wyniki or "sand" not in wyniki:
            return {
                "kategoria_gleby": None,
                "prochnica_proc": None,
                "zrodlo": f"{zrodlo} (brak pokrycia w punkcie)",
                "ostrzezenie": "Brak danych glebowych w SoilGrids dla tej lokalizacji (działka w strefie zabudowanej lub poza maską glebową).",
            }
        il, piasek = wyniki["clay"], wyniki["sand"]
        if il < 10 and piasek >= 75:
            kategoria = "bardzo lekka"
        elif il < 18:
            kategoria = "lekka"
        elif il < 35:
            kategoria = "średnia"
        else:
            kategoria = "ciężka"
        prochnica_proc = None
        ostrzezenie = None
        if "soc" in wyniki:
            prochnica_proc = round((wyniki["soc"] / 10.0) * 1.724, 2)  # węgiel organiczny g/kg -> % próchnicy
        else:
            ostrzezenie = "Brak danych o zawartości węgla organicznego (próchnicy) w SoilGrids dla tego punktu."
        return {"kategoria_gleby": kategoria, "prochnica_proc": prochnica_proc, "zrodlo": zrodlo, "ostrzezenie": ostrzezenie}

    @jedno_pobranie_naraz
    def pobierz_glebe(self) -> Dict[str, Any]:
        # siatka ok. 250 m (rozdzielczość SoilGrids): sąsiednie działki dzielą wynik
        klucz = f"v3_{round(self.lat * 400) / 400}_{round(self.lon * 400) / 400}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
        if z_cache is not None:
            return z_cache

        zrodla = []
        if os.path.exists(self.PLIK_LOKALNY):
            zrodla.append((self._z_pliku_lokalnego, f"{self.ZRODLO} – plik lokalny dla Polski"))
        zrodla += [
            (self._z_rest_api, f"{self.ZRODLO} – REST API"),
            (self._z_plikow_isric, f"{self.ZRODLO} – pliki files.isric.org"),
        ]
        bledy = []
        for funkcja, opis in zrodla:
            t = time.perf_counter()
            try:
                wyniki = funkcja()
            except Exception as err:
                bledy.append(krotki_blad(err))
                print(f"      gleba: {opis} – błąd po {time.perf_counter() - t:.1f} s ({krotki_blad(err)})")
                continue
            print(f"      gleba: {opis} {time.perf_counter() - t:.1f} s")
            wynik = self._opisz(wyniki, opis)
            _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
            return wynik

        return {
            "kategoria_gleby": None,
            "prochnica_proc": None,
            "zrodlo": "brak danych",
            "ostrzezenie": f"Brak danych glebowych (serwery ISRIC SoilGrids chwilowo niedostępne: {'; '.join(bledy)}).",
        }


# Identyfikujący User-Agent dla usług OpenStreetMap (OSM API, Overpass) i MET Norway.
# Overpass odrzuca albo spowalnia zapytania bez "sensownego" User-Agenta (406 / 429 / kolejka).
# Na produkcji ustaw KONTAKT_APLIKACJI (np. adres e-mail zespołu) - usługi proszą o kontakt.
KONTAKT_APLIKACJI = os.environ.get("KONTAKT_APLIKACJI", "").strip()
USER_AGENT = "AsystentWodyNaDzialce/1.0 (Hacknation 2026, zadanie KOWR" + (
    f"; {KONTAKT_APLIKACJI}" if KONTAKT_APLIKACJI else "") + ")"


class Dane_Hydrologiczne:
    """Odległość [m] od granicy działki do najbliższego cieku, rowu lub zbiornika (OpenStreetMap).
    Kolejność: OSM Map API (600 m, potem 1500 m) -> Overpass (3 serwery naraz, 2000 m).
    Bez granic działki (sam punkt z mapy) odległość liczona jest od punktu."""
    OSM_MAP_API = "https://api.openstreetmap.org/api/0.6/map.json"
    OVERPASS_URLS = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
    ]
    CACHE_FILE = "hydro_cache.json"
    DOZWOLONE_CIEKI = {"river", "stream", "ditch", "drain", "canal"}
    PROMIENIE_MAP_API = (600, 1500)
    NAZWY_TYPOW = {"river": "rzeka", "stream": "strumień", "ditch": "rów", "drain": "rów odwadniający",
                   "canal": "kanał"}
    PROMIEN_OVERPASS = 2000

    def __init__(self, wspolrzedne: Tuple[float, float], geometria: Optional[str] = None):
        self.lat, self.lon = wspolrzedne
        self.to_2180 = Transformer.from_crs("EPSG:4326", "EPSG:2180", always_xy=True)
        self.to_4326 = Transformer.from_crs("EPSG:2180", "EPSG:4326", always_xy=True)
        e0, n0 = self.to_2180.transform(self.lon, self.lat)
        self.punkt_2180 = Point(e0, n0)

        # granice działki w EPSG:2180 (geometria z ekstraktora jest w EPSG:4326, kolejność lon lat)
        self.obszar_2180 = None
        if geometria:
            try:
                g = shapely_wkt.loads(str(geometria))
                if not g.is_empty and g.geom_type in ("Polygon", "MultiPolygon"):
                    self.obszar_2180 = shapely_transform(self.to_2180.transform, g)
            except Exception:
                self.obszar_2180 = None
        self.cel = self.obszar_2180 if self.obszar_2180 is not None else self.punkt_2180
        self.najblizszy: Optional[str] = None
        minx, miny, maxx, maxy = self.cel.bounds
        # najdalszy róg działki od środka - o tyle poszerzamy promień wyszukiwania wokół środka
        self.zasieg_m = max(math.hypot(x - e0, y - n0) for x in (minx, maxx) for y in (miny, maxy))

    def _opis_obiektu(self, el: dict) -> str:
        """Np. 'rów „Rów Główny” (OSM way 123)' - żeby wynik dało się sprawdzić na openstreetmap.org."""
        tags = el.get("tags", {})
        typ = self.NAZWY_TYPOW.get(tags.get("waterway", ""), "zbiornik wodny")
        nazwa = f" „{tags['name']}”" if tags.get("name") else ""
        return f"{typ}{nazwa} (OSM way {el.get('id')})"

    def _odleglosc(self, punkty_2180: list) -> Optional[float]:
        if not punkty_2180:
            return None
        geom = LineString(punkty_2180) if len(punkty_2180) >= 2 else Point(punkty_2180[0])
        return self.cel.distance(geom)

    def _dystans_z_osm_map_api(self, promien_m: int) -> Tuple[bool, Optional[float]]:
        """Zwraca (czy_zapytanie_sie_udalo, dystans_m_lub_None). Obszar: granice działki + promien_m."""
        minx, miny, maxx, maxy = self.cel.bounds
        rogi = [self.to_4326.transform(x, y) for x in (minx - promien_m, maxx + promien_m)
                for y in (miny - promien_m, maxy + promien_m)]
        lons, lats = [r[0] for r in rogi], [r[1] for r in rogi]
        bbox = f"{min(lons):.6f},{min(lats):.6f},{max(lons):.6f},{max(lats):.6f}"

        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        resp = requests.get(self.OSM_MAP_API, params={"bbox": bbox}, headers=headers, timeout=(3, 8))
        if resp.status_code != 200:
            return False, None  # np. 400 przy zbyt wielu obiektach w mieście -> Overpass

        elementy = resp.json().get("elements", [])
        wezly = {el["id"]: (el["lon"], el["lat"]) for el in elementy if el.get("type") == "node"}
        min_dystans = None
        for el in elementy:
            if el.get("type") != "way":
                continue
            tags = el.get("tags", {})
            if tags.get("natural") != "water" and tags.get("waterway") not in self.DOZWOLONE_CIEKI:
                continue
            d = self._odleglosc([self.to_2180.transform(*wezly[nid]) for nid in el.get("nodes", []) if nid in wezly])
            if d is not None and d <= promien_m and (min_dystans is None or d < min_dystans):
                min_dystans = d
                self.najblizszy = self._opis_obiektu(el)
        return True, (round(min_dystans, 1) if min_dystans is not None else None)

    def _dystans_z_overpass(self, promien_m: int) -> Tuple[bool, Optional[float]]:
        # around: wokół środka działki (z zapasem na jej wielkość), filtr typów cieków po stronie serwera;
        # out geom zostaje, bo odległość liczymy do całej linii rowu/rzeki, a nie do jej środka
        zasieg = int(promien_m + self.zasieg_m)
        cieki = "|".join(sorted(self.DOZWOLONE_CIEKI))
        query = f"""
        [out:json][timeout:5];
        (
          way["waterway"~"^({cieki})$"](around:{zasieg},{self.lat:.6f},{self.lon:.6f});
          way["natural"="water"](around:{zasieg},{self.lat:.6f},{self.lon:.6f});
        );
        out geom;
        """
        headers = {"User-Agent": USER_AGENT}

        def _zapytaj(url: str) -> dict:
            resp = requests.post(url, data={"data": query}, headers=headers, timeout=(3, 7))
            resp.raise_for_status()
            data = resp.json()
            # Overpass przy przeciążeniu potrafi zwrócić 200 z pustą listą i uwagą o błędzie -
            # to nie znaczy "brak wody w okolicy", więc traktujemy to jak awarię serwera
            if "runtime error" in str(data.get("remark", "")).lower():
                raise RuntimeError(data["remark"])
            return data

        # Wszystkie serwery naraz, bierzemy pierwszą poprawną odpowiedź (bywają przeciążone)
        pula = ThreadPoolExecutor(max_workers=len(self.OVERPASS_URLS))
        try:
            for fut in as_completed([pula.submit(_zapytaj, url) for url in self.OVERPASS_URLS]):
                try:
                    data = fut.result()
                except Exception:
                    continue
                min_dystans = None
                for el in data.get("elements", []):
                    tags = el.get("tags", {})
                    if tags.get("natural") != "water" and tags.get("waterway") not in self.DOZWOLONE_CIEKI:
                        continue
                    d = self._odleglosc([self.to_2180.transform(pt["lon"], pt["lat"]) for pt in el.get("geometry", [])])
                    if d is not None and d <= promien_m and (min_dystans is None or d < min_dystans):
                        min_dystans = d
                        self.najblizszy = self._opis_obiektu(el)
                return True, (round(min_dystans, 1) if min_dystans is not None else None)
        finally:
            pula.shutdown(wait=False, cancel_futures=True)
        return False, None

    @jedno_pobranie_naraz
    def pobierz_odleglosc_od_wody(self) -> Dict[str, Any]:
        od_czego = "od granicy działki" if self.obszar_2180 is not None else "od wskazanego punktu"
        rodzaj = f"g{round(self.obszar_2180.area)}" if self.obszar_2180 is not None else "p"
        klucz = f"v4_{round(self.lat, 5)}_{round(self.lon, 5)}_{rodzaj}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
        if z_cache is not None:
            return z_cache

        def _wynik(odl: Optional[float], zrodlo: str, promien: int, do_cache: bool = True,
                   dopisek: str = "") -> Dict[str, Any]:
            if odl is not None and self.najblizszy:
                gdzie = "przecina działkę lub biegnie wzdłuż jej granicy" if odl < 1 else f"{odl:.0f} m {od_czego}"
                najblizej = f"; najbliżej: {self.najblizszy} – {gdzie}"
            else:
                najblizej = ""
            wynik = {
                "odl_od_wody_m": odl,
                "zrodlo": f"{zrodlo} (cieki, rowy melioracyjne, zbiorniki; odległość {od_czego}{najblizej})",
                "ostrzezenie": None if odl is not None else (
                    f"Brak zinwentaryzowanych cieków, rowów lub zbiorników wodnych w promieniu {promien} m "
                    f"{od_czego}{dopisek}."),
            }
            if do_cache:
                _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
            return wynik

        # 1. OSM Map API: małe obszary, zwykle odpowiada w 1-2 s
        sprawdzony_map_api = None
        for promien in self.PROMIENIE_MAP_API:
            try:
                ok, d = self._dystans_z_osm_map_api(promien)
            except Exception:
                ok, d = False, None
            if not ok:
                break
            sprawdzony_map_api = promien
            if d is not None:
                return _wynik(d, "OpenStreetMap Map API v0.6", promien)
        if sprawdzony_map_api == self.PROMIENIE_MAP_API[-1]:
            return _wynik(None, "OpenStreetMap Map API v0.6", sprawdzony_map_api)

        # 2. Overpass: gdy Map API odmówiło (np. za dużo obiektów w mieście) albo nie odpowiada
        ok_ov, d_ov = self._dystans_z_overpass(self.PROMIEN_OVERPASS)
        if ok_ov:
            return _wynik(d_ov, "OpenStreetMap Overpass API", self.PROMIEN_OVERPASS)

        # 3. Wynik częściowy: wiadomo tylko, że w małym promieniu nie ma wody - bez zapisu do cache
        if sprawdzony_map_api is not None:
            return _wynik(None, "OpenStreetMap Map API v0.6", sprawdzony_map_api, do_cache=False,
                          dopisek=" (dalszy obszar chwilowo niedostępny)")
        return {
            "odl_od_wody_m": None,
            "zrodlo": "brak danych",
            "ostrzezenie": "Brak danych hydrologicznych (serwery OpenStreetMap chwilowo niedostępne).",
        }
