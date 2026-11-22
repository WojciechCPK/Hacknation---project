"""Testy kontraktu „brak danych = None” dla silnika rekomendacji (bez internetu).

Uruchomienie:  uv run python test_brak_danych.py   (albo: uv run pytest test_brak_danych.py)

Moduły pobierania danych zwracają None zamiast 0.0, gdy źródło nie odpowiedziało
albo danej nie ma (np. prognoza dla daty historycznej, gleba w zabudowie).
Te testy pilnują, żeby silnik i raport nigdy nie wywróciły się na takim None.
"""
from datetime import date

from algorytmDEC import ParcelInputData, WaterDecisionEngine
from databases import AnalizaDzialki


def _ocen(**pola):
    dane = ParcelInputData(parcel_id="143404_1.0052.208", analysis_date=date(2024, 7, 10),
                           crop_type="Agrest", **pola)
    return WaterDecisionEngine().evaluate_parcel(dane)


def test_wszystko_none_nie_wywraca_silnika():
    raport = _ocen()
    assert raport.drought_risk_level == "BRAK DANYCH DO OCENY"
    assert raport.irrigation_recommendation  # zawsze jest jakiś tekst zalecenia
    assert raport.ostrzezenia_i_braki        # braki są opisane w stopce


def test_tryb_historyczny_bez_prognozy_i_powierzchni():
    raport = _ocen(precip_60d_mm=40.0, et0_60d_mm=190.0, forecast_precip_14d_mm=None,
                   area_ha=None, has_irrigation_infra=True)
    assert raport.water_balance_60d_mm is not None
    assert "m³" not in raport.irrigation_recommendation  # bez powierzchni dawka tylko w mm


def test_adapter_z_pustej_analizy():
    analiza = AnalizaDzialki(teryt=None, uprawa="Bobik", data_analizy=date(2024, 7, 10))
    wejscie = WaterDecisionEngine.from_analiza_dzialki(analiza)
    assert wejscie.forecast_precip_14d_mm is None
    assert wejscie.estimated_awc_mm is None
    WaterDecisionEngine().evaluate_parcel(wejscie)


def test_zrodla_ze_slownika_sa_czytelne():
    analiza = AnalizaDzialki(teryt="1", uprawa="Bobik", data_analizy=date(2024, 7, 10),
                             zrodla_danych={"meteo_biezace": "Open-Meteo"})
    wejscie = WaterDecisionEngine.from_analiza_dzialki(analiza)
    assert "Pogoda – ostatnie 60 dni: Open-Meteo" in wejscie.extractor_sources


if __name__ == "__main__":
    for nazwa, funkcja in list(globals().items()):
        if nazwa.startswith("test_"):
            funkcja()
            print("OK", nazwa)
