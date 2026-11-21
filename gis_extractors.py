from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor
from typing import Tuple, Dict, Optional
from urllib.parse import quote
import math
import re
import requests
import rasterio
from pyproj import Transformer


class Dane_RzezbyTerenu:
    """Pobiera wysokości z NMT GUGiK (siatka 3x3) i liczy nachylenie oraz ekspozycję (algorytm Horna)."""
    GUGIK_NMT_URL = "https://services.gugik.gov.pl/nmt/"
    OPEN_METEO_ELEV_URL = "https://api.open-meteo.com/v1/elevation"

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
        # spacje jako %20 (nie "+"), przecinki bez kodowania - tak jak w przykładzie z dokumentacji GUGiK
        url = f"{self.GUGIK_NMT_URL}?request=GetHByPointList&list={quote(lista_str, safe=',.')}"
        try:
            tekst = self._pobierz_krotko(url, limit_bajtow=8192)
            wysokosci = self._wysokosci_z_listy(tekst, len(punkty_2180))
            if wysokosci is not None:
                return wysokosci
            print(f"    (NMT GUGiK: nieczytelna odpowiedź listy: {tekst[:80]!r}... -> pytam punkt po punkcie)")
        except requests.RequestException as err:
            print(f"    (NMT GUGiK GetHByPointList błąd: {err} -> pytam punkt po punkcie)")

        # Zapas: 9 zapytań GetHbyXY równolegle
        with ThreadPoolExecutor(max_workers=len(punkty_2180)) as pula:
            return list(pula.map(lambda p: self._wysokosc_punktu(p[1], p[0]), punkty_2180))

    def _pobierz_wysokosci_fallback(self, punkty_2180) -> list[float]:
        lats, lons = [], []
        for e, n in punkty_2180:
            lon, lat = self.to_4326.transform(e, n)
            lats.append(f"{lat:.6f}")
            lons.append(f"{lon:.6f}")
        resp = requests.get(
            self.OPEN_METEO_ELEV_URL,
            params={"latitude": ",".join(lats), "longitude": ",".join(lons)},
            timeout=15,
        )
        resp.raise_for_status()
        elev = resp.json().get("elevation", [])
        if len(elev) != 9:
            raise RuntimeError("Fallback elevation API nie zwróciło 9 punktów")
        return [float(x) for x in elev]

    def pobierz_nachylenie_i_ekspozycje(self, krok_m: float = 20.0) -> Dict[str, object]:
        e0, n0 = self.to_2180.transform(self.lon, self.lat)

        punkty = [
            (e0 - krok_m, n0 + krok_m), (e0, n0 + krok_m), (e0 + krok_m, n0 + krok_m),
            (e0 - krok_m, n0),          (e0, n0),          (e0 + krok_m, n0),
            (e0 - krok_m, n0 - krok_m), (e0, n0 - krok_m), (e0 + krok_m, n0 - krok_m),
        ]

        try:
            a, b, c, d, e, f, g, h, i = self._pobierz_wysokosci_gugik(punkty)
        except Exception as err:
            print(f"    (NMT GUGiK niedostępne: {str(err)[:150]} -> używam fallback Elevation API)")
            a, b, c, d, e, f, g, h, i = self._pobierz_wysokosci_fallback(punkty)

        dz_dx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8.0 * krok_m)
        dz_dy = ((a + 2 * b + c) - (g + 2 * h + i)) / (8.0 * krok_m)

        nachylenie_st = round(math.degrees(math.atan(math.hypot(dz_dx, dz_dy))), 2)

        if nachylenie_st < 0.5:
            ekspozycja = "Płaski"
        else:
            azymut = math.degrees(math.atan2(-dz_dx, -dz_dy)) % 360.0
            kierunki = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
            ekspozycja = kierunki[int((azymut + 22.5) // 45) % 8]

        return {"nachylenie_sr": nachylenie_st, "ekspozycja": ekspozycja}


class Dane_Satelitarne:
    """Pobiera bezchmurną scenę Sentinel-2 z publicznego Earth Search (bez konta) i liczy NDVI oraz NDMI."""
    STAC_SEARCH_URL = "https://earth-search.aws.element84.com/v1/search"

    def __init__(self, wspolrzedne: Tuple[float, float], data_analizy: date = date.today()):
        self.lat, self.lon = wspolrzedne
        self.data_analizy = data_analizy

    def _wyszukaj_sceny(self, dni_wstecz: int, max_chmury: int) -> list:
        start = (self.data_analizy - timedelta(days=dni_wstecz)).isoformat()
        koniec = self.data_analizy.isoformat()
        payload = {
            "collections": ["sentinel-2-c1-l2a"],
            "intersects": {"type": "Point", "coordinates": [self.lon, self.lat]},
            "datetime": f"{start}T00:00:00Z/{koniec}T23:59:59Z",
            "query": {"eo:cloud_cover": {"lt": max_chmury}},
            "sortby": [{"field": "properties.datetime", "direction": "desc"}],
            "limit": 5,
        }
        resp = requests.post(self.STAC_SEARCH_URL, json=payload, timeout=25)
        resp.raise_for_status()
        return resp.json().get("features", [])

    def _odczytaj_piksel_odbicia(self, asset: dict) -> Optional[float]:
        href = asset["href"]
        band_meta = (asset.get("raster:bands") or [{}])[0]
        scale = band_meta.get("scale", 0.0001)
        offset = band_meta.get("offset", -0.1)

        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", AWS_NO_SIGN_REQUEST="YES"):
            with rasterio.open(href) as src:
                transformer = Transformer.from_crs("EPSG:4326", src.crs, always_xy=True)
                x, y = transformer.transform(self.lon, self.lat)
                val = float(next(src.sample([(x, y)]))[0])

        if val == 0:
            return None
        return max(0.0, val * scale + offset)

    def pobierz_ndvi_i_ndmi(self) -> Dict[str, Optional[float]]:
        sceny = self._wyszukaj_sceny(dni_wstecz=60, max_chmury=30)
        if not sceny:
            sceny = self._wyszukaj_sceny(dni_wstecz=120, max_chmury=60)

        for scena in sceny:
            assets = scena.get("assets", {})
            if not all(k in assets for k in ("red", "nir", "swir16")):
                continue
            try:
                red = self._odczytaj_piksel_odbicia(assets["red"])
                nir = self._odczytaj_piksel_odbicia(assets["nir"])
                swir16 = self._odczytaj_piksel_odbicia(assets["swir16"])
            except Exception:
                continue

            if red is None or nir is None or swir16 is None:
                continue
            if (nir + red) == 0 or (nir + swir16) == 0:
                continue

            ndvi = round((nir - red) / (nir + red), 3)
            ndmi = round((nir - swir16) / (nir + swir16), 3)
            data_sceny = scena["properties"].get("datetime", "")[:10]
            print(f"    (scena Sentinel-2 z dnia {data_sceny}, zachmurzenie {scena['properties'].get('eo:cloud_cover')}%)")
            return {"ndvi": ndvi, "ndwi_ndmi": ndmi}

        return {"ndvi": None, "ndwi_ndmi": None}


class Dane_Glebowe:
    """Pobiera uziarnienie i węgiel organiczny (0–30 cm) z ISRIC SoilGrids v2.0."""
    SOILGRIDS_URL = "https://rest.isric.org/soilgrids/v2.0/properties/query"

    def __init__(self, wspolrzedne: Tuple[float, float]):
        self.lat, self.lon = wspolrzedne

    def pobierz_glebe(self) -> Dict[str, object]:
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
            resp = requests.get(self.SOILGRIDS_URL, params=params, timeout=30)
            resp.raise_for_status()
            layers = resp.json().get("properties", {}).get("layers", [])
        except Exception as err:
            print(f"    (SoilGrids błąd HTTP: {err})")
            return {"kategoria_gleby": "brak danych", "prochnica_proc": 0.0}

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
            return {"kategoria_gleby": "teren zabudowany / brak danych", "prochnica_proc": 0.0}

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

        soc_g_kg = wyniki.get("soc", 0.0)
        prochnica_proc = round((soc_g_kg / 10.0) * 1.724, 2)

        return {"kategoria_gleby": kategoria, "prochnica_proc": prochnica_proc}


class Dane_Hydrologiczne:
    """Oblicza odległość w metrach od najbliższego cieku, rowu melioracyjnego lub zbiornika (Overpass OSM)."""
    OVERPASS_URLS = [
        "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
    ]

    def __init__(self, wspolrzedne: Tuple[float, float]):
        self.lat, self.lon = wspolrzedne
        self.to_2180 = Transformer.from_crs("EPSG:4326", "EPSG:2180", always_xy=True)

    def pobierz_odleglosc_od_wody(self, promien_m: int = 2500) -> float:
        query = f"""
        [out:json][timeout:20];
        (
          way["waterway"~"river|stream|ditch|drain|canal"](around:{promien_m},{self.lat},{self.lon});
          way["natural"="water"](around:{promien_m},{self.lat},{self.lon});
        );
        out geom;
        """
        headers = {"User-Agent": "HacknationAgroApp/1.0"}
        data = None
        for url in self.OVERPASS_URLS:
            try:
                resp = requests.post(url, data={"data": query}, headers=headers, timeout=8)
                resp.raise_for_status()
                data = resp.json()
                break
            except Exception as err:
                print(f"    (Overpass {url} błąd: {err})")
                continue

        if not data or not data.get("elements"):
            return float(promien_m)

        e0, n0 = self.to_2180.transform(self.lon, self.lat)
        min_dystans = float(promien_m)

        for el in data["elements"]:
            for pt in el.get("geometry", []):
                e, n = self.to_2180.transform(pt["lon"], pt["lat"])
                d = math.hypot(e - e0, n - n0)
                if d < min_dystans:
                    min_dystans = d

        return round(min_dystans, 1)


if __name__ == "__main__":
    # Nowy punkt testowy: pole rolne poza miastem
    test_wsp = (52.1450, 21.6200)
    print(f"Testuję dla punktu: {test_wsp}")

    print("1. Rzeźba terenu (NMT GUGiK)...")
    print("  ", Dane_RzezbyTerenu(test_wsp).pobierz_nachylenie_i_ekspozycje())

    print("2. Satelita (Sentinel-2 Earth Search)...")
    print("  ", Dane_Satelitarne(test_wsp).pobierz_ndvi_i_ndmi())

    print("3. Gleba (ISRIC SoilGrids)...")
    print("  ", Dane_Glebowe(test_wsp).pobierz_glebe())

    print("4. Hydrologia (Overpass OSM)...")
    print("  ", Dane_Hydrologiczne(test_wsp).pobierz_odleglosc_od_wody(), "m")