from datetime import date, timedelta
from typing import Tuple, Dict, Any, cast
import json
import math
import os
import sqlite3
import requests
from pyproj import Transformer
from shapely import wkt
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform

from databases import Dane_Z_Ankiet, AnalizaDzialki, zapisz_do_bazy
from gis_extractors import (
    Dane_RzezbyTerenu,
    Dane_Satelitarne,
    Dane_Glebowe,
    Dane_Hydrologiczne,
)


def _cofnij_lata(d: date, lata: int) -> date:
    """Bezpieczne cofnięcie daty o N lat (obsługa 29 lutego)."""
    try:
        return d.replace(year=d.year - lata)
    except ValueError:
        return d.replace(year=d.year - lata, day=28)


class Dane_Dzialki:
    ULDK_URL = "https://uldk.gugik.gov.pl/"

    def __init__(self, id_dzialki: str):
        self.id_dzialki = id_dzialki

    def _pobierz_wkt(self, srid: int) -> str:
        params = {
            "request": "GetParcelById",
            "id": self.id_dzialki,
            "result": "geom_wkt",
            "srid": srid,
        }
        resp = requests.get(self.ULDK_URL, params=params, timeout=15)
        resp.raise_for_status()
        linie = resp.text.strip().splitlines()
        if len(linie) < 2 or not linie[0].startswith("0"):
            raise ValueError(f"Nie znaleziono działki o ID: {self.id_dzialki}")
        return linie[1].split(";", 1)[-1]

    @staticmethod
    def _wczytaj_geometrie(tekst_wkt: str) -> BaseGeometry | None:
        """WKT -> geometria; None, jeśli ULDK zwróciło coś niepoprawnego (np. współrzędne 'inf')."""
        try:
            geom = wkt.loads(tekst_wkt)
        except Exception:
            return None
        if geom.is_empty or not all(math.isfinite(v) for v in geom.bounds):
            return None
        return geom

    def pobierz_geometrie_i_powierzchnie(self) -> Tuple[str, Tuple[float, float], float]:
        # Dla części działek ULDK zwraca w EPSG:4326 współrzędne 'inf' - wtedy przeliczamy z EPSG:2180 sami
        geom_2180 = self._wczytaj_geometrie(self._pobierz_wkt(srid=2180))
        geom_4326 = self._wczytaj_geometrie(self._pobierz_wkt(srid=4326))

        if geom_4326 is None and geom_2180 is not None:
            do_4326 = Transformer.from_crs("EPSG:2180", "EPSG:4326", always_xy=True)
            geom_4326 = transform(do_4326.transform, geom_2180)
        if geom_4326 is None:
            # ULDK tak odpowiada m.in. dla numerów, które nie istnieją (zamiast "brak wyników")
            raise ValueError(
                f"Nie znaleziono działki {self.id_dzialki} – ULDK nie zwróciło jej granic. "
                "Sprawdź numer albo wskaż działkę na mapie."
            )
        if geom_2180 is None:
            do_2180 = Transformer.from_crs("EPSG:4326", "EPSG:2180", always_xy=True)
            geom_2180 = transform(do_2180.transform, geom_4326)

        centroid = geom_4326.centroid
        wspolrzedne = (round(centroid.y, 6), round(centroid.x, 6))  # (lat, lon)
        powierzchnia_ha = round(geom_2180.area / 10_000.0, 4)

        return geom_4326.wkt, wspolrzedne, powierzchnia_ha


