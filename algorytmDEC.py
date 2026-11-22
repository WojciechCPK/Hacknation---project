from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any, TYPE_CHECKING
from datetime import date

if TYPE_CHECKING:
    from databases import AnalizaDzialki
else:
    try:
        from databases import AnalizaDzialki
    except ImportError:
        AnalizaDzialki = Any


@dataclass
class ParcelInputData:
    """Ustandaryzowane dane wejściowe (zachowuje None przy braku danych)."""
    parcel_id: str
    analysis_date: date
    crop_type: str
    area_ha: Optional[float] = None

    # Dane satelitarne (Sentinel-2 Earth Search)
    ndvi_current: Optional[float] = None
    ndwi_ndmi_current: Optional[float] = None

    # Dane meteorologiczne
    precip_60d_mm: Optional[float] = None
    et0_60d_mm: Optional[float] = None
    precip_10yr_avg_mm: Optional[float] = None
    et0_10yr_avg_mm: Optional[float] = None
    forecast_precip_14d_mm: Optional[float] = None  # None w trybie historycznym (bez zamiany na 0.0!)

    # Dane glebowe (ISRIC SoilGrids)
    soil_category: Optional[str] = None
    humus_percent: Optional[float] = None
    estimated_awc_mm: Optional[float] = None

    # Dane przestrzenne i hydrologiczne (GUGiK NMT, OSM Overpass)
    slope_deg: Optional[float] = None
    aspect_dir: Optional[str] = None
    distance_to_water_m: Optional[float] = None
    has_irrigation_infra: bool = False

    # Listy przekazane bezpośrednio z modułu ekstraktora
    extractor_warnings: List[str] = field(default_factory=list)
    extractor_sources: List[str] = field(default_factory=list)


@dataclass
class DecisionReport:
    """Wynikowy raport dla rolnika wraz ze stopką źródeł i ostrzeżeń."""
    parcel_id: str
    analysis_date: date
    crop_type: str
    crop_group: str

    # Etap 1: Ocena stanu wilgotności i podatności historycznej
    drought_risk_level: str
    water_balance_60d_mm: Optional[float]
    historical_balance_diff_mm: Optional[float]
    historical_vulnerability: str
    status_justifications: List[str] = field(default_factory=list)

    # Etap 2: Rekomendacje retencyjne i agrotechniczne
    retention_recommendations: List[str] = field(default_factory=list)
    agrotech_recommendations: List[str] = field(default_factory=list)

    # Etap 3: Rekomendacje nawadniania
    irrigation_recommendation: str = ""

    # Stopka raportu PDF (łącząca dane z ekstraktora i silnika)
    zrodla_danych: List[str] = field(default_factory=list)
    ostrzezenia_i_braki: List[str] = field(default_factory=list)


# ==============================================================================
# BAZA WIEDZY AGROTECHNICZNO-HYDROLOGICZNEJ DLA GRUP UPRAW
# ==============================================================================

