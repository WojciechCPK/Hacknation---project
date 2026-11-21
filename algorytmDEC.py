from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
from datetime import date

try:
    from databases import AnalizaDzialki
except ImportError:
    AnalizaDzialki = Any


@dataclass
class ParcelInputData:
    """Ustandaryzowane dane wejściowe dla silnika decyzyjnego."""
    parcel_id: str
    analysis_date: date
    crop_type: str
    area_ha: float = 1.0

    # Dane satelitarne (Sentinel-2 Earth Search)
    ndvi_current: Optional[float] = None
    ndwi_ndmi_current: Optional[float] = None

    # Dane meteorologiczne (okno 60-dniowe oraz średnia z 10 lat z Open-Meteo / NASA POWER)
    precip_60d_mm: Optional[float] = None
    et0_60d_mm: Optional[float] = None
    precip_10yr_avg_mm: Optional[float] = None
    et0_10yr_avg_mm: Optional[float] = None
    forecast_precip_14d_mm: float = 0.0

    # Dane glebowe (ISRIC SoilGrids)
    soil_category: Optional[str] = None
    humus_percent: Optional[float] = None
    estimated_awc_mm: Optional[float] = None

    # Dane przestrzenne i hydrologiczne (GUGiK NMT, OSM Overpass)
    slope_deg: Optional[float] = None
    aspect_dir: Optional[str] = None
    distance_to_water_m: Optional[float] = None
    has_irrigation_infra: bool = False


@dataclass
class DecisionReport:
    """Wynikowy raport dla rolnika wraz z uzasadnieniem i oceną niepewności."""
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

    # Metadane i ograniczenia (Wymóg 3.3.5 KOWR)
    data_sources_used: List[str] = field(default_factory=list)
    limitations_and_uncertainty: List[str] = field(default_factory=list)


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
            "co ogranicza parowanie z szerokich międzyrzędzi o 20–30%. (Uwaga: sorgo i proso wykazują wyższą naturalną tolerancję na suszę)."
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
            "W uprawach redlinowych (ziemniak) zaleca się profilowanie redlin o spłaszczonym grzbiecie lub stosowanie mikro-grobli międzyrzędowych, "
            "które zatrzymują wodę opadową w strefie korzeniowej i zapobiegają jej spływowi."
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
            "Po zbiorze roślin oleistych (np. rzepaku) należy niezwłocznie wykonać płytką uprawę pożniwną w celu przerwania parowania "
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
            "oraz stosowanie preparatów antystresowych/krzemowych ograniczających transpirację w okresie kwitnienia."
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
        "base_dose_mm": 15,  # Mniejsze dawki, ale częstsze z uwagi na płytki system korzeniowy
        "agrotech_advice": (
            "Ze względu na bardzo płytki system korzeniowy (20–40 cm) zaleca się ściółkowanie międzyrzędzi (słomą, agrowłókniną lub biodegradowalną folią) "
            "oraz stosowanie pasów przeciwwietrznych ograniczających wysuszanie gleby."
        ),
        "irrigation_tip": "Wymagają częstego nawadniania małymi dawkami (10–20 mm co 3–5 dni), najlepiej za pomocą linii kroplujących lub mikrozraszaczy."
    },
    "warzywa_korzeniowe_kapustne": {
        "nazwa": "Warzywa korzeniowe, kapustne i psiankowate (marchew, kapusta, pomidor, seler)",
        "kc": 1.10,
        "critical_months": [6, 7, 8],
        "drought_sensitivity": "wysoka",
        "base_dose_mm": 25,
        "agrotech_advice": (
            "W uprawie warzyw korzeniowych i kapustnych kluczowe jest utrzymanie równomiernej wilgotności bez gwałtownych wahań "
            "(zapobiega to pękaniu korzeni i główek). Zalecane głębokie spulchnianie przed siewem bez odwracania skiby."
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
            "W sadach i winnicach zaleca się utrzymanie czarnego ugoru lub ściółkowanie (kora, zrębki, kompost) wyłącznie w pasach herbicydowych pod koronami drzew, "
            "natomiast w międzyrzędziach utrzymanie nisko koszonej murawy zatrzymującej wodę opadową."
        ),
        "irrigation_tip": "Najwyższą efektywność zapewnia fertygacja i nawadnianie kroplowe w strefie rzutowania korony w okresie wzrostu zawiązków."
    },
    "jagodowe_truskawka": {
        "nazwa": "Uprawy jagodowe i truskawka (borówka, malina, truskawka, porzeczka)",
        "kc": 1.00,
        "critical_months": [5, 6, 7],
        "drought_sensitivity": "bardzo_wysoka",
        "base_dose_mm": 15,
        "agrotech_advice": (
            "Plantacje jagodowe (szczególnie borówka wysoka i truskawka) mają płytki system korzeniowy i wymagają obowiązkowego ściółkowania rzędów "
            "(trocinami, korą sosnową lub słomą) w celu utrzymania wilgoci i stabilnej temperatury podłoża."
        ),
        "irrigation_tip": "Zalecane precyzyjne nawadnianie kroplowe małymi dawkami od początku kwitnienia aż do zakończenia zbiorów owoców."
    },
}

