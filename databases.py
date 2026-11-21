from dataclasses import dataclass

@dataclass
class Dane_Z_Ankiet:
    id_dzialki : str
    plon : str



@dataclass
class AnalizaDzialki:
    # Identyfikacja i czas
    teryt: Optional[str] = None                  # Identyfikator działki ewidencyjnej (TERYT)
    wspolrzedne: Optional[Tuple[float, float]] = None  # Współrzędne punktu (lat, lon)
    data_analizy: date = date.today()            # Data analizy (bieżąca lub do 10 lat wstecz)
    uprawa: str = ""                             # Rodzaj uprawy

    # Geometria i ukształtowanie terenu
    geometria: Any = None                        # Geometria działki (np. WKT, GeoJSON lub obiekt Shapely)
    powierzchnia_ha: float = 0.0                 # Powierzchnia działki [ha]
    nachylenie_sr: float = 0.0                   # Średnie nachylenie terenu [stopnie lub %]
    ekspozycja: str = ""                         # Ekspozycja stoku (np. "N", "SE", "SW")

    # Dane meteorologiczne (bieżące, historyczne i prognoza)
    opady_30_60d: float = 0.0                    # Suma opadów z ostatnich 30–60 dni [mm]
    et0_30_60d: float = 0.0                      # Ewapotranspiracja wskaźnikowa z 30–60 dni [mm]
    opady_sr_10l: float = 0.0                    # Wieloletnia średnia opadów z 10 lat [mm]
    et0_sr_10l: float = 0.0                      # Wieloletnia średnia ET0 z 10 lat [mm]
    prognoza_opadow_7_14d: float = 0.0           # Prognoza opadów na najbliższe 7–14 dni [mm]

    # Wskaźniki satelitarne
    ndwi_ndmi: Optional[float] = None            # Wskaźnik uwilgotnienia roślinności (NDWI / NDMI)
    ndvi: Optional[float] = None                 # Wskaźnik wegetacji (NDVI)

    # Gleba i hydrografia
    kategoria_gleby: str = ""                    # Kategoria agronomiczna gleby (uziarnienie)
    prochnica_proc: float = 0.0                  # Zawartość próchnicy / węgla organicznego [%]
    odl_od_wody_m: float = 0.0                   # Odległość od cieków, rowów i zbiorników [m]
