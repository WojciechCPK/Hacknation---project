from dataclasses import dataclass, field
from datetime import date
from typing import Optional, Tuple, Any
import sqlite3


@dataclass
class Dane_Z_Ankiet:
    id_dzialki: str
    plon: str


@dataclass
class AnalizaDzialki:
    # Identyfikacja i czas
    teryt: Optional[str] = None
    wspolrzedne: Optional[Tuple[float, float]] = None
    data_analizy: date = field(default_factory=date.today)
    uprawa: str = ""

    # Geometria i ukształtowanie terenu
    geometria: Any = None
    powierzchnia_ha: float = 0.0
    nachylenie_sr: float = 0.0
    ekspozycja: str = ""

    # Dane meteorologiczne (bieżące, historyczne i prognoza)
    opady_30_60d: float = 0.0
    et0_30_60d: float = 0.0
    opady_sr_10l: float = 0.0
    et0_sr_10l: float = 0.0
    prognoza_opadow_7_14d: float = 0.0

    # Wskaźniki satelitarne
    ndwi_ndmi: Optional[float] = None
    ndvi: Optional[float] = None

    # Gleba i hydrografia
    kategoria_gleby: str = ""
    prochnica_proc: float = 0.0
    odl_od_wody_m: float = 0.0


def zapisz_do_bazy(analiza: AnalizaDzialki, sciezka_db: str = "analizy.db") -> None:
    """Tworzy tabelę (jeśli nie istnieje) i zapisuje obiekt AnalizaDzialki do SQLite."""
    with sqlite3.connect(sciezka_db) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS analizy_dzialek (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                teryt TEXT,
                lat REAL,
                lon REAL,
                data_analizy TEXT,
                uprawa TEXT,
                geometria_wkt TEXT,
                powierzchnia_ha REAL,
                nachylenie_sr REAL,
                ekspozycja TEXT,
                opady_30_60d REAL,
                et0_30_60d REAL,
                opady_sr_10l REAL,
                et0_sr_10l REAL,
                prognoza_opadow_7_14d REAL,
                ndwi_ndmi REAL,
                ndvi REAL,
                kategoria_gleby TEXT,
                prochnica_proc REAL,
                odl_od_wody_m REAL
            )
        """)
        lat, lon = analiza.wspolrzedne if analiza.wspolrzedne else (None, None)
        conn.execute("""
            INSERT INTO analizy_dzialek (
                teryt, lat, lon, data_analizy, uprawa, geometria_wkt,
                powierzchnia_ha, nachylenie_sr, ekspozycja,
                opady_30_60d, et0_30_60d, opady_sr_10l, et0_sr_10l,
                prognoza_opadow_7_14d, ndwi_ndmi, ndvi,
                kategoria_gleby, prochnica_proc, odl_od_wody_m
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            analiza.teryt, lat, lon, analiza.data_analizy.isoformat(), analiza.uprawa,
            str(analiza.geometria) if analiza.geometria else None,
            analiza.powierzchnia_ha, analiza.nachylenie_sr, analiza.ekspozycja,
            analiza.opady_30_60d, analiza.et0_30_60d, analiza.opady_sr_10l,
            analiza.et0_sr_10l, analiza.prognoza_opadow_7_14d,
            analiza.ndwi_ndmi, analiza.ndvi,
            analiza.kategoria_gleby, analiza.prochnica_proc, analiza.odl_od_wody_m
        ))