# Pełne mapowanie wszystkich gatunków z listy użytkownika na grupy profilowe
SPECIES_TO_GROUP: Dict[str, str] = {
    # Rośliny rolnicze – zbożowe
    "gryka zwyczajna": "zboza_jare",
    "jęczmień jary": "zboza_jare",
    "jęczmień ozimy": "zboza_ozime",
    "kukurydza": "kukurydza_prosowate",
    "owies nagi": "zboza_jare",
    "owies zwyczajny": "zboza_jare",
    "proso zwyczajne": "kukurydza_prosowate",
    "pszenica orkisz": "zboza_ozime",
    "pszenica twarda": "zboza_jare",
    "pszenica zwyczajna jara": "zboza_jare",
    "pszenica jara": "zboza_jare",
    "pszenica zwyczajna ozima": "zboza_ozime",
    "pszenica ozima": "zboza_ozime",
    "pszenżyto jare": "zboza_jare",
    "pszenżyto ozime": "zboza_ozime",
    "sorgo": "kukurydza_prosowate",
    "żyto jare": "zboza_jare",
    "żyto ozime": "zboza_ozime",

    # Rośliny rolnicze – okopowe, oleiste, włókniste i specjalne
    "brukiew": "okopowe_korzeniowe",
    "burak cukrowy": "okopowe_korzeniowe",
    "burak pastewny": "okopowe_korzeniowe",
    "chmiel zwyczajny": "oleiste_wlockniste_specjalne",
    "cykoria korzeniowa": "okopowe_korzeniowe",
    "facelia błękitna": "oleiste_wlockniste_specjalne",
    "gorczyca biała": "oleiste_wlockniste_specjalne",
    "gorczyca sarepska": "oleiste_wlockniste_specjalne",
    "kapusta pastewna": "okopowe_korzeniowe",
    "kminek zwyczajny": "oleiste_wlockniste_specjalne",
    "konopie siewne": "oleiste_wlockniste_specjalne",
    "len zwyczajny": "oleiste_wlockniste_specjalne",
    "lnianka siewna": "oleiste_wlockniste_specjalne",
    "mak lekarski": "oleiste_wlockniste_specjalne",
    "marchew pastewna": "okopowe_korzeniowe",
    "rzepa ścierniskowa": "okopowe_korzeniowe",
    "rzepak jary": "oleiste_wlockniste_specjalne",
    "rzepak ozimy": "oleiste_wlockniste_specjalne",
    "rzepik jary": "oleiste_wlockniste_specjalne",
    "rzepik ozimy": "oleiste_wlockniste_specjalne",
    "rzodkiew oleista": "oleiste_wlockniste_specjalne",
    "słonecznik zwyczajny": "oleiste_wlockniste_specjalne",
    "soja": "bobowate_grubonasienne",
    "tytoń szlachetny": "oleiste_wlockniste_specjalne",
    "ziemniak": "okopowe_korzeniowe",

    # Rośliny rolnicze – bobowate i trawy
    "bobik": "bobowate_grubonasienne",
    "esparceta siewna": "bobowate_drobnonasienne_trawy",
    "festulolium": "bobowate_drobnonasienne_trawy",
    "groch siewny": "bobowate_grubonasienne",
    "komonica zwyczajna": "bobowate_drobnonasienne_trawy",
    "koniczyna biała": "bobowate_drobnonasienne_trawy",
    "koniczyna białoróżowa": "bobowate_drobnonasienne_trawy",
    "koniczyna czerwona": "bobowate_drobnonasienne_trawy",
    "koniczyna krwistoczerwona": "bobowate_drobnonasienne_trawy",
    "koniczyna perska": "bobowate_drobnonasienne_trawy",
    "kostrzewa czerwona": "bobowate_drobnonasienne_trawy",
    "kostrzewa łąkowa": "bobowate_drobnonasienne_trawy",
    "kostrzewa owcza": "bobowate_drobnonasienne_trawy",
    "kostrzewa szczeciniasta": "bobowate_drobnonasienne_trawy",
    "kostrzewa trzcinowa": "bobowate_drobnonasienne_trawy",
    "kupkówka pospolita": "bobowate_drobnonasienne_trawy",
    "lucerna chmielowa": "bobowate_drobnonasienne_trawy",
    "lucerna mieszańcowa": "bobowate_drobnonasienne_trawy",
    "lucerna siewna": "bobowate_drobnonasienne_trawy",
    "łubin biały": "bobowate_grubonasienne",
    "łubin wąskolistny": "bobowate_grubonasienne",
    "łubin żółty": "bobowate_grubonasienne",
    "mietlica biaława": "bobowate_drobnonasienne_trawy",
    "mietlica pospolita": "bobowate_drobnonasienne_trawy",
    "mietlica rozłogowa": "bobowate_drobnonasienne_trawy",
    "mozga trzcinowata": "bobowate_drobnonasienne_trawy",
    "nostrzyk biały": "bobowate_drobnonasienne_trawy",
    "rajgras wyniosły": "bobowate_drobnonasienne_trawy",
    "seradela uprawna": "bobowate_drobnonasienne_trawy",
    "soczewica jadalna": "bobowate_grubonasienne",
    "stokłosa bezostna": "bobowate_drobnonasienne_trawy",
    "stokłosa obiedkowata": "bobowate_drobnonasienne_trawy",
    "tymotka łąkowa": "bobowate_drobnonasienne_trawy",
    "wiechlina błotna": "bobowate_drobnonasienne_trawy",
    "wiechlina łąkowa": "bobowate_drobnonasienne_trawy",
    "wiechlina zwyczajna": "bobowate_drobnonasienne_trawy",
    "wyczyniec łąkowy": "bobowate_drobnonasienne_trawy",
    "wyka kosmata": "bobowate_drobnonasienne_trawy",
    "wyka siewna": "bobowate_drobnonasienne_trawy",
    "życica mieszańcowa": "bobowate_drobnonasienne_trawy",
    "życica trwała": "bobowate_drobnonasienne_trawy",
    "życica wielokwiatowa": "bobowate_drobnonasienne_trawy",

    # Rośliny warzywne
    "bakłażan (oberżyna)": "warzywa_korzeniowe_kapustne",
    "bób": "bobowate_grubonasienne",
    "brokuł": "warzywa_korzeniowe_kapustne",
    "burak ćwikłowy": "warzywa_korzeniowe_kapustne",
    "burak liściowy": "warzywa_plytko_korzeniace",
    "cebula": "warzywa_plytko_korzeniace",
    "cebula siedmiolatka": "warzywa_plytko_korzeniace",
    "chrzan pospolity": "warzywa_korzeniowe_kapustne",
    "cykoria sałatowa": "warzywa_plytko_korzeniace",
    "czosnek pospolity": "warzywa_plytko_korzeniace",
    "dynia olbrzymia": "warzywa_korzeniowe_kapustne",
    "dynia zwyczajna": "warzywa_korzeniowe_kapustne",
    "fasola wielokwiatowa": "bobowate_grubonasienne",
    "fasola zwykła": "bobowate_grubonasienne",
    "groch siewny cukrowy": "bobowate_grubonasienne",
    "groch siewny łuskowy": "bobowate_grubonasienne",
    "jarmuż": "warzywa_korzeniowe_kapustne",
    "kalafior": "warzywa_korzeniowe_kapustne",
    "kalarepa": "warzywa_korzeniowe_kapustne",
    "kapusta brukselska": "warzywa_korzeniowe_kapustne",
    "kapusta głowiasta biała": "warzywa_korzeniowe_kapustne",
    "kapusta głowiasta czerwona": "warzywa_korzeniowe_kapustne",
    "kapusta pekińska": "warzywa_plytko_korzeniace",
    "kapusta włoska": "warzywa_korzeniowe_kapustne",
    "kawon (arbuz)": "warzywa_korzeniowe_kapustne",
    "koper ogrodowy": "warzywa_plytko_korzeniace",
    "kukurydza cukrowa": "kukurydza_prosowate",
    "marchew": "warzywa_korzeniowe_kapustne",
    "melon": "warzywa_korzeniowe_kapustne",
    "ogórek": "warzywa_plytko_korzeniace",
    "papryka roczna": "warzywa_korzeniowe_kapustne",
    "pasternak": "warzywa_korzeniowe_kapustne",
    "pietruszka korzeniowa": "warzywa_korzeniowe_kapustne",
    "pietruszka naciowa": "warzywa_plytko_korzeniace",
    "pomidor": "warzywa_korzeniowe_kapustne",
    "por": "warzywa_plytko_korzeniace",
    "rabarbar": "warzywa_korzeniowe_kapustne",
    "roszponka warzywna": "warzywa_plytko_korzeniace",
    "rzepa": "warzywa_korzeniowe_kapustne",
    "rzodkiew": "warzywa_korzeniowe_kapustne",
    "rzodkiewka": "warzywa_plytko_korzeniace",
    "sałata": "warzywa_plytko_korzeniace",
    "seler korzeniowy": "warzywa_korzeniowe_kapustne",
    "seler naciowy": "warzywa_plytko_korzeniace",
    "skorzonera": "warzywa_korzeniowe_kapustne",
    "szalotka": "warzywa_plytko_korzeniace",
    "szparag": "warzywa_korzeniowe_kapustne",
    "szpinak": "warzywa_plytko_korzeniace",

    # Rośliny sadownicze
    "agrest": "jagodowe_truskawka",
    "aktinidia ostrolistna": "sadownicze_drzewa_krzewy",
    "aronia czarnoowocowa": "sadownicze_drzewa_krzewy",
    "borówka wysoka": "jagodowe_truskawka",
    "brzoskwinia": "sadownicze_drzewa_krzewy",
    "czereśnia": "sadownicze_drzewa_krzewy",
    "grusza": "sadownicze_drzewa_krzewy",
    "jabłoń": "sadownicze_drzewa_krzewy",
    "jagoda kamczacka": "jagodowe_truskawka",
    "jeżyna": "jagodowe_truskawka",
    "leszczyna": "sadownicze_drzewa_krzewy",
    "malina": "jagodowe_truskawka",
    "morela": "sadownicze_drzewa_krzewy",
    "orzech włoski": "sadownicze_drzewa_krzewy",
    "pigwa": "sadownicze_drzewa_krzewy",
    "pigwowiec": "sadownicze_drzewa_krzewy",
    "porzeczka biała": "jagodowe_truskawka",
    "porzeczka czarna": "jagodowe_truskawka",
    "porzeczka czerwona": "jagodowe_truskawka",
    "poziomka": "jagodowe_truskawka",
    "śliwa": "sadownicze_drzewa_krzewy",
    "truskawka": "jagodowe_truskawka",
    "winorośl": "sadownicze_drzewa_krzewy",
    "wiśnia": "sadownicze_drzewa_krzewy",
    "żurawina wielkoowocowa": "jagodowe_truskawka",
}