class Dane_Meteorologiczne:
    FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
    ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
    NASA_POWER_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"
    CACHE_FILE = "meteo_cache.json"

    def __init__(self, wspolrzedne: Tuple[float, float], data_analizy: date = date.today()):
        self.lat, self.lon = wspolrzedne
        self.data_analizy = data_analizy

    def _wczytaj_cache(self, klucz: str) -> Any:
        if not os.path.exists(self.CACHE_FILE):
            return None
        try:
            with open(self.CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f).get(klucz)
        except (OSError, json.JSONDecodeError):
            return None

    def _zapisz_cache(self, klucz: str, wartosc: Any) -> None:
        dane = {}
        if os.path.exists(self.CACHE_FILE):
            try:
                with open(self.CACHE_FILE, "r", encoding="utf-8") as f:
                    dane = json.load(f)
            except (OSError, json.JSONDecodeError):
                dane = {}
        dane[klucz] = wartosc
        with open(self.CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(dane, f, ensure_ascii=False, indent=2)

    def _zapytaj_open_meteo(self, url: str, params: dict) -> dict:
        resp = requests.get(url, params=params, timeout=30)
        try:
            payload = resp.json()
        except ValueError:
            raise RuntimeError(f"Brak JSON z API (HTTP {resp.status_code}): {resp.text[:200]}")

        if resp.status_code != 200 or payload.get("error") or "daily" not in payload:
            powod = payload.get("reason", payload)
            raise RuntimeError(f"Błąd Open-Meteo (HTTP {resp.status_code}): {powod}")

        return payload["daily"]

    def _nasa_jako_daily(self, start: date, koniec: date) -> Dict[str, list]:
        """Zapasowe dane dzienne z NASA POWER w formacie odpowiedzi Open-Meteo ('daily')."""
        dzienne = self._pobierz_10_lat_nasa_power(start, koniec)
        dni = sorted(dzienne)
        return {
            "time": dni,
            "precipitation_sum": [dzienne[d][0] for d in dni],
            "et0_fao_evapotranspiration": [dzienne[d][1] for d in dni],
        }

    def pobierz_okno_i_prognoze(self, dni_wstecz: int = 60, dni_prognozy: int = 14) -> Dict[str, float]:
        klucz_cache = f"biezace_{round(self.lat, 2)}_{round(self.lon, 2)}_{self.data_analizy}_{dni_wstecz}_{dni_prognozy}"
        z_cache = self._wczytaj_cache(klucz_cache)
        if z_cache is not None:
            print("    (odczytano z lokalnego cache)")
            return z_cache

        dzis = date.today()

        if (dzis - self.data_analizy).days <= 5:
            params = {
                "latitude": self.lat,
                "longitude": self.lon,
                "daily": "precipitation_sum,et0_fao_evapotranspiration",
                "past_days": dni_wstecz,
                "forecast_days": dni_prognozy,
                "timezone": "Europe/Warsaw",
            }
            bez_prognozy = False
            try:
                data = self._zapytaj_open_meteo(self.FORECAST_URL, params)
            except RuntimeError as e:
                # np. dzienny limit Open-Meteo (HTTP 429) -> NASA POWER: tylko dane przeszłe, bez prognozy
                print(f"    Open-Meteo Forecast niedostępne ({e}) -> zapasowe NASA POWER (bez prognozy)")
                data = self._nasa_jako_daily(self.data_analizy - timedelta(days=dni_wstecz), self.data_analizy)
                bez_prognozy = True

            start_okna = (self.data_analizy - timedelta(days=dni_wstecz)).isoformat()
            koniec_okna = self.data_analizy.isoformat()
            koniec_prognozy = (self.data_analizy + timedelta(days=dni_prognozy)).isoformat()

            opady_okno = 0.0
            et0_okno = 0.0
            prognoza = 0.0

            for d_str, opad, et0 in zip(
                data["time"],
                data["precipitation_sum"],
                data["et0_fao_evapotranspiration"],
            ):
                opad = opad or 0.0
                et0 = et0 or 0.0
                if start_okna <= d_str < koniec_okna:
                    opady_okno += opad
                    et0_okno += et0
                elif koniec_okna <= d_str < koniec_prognozy:
                    prognoza += opad

            wynik = {
                "opady_30_60d": round(opady_okno, 2),
                "et0_30_60d": round(et0_okno, 2),
                "prognoza_opadow_7_14d": round(prognoza, 2),
            }
            if bez_prognozy:
                wynik["zrodlo_zapasowe"] = 1.0
                wynik["prognoza_niedostepna"] = 1.0
                return wynik  # bez cache - przy następnym zapytaniu spróbujemy znowu Open-Meteo
            self._zapisz_cache(klucz_cache, wynik)
            return wynik

        start = self.data_analizy - timedelta(days=dni_wstecz)
        koniec = min(self.data_analizy + timedelta(days=dni_prognozy), dzis - timedelta(days=5))
        params = {
            "latitude": self.lat,
            "longitude": self.lon,
            "start_date": start.isoformat(),
            "end_date": koniec.isoformat(),
            "daily": "precipitation_sum,et0_fao_evapotranspiration",
            "timezone": "Europe/Warsaw",
        }
        zapasowe = False
        try:
            data = self._zapytaj_open_meteo(self.ARCHIVE_URL, params)
        except RuntimeError as e:
            print(f"    Open-Meteo Archive niedostępne ({e}) -> zapasowe NASA POWER")
            data = self._nasa_jako_daily(start, koniec)
            zapasowe = True
        granica = self.data_analizy.isoformat()

        opady_okno = sum((v or 0.0) for d, v in zip(data["time"], data["precipitation_sum"]) if d < granica)
        et0_okno = sum((v or 0.0) for d, v in zip(data["time"], data["et0_fao_evapotranspiration"]) if d < granica)
        prognoza = sum((v or 0.0) for d, v in zip(data["time"], data["precipitation_sum"]) if d >= granica)

        wynik = {
            "opady_30_60d": round(opady_okno, 2),
            "et0_30_60d": round(et0_okno, 2),
            "prognoza_opadow_7_14d": round(prognoza, 2),
        }
        if zapasowe:
            wynik["zrodlo_zapasowe"] = 1.0
        self._zapisz_cache(klucz_cache, wynik)
        return wynik

    def _pobierz_10_lat_nasa_power(self, start_10l: date, koniec_10l: date) -> Dict[str, Tuple[float, float]]:
        params = {
            "parameters": "PRECTOTCORR,T2M,ALLSKY_SFC_SW_DWN",
            "community": "AG",
            "longitude": self.lon,
            "latitude": self.lat,
            "start": start_10l.strftime("%Y%m%d"),
            "end": koniec_10l.strftime("%Y%m%d"),
            "format": "JSON",
        }
        resp = requests.get(self.NASA_POWER_URL, params=params, timeout=45)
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

    def pobierz_srednia_10_lat(self, dni_okna: int = 60) -> Dict[str, float]:
        klucz_cache = f"sr10l_{round(self.lat, 2)}_{round(self.lon, 2)}_{self.data_analizy}_{dni_okna}"
        z_cache = self._wczytaj_cache(klucz_cache)
        if z_cache is not None:
            print("    (odczytano z lokalnego cache)")
            return z_cache

        start_10l = _cofnij_lata(self.data_analizy, 10) - timedelta(days=dni_okna)
        koniec_10l = _cofnij_lata(self.data_analizy, 1)

        try:
            params = {
                "latitude": self.lat,
                "longitude": self.lon,
                "start_date": start_10l.isoformat(),
                "end_date": koniec_10l.isoformat(),
                "daily": "precipitation_sum,et0_fao_evapotranspiration",
                "timezone": "Europe/Warsaw",
            }
            data = self._zapytaj_open_meteo(self.ARCHIVE_URL, params)
            dzienne = {
                d: (opad or 0.0, et0 or 0.0)
                for d, opad, et0 in zip(
                    data["time"],
                    data["precipitation_sum"],
                    data["et0_fao_evapotranspiration"],
                )
            }
        except RuntimeError as e:
            print(f"    Open-Meteo Archive niedostępne ({e})")
            print("    Przełączam automatycznie na zapasowe API NASA POWER...")
            dzienne = self._pobierz_10_lat_nasa_power(start_10l, koniec_10l)

        sumy_opadow = []
        sumy_et0 = []
        for lata_wstecz in range(1, 11):
            koniec_roku = _cofnij_lata(self.data_analizy, lata_wstecz)
            opad_okna = 0.0
            et0_okna = 0.0
            for offset in range(1, dni_okna + 1):
                dzien = (koniec_roku - timedelta(days=offset)).isoformat()
                if dzien in dzienne:
                    opad_okna += dzienne[dzien][0]
                    et0_okna += dzienne[dzien][1]
            sumy_opadow.append(opad_okna)
            sumy_et0.append(et0_okna)

        wynik = {
            "opady_sr_10l": round(sum(sumy_opadow) / len(sumy_opadow), 2),
            "et0_sr_10l": round(sum(sumy_et0) / len(sumy_et0), 2),
        }
        self._zapisz_cache(klucz_cache, wynik)
        return wynik


def przetworz_ankiete(ankieta: Dane_Z_Ankiet, data_analizy: date = date.today()) -> AnalizaDzialki:
    print("1/8 Pobieram geometrię działki z ULDK...")
    dzialka_api = Dane_Dzialki(ankieta.id_dzialki)
    geom_wkt, wspolrzedne, powierzchnia_ha = dzialka_api.pobierz_geometrie_i_powierzchnie()
    print(f"    OK -> wsp={wspolrzedne}, powierzchnia={powierzchnia_ha} ha")

    meteo_api = Dane_Meteorologiczne(wspolrzedne, data_analizy=data_analizy)

    print("2/8 Pobieram opady 60d, ET0 i prognozę 14d z Open-Meteo...")
    biezace = meteo_api.pobierz_okno_i_prognoze(dni_wstecz=60, dni_prognozy=14)
    print(f"    OK -> {biezace}")

    print("3/8 Pobieram średnią 10-letnią (Open-Meteo / NASA POWER)...")
    wieloletnie = meteo_api.pobierz_srednia_10_lat(dni_okna=60)
    print(f"    OK -> {wieloletnie}")

    print("4/8 Liczę nachylenie i ekspozycję (NMT GUGiK)...")
    rzezba = Dane_RzezbyTerenu(wspolrzedne).pobierz_nachylenie_i_ekspozycje()
    print(f"    OK -> {rzezba}")

    print("5/8 Pobieram NDVI i NDMI (Sentinel-2 Earth Search)...")
    satelita = Dane_Satelitarne(wspolrzedne, data_analizy=data_analizy).pobierz_ndvi_i_ndmi()
    print(f"    OK -> {satelita}")

    print("6/8 Pobieram dane glebowe (ISRIC SoilGrids)...")
    gleba = Dane_Glebowe(wspolrzedne).pobierz_glebe()
    print(f"    OK -> {gleba}")

    print("7/8 Liczę odległość od cieków wodnych (OSM Overpass)...")
    odl_wody = Dane_Hydrologiczne(wspolrzedne).pobierz_odleglosc_od_wody()
    print(f"    OK -> {odl_wody} m")

    analiza = AnalizaDzialki(
        teryt=ankieta.id_dzialki,
        wspolrzedne=wspolrzedne,
        data_analizy=data_analizy,
        uprawa=ankieta.plon,
        geometria=geom_wkt,
        powierzchnia_ha=powierzchnia_ha,
        nachylenie_sr=cast(float, rzezba["nachylenie_sr"]),
        ekspozycja=str(rzezba["ekspozycja"]),
        opady_30_60d=biezace["opady_30_60d"],
        et0_30_60d=biezace["et0_30_60d"],
        prognoza_opadow_7_14d=biezace["prognoza_opadow_7_14d"],
        opady_sr_10l=wieloletnie["opady_sr_10l"],
        et0_sr_10l=wieloletnie["et0_sr_10l"],
        ndvi=satelita["ndvi"],
        ndwi_ndmi=satelita["ndwi_ndmi"],
        kategoria_gleby=str(gleba["kategoria_gleby"]),
        prochnica_proc=cast(float, gleba["prochnica_proc"]),
        odl_od_wody_m=odl_wody,
    )

    print("8/8 Zapisuję kompletny rekord do bazy SQLite (analizy.db)...")
    zapisz_do_bazy(analiza)
    print("    OK -> Zapisano!")
    return analiza


if __name__ == "__main__":
    ankieta = Dane_Z_Ankiet(id_dzialki="141201_1.0001.6509", plon="pszenica ozima")
    przetworz_ankiete(ankieta)

    print("\n--- PODGLĄD KOMPLETNEGO REKORDU W BAZIE ---")
    with sqlite3.connect("analizy.db") as conn:
        conn.row_factory = sqlite3.Row
        wiersz = conn.execute("SELECT * FROM analizy_dzialek ORDER BY id DESC LIMIT 1").fetchone()
        for kolumna in wiersz.keys():
            wartosc = str(wiersz[kolumna])
            if len(wartosc) > 60:
                wartosc = wartosc[:60] + "..."
            print(f"{kolumna}: {wartosc}")