CROP_GROUP_PROFILES: Dict[str, Dict[str, Any]] = {
    "zboza_ozime": {
        "nazwa": "Zboża ozime",
        "kc": 1.05,
        "critical_months": [4, 5, 6],
        "drought_sensitivity": "umiarkowana",
        "base_dose_mm": 30,
        "agrotech_advice": (
            "Dla zbóż ozimych kluczowe jest zatrzymanie wody pozimowej – zalecane wczesnowiosenne włókowanie lub lekkie bronowanie "
            "przerywające parowanie kapilarne oraz zbilansowane nawożenie potasem poprawiającym gospodarkę wodną roślin."
        ),
        "irrigation_tip": "Nawadnianie zbóż ozimych jest uzasadnione głównie w fazie strzelania w źdźbło i kłoszenia (maj–czerwiec)."
    },
    "zboza_jare": {
        "nazwa": "Zboża jare",
        "kc": 1.00,
        "critical_months": [5, 6],
        "drought_sensitivity": "wysoka",
        "base_dose_mm": 25,
        "agrotech_advice": (
            "Zboża jare mają płytszy system korzeniowy niż ozime – zalecany jest jak najwcześniejszy siew w wilgotną glebę "
            "oraz ograniczenie wiosennych uprawek przedsiewnych do jednego przejazdu agregatem."
        ),
        "irrigation_tip": "Najwyższą efektywność nawadniania zbóż jarych uzyskuje się od krzewienia do początku kłoszenia."
    },
    "kukurydza_prosowate": {
        "nazwa": "Kukurydza i prosowate (sorgo, proso)",
        "kc": 1.15,
        "critical_months": [6, 7, 8],
        "drought_sensitivity": "wysoka",
        "base_dose_mm": 35,
        "agrotech_advice": (
            "Dla kukurydzy zalecana jest uprawa pasowa (strip-till) lub siew w mulcz z międzyplonów ozimych, "
            "co ogranicza parowanie z szerokich międzyrzędzi o 20–30%."
        ),
        "irrigation_tip": "Krytyczny okres zapotrzebowania na wodę przypada od wiechowania do fazy mlecznej ziarna (lipiec–sierpień)."
    },
    "okopowe_korzeniowe": {
        "nazwa": "Rośliny okopowe (ziemniak, burak, cykoria)",
        "kc": 1.15,
        "critical_months": [6, 7, 8],
        "drought_sensitivity": "bardzo_wysoka",
        "base_dose_mm": 30,
        "agrotech_advice": (
            "W uprawach redlinowych zaleca się profilowanie redlin o spłaszczonym grzbiecie lub stosowanie mikro-grobli międzyrzędowych, "
            "które zatrzymują wodę opadową w strefie korzeniowej."
        ),
        "irrigation_tip": "Wymagają utrzymania stałej wilgotności gleby (min. 65–70% PPW) od zawiązywania bulw/korzeni do końca sierpnia."
    },
    "oleiste_wlockniste_specjalne": {
        "nazwa": "Rośliny oleiste, włókniste i specjalne",
        "kc": 1.05,
        "critical_months": [4, 5, 6],
        "drought_sensitivity": "umiarkowana",
        "base_dose_mm": 30,
        "agrotech_advice": (
            "Po zbiorze roślin oleistych należy niezwłocznie wykonać płytką uprawę pożniwną w celu przerwania parowania "
            "i wykorzystania resztek pożniwnych jako warstwy ochronnej."
        ),
        "irrigation_tip": "Największa wrażliwość na deficyt wody występuje od pąkowania do końca kwitnienia i zawiązywania łuszczyn/torebek."
    },
    "bobowate_grubonasienne": {
        "nazwa": "Bobowate grubonasienne (soja, groch, łubin, bobik, fasola)",
        "kc": 1.05,
        "critical_months": [5, 6, 7],
        "drought_sensitivity": "wysoka",
        "base_dose_mm": 25,
        "agrotech_advice": (
            "Rośliny strączkowe silnie reagują zrzucaniem kwiatów i zawiązków na suszę. Zalecany jest siew w glebę nieprzesuszoną "
            "oraz stosowanie preparatów antystresowych ograniczających transpirację w okresie kwitnienia."
        ),
        "irrigation_tip": "Nawadnianie jest najbardziej opłacalne w fazie kwitnienia i zawiązywania strąków."
    },
    "bobowate_drobnonasienne_trawy": {
        "nazwa": "Trawy nasienne/pastewne i bobowate drobnonasienne",
        "kc": 0.95,
        "critical_months": [5, 6, 7],
        "drought_sensitivity": "umiarkowana",
        "base_dose_mm": 30,
        "agrotech_advice": (
            "Na użytkach zielonych i w uprawie lucerny/koniczyn należy podwyższyć wysokość koszenia podczas suszy (do 7–8 cm), "
            "aby zacienić węzeł krzewienia i ograniczyć nagrzewanie powierzchni gleby."
        ),
        "irrigation_tip": "Nawadnianie najlepiej stosować bezpośrednio po zbiorze I i II pokosu w celu stymulacji odrostu."
    },
    "warzywa_plytko_korzeniace": {
        "nazwa": "Warzywa gruntowe płytko korzeniące się (cebula, ogórek, sałata, szpinak)",
        "kc": 1.05,
        "critical_months": [5, 6, 7, 8],
        "drought_sensitivity": "bardzo_wysoka",
        "base_dose_mm": 15,
        "agrotech_advice": (
            "Ze względu na bardzo płytki system korzeniowy (20–40 cm) zaleca się ściółkowanie międzyrzędzi "
            "oraz stosowanie pasów przeciwwietrznych ograniczających wysuszanie gleby."
        ),
        "irrigation_tip": "Wymagają częstego nawadniania małymi dawkami (10–20 mm co 3–5 dni), najlepiej liniami kroplującymi."
    },
    "warzywa_korzeniowe_kapustne": {
        "nazwa": "Warzywa korzeniowe, kapustne i psiankowate (marchew, kapusta, pomidor, seler)",
        "kc": 1.10,
        "critical_months": [6, 7, 8],
        "drought_sensitivity": "wysoka",
        "base_dose_mm": 25,
        "agrotech_advice": (
            "Kluczowe jest utrzymanie równomiernej wilgotności bez gwałtownych wahań (zapobiega pękaniu korzeni i główek). "
            "Zalecane głębokie spulchnianie przed siewem bez odwracania skiby."
        ),
        "irrigation_tip": "Rekomendowane nawadnianie kroplowe lub deszczowanie w dawkach 20–30 mm w okresie intensywnego przyrostu masy."
    },
    "sadownicze_drzewa_krzewy": {
        "nazwa": "Sady drzewiaste i krzewy wysokie (jabłoń, czereśnia, leszczyna, winorośl)",
        "kc": 0.90,
        "critical_months": [5, 6, 7, 8],
        "drought_sensitivity": "umiarkowana",
        "base_dose_mm": 25,
        "agrotech_advice": (
            "Zaleca się ściółkowanie (kora, zrębki, kompost) w pasach herbicydowych pod koronami drzew, "
            "natomiast w międzyrzędziach utrzymanie nisko koszonej murawy zatrzymującej wodę opadową."
        ),
        "irrigation_tip": "Najwyższą efektywność zapewnia fertygacja i nawadnianie kroplowe w strefie rzutowania korony."
    },
    "jagodowe_truskawka": {
        "nazwa": "Uprawy jagodowe i truskawka (borówka, malina, truskawka, porzeczka)",
        "kc": 1.00,
        "critical_months": [5, 6, 7],
        "drought_sensitivity": "bardzo_wysoka",
        "base_dose_mm": 15,
        "agrotech_advice": (
            "Plantacje jagodowe wymagają ściółkowania rzędów (trocinami, korą sosnową lub słomą) "
            "w celu utrzymania wilgoci i stabilnej temperatury płytkiego systemu korzeniowego."
        ),
        "irrigation_tip": "Zalecane precyzyjne nawadnianie kroplowe małymi dawkami od początku kwitnienia do końca zbiorów."
    },
}