class WaterDecisionEngine:
    """Silnik algorytmów decyzyjnych zintegrowany z data_extractor.py i bazą 130+ gatunków."""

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
        """Zwraca profil hydro-agrotechniczny dla konkretnego gatunku rośliny."""
        normalized = (crop_name or "").lower().strip()
        group_key = SPECIES_TO_GROUP.get(normalized, "zboza_jare")
        return CROP_GROUP_PROFILES[group_key]

    @classmethod
    def from_analiza_dzialki(
        cls, analiza: AnalizaDzialki, has_irrigation_infra: bool = False
    ) -> ParcelInputData:
        """Adapter mapujący obiekt AnalizaDzialki (z data_extractor.py) na ParcelInputData."""
        kat_gleby = (analiza.kategoria_gleby or "").lower().strip()
        base_awc = cls.SOIL_AWC_MAP.get(kat_gleby)

        if base_awc is not None and analiza.prochnica_proc is not None:
            bonus_prochnica = max(0.0, (analiza.prochnica_proc - 1.5) * 8.0)
            base_awc = round(base_awc + bonus_prochnica, 1)

        d_analizy = analiza.data_analizy
        if isinstance(d_analizy, str):
            d_analizy = date.fromisoformat(d_analizy)

        return ParcelInputData(
            parcel_id=analiza.teryt,
            analysis_date=d_analizy,
            crop_type=(analiza.uprawa or "Pszenica zwyczajna ozima").strip(),
            area_ha=analiza.powierzchnia_ha or 1.0,
            ndvi_current=analiza.ndvi,
            ndwi_ndmi_current=analiza.ndwi_ndmi,
            precip_60d_mm=analiza.opady_30_60d,
            et0_60d_mm=analiza.et0_30_60d,
            precip_10yr_avg_mm=analiza.opady_sr_10l,
            et0_10yr_avg_mm=analiza.et0_sr_10l,
            forecast_precip_14d_mm=analiza.prognoza_opadow_7_14d or 0.0,
            soil_category=analiza.kategoria_gleby,
            humus_percent=analiza.prochnica_proc,
            estimated_awc_mm=base_awc,
            slope_deg=analiza.nachylenie_sr,
            aspect_dir=analiza.ekspozycja,
            distance_to_water_m=analiza.odl_od_wody_m,
            has_irrigation_infra=has_irrigation_infra,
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
        )

        # KROK 1: Ocena stanu wilgotności z uwzględnieniem specyfiki gatunku
        risk_score = self._step1_assess_moisture_status(data, report, crop_profile)

        # KROK 2: Rekomendacje retencyjne i gatunkowe zalecenia agrotechniczne
        self._step2_generate_retention_and_agrotech(data, report, risk_score, crop_profile)

        # KROK 3: Rekomendacje dotyczące nawadniania dopasowane do gatunku
        self._step3_generate_irrigation_advice(data, report, risk_score, crop_profile)

        # KROK 4: Transparentne raportowanie ograniczeń i braków danych.
        self