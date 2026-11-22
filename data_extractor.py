from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from typing import Tuple, Dict, Any, Optional, Union, List, Callable
import json
import os
import re
import sqlite3
import sys
import threading
import time
import requests
from pyproj import Transformer
from shapely import wkt
from shapely.ops import transform
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape as xml_escape
from shapely.geometry import Polygon, MultiPolygon, Point

from databases import (
    Dane_Z_Ankiet,
    AnalizaDzialki,
    zapisz_do_bazy,
    cofnij_lata,
    waliduj_date_analizy,
)
from gis_extractors import (
    USER_AGENT,
    blokada_pobierania,
    krotki_blad,
    _BezpiecznyCache,
    Dane_RzezbyTerenu,
    Dane_Satelitarne,
    Dane_Glebowe,
    Dane_Hydrologiczne,
)

class DzialkaNieIstnieje(ValueError):
    """Działki o podanym numerze nie ma w ewidencji (albo numer ma zły format)."""


# Format identyfikatora: WWPPGG_R.OOOO.NR (opcjonalnie z arkuszem: WWPPGG_R.OOOO.AR_N.NR)
WZOR_ID_DZIALKI = re.compile(r"^\d{6}_\d\.\d{4}\.(?:AR_\d+\.)?[0-9A-Za-z/]+$")

# Budżet czasu analizy liczony od startu (wymóg jury: wynik < 30 s)
BUDZET_OPCJONALNE_S = 22.0   # rzeźba, satelita, gleba, hydrologia
BUDZET_POGODA_S = 26.0       # pogoda jest wymagana do raportu, dostaje więcej czasu
MIN_CZAS_MODULU_S = 6.0      # gdy pobieranie działki trwało długo, moduły i tak dostają chwilę
MIN_CZAS_POGODY_S = 10.0

NAZWY_MIESIECY = {
    1: "styczeń", 2: "luty", 3: "marzec", 4: "kwiecień",
    5: "maj", 6: "czerwiec", 7: "lipiec", 8: "sierpień",
    9: "wrzesień", 10: "październik", 11: "listopad", 12: "grudzień",
}