SPECIES_TO_GROUP: Dict[str, str] = {
    "gryka zwyczajna": "zboza_jare", "jęczmień jary": "zboza_jare", "jęczmień ozimy": "zboza_ozime",
    "kukurydza": "kukurydza_prosowate", "owies nagi": "zboza_jare", "owies zwyczajny": "zboza_jare",
    "proso zwyczajne": "kukurydza_prosowate", "pszenica orkisz": "zboza_ozime", "pszenica twarda": "zboza_jare",
    "pszenica zwyczajna jara": "zboza_jare", "pszenica jara": "zboza_jare",
    "pszenica zwyczajna ozima": "zboza_ozime", "pszenica ozima": "zboza_ozime",
    "pszenżyto jare": "zboza_jare", "pszenżyto ozime": "zboza_ozime", "sorgo": "kukurydza_prosowate",
    "żyto jare": "zboza_jare", "żyto ozime": "zboza_ozime", "brukiew": "okopowe_korzeniowe",
    "burak cukrowy": "okopowe_korzeniowe", "burak pastewny": "okopowe_korzeniowe",
    "chmiel zwyczajny": "oleiste_wlockniste_specjalne", "cykoria korzeniowa": "okopowe_korzeniowe",
    "facelia błękitna": "oleiste_wlockniste_specjalne", "gorczyca biała": "oleiste_wlockniste_specjalne",
    "gorczyca sarepska": "oleiste_wlockniste_specjalne", "kapusta pastewna": "okopowe_korzeniowe",
    "kminek zwyczajny": "oleiste_wlockniste_specjalne", "konopie siewne": "oleiste_wlockniste_specjalne",
    "len zwyczajny": "oleiste_wlockniste_specjalne", "lnianka siewna": "oleiste_wlockniste_specjalne",
    "mak lekarski": "oleiste_wlockniste_specjalne", "marchew pastewna": "okopowe_korzeniowe",
    "rzepa ścierniskowa": "okopowe_korzeniowe", "rzepak jary": "oleiste_wlockniste_specjalne",
    "rzepak ozimy": "oleiste_wlockniste_specjalne", "rzepik jary": "oleiste_wlockniste_specjalne",
    "rzepik ozimy": "oleiste_wlockniste_specjalne", "rzodkiew oleista": "oleiste_wlockniste_specjalne",
    "słonecznik zwyczajny": "oleiste_wlockniste_specjalne", "soja": "bobowate_grubonasienne",
    "tytoń szlachetny": "oleiste_wlockniste_specjalne", "ziemniak": "okopowe_korzeniowe",
    "bobik": "bobowate_grubonasienne", "esparceta siewna": "bobowate_drobnonasienne_trawy",
    "festulolium": "bobowate_drobnonasienne_trawy", "groch siewny": "bobowate_grubonasienne",
    "komonica zwyczajna": "bobowate_drobnonasienne_trawy", "koniczyna biała": "bobowate_drobnonasienne_trawy",
    "koniczyna białoróżowa": "bobowate_drobnonasienne_trawy", "koniczyna czerwona": "bobowate_drobnonasienne_trawy",
    "koniczyna krwistoczerwona": "bobowate_drobnonasienne_trawy", "koniczyna perska": "bobowate_drobnonasienne_trawy",
    "kostrzewa czerwona": "bobowate_drobnonasienne_trawy", "kostrzewa łąkowa": "bobowate_drobnonasienne_trawy",
    "kostrzewa owcza": "bobowate_drobnonasienne_trawy", "kostrzewa szczeciniasta": "bobowate_drobnonasienne_trawy",
    "kostrzewa trzcinowa": "bobowate_drobnonasienne_trawy", "kupkówka pospolita": "bobowate_drobnonasienne_trawy",
    "lucerna chmielowa": "bobowate_drobnonasienne_trawy", "lucerna mieszańcowa": "bobowate_drobnonasienne_trawy",
    "lucerna siewna": "bobowate_drobnonasienne_trawy", "łubin biały": "bobowate_grubonasienne",
    "łubin wąskolistny": "bobowate_grubonasienne", "łubin żółty": "bobowate_grubonasienne",
    "mietlica biaława": "bobowate_drobnonasienne_trawy", "mietlica pospolita": "bobowate_drobnonasienne_trawy",
    "mietlica rozłogowa": "bobowate_drobnonasienne_trawy", "mozga trzcinowata": "bobowate_drobnonasienne_trawy",
    "nostrzyk biały": "bobowate_drobnonasienne_trawy", "rajgras wyniosły": "bobowate_drobnonasienne_trawy",
    "seradela uprawna": "bobowate_drobnonasienne_trawy", "soczewica jadalna": "bobowate_grubonasienne",
    "stokłosa bezostna": "bobowate_drobnonasienne_trawy", "stokłosa obiedkowata": "bobowate_drobnonasienne_trawy",
    "tymotka łąkowa": "bobowate_drobnonasienne_trawy", "wiechlina błotna": "bobowate_drobnonasienne_trawy",
    "wiechlina łąkowa": "bobowate_drobnonasienne_trawy", "wiechlina zwyczajna": "bobowate_drobnonasienne_trawy",
    "wyczyniec łąkowy": "bobowate_drobnonasienne_trawy", "wyka kosmata": "bobowate_drobnonasienne_trawy",
    "wyka siewna": "bobowate_drobnonasienne_trawy", "życica mieszańcowa": "bobowate_drobnonasienne_trawy",
    "życica trwała": "bobowate_drobnonasienne_trawy", "życica wielokwiatowa": "bobowate_drobnonasienne_trawy",
    "bakłażan (oberżyna)": "warzywa_korzeniowe_kapustne", "bób": "bobowate_grubonasienne",
    "brokuł": "warzywa_korzeniowe_kapustne", "burak ćwikłowy": "warzywa_korzeniowe_kapustne",
    "burak liściowy": "warzywa_plytko_korzeniace", "cebula": "warzywa_plytko_korzeniace",
    "cebula siedmiolatka": "warzywa_plytko_korzeniace", "chrzan pospolity": "warzywa_korzeniowe_kapustne",
    "cykoria sałatowa": "warzywa_plytko_korzeniace", "czosnek pospolity": "warzywa_plytko_korzeniace",
    "dynia olbrzymia": "warzywa_korzeniowe_kapustne", "dynia zwyczajna": "warzywa_korzeniowe_kapustne",
    "fasola wielokwiatowa": "bobowate_grubonasienne", "fasola zwykła": "bobowate_grubonasienne",
    "groch siewny cukrowy": "bobowate_grubonasienne", "groch siewny łuskowy": "bobowate_grubonasienne",
    "jarmuż": "warzywa_korzeniowe_kapustne", "kalafior": "warzywa_korzeniowe_kapustne",
    "kalarepa": "warzywa_korzeniowe_kapustne", "kapusta brukselska": "warzywa_korzeniowe_kapustne",
    "kapusta głowiasta biała": "warzywa_korzeniowe_kapustne", "kapusta głowiasta czerwona": "warzywa_korzeniowe_kapustne",
    "kapusta pekińska": "warzywa_plytko_korzeniace", "kapusta włoska": "warzywa_korzeniowe_kapustne",
    "kawon (arbuz)": "warzywa_korzeniowe_kapustne", "koper ogrodowy": "warzywa_plytko_korzeniace",
    "kukurydza cukrowa": "kukurydza_prosowate", "marchew": "warzywa_korzeniowe_kapustne",
    "melon": "warzywa_korzeniowe_kapustne", "ogórek": "warzywa_plytko_korzeniace",
    "papryka roczna": "warzywa_korzeniowe_kapustne", "pasternak": "warzywa_korzeniowe_kapustne",
    "pietruszka korzeniowa": "warzywa_korzeniowe_kapustne", "pietruszka naciowa": "warzywa_plytko_korzeniace",
    "pomidor": "warzywa_korzeniowe_kapustne", "por": "warzywa_plytko_korzeniace",
    "rabarbar": "warzywa_korzeniowe_kapustne", "roszponka warzywna": "warzywa_plytko_korzeniace",
    "rzepa": "warzywa_korzeniowe_kapustne", "rzodkiew": "warzywa_korzeniowe_kapustne",
    "rzodkiewka": "warzywa_plytko_korzeniace", "sałata": "warzywa_plytko_korzeniace",
    "seler korzeniowy": "warzywa_korzeniowe_kapustne", "seler naciowy": "warzywa_plytko_korzeniace",
    "skorzonera": "warzywa_korzeniowe_kapustne", "szalotka": "warzywa_plytko_korzeniace",
    "szparag": "warzywa_korzeniowe_kapustne", "szpinak": "warzywa_plytko_korzeniace",
    "agrest": "jagodowe_truskawka", "aktinidia ostrolistna": "sadownicze_drzewa_krzewy",
    "aronia czarnoowocowa": "sadownicze_drzewa_krzewy", "borówka wysoka": "jagodowe_truskawka",
    "brzoskwinia": "sadownicze_drzewa_krzewy", "czereśnia": "sadownicze_drzewa_krzewy",
    "grusza": "sadownicze_drzewa_krzewy", "jabłoń": "sadownicze_drzewa_krzewy",
    "jagoda kamczacka": "jagodowe_truskawka", "jeżyna": "jagodowe_truskawka",
    "leszczyna": "sadownicze_drzewa_krzewy", "malina": "jagodowe_truskawka",
    "morela": "sadownicze_drzewa_krzewy", "orzech włoski": "sadownicze_drzewa_krzewy",
    "pigwa": "sadownicze_drzewa_krzewy", "pigwowiec": "sadownicze_drzewa_krzewy",
    "porzeczka biała": "jagodowe_truskawka", "porzeczka czarna": "jagodowe_truskawka",
    "porzeczka czerwona": "jagodowe_truskawka", "poziomka": "jagodowe_truskawka",
    "śliwa": "sadownicze_drzewa_krzewy", "truskawka": "jagodowe_truskawka",
    "winorośl": "sadownicze_drzewa_krzewy", "wiśnia": "sadownicze_drzewa_krzewy",
    "żurawina wielkoowocowa": "jagodowe_truskawka",
}


