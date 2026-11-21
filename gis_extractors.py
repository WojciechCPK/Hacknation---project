from datetime import date, timedelta
from typing import Tuple, Dict, Optional, Any
import json
import math
import os
import threading
import requests
import rasterio
from pyproj import Transformer
from shapely.geometry import Point, LineString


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

    @staticmethod
    def _pobierz_krotko(url: str, params: Optional[dict] = None, limit_bajtow: int = 4096) -> str:
        """GET, ale czyta najwyżej `limit_bajtow` odpowiedzi (nie ściąga setek KB, gdy usługa zwróci śmieci)."""
        with requests.get(url, params=params, timeout=8, stream=True) as resp:
            resp.raise_for_status()
            dane = resp.raw.read(limit_bajtow, decode_content=True)
        return dane.decode("utf-8", errors="replace")

    @staticmethod
    def _wysokosc_ok(h: float) -> bool:
        # -9999 itp. = brak danych; dokładnie 0 GUGiK zwraca dla punktu poza zasięgiem NMT
        return math.isfinite(h) and h > -500 and h != 0.0

    def _wysokosci_z_listy(self, tekst: str, n: int) -> Optional[list[float]]:
        """Odczyt odpowiedzi GetHByPointList niezależnie od separatorów (przecinki, nowe linie, spacje).
        Format z dokumentacji: 'x y h,x y h,...' - bierzemy co trzecią liczbę."""
        tokeny = re.findall(r"-?\d+(?:\.\d+)?", tekst)
        if any(len(t) > 20 for t in tokeny):   # np. ciąg "010101..." zamiast współrzędnych i wysokości
            return None
        liczby = [float(t) for t in tokeny]
        if len(liczby) == 3 * n:
            wys = liczby[2::3]
        elif len(liczby) == n:          # gdyby usługa zwróciła same wysokości
            wys = liczby
        else:
            return None
        return wys if all(self._wysokosc_ok(h) for h in wys) else None

    def _wysokosc_punktu(self, x_pl: float, y_pl: float) -> float:
        """GetHbyXY dla jednego punktu (x = northing, y = easting w PUWG 1992)."""
        tekst = self._pobierz_krotko(
            self.GUGIK_NMT_URL,
            params={"request": "GetHbyXY", "x": f"{x_pl:.2f}", "y": f"{y_pl:.2f}"},
            limit_bajtow=64,
        ).strip().replace(",", ".")
        if not re.fullmatch(r"-?\d{1,5}(?:\.\d+)?", tekst):
            raise RuntimeError(f"NMT GUGiK: niepoprawna odpowiedź dla punktu ({tekst[:40]!r}...)")
        h = float(tekst)
        if not self._wysokosc_ok(h):
            raise RuntimeError(f"NMT GUGiK: brak wysokości dla punktu ({tekst!r})")
        return h

    def _pobierz_wysokosci_gugik(self, punkty_2180) -> list[float]:
        # GUGiK oczekuje "x y" w konwencji geodezyjnej: x = northing, y = easting
        lista_str = ",".join(f"{n:.2f} {e:.2f}" for e, n in punkty_2180)
        resp = requests.get(
            self.GUGIK_NMT_URL,
            params={"request": "GetHByPointList", "list": lista_str},
            timeout=10,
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
            timeout=12,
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
            timeout=10,
        )
        resp.raise_for_status()
        elev = resp.json().get("elevation", [])
        if len(elev) != 9:
            raise RuntimeError("Open-Meteo Elevation nie zwróciło 9 punktów")
        return [float(x) for x in elev]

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
            "limit": 5,
        }
        resp = requests.post(self.STAC_SEARCH_URL, json=payload, timeout=18)
        resp.raise_for_status()
        return resp.json().get("features", [])

    def _odczytaj_piksel_odbicia(self, asset: dict, uzyj_offsetu: bool = True) -> Optional[float]:
        href = asset["href"]
        band_meta = (asset.get("raster:bands") or [{}])[0]
        scale = band_meta.get("scale", 0.0001)
        offset = band_meta.get("offset", -0.1) if uzyj_offsetu else 0.0

        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", AWS_NO_SIGN_REQUEST="YES"):
            with rasterio.open(href) as src:
                transformer = Transformer.from_crs("EPSG:4326", src.crs, always_xy=True)
                x, y = transformer.transform(self.lon, self.lat)
                val = float(next(src.sample([(x, y)]))[0])

        if val == 0:
            return None
        return max(0.0, val * scale + offset)

    def pobierz_ndvi_i_ndmi(self) -> Dict[str, Any]:
        klucz = f"v2_{round(self.lat, 4)}_{round(self.lon, 4)}_{self.data_analizy.isoformat()}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
        if z_cache is not None:
            return z_cache

        kolekcje = [
            ("sentinel-2-c1-l2a", True),
            ("sentinel-2-l2a", False),
        ]

        for kolekcja, uzyj_offsetu in kolekcje:
            try:
                sceny = self._wyszukaj_sceny(kolekcja, dni_wstecz=60, max_chmury=30)
                rozszerzone_okno = False
                if not sceny:
                    sceny = self._wyszukaj_sceny(kolekcja, dni_wstecz=120, max_chmury=60)
                    rozszerzone_okno = True
            except Exception:
                continue

            for scena in sceny:
                assets = scena.get("assets", {})
                if not all(k in assets for k in ("red", "nir", "swir16")):
                    continue
                try:
                    red = self._odczytaj_piksel_odbicia(assets["red"], uzyj_offsetu=uzyj_offsetu)
                    nir = self._odczytaj_piksel_odbicia(assets["nir"], uzyj_offsetu=uzyj_offsetu)
                    swir16 = self._odczytaj_piksel_odbicia(assets["swir16"], uzyj_offsetu=uzyj_offsetu)
                except Exception:
                    continue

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

        return {
            "ndvi": None,
            "ndwi_ndmi": None,
            "data_sceny": None,
            "zrodlo": "brak danych",
            "ostrzezenie": f"Brak bezchmurnego zdjęcia satelitarnego Sentinel-2 w oknie 120 dni przed {self.data_analizy}.",
        }