class Dane_Dzialki:
    """
    Pobiera granice, powierzchnię i środek działki (po TERYT lub kliknięciu w mapę).
    Kolejność źródeł: lokalny cache -> ULDK GUGiK -> Zbiorcza usługa WFS EGiB -> baza analizy.db.
    """
    ULDK_URL = "https://uldk.gugik.gov.pl/"
    WFS_EGIB_URL = "https://mapy.geoportal.gov.pl/wss/service/PZGIK/EGIB/WFS/UslugaZbiorcza"
    CACHE_FILE = "dzialki_cache.json"
    TIMEOUT_ULDK = (4, 8)      # (połączenie, odczyt) - sprawne ULDK odpowiada w ułamku sekundy
    TIMEOUT_WFS_S = 5          # pojedyncze zapytanie do WFS EGiB
    LIMIT_CZASU_WFS_S = 12     # wszystkie warianty zapasowego WFS łącznie (wymóg jury: wynik < 30 s)
    HEADERS = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
    }

    def __init__(
        self,
        id_dzialki: Optional[str] = None,
        wspolrzedne: Optional[Tuple[float, float]] = None,
    ):
        self.id_dzialki = id_dzialki.strip() if id_dzialki else None
        self.wspolrzedne = wspolrzedne
        self.to_4326 = Transformer.from_crs("EPSG:2180", "EPSG:4326", always_xy=True)
        self.to_2180 = Transformer.from_crs("EPSG:4326", "EPSG:2180", always_xy=True)

    def _wczytaj_z_bazy_fallback(self, teryt: str) -> Optional[Dict[str, Any]]:
        if not os.path.exists("analizy.db"):
            return None
        try:
            with sqlite3.connect("analizy.db") as conn:
                wiersz = conn.execute(
                    "SELECT geometria_wkt, lat, lon, powierzchnia_ha FROM analizy_dzialek "
                    "WHERE teryt = ? AND geometria_wkt IS NOT NULL ORDER BY id DESC LIMIT 1",
                    (teryt,),
                ).fetchone()
                if wiersz:
                    return {
                        "teryt": teryt,
                        "geometria": wiersz[0],
                        "wspolrzedne": (wiersz[1], wiersz[2]),
                        "powierzchnia_ha": wiersz[3],
                        "zrodlo": "ULDK GUGiK (zapisana geometria z lokalnej bazy analizy.db)",
                        "ostrzezenie": None,
                    }
        except sqlite3.Error:
            pass
        return None

    def _parsuj_wkt_2180(self, wkt_raw: str) -> Tuple[str, Tuple[float, float], float]:
        wkt_str = wkt_raw.split(";", 1)[-1].strip()
        if not wkt_str.upper().startswith(("POLYGON", "MULTIPOLYGON", "POINT", "GEOMETRYCOLLECTION")):
            raise RuntimeError("ULDK zwróciło zaślepkę anty-botową (limit zapytań na tym IP).")
        geom_2180 = wkt.loads(wkt_str)
        powierzchnia_ha = round(geom_2180.area / 10_000.0, 4)
        geom_4326 = transform(self.to_4326.transform, geom_2180)
        centroid = geom_4326.centroid
        wsp = (round(centroid.y, 6), round(centroid.x, 6))
        return geom_4326.wkt, wsp, powierzchnia_ha

    def _parsuj_poslist(self, pos_elem: ET.Element) -> List[Tuple[float, float]]:
        dim = int(pos_elem.attrib.get("srsDimension", "2"))
        liczby = [float(x) for x in (pos_elem.text or "").split()]
        return [(liczby[i], liczby[i + 1]) for i in range(0, len(liczby) - 1, dim)]

    def _parsuj_gml_feature(self, feat_elem: ET.Element) -> Tuple[Optional[str], Any, Tuple[float, float], float]:
        """Wyciąga TERYT, geometrię (WGS84), centroid (lat, lon) i powierzchnię [ha] z obiektu GML WFS."""
        teryt_znaleziony = None
        srs_info = ""
        for el in feat_elem.iter():
            tag = el.tag.split("}")[-1].lower()
            if tag in ("id_dzialki", "identyfikatordzialki") and el.text:
                teryt_znaleziony = el.text.strip()
            if not srs_info and "srsName" in el.attrib:
                srs_info = el.attrib["srsName"]

        poligony_surowe = []
        for poly_el in feat_elem.iter():
            if not poly_el.tag.endswith("Polygon"):
                continue
            ext_rings = []
            int_rings = []
            for child in poly_el:
                if child.tag.endswith("exterior"):
                    for p in child.iter():
                        if p.tag.endswith("posList"):
                            ext_rings.append(self._parsuj_poslist(p))
                elif child.tag.endswith("interior"):
                    for p in child.iter():
                        if p.tag.endswith("posList"):
                            int_rings.append(self._parsuj_poslist(p))
            if not ext_rings:
                for p in poly_el.iter():
                    if p.tag.endswith("posList"):
                        ext_rings.append(self._parsuj_poslist(p))
                        break
            if ext_rings and len(ext_rings[0]) >= 4:
                poligony_surowe.append((ext_rings[0], [r for r in int_rings if len(r) >= 4]))

        if not poligony_surowe:
            raise ValueError("Brak geometrii poligonu w odpowiedzi WFS EGiB.")

        a0, b0 = poligony_surowe[0][0][0]
        czy_stopnie = abs(a0) <= 180.0 and abs(b0) <= 180.0

        if czy_stopnie:
            czy_lat_lon = 48.0 <= a0 <= 56.0 and 13.0 <= b0 <= 25.0

            def norm_4326(ring):
                return [(b, a) for a, b in ring] if czy_lat_lon else list(ring)

            polys_4326 = [Polygon(norm_4326(ext), [norm_4326(h) for h in holes]) for ext, holes in poligony_surowe]
            geom_4326 = polys_4326[0] if len(polys_4326) == 1 else MultiPolygon(polys_4326)
            geom_2180 = transform(self.to_2180.transform, geom_4326)
        else:
            # WFS 2.0.0 z urn:ogc:def:crs:EPSG::2180 używa kolejności (Northing, Easting), czyli trzeba zamienić osie
            zamien_osie = "urn:ogc" in srs_info.lower() or "opengis.net" in srs_info.lower()

            def zbuduj_2180(zamien: bool):
                def norm(ring):
                    return [(b, a) for a, b in ring] if zamien else list(ring)
                polys = [Polygon(norm(ext), [norm(h) for h in holes]) for ext, holes in poligony_surowe]
                g2180 = polys[0] if len(polys) == 1 else MultiPolygon(polys)
                g4326 = transform(self.to_4326.transform, g2180)
                return g2180, g4326

            geom_2180, geom_4326 = zbuduj_2180(zamien_osie)
            c = geom_4326.centroid
            if not (48.5 <= c.y <= 55.5 and 13.5 <= c.x <= 24.5):
                geom_2180, geom_4326 = zbuduj_2180(not zamien_osie)

        centroid = geom_4326.centroid
        wsp = (round(centroid.y, 6), round(centroid.x, 6))
        if not (48.5 <= wsp[0] <= 55.5 and 13.5 <= wsp[1] <= 24.5):
            raise ValueError(f"Współrzędne z WFS poza granicami Polski: {wsp}")

        powierzchnia_ha = round(geom_2180.area / 10_000.0, 4)
        return teryt_znaleziony, geom_4326, wsp, powierzchnia_ha

    @staticmethod
    def _tresc_bledu_wfs(tekst: str) -> str:
        """Z raportu błędu OGC (ExceptionReport) wyciąga właściwy komunikat zamiast nagłówka XML."""
        try:
            root = ET.fromstring(tekst.encode("utf-8"))
            komunikaty = [el.text.strip() for el in root.iter() if el.tag.endswith("ExceptionText") and el.text]
            kody = [el.attrib.get("exceptionCode", "") for el in root.iter() if el.tag.endswith("Exception")]
            if komunikaty or kody:
                return f"{'/'.join(k for k in kody if k)}: {' | '.join(komunikaty)}"[:300]
        except ET.ParseError:
            pass
        return tekst[:200].strip()

    def _zapytania_wfs_by_id(self, teryt: str, pole: str) -> List[Tuple[str, Any]]:
        """Kilka wariantów tego samego zapytania - serwery WFS różnie akceptują filtry w GET/POST."""
        t = xml_escape(teryt)
        ns_ms = 'xmlns:ms="http://mapserver.gis.umn.edu/mapserver"'
        post_20 = (
            f'<wfs:GetFeature service="WFS" version="2.0.0" count="1" '
            f'xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:fes="http://www.opengis.net/fes/2.0" {ns_ms}>'
            '<wfs:Query typeNames="ms:dzialki"><fes:Filter><fes:PropertyIsEqualTo>'
            f"<fes:ValueReference>{pole}</fes:ValueReference><fes:Literal>{t}</fes:Literal>"
            "</fes:PropertyIsEqualTo></fes:Filter></wfs:Query></wfs:GetFeature>"
        )
        post_11 = (
            f'<wfs:GetFeature service="WFS" version="1.1.0" maxFeatures="1" '
            f'xmlns:wfs="http://www.opengis.net/wfs" xmlns:ogc="http://www.opengis.net/ogc" {ns_ms}>'
            '<wfs:Query typeName="ms:dzialki"><ogc:Filter><ogc:PropertyIsEqualTo>'
            f"<ogc:PropertyName>{pole}</ogc:PropertyName><ogc:Literal>{t}</ogc:Literal>"
            "</ogc:PropertyIsEqualTo></ogc:Filter></wfs:Query></wfs:GetFeature>"
        )
        get_11_filter = (
            "<ogc:Filter xmlns:ogc=\"http://www.opengis.net/ogc\"><ogc:PropertyIsEqualTo>"
            f"<ogc:PropertyName>{pole}</ogc:PropertyName><ogc:Literal>{t}</ogc:Literal>"
            "</ogc:PropertyIsEqualTo></ogc:Filter>"
        )
        get_20_filter = (
            '<fes:Filter xmlns:fes="http://www.opengis.net/fes/2.0"><fes:PropertyIsEqualTo>'
            f"<fes:ValueReference>{pole}</fes:ValueReference><fes:Literal>{t}</fes:Literal>"
            "</fes:PropertyIsEqualTo></fes:Filter>"
        )
        return [
            ("POST WFS 2.0", {"data": post_20.encode("utf-8")}),
            ("POST WFS 1.1", {"data": post_11.encode("utf-8")}),
            ("GET WFS 1.1", {"params": {"service": "WFS", "version": "1.1.0", "request": "GetFeature",
                                        "typename": "ms:dzialki", "maxFeatures": "1", "filter": get_11_filter}}),
            ("GET WFS 2.0", {"params": {"service": "WFS", "version": "2.0.0", "request": "GetFeature",
                                        "typenames": "ms:dzialki", "count": "1", "filter": get_20_filter}}),
        ]

    def _pobierz_z_wfs_by_id(self, teryt: str) -> Dict[str, Any]:
        """Zapasowe pobranie działki po TERYT ze Zbiorczej usługi WFS EGiB.
        Atrybut z numerem działki w schemacie ms:dzialki to ID_DZIALKI."""
        headers = {**self.HEADERS, "Accept": "application/xml, text/xml, */*"}
        pola = ["ID_DZIALKI", "ms:ID_DZIALKI"]
        bledy: List[str] = []
        termin = time.monotonic() + self.LIMIT_CZASU_WFS_S  # cały zapas WFS najwyżej tyle sekund

        for pole in pola:
            for opis, kwargs in self._zapytania_wfs_by_id(teryt, pole):
                pozostalo = termin - time.monotonic()
                if pozostalo <= 1:
                    bledy.append("przekroczony limit czasu zapasowego WFS")
                    break
                timeout = min(self.TIMEOUT_WFS_S, pozostalo)
                try:
                    if "data" in kwargs:
                        resp = requests.post(self.WFS_EGIB_URL, headers={**headers, "Content-Type": "text/xml; charset=utf-8"},
                                             timeout=timeout, **kwargs)
                    else:
                        resp = requests.get(self.WFS_EGIB_URL, headers=headers, timeout=timeout, **kwargs)
                except Exception as err:
                    bledy.append(f"{opis}: {str(err)[:120]}")
                    continue

                if resp.status_code != 200 or not resp.text.strip():
                    bledy.append(f"{opis}: HTTP {resp.status_code} {self._tresc_bledu_wfs(resp.text)}")
                    continue
                try:
                    root = ET.fromstring(resp.content)
                except ET.ParseError:
                    bledy.append(f"{opis}: odpowiedź nie jest XML ({resp.text[:100].strip()!r})")
                    continue
                if root.tag.endswith("ExceptionReport"):
                    bledy.append(f"{opis}: {self._tresc_bledu_wfs(resp.text)}")
                    continue

                obiekty = [el for el in root.iter() if el.tag.endswith("}dzialki")]
                if not obiekty:
                    bledy.append(f"{opis}: brak wyników")
                    continue

                teryt_wfs, geom_4326, wsp, pow_ha = self._parsuj_gml_feature(obiekty[0])
                print(f"    (WFS EGiB: działka pobrana wariantem '{opis}', pole {pole})")
                return {
                    "teryt": teryt_wfs or teryt,
                    "geometria": geom_4326.wkt,
                    "wspolrzedne": list(wsp),
                    "powierzchnia_ha": pow_ha,
                    "zrodlo": "GUGiK Zbiorcza usługa WFS EGiB (automatyczny fallback dla ULDK)",
                    "ostrzezenie": None,
                }

        # Jeśli wszystkie warianty dały "brak wyników", działka najpewniej nie istnieje
        if bledy and all(b.endswith("brak wyników") for b in bledy):
            raise ValueError(f"WFS EGiB nie zna działki {teryt} – sprawdź numer.")
        raise ValueError(f"WFS EGiB nie zwróciło działki {teryt}. Szczegóły: " + " || ".join(bledy[:4]))

    def _pobierz_z_wfs_by_xy(self, lat: float, lon: float) -> Dict[str, Any]:
        """Zapasowe pobranie działki po punkcie (lat, lon) ze Zbiorczej usługi WFS EGiB."""
        e, n = self.to_2180.transform(lon, lat)
        punkt_4326 = Point(lon, lat)
        headers = {**self.HEADERS, "Accept": "application/xml, text/xml, */*"}

        # Filtr BBOX w EPSG:2180 zgodny z oficjalnym klientem GUGiK (ymin xmin / ymax xmax)
        filter_xml = (
            '<fes:Filter xmlns:fes="http://www.opengis.net/fes/2.0" '
            'xmlns:gml="http://www.opengis.net/gml/3.2">'
            "<fes:BBOX>"
            "<fes:ValueReference>geom</fes:ValueReference>"
            '<gml:Envelope srsName="EPSG:2180">'
            f"<gml:lowerCorner>{n - 2.0:.2f} {e - 2.0:.2f}</gml:lowerCorner>"
            f"<gml:upperCorner>{n + 2.0:.2f} {e + 2.0:.2f}</gml:upperCorner>"
            "</gml:Envelope>"
            "</fes:BBOX></fes:Filter>"
        )
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typenames": "ms:dzialki",
            "filter": filter_xml,
            "startIndex": "0",
            "count": "5",
        }
        resp = requests.get(self.WFS_EGIB_URL, params=params, headers=headers, timeout=self.TIMEOUT_WFS_S)
        if resp.status_code != 200 or not resp.text.strip():
            raise ValueError(f"HTTP {resp.status_code}: {resp.text[:250].strip()}")

        root = ET.fromstring(resp.content)
        if root.tag.endswith("ExceptionReport"):
            raise ValueError(resp.text[:250].strip())

        kandydaci = []
        for el in root.iter():
            if not el.tag.endswith("dzialki"):
                continue
            try:
                kandydaci.append(self._parsuj_gml_feature(el))
            except Exception:
                continue

        if not kandydaci:
            raise ValueError("WFS EGiB nie znalazło działki pod wskazanym punktem.")

        wybrana = next((k for k in kandydaci if k[1].contains(punkt_4326)), kandydaci[0])
        teryt_wfs, geom_4326, wsp, pow_ha = wybrana
        return {
            "teryt": teryt_wfs,
            "geometria": geom_4326.wkt,
            "wspolrzedne": list(wsp),
            "powierzchnia_ha": pow_ha,
            "zrodlo": "GUGiK Zbiorcza usługa WFS EGiB (wyszukanie po współrzędnych z mapy)",
            "ostrzezenie": None,
        }

    @classmethod
    def zapisz_z_uldk_do_cache(cls, teryt: str, wkt_raw: str) -> None:
        """Zapisuje działkę pobraną już przez /api/uldk/punkt, żeby /api/analiza nie pytała ULDK drugi raz."""
        teryt = teryt.strip()
        if not WZOR_ID_DZIALKI.match(teryt):
            return
        geom_wkt, wsp, pow_ha = cls(teryt, None)._parsuj_wkt_2180(wkt_raw)
        _BezpiecznyCache.zapisz(cls.CACHE_FILE, f"v2_id_{teryt}", {
            "teryt": teryt,
            "geometria": geom_wkt,
            "wspolrzedne": list(wsp),
            "powierzchnia_ha": pow_ha,
            "zrodlo": "ULDK GUGiK (Ewidencja Gruntów i Budynków)",
            "ostrzezenie": None,
        })

    def pobierz_dane_dzialki(self) -> Dict[str, Any]:
        # Tryb 1: Użytkownik podał numer TERYT
        if self.id_dzialki:
            if not WZOR_ID_DZIALKI.match(self.id_dzialki):
                raise DzialkaNieIstnieje(
                    f"Niepoprawny numer działki: {self.id_dzialki}. "
                    "Wymagany format to WWPPGG_R.OOOO.NR, np. 141201_1.0001.123/4."
                )
            klucz = f"v2_id_{self.id_dzialki}"
            z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
            if z_cache is not None:
                z_cache["wspolrzedne"] = tuple(z_cache["wspolrzedne"])
                return z_cache

            try:
                params = {
                    "request": "GetParcelById",
                    "id": self.id_dzialki,
                    "result": "geom_wkt",
                    "srid": 2180,
                }
                resp = requests.get(self.ULDK_URL, params=params, headers=self.HEADERS, timeout=self.TIMEOUT_ULDK)
                resp.raise_for_status()
                linie = [l.strip() for l in resp.text.strip().splitlines() if l.strip()]
                if linie and linie[0].startswith("-1"):
                    # jednoznaczna odpowiedź ULDK "brak wyników" - działka nie istnieje
                    raise DzialkaNieIstnieje(
                        f"Działka {self.id_dzialki} nie istnieje w ewidencji gruntów (ULDK GUGiK). "
                        "Sprawdź numer albo wskaż działkę na mapie."
                    )
                if len(linie) < 2 or linie[0].split()[0] != "0":
                    raise ValueError(f"Nieczytelna odpowiedź ULDK dla działki {self.id_dzialki}")

                geom_wkt, wsp, pow_ha = self._parsuj_wkt_2180(linie[1])
                wynik = {
                    "teryt": self.id_dzialki,
                    "geometria": geom_wkt,
                    "wspolrzedne": list(wsp),
                    "powierzchnia_ha": pow_ha,
                    "zrodlo": "ULDK GUGiK (Ewidencja Gruntów i Budynków)",
                    "ostrzezenie": None,
                }
                _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
                wynik["wspolrzedne"] = wsp
                return wynik
            except DzialkaNieIstnieje:
                raise  # ULDK odpowiedziało, że działki nie ma - nie ma sensu pytać innych usług
            except Exception as uldk_err:
                # Plan B: Zbiorcza usługa WFS EGiB (działa nawet przy blokadzie IP w ULDK)
                try:
                    wynik = self._pobierz_z_wfs_by_id(self.id_dzialki)
                    _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, wynik)
                    wynik["wspolrzedne"] = tuple(wynik["wspolrzedne"])
                    return wynik
                except Exception as wfs_err:
                    z_bazy = self._wczytaj_z_bazy_fallback(self.id_dzialki)
                    if z_bazy is not None:
                        return z_bazy
                    if self.wspolrzedne is None:
                        raise RuntimeError(
                            f"Nie udało się pobrać działki {self.id_dzialki} "
                            f"(ULDK: {uldk_err}; WFS EGiB: {wfs_err})"
                        )

        # Tryb 2: Użytkownik wskazał punkt na mapie (lat, lon)
        if self.wspolrzedne is None:
            raise ValueError("Podaj numer działki (TERYT) albo współrzędne punktu (lat, lon).")
        lat, lon = self.wspolrzedne
        klucz_xy = f"v2_xy_{round(lat, 5)}_{round(lon, 5)}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz_xy)
        if z_cache is not None:
            z_cache["wspolrzedne"] = tuple(z_cache["wspolrzedne"])
            return z_cache

        try:
            params = {
                "request": "GetParcelByXY",
                "xy": f"{lon},{lat},4326",
                "result": "id,geom_wkt",
                "srid": 2180,
            }
            resp = requests.get(self.ULDK_URL, params=params, headers=self.HEADERS, timeout=self.TIMEOUT_ULDK)
            resp.raise_for_status()
            linie = [l.strip() for l in resp.text.strip().splitlines() if l.strip()]
            if len(linie) < 2 or linie[0].split()[0] != "0" or "|" not in linie[1]:
                raise ValueError("Brak działki ewidencyjnej pod wskazanym punktem.")

            teryt_znaleziony, wkt_raw = linie[1].split("|", 1)
            geom_wkt, wsp, pow_ha = self._parsuj_wkt_2180(wkt_raw)
            wynik = {
                "teryt": teryt_znaleziony.strip(),
                "geometria": geom_wkt,
                "wspolrzedne": list(wsp),
                "powierzchnia_ha": pow_ha,
                "zrodlo": "ULDK GUGiK (wyszukanie po współrzędnych z mapy)",
                "ostrzezenie": None,
            }
            _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz_xy, wynik)
            wynik["wspolrzedne"] = wsp
            return wynik
        except Exception:
            # Plan B: Zbiorcza usługa WFS EGiB (BBOX wokół punktu)
            try:
                wynik = self._pobierz_z_wfs_by_xy(lat, lon)
                _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz_xy, wynik)
                wynik["wspolrzedne"] = tuple(wynik["wspolrzedne"])
                return wynik
            except Exception as err:
                return {
                    "teryt": self.id_dzialki,
                    "geometria": None,
                    "wspolrzedne": (round(lat, 6), round(lon, 6)),
                    "powierzchnia_ha": None,
                    "zrodlo": "Współrzędne punktu wskazane przez użytkownika (bez konturu ULDK/WFS)",
                    "ostrzezenie": f"Nie udało się pobrać granic działki ({err}) — analizę wykonano dla wskazanego punktu.",
                }


