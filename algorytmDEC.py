from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
from datetime import date
import sqlite3

# Import klasy modelu z Twojego projektu (zakładam, że znajduje się w databases.py)
try:
    from databases import AnalizaDzialki
except ImportError:
    AnalizaDzialki = Any  # Fallback umożliwiający uruchomienie pliku samodzielnie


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
    soil_category: Optional[str] = None     # np. 'lekka', 'srednia', 'ciezka', 'bardzo_lekka'
    humus_percent: Optional[float] = None   # zawartość próchnicy [%]
    estimated_awc_mm: Optional[float] = None

    # Dane przestrzenne i hydrologiczne (GUGiK NMT, OSM Overpass)
    slope_deg: Optional[float] = None
    aspect_dir: Optional[str] = None        # np. 'S', 'SW', 'N', 'E'
    distance_to_water_m: Optional[float] = None
    has_irrigation_infra: bool = False


@dataclass
class DecisionReport:
    """Wynikowy raport dla rolnika wraz z uzasadnieniem i oceną niepewności."""
    parcel_id: str
    analysis_date: date
    crop_type: str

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


class WaterDecisionEngine:
    """Silnik algorytmów decyzyjnych zintegrowany z data_extractor.py."""

    CROP_PROFILES: Dict[str, Dict] = {
        "kukurydza": {"kc": 1.15, "critical_months": [6, 7, 8], "drought_sensitivity": "wysoka"},
        "ziemniak": {"kc": 1.10, "critical_months": [6, 7], "drought_sensitivity": "bardzo_wysoka"},
        "pszenica ozima": {"kc": 1.05, "critical_months": [4, 5, 6], "drought_sensitivity": "umiarkowana"},
        "pszenica jara": {"kc": 1.05, "critical_months": [5, 6], "drought_sensitivity": "wysoka"},
        "rzepak ozimy": {"kc": 1.10, "critical_months": [4, 5], "drought_sensitivity": "umiarkowana"},
        "burak cukrowy": {"kc": 1.15, "critical_months": [7, 8], "drought_sensitivity": "wysoka"},
        "default": {"kc": 1.00, "critical_months": [5, 6, 7], "drought_sensitivity": "umiarkowana"},
    }

    # Szacunkowa polowa pojemność wodna (AWC w mm dla warstwy 0-100 cm) wg kategorii gleby
    SOIL_AWC_MAP: Dict[str, float] = {
        "bardzo lekka": 85.0,
        "lekka": 115.0,
        "srednia": 165.0,
        "średnia": 165.0,
        "ciezka": 210.0,
        "ciężka": 210.0,
    }

    @classmethod
    def from_analiza_dzialki(
        cls, analiza: AnalizaDzialki, has_irrigation_infra: bool = False
    ) -> ParcelInputData:
        """Adapter mapujący obiekt AnalizaDzialki (z data_extractor.py) na ParcelInputData."""
        kat_gleby = (analiza.kategoria_gleby or "").lower().strip()
        base_awc = cls.SOIL_AWC_MAP.get(kat_gleby)

        # Korekta pojemności wodnej o zawartość próchnicy (1% próchnicy zwiększa retencję)
        if base_awc is not None and analiza.prochnica_proc is not None:
            bonus_prochnica = max(0.0, (analiza.prochnica_proc - 1.5) * 8.0)
            base_awc = round(base_awc + bonus_prochnica, 1)

        # Obsługa daty, jeśli z bazy SQLite wróciła jako tekst ISO (YYYY-MM-DD)
        d_analizy = analiza.data_analizy
        if isinstance(d_analizy, str):
            d_analizy = date.fromisoformat(d_analizy)

        return ParcelInputData(
            parcel_id=analiza.teryt,
            analysis_date=d_analizy,
            crop_type=(analiza.uprawa or "default").lower().strip(),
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
        """Główny punkt wejścia przyjmujący bezpośrednio wynik z przetworz_ankiete()."""
        input_data = self.from_analiza_dzialki(analiza, has_irrigation_infra)
        return self.evaluate_parcel(input_data)

    def evaluate_parcel(self, data: ParcelInputData) -> DecisionReport:
        report = DecisionReport(
            parcel_id=data.parcel_id,
            analysis_date=data.analysis_date,
            crop_type=data.crop_type,
            drought_risk_level="NIEOKREŚLONE",
            water_balance_60d_mm=None,
            historical_balance_diff_mm=None,
            historical_vulnerability="NIEOKREŚLONA",
        )

        # KROK 1: Ocena stanu wilgotności i porównanie z 10-leciem
        risk_score = self._step1_assess_moisture_status(data, report)

        # KROK 2: Rekomendacje retencyjne i agrotechniczne
        self._step2_generate_retention_and_agrotech(data, report, risk_score)

        # KROK 3: Rekomendacje dotyczące nawadniania
        self._step3_generate_irrigation_advice(data, report, risk_score)

        # KROK 4: Transparentne raportowanie ograniczeń i braków danych
        self._audit_data_limitations(data, report)

        return report

    def _step1_assess_moisture_status(self, data: ParcelInputData, report: DecisionReport) -> int:
        risk_score = 0
        crop_profile = self.CROP_PROFILES.get(data.crop_type, self.CROP_PROFILES["default"])

        # 1A. Bieżący Klimatyczny Bilans Wodny (okno 60-dniowe z data_extractor.py)
        if data.precip_60d_mm is not None and data.et0_60d_mm is not None:
            report.data_sources_used.append("Dane meteorologiczne bieżące (Open-Meteo)")
            crop_et = data.et0_60d_mm * crop_profile["kc"]
            kbw_current = round(data.precip_60d_mm - crop_et, 1)
            report.water_balance_60d_mm = kbw_current

            # Porównanie ze średnią 10-letnią (jeśli dostępna)
            if data.precip_10yr_avg_mm is not None and data.et0_10yr_avg_mm is not None:
                report.data_sources_used.append("Dane klimatyczne wieloletnie 10 lat (Open-Meteo / NASA POWER)")
                kbw_10yr = data.precip_10yr_avg_mm - (data.et0_10yr_avg_mm * crop_profile["kc"])
                diff_vs_10yr = round(kbw_current - kbw_10yr, 1)
                report.historical_balance_diff_mm = diff_vs_10yr

                if diff_vs_10yr < -50:
                    risk_score += 20
                    report.status_justifications.append(
                        f"Bieżący bilans wodny ({kbw_current} mm) jest o {abs(diff_vs_10yr)} mm gorszy od średniej z ostatnich 10 lat dla tego okresu."
                    )

            if kbw_current < -100:
                risk_score += 35
                report.status_justifications.append(
                    f"Głęboki deficyt wodny w okresie ostatnich 60 dni ({kbw_current} mm) przy zapotrzebowaniu uprawy ({data.crop_type})."
                )
            elif kbw_current < -45:
                risk_score += 20
                report.status_justifications.append(
                    f"Umiarkowany niedobór opadów względem parowania w ostatnich 60 dniach ({kbw_current} mm)."
                )
            else:
                report.status_justifications.append(
                    f"Bilans wodny z ostatnich 60 dni ({kbw_current} mm) nie wskazuje na skrajny deficyt opadów."
                )

        # 1B. Ocena satelitarna (NDVI i NDWI/NDMI z Sentinel-2 Earth Search)
        if data.ndvi_current is not None or data.ndwi_ndmi_current is not None:
            report.data_sources_used.append("Dane satelitarne (Sentinel-2 Earth Search)")

        if data.ndwi_ndmi_current is not None and data.ndwi_ndmi_current < -0.05:
            risk_score += 20
            report.status_justifications.append(
                f"Wskaźnik uwodnienia roślinności i gleby (NDWI/NDMI: {data.ndwi_ndmi_current:.2f}) wskazuje na niski zapas wilgoci."
            )

        if (
            data.ndvi_current is not None
            and data.ndvi_current < 0.45
            and data.analysis_date.month in crop_profile["critical_months"]
        ):
            risk_score += 15
            report.status_justifications.append(
                f"Obniżony wskaźnik wegetacji (NDVI: {data.ndvi_current:.2f}) w fazie intensywnego wzrostu uprawy ({data.crop_type})."
            )

        # 1C. Podatność glebowa (ISRIC SoilGrids: kategoria gleby + próchnica)
        if data.estimated_awc_mm is not None:
            report.data_sources_used.append("Dane glebowe (ISRIC SoilGrids)")
            if data.estimated_awc_mm < 125:
                risk_score += 20
                report.historical_vulnerability = f"WYSOKA (gleba {data.soil_category}, próchnica {data.humus_percent}%)"
                report.status_justifications.append(
                    f"Gleba kategorii '{data.soil_category}' (szacowana pojemność wodna {data.estimated_awc_mm} mm) szybko traci wilgoć."
                )
            elif data.estimated_awc_mm < 175:
                risk_score += 10
                report.historical_vulnerability = f"UMIARKOWANA (gleba {data.soil_category})"
            else:
                report.historical_vulnerability = f"NISKA (gleba {data.soil_category} o wysokiej retencji)"

        # Ekspozycja południowa zwiększa parowanie
        if data.aspect_dir in {"S", "SW", "SE", "południowa"} and risk_score >= 25:
            risk_score += 5
            report.status_justifications.append(
                f"Ekspozycja stoku ({data.aspect_dir}) zwiększa nasłonecznienie i parowanie wody z gleby."
            )

        # Klasyfikacja końcowa Etapu 1
        if risk_score >= 70:
            report.drought_risk_level = "KRYTYCZNE"
        elif risk_score >= 45:
            report.drought_risk_level = "WYSOKIE"
        elif risk_score >= 20:
            report.drought_risk_level = "UMIARKOWANE"
        else:
            report.drought_risk_level = "NISKIE"

        return risk_score

    def _step2_generate_retention_and_agrotech(
        self, data: ParcelInputData, report: DecisionReport, risk_score: int
    ) -> None:
        # Rekomendacje na bazie odległości od cieków (OSM Overpass)
        if data.distance_to_water_m is not None:
            report.data_sources_used.append("Dane hydrologiczne (OSM Overpass)")
            if data.distance_to_water_m <= 200 and risk_score >= 40:
                report.retention_recommendations.append(
                    f"Działka leży w odległości {data.distance_to_water_m:.0f} m od cieku/rowu wodnego. "
                    "Wskazane jest spowolnienie odpływu (zastawki piętrzące na rowach melioracyjnych) w celu podniesienia zwierciadła wód gruntowych."
                )

        # Rekomendacje na bazie NMT GUGiK (nachylenie terenu)
        if data.slope_deg is not None:
            report.data_sources_used.append("Numeryczny Model Terenu (GUGiK NMT)")
            if data.slope_deg > 3.0:
                report.retention_recommendations.append(
                    f"Nachylenie terenu wynosi {data.slope_deg:.1f}° – występuje ryzyko szybkiego spływu powierzchniowego wód opadowych. "
                    "Zalecana uprawa poprzeczna do stoku oraz zadarnione pasy buforowe."
                )

        if not report.retention_recommendations:
            report.retention_recommendations.append(
                "Zatrzymywanie wód roztopowych i nawalnych opadów w lokalnych mikrozagłębieniach terenu oraz utrzymanie drożności urządzeń melioracyjnych z funkcją piętrzenia."
            )

        # Rekomendacje agrotechniczne uwzględniające zawartość próchnicy
        if data.humus_percent is not None and data.humus_percent < 1.8:
            report.agrotech_recommendations.append(
                f"Niska zawartość próchnicy ({data.humus_percent}%) ogranicza magazynowanie wody. "
                "Zalecane przyorywanie słomy, stosowanie nawozów naturalnych oraz mieszanek międzyplonowych w celu odbudowy materii organicznej."
            )

        if risk_score >= 45 or (data.estimated_awc_mm is not None and data.estimated_awc_mm < 130):
            report.agrotech_recommendations.append(
                "Zastąpienie głębokiej orki uprawą bezorkową lub pasową (strip-till) oraz mulczowanie gleby resztkami pożniwnymi w celu ograniczenia parowania."
            )
        else:
            report.agrotech_recommendations.append(
                "Utrzymanie okrywy roślinnej (międzyplony ozime) po zbiorze plonu głównego dla ochrony wilgoci glebowej."
            )

    def _step3_generate_irrigation_advice(
        self, data: ParcelInputData, report: DecisionReport, risk_score: int
    ) -> None:
        if not data.has_irrigation_infra:
            report.irrigation_recommendation = (
                "Brak zadeklarowanej infrastruktury nawadniającej. Przy obecnym ryzyku suszy "
                f"({report.drought_risk_level}) kluczowe jest ograniczenie parowania glebowego zabiegami agrotechnicznymi."
            )
            return

        # Wykorzystujemy prognozę 14-dniową z data_extractor.py
        if risk_score >= 55 and data.forecast_precip_14d_mm < 15.0:
            dose_mm = 25 if (data.estimated_awc_mm and data.estimated_awc_mm < 125) else 35
            total_m3 = round(dose_mm * 10 * data.area_ha)
            report.irrigation_recommendation = (
                f"ZALECANE NAWADNIANIE: Wysokie ryzyko suszy oraz niskie prognozowane opady w ciągu 14 dni ({data.forecast_precip_14d_mm} mm). "
                f"Zalecana dawka: {dose_mm} mm (ok. {total_m3} m³ wody dla całej działki o pow. {data.area_ha} ha), aplikowana wieczorem lub nocą."
            )
        elif risk_score >= 40 and data.forecast_precip_14d_mm >= 20.0:
            report.irrigation_recommendation = (
                f"WSTRZYMAĆ NAWADNIANIE: Prognoza na najbliższe 14 dni przewiduje {data.forecast_precip_14d_mm} mm opadów, "
                "co pozwoli uzupełnić niedobór wilgoci bez uruchamiania deszczowni."
            )
        else:
            report.irrigation_recommendation = (
                "NAWADNIANIE NIE JEST WYMAGANE: Aktualne warunki wodne nie uzasadniają ponoszenia kosztów nawadniania."
            )

    def _audit_data_limitations(self, data: ParcelInputData, report: DecisionReport) -> None:
        if data.ndvi_current is None or data.ndwi_ndmi_current is None:
            report.limitations_and_uncertainty.append(
                "Brak bezchmurnych zobrazowań satelitarnych Sentinel-2 dla wybranej daty – ocena oparta głównie na danych meteorologicznych i glebowych."
            )
        if data.estimated_awc_mm is None:
            report.limitations_and_uncertainty.append(
                "Brak kompletnych danych glebowych (SoilGrids) – pojemność wodna gleby nie została uwzględniona w punktacji."
            )
        if data.distance_to_water_m is None:
            report.limitations_and_uncertainty.append(
                "Brak danych o lokalnych rowach melioracyjnych w bazie OpenStreetMap dla otoczenia działki."
            )
        report.limitations_and_uncertainty.append(
            "Dane klimatyczne i glebowe pochodzą z modeli przestrzennych o uśrednionej rozdzielczości siatki i mogą nie oddawać lokalnych zjawisk (np. opadów burzowych lub lokalnego drenażu)."
        )


# --- PRZYKŁAD INTEGRACJI Z TWOIM PLIKIEM data_extractor.py ---
if __name__ == "__main__":
    # Wariant 1: Bezpośrednie wywołanie po przetworzeniu ankiety z data_extractor.py
    from databases import Dane_Z_Ankiet
    from data_extractor import przetworz_ankiete

    ankieta = Dane_Z_Ankiet(id_dzialki="141201_1.0001.6509", plon="pszenica ozima")
    wynik_ekstrakcji = przetworz_ankiete(ankieta)

    engine = WaterDecisionEngine()
    raport = engine.evaluate_from_extractor(wynik_ekstrakcji, has_irrigation_infra=True)

    print(f"\n=== RAPORT DECYZYJNY DLA DZIAŁKI {raport.parcel_id} ===")
    print(f"Ryzyko suszy: {raport.drought_risk_level} | Bilans 60d: {raport.water_balance_60d_mm} mm")
    print(f"Różnica względem 10-lecia: {raport.historical_balance_diff_mm} mm")
    print(f"Podatność glebowa: {raport.historical_vulnerability}\n")

    print("Uzasadnienie:")
    for u in raport.status_justifications:
        print(f" - {u}")

    print("\nRekomendacje retencyjne i agrotechniczne:")
    for r in raport.retention_recommendations + raport.agrotech_recommendations:
        print(f" - {r}")

    print(f"\nNawadnianie:\n - {raport.irrigation_recommendation}")

    print("\nOgraniczenia i braki danych:")
    for o in raport.limitations_and_uncertainty:
        print(f" ! {o}")