class Dane_Glebowe:
    """Pobiera uziarnienie i węgiel organiczny (0–30 cm) z ISRIC SoilGrids v2.0 (bez fałszywych zer)."""
    SOILGRIDS_URL = "https://rest.isric.org/soilgrids/v2.0/properties/query"
    CACHE_FILE = "gleba_cache.json"

    def __init__(self, wspolrzedne: Tuple[float, float]):
        self.lat, self.lon = wspolrzedne

    def pobierz_glebe(self) -> Dict[str, Any]:
        klucz = f"v2_{round(self.lat, 4)}_{round(self.lon, 4)}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
        if z_cache is not None:
            return z_cache

        params = [
            ("lon", self.lon),
            ("lat", self.lat),
            ("property", "clay"),
            ("property", "sand"),
            ("property", "silt"),
            ("property", "soc"),
            ("depth", "0-5cm"),
            ("depth", "5-15cm"),
            ("depth", "15-30cm"),
            ("value", "mean"),
        ]
        try:
            resp = requests.get(self.SOILGRIDS_URL, params=params, timeout=20)
            resp.raise_for_status()
            layers = resp.json().get("properties", {}).get("layers", [])
        except Exception as err:
            return {
                "kategoria_gleby": None,
                "prochnica_proc": None,
                "zrodlo": "brak danych",
                "ostrzezenie": f"Brak danych glebowych (serwer ISRIC SoilGrids chwilowo niedostępny: {err}).",
            }

        wyniki = {}
        for layer in layers:
            nazwa = layer["name"]
            d_factor = layer["unit_measure"]["d_factor"]
            wartosci = [
                d["values"]["mean"] / d_factor
                for d in layer["depths"]
                if d["values"].get("mean") is not None
            ]
            if wartosci:
                wyniki[nazwa] = sum(wartosci) / len(wartosci)

        if "clay" not in wyniki or "sand" not in wyniki:
            wynik = {
                "kategoria_gleby": None,
                "prochnica_proc": None,
                "zrodlo": "ISRIC SoilGrids v2.0 (brak pokrycia w punkcie)",
                "ostrzezenie": "Brak danych glebowych w SoilGrids dla tej lokalizacji (działka w strefie zabudowanej lub poza maską glebową).",
            }
            _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
            return wynik

        il = wyniki["clay"]
        piasek = wyniki["sand"]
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
            prochnica_proc = round((wyniki["soc"] / 10.0) * 1.724, 2)
        else:
            ostrzezenie = "Brak danych o zawartości węgla organicznego (próchnicy) w SoilGrids dla tego punktu."

        wynik = {
            "kategoria_gleby": kategoria,
            "prochnica_proc": prochnica_proc,
            "zrodlo": "ISRIC SoilGrids v2.0 (0–30 cm, rozdzielczość 250 m)",
            "ostrzezenie": ostrzezenie,
        }
        _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
        return wynik