class _DniPogodowe:
    """Dzienne opady i ET0 per komórka siatki (0,1°) w osobnym pliku: meteo_dni/<źródło>_<lat>_<lon>.json.
    Te same dni przydają się każdej działce w komórce i każdej dacie analizy, więc 10 lat danych
    pobieramy raz, a nie przy każdej analizie (Open-Meteo liczy 10 lat jako ok. 260 wywołań limitu)."""
    FOLDER = "meteo_dni"
    _locks: Dict[str, threading.Lock] = {}
    _meta_lock = threading.Lock()

    @classmethod
    def _lock(cls, sciezka: str) -> threading.Lock:
        with cls._meta_lock:
            return cls._locks.setdefault(sciezka, threading.Lock())

    @classmethod
    def _sciezka(cls, zrodlo: str, lat: float, lon: float) -> str:
        return os.path.join(cls.FOLDER, f"{zrodlo}_{lat:.1f}_{lon:.1f}.json")

    @classmethod
    def wczytaj(cls, zrodlo: str, lat: float, lon: float) -> Dict[str, list]:
        sciezka = cls._sciezka(zrodlo, lat, lon)
        with cls._lock(sciezka):
            try:
                with open(sciezka, "r", encoding="utf-8") as f:
                    dane = json.load(f)
                return dane if isinstance(dane, dict) else {}
            except (OSError, ValueError):
                return {}

    @classmethod
    def dopisz(cls, zrodlo: str, lat: float, lon: float, nowe: Dict[str, list]) -> None:
        if not nowe:
            return
        sciezka = cls._sciezka(zrodlo, lat, lon)
        with cls._lock(sciezka):
            try:
                with open(sciezka, "r", encoding="utf-8") as f:
                    dane = json.load(f)
                if not isinstance(dane, dict):
                    dane = {}
            except (OSError, ValueError):
                dane = {}
            dane.update(nowe)
            os.makedirs(cls.FOLDER, exist_ok=True)
            tymczasowy = sciezka + ".tmp"
            with open(tymczasowy, "w", encoding="utf-8") as f:
                json.dump(dane, f, separators=(",", ":"))
            os.replace(tymczasowy, sciezka)


