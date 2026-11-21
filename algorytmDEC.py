from dataclasses import dataclass, field
from typing import Optional, List, Dict
from datetime import date


@dataclass
class ParcelInputData:
    """Struktura danych wejściowych pobranych z API (IMGW/Open-Meteo, Sentinel-2, SoilGrids, NMT/Hydroportal)."""
    parcel_id: str
    analysis_date: date
    crop_type: str  # np. 'kukurydza', 'pszenica_ozima', 'ziemniak', 'uzytki_zielone'
    
    # Dane satelitarne (np. Sentinel-2) - None oznacza np. zachmurzenie
    ndvi_current: Optional[float] = None       # Znormalizowany wskaźnik wegetacji (-1 do 1)
    ndwi_current: Optional[float] = None       # Znormalizowany wskaźnik zawartości wody (-1 do 1)
    ndvi_10yr_mean: Optional[float] = None     # Średnia wieloletnia dla danego okresu (10 lat)
    
    # Dane meteorologiczne (IMGW / Open-Meteo)
    precip_30d_mm: Optional[float] = None      # Suma opadów z ostatnich 30 dni [mm]
    et0_30d_mm: Optional[float] = None         # Ewapotranspiracja potencjalna z 30 dni [mm]
    precip_10yr_avg_mm: Optional[float] = None # Średnia 10-letnia opadów dla tego okresu [mm]
    forecast_precip_7d_mm: float = 0.0         # Prognoza opadów na najbliższe 7 dni [mm]
    
    # Dane glebowe i przestrzenne (IUNG, SoilGrids, GUGiK NMT, ISOK)
    soil_awc_mm: Optional[float] = None        # Polowa pojemność wodna użyteczna gleby [mm]
    slope_deg: Optional[float] = None          # Średnie nachylenie terenu [stopnie]
    distance_to_ditch_m: Optional[float] = None # Odległość od rowu melioracyjnego/cieku [m]
    has_irrigation_infra: bool = False         # Czy rolnik zadeklarował dostęp do infrastruktury nawadniającej


@dataclass
class DecisionReport:
    """Wynikowy raport dla rolnika wraz z uzasadnieniem i oceną niepewności."""
    parcel_id: str
    analysis_date: date
    crop_type: str
    
    # Etap 1: Ocena stanu
    drought_risk_level: str          # 'NISKIE', 'UMIARKOWANE', 'WYSOKIE', 'KRYTYCZNE'
    water_balance_30d_mm: Optional[float]
    historical_vulnerability: str
    status_justifications: List[str] = field(default_factory=list)
    
    # Etap 2: Rekomendacje retencyjne i agrotechniczne
    retention_recommendations: List[str] = field(default_factory=list)
    agrotech_recommendations: List[str] = field(default_factory=list)
    
    # Etap 3: Rekomendacje nawadniania
    irrigation_recommendation: str = ""
    
    # Metadane i ograniczenia (Wymóg 3.3.5)
    data_sources_used: List[str] = field(default_factory=list)
    limitations_and_uncertainty: List[str] = field(default_factory=list)