class Dane_Hydrologiczne:
    """Oblicza odległość [m] od najbliższego cieku, rowu lub zbiornika (OSM Map API v0.6 + fallback Overpass)."""
    OSM_MAP_API = "https://api.openstreetmap.org/api/0.6/map.json"
    OVERPASS_URLS = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
    ]
    CACHE_FILE = "hydro_cache.json"
    DOZWOLONE_CIEKI = {"river", "stream", "ditch", "drain", "canal"}

    def __init__(self, wspolrzedne: Tuple[float, float]):
        self.lat, self.lon = wspolrzedne
        self.to_2180 = Transformer.from_crs("EPSG:4326", "EPSG:2180", always_xy=True)

    def _dystans_z_osm_map_api(self, promien_m: int) -> Tuple[bool, Optional[float]]:
        """Zwraca (czy_zapytanie_sie_udalo, dystans_m_lub_None)."""
        d_lat = promien_m / 111_320.0
        d_lon = promien_m / (111_320.0 * math.cos(math.radians(self.lat)))
        bbox = f"{self.lon - d_lon:.6f},{self.lat - d_lat:.6f},{self.lon + d_lon:.6f},{self.lat + d_lat:.6f}"

        headers = {"User-Agent": "HacknationAgroApp/1.0", "Accept": "application/json"}
        resp = requests.get(self.OSM_MAP_API, params={"bbox": bbox}, headers=headers, timeout=10)
        if resp.status_code != 200:
            return False, None

        elementy = resp.json().get("elements", [])
        wezly = {el["id"]: (el["lon"], el["lat"]) for el in elementy if el.get("type") == "node"}

        e0, n0 = self.to_2180.transform(self.lon, self.lat)
        punkt_dzialki = Point(e0, n0)
        min_dystans = None

        for el in elementy:
            if el.get("type") != "way":
                continue
            tags = el.get("tags", {})
            if tags.get("natural") != "water" and tags.get("waterway") not in self.DOZWOLONE_CIEKI:
                continue

            punkty_2180 = [
                self.to_2180.transform(*wezly[nid])
                for nid in el.get("nodes", [])
                if nid in wezly
            ]
            if not punkty_2180:
                continue

            geom = LineString(punkty_2180) if len(punkty_2180) >= 2 else Point(punkty_2180[0])
            d = punkt_dzialki.distance(geom)
            if min_dystans is None or d < min_dystans:
                min_dystans = d

        return True, (round(min_dystans, 1) if min_dystans is not None else None)

    def _dystans_z_overpass(self, promien_m: int) -> Tuple[bool, Optional[float]]:
        d_lat = promien_m / 111_320.0
        d_lon = promien_m / (111_320.0 * math.cos(math.radians(self.lat)))
        bbox = f"{self.lat - d_lat:.6f},{self.lon - d_lon:.6f},{self.lat + d_lat:.6f},{self.lon + d_lon:.6f}"

        query = f"""
        [out:json][timeout:8][bbox:{bbox}];
        (
          way["waterway"];
          way["natural"="water"];
        );
        out geom;
        """
        headers = {"User-Agent": "HacknationAgroApp/1.0"}
        for url in self.OVERPASS_URLS:
            try:
                resp = requests.post(url, data={"data": query}, headers=headers, timeout=10)
                resp.raise_for_status()
                data = resp.json()
            except Exception:
                continue

            e0, n0 = self.to_2180.transform(self.lon, self.lat)
            punkt_dzialki = Point(e0, n0)
            min_dystans = None

            for el in data.get("elements", []):
                tags = el.get("tags", {})
                if tags.get("natural") != "water" and tags.get("waterway") not in self.DOZWOLONE_CIEKI:
                    continue
                punkty_2180 = [self.to_2180.transform(pt["lon"], pt["lat"]) for pt in el.get("geometry", [])]
                if not punkty_2180:
                    continue
                geom = LineString(punkty_2180) if len(punkty_2180) >= 2 else Point(punkty_2180[0])
                d = punkt_dzialki.distance(geom)
                if min_dystans is None or d < min_dystans:
                    min_dystans = d

            return True, (round(min_dystans, 1) if min_dystans is not None else None)

        return False, None

    def pobierz_odleglosc_od_wody(self, promien_m: int = 2000) -> Dict[str, Any]:
        klucz = f"v2_{round(self.lat, 4)}_{round(self.lon, 4)}_{promien_m}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
        if z_cache is not None:
            return z_cache

        udalo_sie_osm = False
        for r in (600, 1500):
            try:
                ok, d = self._dystans_z_osm_map_api(r)
                if ok:
                    udalo_sie_osm = True
                    if d is not None:
                        wynik = {
                            "odl_od_wody_m": d,
                            "zrodlo": "OpenStreetMap Map API v0.6 (cieki, rowy melioracyjne, zbiorniki)",
                            "ostrzezenie": None,
                        }
                        _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
                        return wynik
            except Exception:
                continue

        ok_ov, d_ov = self._dystans_z_overpass(promien_m)
        if ok_ov:
            if d_ov is not None:
                wynik = {
                    "odl_od_wody_m": d_ov,
                    "zrodlo": "OpenStreetMap Overpass API (cieki, rowy melioracyjne, zbiorniki)",
                    "ostrzezenie": None,
                }
            else:
                wynik = {
                    "odl_od_wody_m": None,
                    "zrodlo": "OpenStreetMap Overpass API",
                    "ostrzezenie": f"Brak zinwentaryzowanych cieków, rowów lub zbiorników wodnych w promieniu {promien_m} m.",
                }
            _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
            return wynik

        if udalo_sie_osm:
            wynik = {
                "odl_od_wody_m": None,
                "zrodlo": "OpenStreetMap Map API v0.6",
                "ostrzezenie": "Brak zinwentaryzowanych cieków, rowów lub zbiorników wodnych w promieniu 1500 m.",
            }
            _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
            return wynik

        return {
            "odl_od_wody_m": None,
            "zrodlo": "brak danych",
            "ostrzezenie": "Brak danych hydrologicznych (serwery OpenStreetMap chwilowo niedostępne).",
        }