# Czytelne nazwy kluczy ze słownika źródeł ekstraktora (data_extractor.przetworz_ankiete)
NAZWY_ZRODEL = {
    "geometria_dzialki": "Granice działki",
    "meteo_biezace": "Pogoda – ostatnie 60 dni",
    "meteo_wieloletnie": "Pogoda – norma 10-letnia",
    "rzezba_terenu": "Ukształtowanie terenu",
    "satelita": "Zdjęcie satelitarne",
    "gleba": "Gleba",
    "hydrologia": "Odległość od wody",
}

# Ogólne nazwy źródeł dopisywane przez kroki silnika (gdy brak szczegółów z ekstraktora)
OGOLNE_ZRODLA = {
    "Dane meteorologiczne bieżące (Open-Meteo)",
    "Dane klimatyczne wieloletnie 10 lat (Open-Meteo / NASA POWER)",
    "Dane satelitarne (Sentinel-2 Earth Search)",
    "Dane glebowe (ISRIC SoilGrids v2.0)",
    "Dane hydrologiczne (OpenStreetMap)",
    "Numeryczny Model Terenu (NMT GUGiK / OpenTopoData)",
}


class WaterDecisionEngine:
    """Silnik algorytmów decyzyjnych z pełną obsługą wartości None i raportowaniem braków."""

    SOIL_AWC_MAP: Dict[str, float] = {
        "bardzo lekka": 85.0,
        "lekka": 115.0,
        "srednia": 165.0,
        "średnia": 165.0,
        "ciezka": 210.0,
        "ciężka": 210.0,
    }

    @classmethod
    def get_crop_profile(cls, crop_name: str) -> Dict[str, Any]:
        normalized = (crop_name or "").lower().strip()
        group_key = SPECIES_TO_GROUP.get(normalized, "zboza_jare")
        return CROP_GROUP_PROFILES[group_key]

    @classmethod
    def from_analiza_dzialki(
        cls, analiza: AnalizaDzialki, has_irrigation_infra: bool = False
    ) -> ParcelInputData:
        """
        Adapter mapujący obiekt AnalizaDzialki na ParcelInputData.
        Zgodnie z poradą nr 1: zachowuje None dla brakujących danych (np. prognoza_opadow_7_14d
        w trybie historycznym lub kategoria_gleby w zabudowie) oraz pobiera listy ostrzeżeń i źródeł.
        """
        base_awc: Optional[float] = None
        if analiza.kategoria_gleby is not None:
            kat_gleby = str(analiza.kategoria_gleby).lower().strip()
            base_awc = cls.SOIL_AWC_MAP.get(kat_gleby)
            if base_awc is not None and analiza.prochnica_proc is not None:
                bonus_prochnica = max(0.0, (analiza.prochnica_proc - 1.5) * 8.0)
                base_awc = round(base_awc + bonus_prochnica, 1)

        d_analizy = analiza.data_analizy
        if isinstance(d_analizy, str):
            d_analizy = date.fromisoformat(d_analizy)

        # Bezpieczne pobranie list ostrzeżeń i źródeł przekazanych z ekstraktora
        ostrzezenia = list(getattr(analiza, "ostrzezenia_i_braki", None) or [])
        zrodla_raw = getattr(analiza, "zrodla_danych", None) or []
        if isinstance(zrodla_raw, dict):  # ekstraktor zwraca {"meteo_biezace": "Open-Meteo", ...}
            # "brak danych" to nie źródło - ten brak trafia już do ostrzeżeń w stopce
            zrodla = [f"{NAZWY_ZRODEL.get(k, k.replace('_', ' '))}: {v}" for k, v in zrodla_raw.items()
                      if v and not str(v).startswith("brak danych")]
        else:
            zrodla = list(zrodla_raw)

        return ParcelInputData(
            parcel_id=analiza.teryt or "",
            analysis_date=d_analizy,
            crop_type=(analiza.uprawa or "Pszenica zwyczajna ozima").strip(),
            area_ha=analiza.powierzchnia_ha,  # Bez zamiany None na 1.0!
            ndvi_current=analiza.ndvi,
            ndwi_ndmi_current=analiza.ndwi_ndmi,
            precip_60d_mm=analiza.opady_30_60d,
            et0_60d_mm=analiza.et0_30_60d,
            precip_10yr_avg_mm=analiza.opady_sr_10l,
            et0_10yr_avg_mm=analiza.et0_sr_10l,
            forecast_precip_14d_mm=analiza.prognoza_opadow_7_14d,  # Zachowuje None w trybie historycznym!
            soil_category=analiza.kategoria_gleby,
            humus_percent=analiza.prochnica_proc,
            estimated_awc_mm=base_awc,
            slope_deg=analiza.nachylenie_sr,
            aspect_dir=analiza.ekspozycja,
            distance_to_water_m=analiza.odl_od_wody_m,
            has_irrigation_infra=has_irrigation_infra,
            extractor_warnings=ostrzezenia,
            extractor_sources=zrodla,
        )

    def evaluate_from_extractor(
        self, analiza: AnalizaDzialki, has_irrigation_infra: bool = False
    ) -> DecisionReport:
        input_data = self.from_analiza_dzialki(analiza, has_irrigation_infra)
        return self.evaluate_parcel(input_data)

    def evaluate_parcel(self, data: ParcelInputData) -> DecisionReport:
        crop_profile = self.get_crop_profile(data.crop_type)

        report = DecisionReport(
            parcel_id=data.parcel_id,
            analysis_date=data.analysis_date,
            crop_type=data.crop_type,
            crop_group=crop_profile["nazwa"],
            drought_risk_level="NIEOKREŚLONE",
            water_balance_60d_mm=None,
            historical_balance_diff_mm=None,
            historical_vulnerability="NIEOKREŚLONA",
            zrodla_danych=list(data.extractor_sources),
            ostrzezenia_i_braki=list(data.extractor_warnings),
        )

        # KROK 1: Ocena stanu wilgotności (z ochroną is not None przed każdym działaniem)
        risk_score, has_any_data = self._step1_assess_moisture_status(data, report, crop_profile)

        # Jeśli brakuje absolutnie wszystkich kluczowych danych, nie zgadujemy niskiego ryzyka
        if not has_any_data:
            report.drought_risk_level = "BRAK DANYCH DO OCENY"

        # KROK 2: Rekomendacje retencyjne i agrotechniczne
        self._step2_generate_retention_and_agrotech(data, report, risk_score, crop_profile)

        # KROK 3: Rekomendacje nawadniania (z rozróżnieniem trybu bieżącego i historycznego)
        self._step3_generate_irrigation_advice(data, report, risk_score, crop_profile)

        # KROK 4: Uzupełnienie stopki o lokalne ograniczenia wykryte podczas obliczeń
        self._audit_data_limitations(data, report)

        # Gdy ekstraktor podał szczegółowe źródła (z nazwą usługi i okresem), ogólne nazwy dopisywane
        # przez kroki silnika byłyby powtórzeniem - zostają tylko przy użyciu silnika bez ekstraktora.
        if data.extractor_sources:
            report.zrodla_danych = [z for z in report.zrodla_danych if z not in OGOLNE_ZRODLA]

        # Usunięcie ewentualnych duplikatów w stopce przy zachowaniu kolejności
        report.zrodla_danych = list(dict.fromkeys(report.zrodla_danych))
        report.ostrzezenia_i_braki = list(dict.fromkeys(report.ostrzezenia_i_braki))

        return report

    def _step1_assess_moisture_status(
        self, data: ParcelInputData, report: DecisionReport, crop_profile: Dict[str, Any]
    ) -> tuple[int, bool]:
        risk_score = 0
        has_any_data = False

        # 1A. Bieżący Klimatyczny Bilans Wodny
        if data.precip_60d_mm is not None and data.et0_60d_mm is not None:
            has_any_data = True
            report.zrodla_danych.append("Dane meteorologiczne bieżące (Open-Meteo)")
            crop_et = data.et0_60d_mm * crop_profile["kc"]
            kbw_current = round(data.precip_60d_mm - crop_et, 1)
            report.water_balance_60d_mm = kbw_current

            if data.precip_10yr_avg_mm is not None and data.et0_10yr_avg_mm is not None:
                report.zrodla_danych.append("Dane klimatyczne wieloletnie 10 lat (Open-Meteo / NASA POWER)")
                kbw_10yr = data.precip_10yr_avg_mm - (data.et0_10yr_avg_mm * crop_profile["kc"])
                diff_vs_10yr = round(kbw_current - kbw_10yr, 1)
                report.historical_balance_diff_mm = diff_vs_10yr

                if diff_vs_10yr < -50:
                    risk_score += 20
                    report.status_justifications.append(
                        f"Bieżący bilans wodny ({kbw_current} mm) jest o {abs(diff_vs_10yr)} mm gorszy od średniej 10-letniej dla tego okresu."
                    )

            if kbw_current < -100:
                risk_score += 35
                report.status_justifications.append(
                    f"Głęboki deficyt wodny z ostatnich 60 dni ({kbw_current} mm) dla gatunku '{data.crop_type}' (Kc={crop_profile['kc']})."
                )
            elif kbw_current < -45:
                risk_score += 20
                report.status_justifications.append(
                    f"Umiarkowany niedobór wody w ostatnich 60 dniach ({kbw_current} mm) dla uprawy '{data.crop_type}'."
                )
            else:
                report.status_justifications.append(
                    f"Bilans wodny z ostatnich 60 dni ({kbw_current} mm) mieści się w normie dla gatunku '{data.crop_type}'."
                )

        # 1B. Wrażliwość gatunku i faza krytyczna
        if data.analysis_date.month in crop_profile["critical_months"] and risk_score >= 20:
            bonus = 15 if crop_profile["drought_sensitivity"] == "bardzo_wysoka" else 10
            risk_score += bonus
            report.status_justifications.append(
                f"Analiza przypada na okres krytycznego zapotrzebowania wodnego dla grupy '{crop_profile['nazwa']}' "
                f"(wrażliwość: {crop_profile['drought_sensitivity'].replace('_', ' ')})."
            )

        # 1C. Dane satelitarne (Sentinel-2)
        if data.ndvi_current is not None or data.ndwi_ndmi_current is not None:
            has_any_data = True
            report.zrodla_danych.append("Dane satelitarne (Sentinel-2 Earth Search)")

        if data.ndwi_ndmi_current is not None and data.ndwi_ndmi_current < -0.05:
            risk_score += 20
            report.status_justifications.append(
                f"Niski wskaźnik uwodnienia łanu (NDWI/NDMI: {data.ndwi_ndmi_current:.2f}) potwierdza stres wodny roślin."
            )

        if (
            data.ndvi_current is not None
            and data.ndvi_current < 0.45
            and data.analysis_date.month in crop_profile["critical_months"]
        ):
            risk_score += 10
            report.status_justifications.append(
                f"Obniżony wskaźnik wegetacji (NDVI: {data.ndvi_current:.2f}) w fazie krytycznej dla uprawy."
            )

        # 1D. Podatność glebowa (ISRIC SoilGrids)
        if data.estimated_awc_mm is not None:
            has_any_data = True
            report.zrodla_danych.append("Dane glebowe (ISRIC SoilGrids v2.0)")
            humus_info = f", próchnica {data.humus_percent}%" if data.humus_percent is not None else ""

            if data.estimated_awc_mm < 125:
                risk_score += 20
                report.historical_vulnerability = f"WYSOKA (gleba {data.soil_category}{humus_info})"
                report.status_justifications.append(
                    f"Gleba kategorii '{data.soil_category}' (pojemność wodna {data.estimated_awc_mm} mm) szybko traci zapasy wilgoci."
                )
            elif data.estimated_awc_mm < 175:
                risk_score += 10
                report.historical_vulnerability = f"UMIARKOWANA (gleba {data.soil_category}{humus_info})"
            else:
                report.historical_vulnerability = f"NISKA (gleba {data.soil_category} o wysokiej retencji)"

        if data.aspect_dir is not None and data.aspect_dir in {"S", "SW", "SE", "południowa"} and risk_score >= 25:
            risk_score += 5
            report.status_justifications.append(
                f"Ekspozycja stoku ({data.aspect_dir}) zwiększa nasłonecznienie i ewapotranspirację."
            )

        if has_any_data:
            if risk_score >= 70:
                report.drought_risk_level = "KRYTYCZNE"
            elif risk_score >= 45:
                report.drought_risk_level = "WYSOKIE"
            elif risk_score >= 20:
                report.drought_risk_level = "UMIARKOWANE"
            else:
                report.drought_risk_level = "NISKIE"

        return risk_score, has_any_data

    def _step2_generate_retention_and_agrotech(
        self, data: ParcelInputData, report: DecisionReport, risk_score: int, crop_profile: Dict[str, Any]
    ) -> None:
        if data.distance_to_water_m is not None:
            report.zrodla_danych.append("Dane hydrologiczne (OpenStreetMap)")
            if data.distance_to_water_m <= 200 and risk_score >= 40:
                report.retention_recommendations.append(
                    ("Ciek lub rów przecina działkę albo biegnie wzdłuż jej granicy"
                     if data.distance_to_water_m < 1 else
                     f"Działka znajduje się {data.distance_to_water_m:.0f} m od cieku/rowu wodnego")
                    + " – zalecane spowolnienie odpływu (zastawki piętrzące na rowach) w celu podniesienia poziomu wód gruntowych."
                )

        if data.slope_deg is not None:
            report.zrodla_danych.append("Numeryczny Model Terenu (NMT GUGiK / OpenTopoData)")
            if data.slope_deg > 3.0:
                report.retention_recommendations.append(
                    f"Nachylenie stoku ({data.slope_deg:.1f}°) sprzyja spływowi powierzchniowemu – zalecana uprawa poprzeczna do stoku oraz zadarnione pasy buforowe."
                )

        if not report.retention_recommendations:
            report.retention_recommendations.append(
                "Zatrzymywanie wód opadowych i roztopowych w lokalnych mikrozagłębieniach terenu oraz utrzymanie drożności urządzeń piętrzących."
            )

        report.agrotech_recommendations.append(
            f"[Zalecenie dla gatunku: {data.crop_type}] {crop_profile['agrotech_advice']}"
        )

        if data.humus_percent is not None and data.humus_percent < 1.8:
            report.agrotech_recommendations.append(
                f"Niska zawartość próchnicy ({data.humus_percent}%) ogranicza retencję glebową – zalecane przyorywanie resztek pożniwnych i wysiew międzyplonów."
            )

        if risk_score >= 45 and crop_profile["nazwa"] not in {
            "Sady drzewiaste i krzewy wysokie (jabłoń, czereśnia, leszczyna, winorośl)",
            "Uprawy jagodowe i truskawka (borówka, malina, truskawka, porzeczka)",
            "Trawy nasienne/pastewne i bobowate drobnonasienne",
        }:
            report.agrotech_recommendations.append(
                "Ograniczenie głębokiej orki na rzecz uprawy bezorkowej lub pasowej (strip-till) w celu zmniejszenia strat wody z gleby."
            )

    def _step3_generate_irrigation_advice(
        self, data: ParcelInputData, report: DecisionReport, risk_score: int, crop_profile: Dict[str, Any]
    ) -> None:
        if not data.has_irrigation_infra:
            report.irrigation_recommendation = (
                f"Brak zadeklarowanej infrastruktury nawadniającej. {crop_profile['irrigation_tip']} "
                "W obecnej sytuacji kluczowe jest ograniczenie parowania poprzez ściółkowanie lub uprawę konserwującą."
            )
            return

        # Wyznaczenie dawki bezpiecznej dla None
        base_dose = crop_profile["base_dose_mm"]
        if data.estimated_awc_mm is not None and data.estimated_awc_mm < 125:
            dose_mm = max(12, round(base_dose * 0.8))
        else:
            dose_mm = base_dose

        # Obliczenie objętości m3 tylko wtedy, gdy znana jest powierzchnia (is not None)
        if data.area_ha is not None:
            total_m3 = round(dose_mm * 10 * data.area_ha)
            volume_info = f"{dose_mm} mm (ok. {total_m3} m³ na {data.area_ha} ha)"
        else:
            volume_info = f"{dose_mm} mm (brak danych o powierzchni działki do przeliczenia na m³)"

        # KLUCZOWA OBSŁUGA None DLA PROGNOZY (np. w trybie analizy dat historycznych!)
        if data.forecast_precip_14d_mm is None:
            if risk_score >= 55:
                report.irrigation_recommendation = (
                    f"ZALECANE NAWADNIANIE ({data.crop_type}): Występuje wysoki deficyt wody "
                    f"(brak danych o opadach po dacie analizy). Rekomendowana dawka jednorazowa: {volume_info}. {crop_profile['irrigation_tip']}"
                )
            else:
                report.irrigation_recommendation = (
                    f"NAWADNIANIE NIE JEST WYMAGANE: Aktualny bilans wodny dla wybranej daty nie uzasadnia nawadniania uprawy '{data.crop_type}'."
                )
            return

        # Opady w 14 dniach po dacie: dla dzisiejszej daty to prognoza, dla daty historycznej - opady zmierzone
        historyczna = data.analysis_date < date.today()
        opady_po = "opady zmierzone w 14 dniach po dacie analizy" if historyczna else "prognoza opadów na 14 dni"

        if risk_score >= 55 and data.forecast_precip_14d_mm < 15.0:
            report.irrigation_recommendation = (
                f"ZALECANE NAWADNIANIE ({data.crop_type}): Wysoki deficyt wody i niskie {opady_po} ({data.forecast_precip_14d_mm} mm). "
                f"Rekomendowana dawka jednorazowa: {volume_info}. {crop_profile['irrigation_tip']}"
            )
        elif risk_score >= 40 and data.forecast_precip_14d_mm >= 20.0:
            report.irrigation_recommendation = (
                f"WSTRZYMAĆ NAWADNIANIE: {opady_po[0].upper() + opady_po[1:]}: {data.forecast_precip_14d_mm} mm, "
                "co częściowo uzupełnia niedobór wilgoci. Ponowna weryfikacja po przejściu opadów."
            )
        else:
            report.irrigation_recommendation = (
                f"NAWADNIANIE NIE JEST WYMAGANE: Aktualne warunki wodne nie uzasadniają nawadniania uprawy '{data.crop_type}'."
            )

    def _audit_data_limitations(self, data: ParcelInputData, report: DecisionReport) -> None:
        if (data.crop_type or "").lower().strip() not in SPECIES_TO_GROUP:
            report.ostrzezenia_i_braki.append(
                f"Gatunek '{data.crop_type}' nie znajdował się w bazie szczegółowej – zastosowano domyślne parametry dla zbóż jarych."
            )
        if data.forecast_precip_14d_mm is None:
            report.ostrzezenia_i_braki.append(
                "Brak danych o opadach w 14 dniach po dacie analizy – rekomendacja nawadniania oparta wyłącznie na bilansie wstecznym."
            )
        if data.ndvi_current is None or data.ndwi_ndmi_current is None:
            report.ostrzezenia_i_braki.append(
                "Brak bezchmurnych zobrazowań satelitarnych Sentinel-2 dla wybranej daty – ocena oparta głównie na danych meteorologicznych i glebowych."
            )
        if data.soil_category is None or data.estimated_awc_mm is None:
            # Gdy ekstraktor zgłosił już awarię serwera gleby, nie sugerujemy "obszaru zabudowanego" -
            # na działce rolnej wprowadzałoby to w błąd; przyczyna jest w jego ostrzeżeniu.
            awaria_serwera = any("gleb" in w.lower() and any(z in w.lower() for z in ("niedostęp", "limicie czasu", "błąd modułu"))
                                 for w in data.extractor_warnings)
            przyczyna = "" if awaria_serwera else " (np. obszar zabudowany lub brak pokrycia SoilGrids)"
            report.ostrzezenia_i_braki.append(
                f"Brak danych o kategorii gleby{przyczyna} – retencja glebowa nie została uwzględniona w punktacji."
            )
        if data.area_ha is None:
            report.ostrzezenia_i_braki.append(
                "Brak dokładnej powierzchni działki z ULDK – dawka nawadniania podana wyłącznie w milimetrach słupa wody."
            )
        if data.distance_to_water_m is None:
            report.ostrzezenia_i_braki.append(
                "Brak danych o lokalnych rowach melioracyjnych w bazie OpenStreetMap dla otoczenia działki."
            )
