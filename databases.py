from dataclasses import dataclass, field
from datetime import date
from typing import Optional, Tuple, Any, Union, Dict, List
import json
import sqlite3


def cofnij_lata(d: date, lata: int) -> date:
    """Bezpieczne cofnięcie daty o N lat (obsługa 29 lutego)."""
    try:
        return d.replace(year=d.year - lata)
    except ValueError:
        return d.replace(year=d.year - lata, day=28)


def waliduj_date_analizy(data_wejsciowa: Optional[Union[date, str]] = None) -> date:
    """
    Akceptuje None (zwraca dzisiaj), obiekt date lub string 'RRRR-MM-DD'.
    Pilnuje, aby data mieściła się w zakresie ostatnich 10 lat (i nie była z przyszłości).
    """
    dzis = date.today()
    if data_wejsciowa is None or data_wejsciowa == "":
        return dzis

    if isinstance(data_wejsciowa, str):
        try:
            wynik = date.fromisoformat(data_wejsciowa.strip())
        except ValueError:
            raise ValueError(
                f"Niepoprawny format daty: '{data_wejsciowa}'. Użyj formatu RRRR-MM-DD (np. 2021-07-15)."
            )
    elif isinstance(data_wejsciowa, date):
        wynik = data_wejsciowa
    else:
        raise TypeError("data_analizy musi być typu date, str ('RRRR-MM-DD') lub None.")

    min_data = cofnij_lata(dzis, 10)
    if wynik > dzis:
        raise ValueError(f"Data analizy ({wynik}) nie może być z przyszłości (maksymalnie {dzis}).")
    if wynik < min_data:
        raise ValueError(f"Data analizy ({wynik}) jest starsza niż 10 lat (minimalnie {min_data}).")

    return wynik


@dataclass
class Dane_Z_Ankiet:
    """Dane wejściowe od użytkownika: numer TERYT lub współrzędne (lat, lon) z mapy, uprawa i opcjonalna data."""
    plon: str
    id_dzialki: Optional[str] = None
    wspolrzedne: Optional[Tuple[float, float]] = None  # (lat, lon) z kliknięcia w mapę
    data_analizy: Optional[Union[date, str]] = None    # np. "2020-07-15", date(...) lub None (= dziś)

    def __post_init__(self) -> None:
        if not self.id_dzialki and not self.wspolrzedne:
            raise ValueError("Musisz podać id_dzialki (TERYT) albo wspolrzedne (lat, lon).")


@dataclass
class AnalizaDzialki:
    # Identyfikacja i czas
    teryt: Optional[str] = None
    wspolrzedne: Optional[Tuple[float, float]] = None
    data_analizy: date = field(default_factory=date.today)
    uprawa: str = ""

    # Geometria i ukształtowanie terenu
    geometria: Any = None
    powierzchnia_ha: Optional[float] = None
    nachylenie_sr: Optional[float] = None
    ekspozycja: Optional[str] = None

    # Dane meteorologiczne (bieżące, historyczne i prognoza)
    opady_30_60d: Optional[float] = None
    et0_30_60d: Optional[float] = None
    opady_sr_10l: Optional[float] = None
    et0_sr_10l: Optional[float] = None
    prognoza_opadow_7_14d: Optional[float] = None

    # Wieloletnia podatność na niedobory wody (10 lat)
    lata_z_deficytem_10l: Optional[int] = None
    miesiace_najwiekszego_deficytu: List[str] = field(default_factory=list)

    # Wskaźniki satelitarne
    ndwi_ndmi: Optional[float] = None
    ndvi: Optional[float] = None
    data_sceny_satelitarnej: Optional[str] = None

    # Gleba i hydrografia
    kategoria_gleby: Optional[str] = None
    prochnica_proc: Optional[float] = None
    odl_od_wody_m: Optional[float] = None

    # Metadane i ograniczenia raportu (wymóg transparentności i braku pozornej precyzji)
    zrodla_danych: Dict[str, str] = field(default_factory=dict)
    ostrzezenia_i_braki: List[str] = field(default_factory=list)


def zapisz_do_bazy(analiza: AnalizaDzialki, sciezka_db: str = "analizy.db") -> None:
    """Tworzy/aktualizuje tabelę w SQLite i zapisuje obiekt AnalizaDzialki."""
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
                lata_z_deficytem_10l INTEGER,
                miesiace_najwiekszego_deficytu TEXT,
                ndwi_ndmi REAL,
                ndvi REAL,
                data_sceny_satelitarnej TEXT,
                kategoria_gleby TEXT,
                prochnica_proc REAL,
                odl_od_wody_m REAL,
                zrodla_danych_json TEXT,
                ostrzezenia_json TEXT
            )
        """)

        # Bezpieczna migracja istniejącej bazy analizy.db (dopisuje brakujące kolumny)
        istniejace = {row[1] for row in conn.execute("PRAGMA table_info(analizy_dzialek)").fetchall()}
        dodatkowe_kolumny = {
            "lata_z_deficytem_10l": "INTEGER",
            "miesiace_najwiekszego_deficytu": "TEXT",
            "data_sceny_satelitarnej": "TEXT",
            "zrodla_danych_json": "TEXT",
            "ostrzezenia_json": "TEXT",
        }
        for nazwa_kol, typ_kol in dodatkowe_kolumny.items():
            if nazwa_kol not in istniejace:
                conn.execute(f"ALTER TABLE analizy_dzialek ADD COLUMN {nazwa_kol} {typ_kol}")

        lat, lon = analiza.wspolrzedne if analiza.wspolrzedne else (None, None)
        conn.execute("""
            INSERT INTO analizy_dzialek (
                teryt, lat, lon, data_analizy, uprawa, geometria_wkt,
                powierzchnia_ha, nachylenie_sr, ekspozycja,
                opady_30_60d, et0_30_60d, opady_sr_10l, et0_sr_10l,
                prognoza_opadow_7_14d, lata_z_deficytem_10l, miesiace_najwiekszego_deficytu,
                ndwi_ndmi, ndvi, data_sceny_satelitarnej,
                kategoria_gleby, prochnica_proc, odl_od_wody_m,
                zrodla_danych_json, ostrzezenia_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            analiza.teryt, lat, lon, analiza.data_analizy.isoformat(), analiza.uprawa,
            str(analiza.geometria) if analiza.geometria else None,
            analiza.powierzchnia_ha, analiza.nachylenie_sr, analiza.ekspozycja,
            analiza.opady_30_60d, analiza.et0_30_60d, analiza.opady_sr_10l,
            analiza.et0_sr_10l, analiza.prognoza_opadow_7_14d,
            analiza.lata_z_deficytem_10l,
            json.dumps(analiza.miesiace_najwiekszego_deficytu, ensure_ascii=False),
            analiza.ndwi_ndmi, analiza.ndvi, analiza.data_sceny_satelitarnej,
            analiza.kategoria_gleby, analiza.prochnica_proc, analiza.odl_od_wody_m,
            json.dumps(analiza.zrodla_danych, ensure_ascii=False),
            json.dumps(analiza.ostrzezenia_i_braki, ensure_ascii=False),
        ))