class Dane_Meteorologiczne:
    """Pogoda dla działki: ostatnie 60 dni (+ prognoza) i norma z 10 poprzednich lat.
    Obie wartości zawsze z TEGO SAMEGO źródła (Open-Meteo albo, przy jego awarii, NASA POWER),
    bo różne źródła liczą ET0 różnymi metodami i porównanie z normą byłoby niespójne."""
    FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
    ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
    NASA_POWER_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"
    CACHE_FILE = "meteo_cache.json"
    DNI_OKNA = 60
    DNI_PO_DACIE = 14          # opady po dacie analizy: zmierzone (data historyczna) albo prognoza (dziś)
    DNI_BEZ_CACHE = 7          # najświeższych dni nie zapisujemy - archiwa uzupełniają je z opóźnieniem
    ZRODLO_OM_PROGNOZA = "Open-Meteo Forecast API (opady, ET0 FAO-56, prognoza 14d)"
    ZRODLO_OM_ARCHIWUM = "Open-Meteo Archive API (reanaliza ERA5, ET0 FAO-56)"
    ZRODLO_NASA = "NASA POWER Agroclimatology (ET0 wg Hargreavesa-Samaniego)"

    def __init__(self, wspolrzedne: Tuple[float, float], data_analizy: Optional[Union[date, str]] = None):
        # środek komórki siatki 0,1° (ok. 11 km): modele pogodowe i tak mają taką rozdzielczość,
        # a wspólny punkt pozwala dzielić cache między sąsiednimi działkami
        self.lat = round(float(wspolrzedne[0]), 1)
        self.lon = round(float(wspolrzedne[1]), 1)
        self.data_analizy = waliduj_date_analizy(data_analizy)
        self._lock = threading.Lock()
        self._wynik: Optional[Dict[str, Any]] = None
        self._blad: Optional[Exception] = None

    def _zapytaj_open_meteo(self, url: str, params: dict) -> dict:
        resp = requests.get(url, params=params, timeout=(4, 15))
        try:
            payload = resp.json()
        except ValueError:
            raise RuntimeError(f"Brak JSON z API (HTTP {resp.status_code})")

        if resp.status_code != 200 or payload.get("error") or "daily" not in payload:
            powod = payload.get("reason", payload)
            raise RuntimeError(f"Błąd Open-Meteo (HTTP {resp.status_code}): {powod}")

        return payload["daily"]

    def _pobierz_zakres_nasa_power(self, start_d: date, koniec_d: date) -> Dict[str, Tuple[float, float]]:
        bezpieczny_koniec = min(koniec_d, date.today() - timedelta(days=2))
        params = {
            "parameters": "PRECTOTCORR,T2M,ALLSKY_SFC_SW_DWN",
            "community": "AG",
            "longitude": self.lon,
            "latitude": self.lat,
            "start": start_d.strftime("%Y%m%d"),
            "end": bezpieczny_koniec.strftime("%Y%m%d"),
            "format": "JSON",
        }
        resp = requests.get(self.NASA_POWER_URL, params=params, timeout=(4, 20))
        resp.raise_for_status()
        parametry = resp.json()["properties"]["parameter"]

        opady = parametry["PRECTOTCORR"]
        temp = parametry["T2M"]
        promieniowanie = parametry["ALLSKY_SFC_SW_DWN"]

        dzienne = {}
        for d_key, opad in opady.items():
            d_iso = f"{d_key[:4]}-{d_key[4:6]}-{d_key[6:8]}"
            opad_val = 0.0 if opad is None or opad < -900 else float(opad)
            t_val = temp.get(d_key)
            rs_val = promieniowanie.get(d_key)

            if t_val is not None and rs_val is not None and t_val > -900 and rs_val > -900:
                et0_val = max(0.0, 0.0135 * 0.408 * float(rs_val) * (float(t_val) + 17.8))
            else:
                et0_val = 0.0

            dzienne[d_iso] = (opad_val, et0_val)

        return dzienne

    def _pobierz_archiwum_open_meteo(self, start_d: date, koniec_d: date) -> Dict[str, Tuple[float, float]]:
        data = self._zapytaj_open_meteo(self.ARCHIVE_URL, {
            "latitude": self.lat,
            "longitude": self.lon,
            "start_date": start_d.isoformat(),
            "end_date": koniec_d.isoformat(),
            "daily": "precipitation_sum,et0_fao_evapotranspiration",
            "timezone": "Europe/Warsaw",
        })
        return {
            d: (opad or 0.0, et0 or 0.0)
            for d, opad, et0 in zip(data["time"], data["precipitation_sum"], data["et0_fao_evapotranspiration"])
        }

    def _dni_z_cache(self, zrodlo: str, start_d: date, koniec_d: date, pobierz) -> Dict[str, Tuple[float, float]]:
        """Dni [start_d, koniec_d] z pliku komórki; brakujący odcinek pobiera jednym zapytaniem."""
        zapisane = _DniPogodowe.wczytaj(zrodlo, self.lat, self.lon)
        wszystkie = [(start_d + timedelta(days=i)).isoformat() for i in range((koniec_d - start_d).days + 1)]
        brakujace = [d for d in wszystkie if d not in zapisane]
        if brakujace:
            pobrane = pobierz(date.fromisoformat(brakujace[0]), date.fromisoformat(brakujace[-1]))
            granica = (date.today() - timedelta(days=self.DNI_BEZ_CACHE)).isoformat()
            _DniPogodowe.dopisz(zrodlo, self.lat, self.lon,
                                {d: [v[0], v[1]] for d, v in pobrane.items() if d <= granica})
            zapisane = {**zapisane, **{d: [v[0], v[1]] for d, v in pobrane.items()}}
        return {d: (float(zapisane[d][0] or 0.0), float(zapisane[d][1] or 0.0)) for d in wszystkie if d in zapisane}

    def _prognoza_open_meteo(self, dni_wstecz: int) -> Dict[str, Tuple[float, float]]:
        """Ostatnie dni + 16 dni prognozy (Forecast API); cache na bieżący dzień."""
        dzis = date.today()
        klucz = f"v4_prognoza_{self.lat}_{self.lon}_{dzis.isoformat()}_{dni_wstecz}"
        z_cache = _BezpiecznyCache.wczytaj(self.CACHE_FILE, klucz)
        if z_cache is not None:
            return {d: (v[0], v[1]) for d, v in z_cache.items()}
        data = self._zapytaj_open_meteo(self.FORECAST_URL, {
            "latitude": self.lat,
            "longitude": self.lon,
            "daily": "precipitation_sum,et0_fao_evapotranspiration",
            "past_days": min(92, dni_wstecz),
            "forecast_days": 16,
            "timezone": "Europe/Warsaw",
        })
        dzienne = {
            d: (opad or 0.0, et0 or 0.0)
            for d, opad, et0 in zip(data["time"], data["precipitation_sum"], data["et0_fao_evapotranspiration"])
        }
        _BezpiecznyCache.zapisz(self.CACHE_FILE, klucz, {d: [v[0], v[1]] for d, v in dzienne.items()})
        return dzienne

    def _pobierz_prognoze_met_no(self) -> Optional[float]:
        """Zapasowa prognoza opadów (9 dni) z MET Norway / Yr.no na wypadek limitu 429 w Open-Meteo."""
        from datetime import datetime

        headers = {"User-Agent": USER_AGENT}  # MET Norway wymaga identyfikującego User-Agenta
        resp = requests.get(
            "https://api.met.no/weatherapi/locationforecast/2.0/compact",
            params={"lat": round(self.lat, 4), "lon": round(self.lon, 4)},
            headers=headers,
            timeout=(4, 8),
        )
        resp.raise_for_status()
        timeseries = resp.json().get("properties", {}).get("timeseries", [])

        suma_opadow = 0.0
        pokryto_do = None
        for wpis in timeseries:
            t = datetime.fromisoformat(wpis["time"].replace("Z", "+00:00"))
            if pokryto_do is not None and t < pokryto_do:
                continue
            dane = wpis.get("data", {})
            if "next_1_hours" in dane:
                suma_opadow += float(dane["next_1_hours"].get("details", {}).get("precipitation_amount", 0.0))
                pokryto_do = t + timedelta(hours=1)
            elif "next_6_hours" in dane:
                suma_opadow += float(dane["next_6_hours"].get("details", {}).get("precipitation_amount", 0.0))
                pokryto_do = t + timedelta(hours=6)
            elif "next_12_hours" in dane and "precipitation_amount" in dane["next_12_hours"].get("details", {}):
                suma_opadow += float(dane["next_12_hours"]["details"]["precipitation_amount"])
                pokryto_do = t + timedelta(hours=12)

        return round(suma_opadow, 2)

    def _opady_po_dacie(self, dzienne: Dict[str, Tuple[float, float]], dzis: date) -> Tuple[Optional[float], Optional[str]]:
        """Suma opadów w 14 dniach od daty analizy. Dni przed dzisiaj są zmierzone (archiwum/analiza),
        od dzisiaj - prognoza. Zwraca (suma, opis dla stopki raportu albo None przy samej prognozie)."""
        dni = [(self.data_analizy + timedelta(days=i)).isoformat() for i in range(self.DNI_PO_DACIE)]
        if not all(d in dzienne for d in dni):
            return None, "Brak pełnych danych o opadach z 14 dni po dacie analizy."
        suma = round(sum(dzienne[d][0] for d in dni), 2)
        zmierzone = sum(1 for d in dni if d < dzis.isoformat())
        if zmierzone == 0:
            return suma, None  # zwykła prognoza 14-dniowa (analiza na dziś)
        if zmierzone == self.DNI_PO_DACIE:
            return suma, ("Opady 14 dni po dacie analizy to dane rzeczywiste (zmierzone), nie prognoza – "
                          "zalecenie nawadniania ocenia sytuację z perspektywy tego, co faktycznie spadło.")
        return suma, (f"Opady 14 dni po dacie analizy: {zmierzone} dni zmierzonych + "
                      f"{self.DNI_PO_DACIE - zmierzone} dni prognozy.")

    def _dane(self) -> Dict[str, Any]:
        """Wszystkie dni potrzebne do okna 60 dni i normy 10-letniej - raz na analizę, z jednego źródła.
        Wołane z dwóch wątków (pogoda bieżąca i 10-letnia), więc pod blokadą: drugi czeka na wynik pierwszego."""
        with self._lock:
            if self._blad is not None:
                raise self._blad  # oba źródła już zawiodły - drugi wątek nie czeka drugi raz
            if self._wynik is None:
                try:
                    # pobieranie w tle i analiza tej samej komórki/daty: pobiera jeden, drugi czyta już z cache
                    with blokada_pobierania(("pogoda", self.lat, self.lon, self.data_analizy.isoformat())):
                        self._wynik = self._wybierz_zrodlo_i_pobierz()
                except Exception as err:
                    self._blad = err
                    raise
            return self._wynik

    def _wybierz_zrodlo_i_pobierz(self) -> Dict[str, Any]:
        dzis = date.today()
        dni_od_dzis = (dzis - self.data_analizy).days
        tryb_historyczny = dni_od_dzis > 0
        swieza_data = dni_od_dzis <= 30   # archiwa mają opóźnienie - ostatnie dni bierzemy z Forecast API
        start_10l = cofnij_lata(self.data_analizy, 10) - timedelta(days=self.DNI_OKNA)
        koniec_10l = cofnij_lata(self.data_analizy, 1)
        ostrzezenia: List[str] = []

        # 1. Open-Meteo (ET0 metodą FAO-56): norma z archiwum, okno z archiwum albo z Forecast API
        try:
            # starsza data: archiwum obejmuje też 14 dni PO dacie (opady już zmierzone)
            koniec_archiwum = koniec_10l if swieza_data else self.data_analizy + timedelta(days=self.DNI_PO_DACIE - 1)
            dzienne = self._dni_z_cache("open-meteo", start_10l, koniec_archiwum, self._pobierz_archiwum_open_meteo)
            if swieza_data:
                # ostatnie ~3 miesiące + 16 dni prognozy: pokrywa okno 60 dni i 14 dni po dacie
                biezace = self._prognoza_open_meteo(dni_od_dzis + self.DNI_OKNA)
                dzienne = {**dzienne, **biezace}
            prognoza, opis_po_dacie = self._opady_po_dacie(dzienne, dzis)
            if opis_po_dacie:
                ostrzezenia.append(opis_po_dacie)
            return {
                "dzienne": dzienne,
                "prognoza": prognoza,
                "zrodlo_okna": self.ZRODLO_OM_PROGNOZA if swieza_data else self.ZRODLO_OM_ARCHIWUM,
                "zrodlo_normy": self.ZRODLO_OM_ARCHIWUM,
                "ostrzezenia": ostrzezenia,
                "tryb_historyczny": tryb_historyczny,
                "swieza_data": swieza_data,
            }
        except (RuntimeError, requests.RequestException, KeyError, ValueError) as err_om:
            powod = str(err_om)
            if "429" in powod or "limit" in powod.lower():
                powod = "przekroczony limit zapytań"
            else:
                powod = powod[:120]

        # 2. NASA POWER dla OBU wartości - porównanie z normą liczone jedną metodą
        koniec_po_dacie = self.data_analizy + timedelta(days=self.DNI_PO_DACIE - 1)
        koniec_nasa = min(koniec_po_dacie, dzis - timedelta(days=2))
        dzienne = self._dni_z_cache("nasa", start_10l, koniec_nasa, self._pobierz_zakres_nasa_power)
        ostrzezenia.append(
            f"Open-Meteo niedostępne ({powod}) — ostatnie 60 dni i normę 10-letnią pobrano z NASA POWER, "
            "żeby porównanie z normą było liczone jedną metodą (ET0 szacowane wzorem Hargreavesa-Samaniego)."
        )
        zrodlo_okna = self.ZRODLO_NASA
        zmierzone = {d: v for d, v in dzienne.items() if d >= self.data_analizy.isoformat()}
        brakuje_dni = (koniec_po_dacie - koniec_nasa).days if koniec_nasa < koniec_po_dacie else 0
        prognoza: Optional[float] = None
        if brakuje_dni == 0:
            prognoza, opis_po_dacie = self._opady_po_dacie(dzienne, dzis)
            if opis_po_dacie:
                ostrzezenia.append(opis_po_dacie)
        else:
            # część dni po dacie jeszcze nie minęła (albo NASA ich jeszcze nie ma) - dopełnia prognoza MET Norway
            try:
                prognoza_met = self._pobierz_prognoze_met_no() or 0.0
                prognoza = round(sum(v[0] for v in zmierzone.values()) + prognoza_met, 2)
                zrodlo_okna = f"{self.ZRODLO_NASA} + MET Norway Yr.no (prognoza 9d)"
                if zmierzone:
                    ostrzezenia.append(
                        f"Opady 14 dni po dacie analizy: {len(zmierzone)} dni zmierzonych (NASA POWER) "
                        "+ prognoza MET Norway na kolejne dni (do 9 dni).")
            except Exception:
                ostrzezenia.append("MET Norway niedostępne — brak prognozy opadów.")
        return {
            "dzienne": dzienne,
            "prognoza": prognoza,
            "zrodlo_okna": zrodlo_okna,
            "zrodlo_normy": self.ZRODLO_NASA,
            "ostrzezenia": ostrzezenia,
            "tryb_historyczny": tryb_historyczny,
            "swieza_data": swieza_data,
        }

    def pobierz_okno_i_prognoze(self, dni_wstecz: int = 60, dni_prognozy: int = 14) -> Dict[str, Any]:
        dane = self._dane()
        dzienne = dane["dzienne"]
        start_okna = (self.data_analizy - timedelta(days=dni_wstecz)).isoformat()
        granica = self.data_analizy.isoformat()

        ostrzezenia = list(dane["ostrzezenia"])

        return {
            "opady_30_60d": round(sum(v[0] for d, v in dzienne.items() if start_okna <= d < granica), 2),
            "et0_30_60d": round(sum(v[1] for d, v in dzienne.items() if start_okna <= d < granica), 2),
            "prognoza_opadow_7_14d": dane["prognoza"],
            "zrodlo": dane["zrodlo_okna"],
            "ostrzezenia": ostrzezenia,
        }

    def pobierz_wieloletnie_10_lat(self, dni_okna: int = 60) -> Dict[str, Any]:
        """
        Dla 10 lat POPRZEDZAJĄCYCH data_analizy oblicza:
        - wieloletnią średnią opadów i ET0 dla analogicznego okna 60 dni,
        - liczbę lat z ujemnym bilansem wodnym (P - ET0 < 0) w tym oknie,
        - 3 miesiące w roku o największym średnim niedoborze wody (podatność sezonowa).
        """
        dane = self._dane()
        start_10l = (cofnij_lata(self.data_analizy, 10) - timedelta(days=dni_okna)).isoformat()
        koniec_10l = cofnij_lata(self.data_analizy, 1).isoformat()
        # tylko dni z okresu normy (bez ostatniego roku), tak jak wcześniej
        dzienne = {d: v for d, v in dane["dzienne"].items() if start_10l <= d <= koniec_10l}

        sumy_opadow = []
        sumy_et0 = []
        lata_z_deficytem = 0

        for lata_wstecz in range(1, 11):
            koniec_roku = cofnij_lata(self.data_analizy, lata_wstecz)
            opad_okna = 0.0
            et0_okna = 0.0
            for offset in range(1, dni_okna + 1):
                dzien = (koniec_roku - timedelta(days=offset)).isoformat()
                if dzien in dzienne:
                    opad_okna += dzienne[dzien][0]
                    et0_okna += dzienne[dzien][1]
            sumy_opadow.append(opad_okna)
            sumy_et0.append(et0_okna)
            if (opad_okna - et0_okna) < 0:
                lata_z_deficytem += 1

        # Sezonowa podatność miesięczna (bilans P - ET0 w poszczególnych miesiącach z ostatnich 10 lat)
        bilans_miesieczny: Dict[int, float] = {m: 0.0 for m in range(1, 13)}
        for d_iso, (opad, et0) in dzienne.items():
            miesiac = int(d_iso[5:7])
            bilans_miesieczny[miesiac] += (opad - et0)

        miesiace_deficytu = [
            NAZWY_MIESIECY[m]
            for m, bilans in sorted(bilans_miesieczny.items(), key=lambda x: x[1])
            if bilans < 0
        ][:3]

        return {
            "opady_sr_10l": round(sum(sumy_opadow) / len(sumy_opadow), 2),
            "et0_sr_10l": round(sum(sumy_et0) / len(sumy_et0), 2),
            "lata_z_deficytem_10l": lata_z_deficytem,
            "miesiace_najwiekszego_deficytu": miesiace_deficytu,
            "zrodlo": f"{dane['zrodlo_normy']} (okres {self.data_analizy.year - 10}–{self.data_analizy.year - 1})",
            "ostrzezenie": None,
        }