class WaterDecisionEngine:
    """Silnik algorytmów decyzyjnych wspierający gospodarowanie wodą na działce."""

    # Współczynniki uprawowe (Kc) i wrażliwość na suszę w okresie wegetacyjnym
    CROP_PROFILES: Dict[str, Dict] = {
        "kukurydza": {"kc": 1.15, "critical_months": [6, 7, 8], "drought_sensitivity": "wysoka"},
        "ziemniak": {"kc": 1.10, "critical_months": [6, 7], "drought_sensitivity": "bardzo_wysoka"},
        "pszenica_ozima": {"kc": 1.05, "critical_months": [4, 5, 6], "drought_sensitivity": "umiarkowana"},
        "burak_cukrowy": {"kc": 1.15, "critical_months": [7, 8], "drought_sensitivity": "wysoka"},
        "default": {"kc": 1.00, "critical_months": [5, 6, 7], "drought_sensitivity": "umiarkowana"},
    }

    def evaluate_parcel(self, data: ParcelInputData) -> DecisionReport:
        report = DecisionReport(
            parcel_id=data.parcel_id,
            analysis_date=data.analysis_date,
            crop_type=data.crop_type,
            drought_risk_level="NIEOKREŚLONE",
            water_balance_30d_mm=None,
            historical_vulnerability="NIEOKREŚLONA"
        )

        # KROK 1: Ocena stanu wilgotności i podatności historycznej
        risk_score = self._step1_assess_moisture_status(data, report)

        # KROK 2: Opracowanie rekomendacji retencyjnych i agrotechnicznych
        # Wykonywane wyłącznie w oparciu o wyniki z Kroku 1
        self._step2_generate_retention_and_agrotech(data, report, risk_score)

        # KROK 3: Opracowanie rekomendacji dotyczących zabiegów nawadniania
        self._step3_generate_irrigation_advice(data, report, risk_score)

        # KROK 4: Transparentne raportowanie ograniczeń i braków danych
        self._audit_data_limitations(data, report)

        return report

    def _step1_assess_moisture_status(self, data: ParcelInputData, report: DecisionReport) -> int:
        """Etap 1: Wyznacza indeks ryzyka suszy (0-100 pkt) oraz uzasadnienie na podstawie danych."""
        risk_score = 0
        crop_profile = self.CROP_PROFILES.get(data.crop_type, self.CROP_PROFILES["default"])

        # 1A. Klimatyczny Bilans Wodny (KBW = Opad - ETc)
        if data.precip_30d_mm is not None and data.et0_30d_mm is not None:
            report.data_sources_used.append("Dane meteorologiczne (IMGW-PIB / Open-Meteo)")
            crop_et = data.et0_30d_mm * crop_profile["kc"]
            kbw = round(data.precip_30d_mm - crop_et, 1)
            report.water_balance_30d_mm = kbw

            if kbw < -60:
                risk_score += 40
                report.status_justifications.append(
                    f"Silny ujemny bilans wodny z ostatnich 30 dni ({kbw} mm) przy wysokim zapotrzebowaniu uprawy ({data.crop_type})."
                )
            elif kbw < -25:
                risk_score += 25
                report.status_justifications.append(
                    f"Umiarkowany niedobór wody w bilansie 30-dniowym ({kbw} mm)."
                )
            else:
                report.status_justifications.append(
                    f"Bilans opadów i parowania w ostatnich 30 dniach jest stabilny ({kbw} mm)."
                )

        # 1B. Ocena satelitarna kondycji roślinności i uwodnienia (NDVI / NDWI)
        if data.ndvi_current is not None and data.ndvi_10yr_mean is not None:
            report.data_sources_used.append("Dane satelitarne Sentinel-2 (wieloletnie 10 lat)")
            ndvi_anomaly = data.ndvi_current - data.ndvi_10yr_mean
            if ndvi_anomaly < -0.12:
                risk_score += 25
                report.status_justifications.append(
                    f"Wskaźnik wegetacji (NDVI: {data.ndvi_current:.2f}) jest wyraźnie niższy od średniej z 10 lat ({data.ndvi_10yr_mean:.2f}), co wskazuje na stres wodny roślin."
                )
        if data.ndwi_current is not None and data.ndwi_current < 0.0:
            risk_score += 15
            report.status_justifications.append(
                f"Niski wskaźnik uwodnienia łanu (NDWI: {data.ndwi_current:.2f}) potwierdza spadek zawartości wody w roślinach."
            )

        # 1C. Podatność glebowa i wieloletnia (10 lat)
        if data.soil_awc_mm is not None:
            report.data_sources_used.append("Dane glebowe (IUNG-PIB / SoilGrids)")
            if data.soil_awc_mm < 110:
                risk_score += 20
                report.historical_vulnerability = "WYSOKA (gleby lekkie, niska pojemność wodna)"
                report.status_justifications.append(
                    f"Gleba na działce ma niską zdolność zatrzymywania wody (AWC: {data.soil_awc_mm} mm), co zwiększa historyczną podatność na suszę."
                )
            elif data.soil_awc_mm < 160:
                risk_score += 10
                report.historical_vulnerability = "UMIARKOWANA"
            else:
                report.historical_vulnerability = "NISKA (gleby o dobrej retencji)"

        # Uwzględnienie krytycznej fazy rozwojowej uprawy
        if data.analysis_date.month in crop_profile["critical_months"] and risk_score >= 30:
            risk_score += 10
            report.status_justifications.append(
                f"Analiza przypada na okres krytycznego zapotrzebowania na wodę dla uprawy: {data.crop_type}."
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
        """Etap 2: Dobór działań retencyjnych i agrotechnicznych na bazie oceny z Etapu 1 oraz NMT/hydrologii."""
        
        # Rekomendacje hydrologiczno-krajobrazowe (na bazie NMT i odległości od cieków)
        if data.distance_to_ditch_m is not None and data.distance_to_ditch_m <= 150:
            report.data_sources_used.append("Dane hydrologiczne i NMT (ISOK / GUGiK)")
            if risk_score >= 45:
                report.retention_recommendations.append(
                    f"Działka znajduje się blisko cieku/rowu melioracyjnego ({data.distance_to_ditch_m} m). "
                    "Zaleca się spowolnienie odpływu wód (np. zastawki piętrzące na rowach), aby podnieść poziom wód gruntowych."
                )

        if data.slope_deg is not None and data.slope_deg > 3.0:
            report.data_sources_used.append("Numeryczny Model Terenu (GUGiK NMT)")
            report.retention_recommendations.append(
                f"Wykryto nachylenie terenu ({data.slope_deg:.1f}°), które sprzyja spływowi powierzchniowemu. "
                "Zaleca się uprawę poprzeczną do stoku oraz tworzenie pasów buforowych lub mikroretencji."
            )

        if not report.retention_recommendations:
            report.retention_recommendations.append(
                "Utrzymanie drożności i okresowe piętrzenie wód opadowych w lokalnych obniżeniach terenu."
            )

        # Rekomendacje agrotechniczne (ograniczanie parowania i budowa próchnicy)
        if risk_score >= 45 or (data.soil_awc_mm is not None and data.soil_awc_mm < 130):
            report.agrotech_recommendations.append(
                "Ograniczenie głębokiej orki na rzecz uprawy bezorkowej lub pasowej (strip-till) w celu zmniejszenia parowania wody z gleby."
            )
            report.agrotech_recommendations.append(
                "Pozostawianie rozdrobnionych resztek pożniwnych (mulczowanie) oraz obowiązkowy wysiew międzyplonów (np. facelia, gorczyca) dla poprawy struktury i retencji glebowej."
            )
        else:
            report.agrotech_recommendations.append(
                "Stosowanie standardowego płodozmianu z udziałem roślin strukturotwórczych utrzymujących obecną pojemność wodną gleby."
            )

    def _step3_generate_irrigation_advice(
        self, data: ParcelInputData, report: DecisionReport, risk_score: int
    ) -> None:
        """Etap 3: Opcjonalne wskazówki dotyczące nawadniania."""
        if not data.has_irrigation_infra:
            report.irrigation_recommendation = (
                "Brak zadeklarowanej infrastruktury nawadniającej na działce. "
                "W przypadku rozważania inwestycji w deszczownię lub linie kroplujące, priorytetem jest zabezpieczenie upraw o wysokiej wrażliwości w miesiącach maj–lipiec."
            )
            return

        if risk_score >= 60 and data.forecast_precip_7d_mm < 10.0:
            dose_mm = 25 if (data.soil_awc_mm and data.soil_awc_mm < 120) else 35
            report.irrigation_recommendation = (
                f"ZALECANE NAWADNIANIE: Wysoki deficyt wody i brak istotnych opadów w prognozie 7-dniowej ({data.forecast_precip_7d_mm} mm). "
                f"Rekomendowana dawka jednorazowa: ok. {dose_mm} mm (najlepiej w godzinach wieczornych/nocnych, aby ograniczyć straty na parowanie)."
            )
        elif risk_score >= 40 and data.forecast_precip_7d_mm >= 15.0:
            report.irrigation_recommendation = (
                f"WSTRZYMAĆ NAWADNIANIE: Występuje niedobór wody, ale prognozowane opady w ciągu 7 dni ({data.forecast_precip_7d_mm} mm) "
                "powinny częściowo uzupełnić wilgotność. Ponowna ocena po przejściu opadów."
            )
        else:
            report.irrigation_recommendation = (
                "NAWADNIANIE NIE JEST WYMAGANE: Aktualny zapas wody w glebie oraz stan roślin nie uzasadniają uruchamiania nawadniania."
            )

    def _audit_data_limitations(self, data: ParcelInputData, report: DecisionReport) -> None:
        """Wymóg 3.3.5: Komunikowanie braków danych i ograniczeń modelu bez pozornej precyzji."""
        if data.ndvi_current is None or data.ndwi_current is None:
            report.limitations_and_uncertainty.append(
                "Brak aktualnych zobrazowań satelitarnych (prawdopodobne zachmurzenie nad działką) – ocena oparta głównie na danych meteorologicznych i glebowych."
            )
        if data.soil_awc_mm is None:
            report.limitations_and_uncertainty.append(
                "Brak szczegółowych danych o pojemności wodnej gleby – przyjęto uśrednione założenia regionalne."
            )
        report.limitations_and_uncertainty.append(
            "Rozdzielczość przestrzenna danych meteorologicznych (siatka/stacje IMGW) może nie uwzględniać lokalnych, przelotnych opadów burzowych."
        )
        report.limitations_and_uncertainty.append(
            "Analiza nie uwzględnia indywidualnego poziomu nawożenia azotowego ani lokalnego poziomu zwierciadła wód gruntowych (brak piezometrów na działce)."
        )


# --- PRZYKŁAD UŻYCIA (SYMULACJA WYWOŁANIA Z BACKENDU API) ---
if __name__ == "__main__":
    sample_parcel = ParcelInputData(
        parcel_id="040301_2.0012.145/2",
        analysis_date=date(2026, 6, 18),
        crop_type="kukurydza",
        ndvi_current=0.52,
        ndwi_current=-0.08,
        ndvi_10yr_mean=0.68,
        precip_30d_mm=22.0,
        et0_30d_mm=95.0,
        precip_10yr_avg_mm=65.0,
        forecast_precip_7d_mm=3.0,
        soil_awc_mm=95.0,
        slope_deg=4.2,
        distance_to_ditch_m=80.0,
        has_irrigation_infra=True
    )

    engine = WaterDecisionEngine()
    result = engine.evaluate_parcel(sample_parcel)

    print(f"=== RAPORT DLA DZIAŁKI: {result.parcel_id} ({result.analysis_date}) ===")
    print(f"Uprawa: {result.crop_type} | Ryzyko suszy: {result.drought_risk_level}")
    print(f"Bilans wodny (30 dni): {result.water_balance_30d_mm} mm | Podatność historyczna: {result.historical_vulnerability}\n")
    
    print("1. Uzasadnienie oceny stanu wody:")
    for item in result.status_justifications:
        print(f" - {item}")
        
    print("\n2. Rekomendacje retencyjne i agrotechniczne:")
    for item in result.retention_recommendations + result.agrotech_recommendations:
        print(f" - {item}")
        
    print(f"\n3. Nawadnianie:\n - {result.irrigation_recommendation}")
    
    print("\n4. Ograniczenia i niepewność analizy:")
    for item in result.limitations_and_uncertainty:
        print(f" ! {item}")