def przetworz_ankiete(
    ankieta: Dane_Z_Ankiet,
    data_analizy: Optional[Union[date, str]] = None,
    na_postep: Optional[Callable[[str, str], None]] = None,
) -> AnalizaDzialki:
    """na_postep(klucz, status): opcjonalne powiadomienie o postępie dla strony raportu.
    Klucze: dzialka, pogoda, pogoda10, rzezba, satelita, gleba, hydro.
    Statusy: start, ok, brak (moduł zwrócił brak danych), blad, limit (nie zdążył w budżecie)."""
    t0 = time.perf_counter()

    def _zglos(klucz: str, status: str) -> None:
        if na_postep is None:
            return
        try:
            na_postep(klucz, status)
        except Exception:
            pass  # powiadomienie nie może przerwać analizy

    docelowa_data = waliduj_date_analizy(
        data_analizy if data_analizy is not None else ankieta.data_analizy
    )
    tryb = "BIEŻĄCA" if docelowa_data == date.today() else "HISTORYCZNA"
    etykieta = ankieta.id_dzialki or f"punkt {ankieta.wspolrzedne}"
    print(f"=== Analiza: {etykieta} | data: {docelowa_data} ({tryb}) ===")

    zrodla: Dict[str, str] = {}
    ostrzezenia: List[str] = []

    # 1. Lokalizacja i geometria (musi być pierwsza, bo wyznacza współrzędne)
    print("1/2 Pobieram geometrię i współrzędne (ULDK)...")
    _zglos("dzialka", "start")
    try:
        dzialka = Dane_Dzialki(ankieta.id_dzialki, ankieta.wspolrzedne).pobierz_dane_dzialki()
    except Exception:
        _zglos("dzialka", "blad")
        raise
    _zglos("dzialka", "ok")
    print(f"   [działka] {time.perf_counter() - t0:.1f} s")
    wspolrzedne = dzialka["wspolrzedne"]
    zrodla["geometria_dzialki"] = dzialka["zrodlo"]
    if dzialka.get("ostrzezenie"):
        ostrzezenia.append(dzialka["ostrzezenie"])

    # 2. Równoległe pobranie 6 niezależnych źródeł (cel: poniżej 30 s nawet dla nowej działki)
    print("2/2 Pobieram równolegle: pogodę (60d + 10 lat), rzeźbę terenu, Sentinel-2, glebę i hydrologię...")
    meteo_api = Dane_Meteorologiczne(wspolrzedne, data_analizy=docelowa_data)

    # Pula bez bloku `with`: `with` przy wyjściu czeka na WSZYSTKIE wątki, także te zawieszone.
    # Moduł, który nie zdąży w budżecie, dostaje None i trafia do braków danych,
    # a jego wątek kończy w tle i zapisuje wynik do cache na kolejne analizy.
    t_start = time.perf_counter()
    termin_opcjonalne = max(t_start + MIN_CZAS_MODULU_S, t0 + BUDZET_OPCJONALNE_S)
    termin_pogoda = max(t_start + MIN_CZAS_POGODY_S, t0 + BUDZET_POGODA_S)

    def _mierz(klucz: str, nazwa: str, funkcja, *args):
        t = time.perf_counter()
        status = "blad"
        try:
            wynik = funkcja(*args)
            zrodlo = str(wynik.get("zrodlo", "")) if isinstance(wynik, dict) else ""
            status = "brak" if zrodlo.startswith("brak danych") else "ok"
            return wynik
        finally:
            print(f"   [{nazwa}] {time.perf_counter() - t:.1f} s")
            _zglos(klucz, status)

    executor = ThreadPoolExecutor(max_workers=6)
    try:
        for klucz in ("pogoda", "pogoda10", "rzezba", "satelita", "gleba", "hydro"):
            _zglos(klucz, "start")
        fut_biezace = executor.submit(_mierz, "pogoda", "pogoda 60 dni", meteo_api.pobierz_okno_i_prognoze, 60, 14)
        fut_wieloletnie = executor.submit(_mierz, "pogoda10", "pogoda 10 lat", meteo_api.pobierz_wieloletnie_10_lat, 60)
        fut_rzezba = executor.submit(_mierz, "rzezba", "rzeźba terenu", Dane_RzezbyTerenu(wspolrzedne).pobierz_nachylenie_i_ekspozycje)
        fut_satelita = executor.submit(_mierz, "satelita", "satelita", Dane_Satelitarne(wspolrzedne, docelowa_data).pobierz_ndvi_i_ndmi)
        fut_gleba = executor.submit(_mierz, "gleba", "gleba", Dane_Glebowe(wspolrzedne).pobierz_glebe)
        fut_hydro = executor.submit(_mierz, "hydro", "hydrologia",
                                    Dane_Hydrologiczne(wspolrzedne, dzialka.get("geometria")).pobierz_odleglosc_od_wody)
        klucz_futury = {fut_biezace: "pogoda", fut_wieloletnie: "pogoda10", fut_rzezba: "rzezba",
                        fut_satelita: "satelita", fut_gleba: "gleba", fut_hydro: "hydro"}

        def _odbierz_bezpiecznie(fut, nazwa: str, domyslne: dict, termin: float) -> dict:
            try:
                return fut.result(timeout=max(0.1, termin - time.perf_counter()))
            except TimeoutError:
                _zglos(klucz_futury[fut], "limit")
                ostrzezenia.append(
                    f"Moduł '{nazwa}' nie odpowiedział w limicie czasu — pominięto te dane w tej analizie."
                )
            except Exception as err:
                ostrzezenia.append(f"Błąd modułu '{nazwa}': {krotki_blad(err)}")
            domyslne["zrodlo"] = "brak danych (błąd pobierania)"
            return domyslne

        biezace = _odbierz_bezpiecznie(fut_biezace, "pogoda bieżąca", {
            "opady_30_60d": None, "et0_30_60d": None, "prognoza_opadow_7_14d": None, "ostrzezenia": []
        }, termin_pogoda)
        wieloletnie = _odbierz_bezpiecznie(fut_wieloletnie, "pogoda 10-letnia", {
            "opady_sr_10l": None, "et0_sr_10l": None, "lata_z_deficytem_10l": None,
            "miesiace_najwiekszego_deficytu": [], "ostrzezenie": None,
        }, termin_pogoda)
        rzezba = _odbierz_bezpiecznie(fut_rzezba, "rzeźba terenu", {
            "nachylenie_sr": None, "ekspozycja": None, "ostrzezenie": None
        }, termin_opcjonalne)
        satelita = _odbierz_bezpiecznie(fut_satelita, "satelita", {
            "ndvi": None, "ndwi_ndmi": None, "data_sceny": None, "ostrzezenie": None
        }, termin_opcjonalne)
        gleba = _odbierz_bezpiecznie(fut_gleba, "gleba", {
            "kategoria_gleby": None, "prochnica_proc": None, "ostrzezenie": None
        }, termin_opcjonalne)
        hydro = _odbierz_bezpiecznie(fut_hydro, "hydrologia", {
            "odl_od_wody_m": None, "ostrzezenie": None
        }, termin_opcjonalne)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    # Zbieranie metadanych źródeł i ostrzeżeń (bez duplikatów)
    zrodla["meteo_biezace"] = biezace.get("zrodlo", "brak danych")
    zrodla["meteo_wieloletnie"] = wieloletnie.get("zrodlo", "brak danych")
    zrodla["rzezba_terenu"] = rzezba.get("zrodlo", "brak danych")
    zrodla["satelita"] = satelita.get("zrodlo", "brak danych")
    zrodla["gleba"] = gleba.get("zrodlo", "brak danych")
    zrodla["hydrologia"] = hydro.get("zrodlo", "brak danych")

    for msg in biezace.get("ostrzezenia", []):
        if msg and msg not in ostrzezenia:
            ostrzezenia.append(msg)
    for blok in (wieloletnie, rzezba, satelita, gleba, hydro):
        msg = blok.get("ostrzezenie")
        if msg and msg not in ostrzezenia:
            ostrzezenia.append(msg)

    analiza = AnalizaDzialki(
        teryt=dzialka["teryt"],
        wspolrzedne=wspolrzedne,
        data_analizy=docelowa_data,
        uprawa=ankieta.plon,
        geometria=dzialka["geometria"],
        powierzchnia_ha=dzialka["powierzchnia_ha"],
        nachylenie_sr=rzezba["nachylenie_sr"],
        ekspozycja=rzezba["ekspozycja"],
        opady_30_60d=biezace["opady_30_60d"],
        et0_30_60d=biezace["et0_30_60d"],
        prognoza_opadow_7_14d=biezace["prognoza_opadow_7_14d"],
        opady_sr_10l=wieloletnie["opady_sr_10l"],
        et0_sr_10l=wieloletnie["et0_sr_10l"],
        lata_z_deficytem_10l=wieloletnie["lata_z_deficytem_10l"],
        miesiace_najwiekszego_deficytu=wieloletnie["miesiace_najwiekszego_deficytu"],
        ndvi=satelita["ndvi"],
        ndwi_ndmi=satelita["ndwi_ndmi"],
        data_sceny_satelitarnej=satelita["data_sceny"],
        kategoria_gleby=gleba["kategoria_gleby"],
        prochnica_proc=gleba["prochnica_proc"],
        odl_od_wody_m=hydro["odl_od_wody_m"],
        zrodla_danych=zrodla,
        ostrzezenia_i_braki=ostrzezenia,
    )

    zapisz_do_bazy(analiza)
    czas_s = round(time.perf_counter() - t0, 2)
    print(f"=== Zakończono i zapisano w analizy.db w {czas_s} s ===")
    return analiza


if __name__ == "__main__":
    # Przykłady uruchomienia z terminala:
    #   python data_extractor.py                          -> działka domyślna, dzisiaj
    #   python data_extractor.py 2020-07-15               -> działka domyślna, data historyczna
    #   python data_extractor.py 2020-07-15 52.145,21.62  -> kliknięcie w mapę (lat,lon) + data
    arg_data = sys.argv[1] if len(sys.argv) > 1 else None
    arg_lok = sys.argv[2] if len(sys.argv) > 2 else "141201_1.0001.6509"

    if "," in arg_lok:
        lat_s, lon_s = arg_lok.split(",", 1)
        ankieta = Dane_Z_Ankiet(
            plon="pszenica ozima",
            wspolrzedne=(float(lat_s), float(lon_s)),
            data_analizy=arg_data,
        )
    else:
        ankieta = Dane_Z_Ankiet(
            plon="pszenica ozima",
            id_dzialki=arg_lok,
            data_analizy=arg_data,
        )

    try:
        wynik = przetworz_ankiete(ankieta)
    except (DzialkaNieIstnieje, RuntimeError, ValueError) as err:
        print(f"\nBŁĄD: {err}")
        sys.exit(1)

    print("\n--- WYNIK ANALIZY ---")
    print(f"TERYT: {wynik.teryt} | wsp: {wynik.wspolrzedne} | pow: {wynik.powierzchnia_ha} ha")
    print(f"Teren: nachylenie={wynik.nachylenie_sr}°, ekspozycja={wynik.ekspozycja}")
    print(f"Pogoda (60d): opady={wynik.opady_30_60d} mm, ET0={wynik.et0_30_60d} mm, prognoza 14d={wynik.prognoza_opadow_7_14d} mm")
    print(
        f"Norma 10 lat: opady={wynik.opady_sr_10l} mm, ET0={wynik.et0_sr_10l} mm | "
        f"lata suche: {wynik.lata_z_deficytem_10l}/10 | najgorsze miesiące: {wynik.miesiace_najwiekszego_deficytu}"
    )
    print(f"Satelita ({wynik.data_sceny_satelitarnej}): NDVI={wynik.ndvi}, NDMI={wynik.ndwi_ndmi}")
    print(f"Gleba: kategoria={wynik.kategoria_gleby}, próchnica={wynik.prochnica_proc}%")
    print(f"Hydrologia: odległość od wody={wynik.odl_od_wody_m} m")
    print("\n--- ŹRÓDŁA DANYCH ---")
    for k, v in wynik.zrodla_danych.items():
        print(f"  {k}: {v}")
    print("\n--- OSTRZEŻENIA I BRAKI DANYCH ---")
    if wynik.ostrzezenia_i_braki:
        for o in wynik.ostrzezenia_i_braki:
            print(f"  - {o}")
    else:
        print("  Brak ostrzeżeń — wszystkie źródła zwróciły pełne dane.")