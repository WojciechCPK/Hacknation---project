import requests
from databases import Dane_Z_Ankiet


class Dane_metereologiczne:

    def __init__(self, id_dzialki: Dane_z_Ankiet.id_dzialki):
        pass






class Dane_Z_Geoportal:
    def __init__(self, srid: str = "2180", timeout: int = 15):
        self.base_url = "https://gugik.gov.pl"
        self.srid = srid
        self.timeout = timeout

    def pobierz_dzialke_uldk(
        self,
        id_dzialki: str,
        wynik: str = "geom_wkt,voivodeship,county,commune,region,parcel",
        szukaj_po_nazwie: bool = False,
    ) -> list[dict]:
        """Pobiera dane działki z usługi ULDK i zwraca je jako listę słowników."""
        tryb = "GetParcelByIdOrNr" if szukaj_po_nazwie else "GetParcelById"
        params = {
            "request": tryb,
            "id": id_dzialki,
            "result": wynik,
            "srid": self.srid,
        }

        response = requests.get(self.base_url, params=params, timeout=self.timeout)
        response.raise_for_status()

        lines = response.text.strip().splitlines()
        if not lines or lines[0].strip() != "0":
            raise ValueError(f"Brak danych lub błąd ULDK: {response.text}")

        klucze = [pole.strip() for pole in wynik.split(",")]
        wyniki = []
        for wiersz in lines[1:]:
            wartosci = wiersz.split("|")
            wyniki.append(dict(zip(klucze, wartosci)))

        return wyniki


if __name__ == "__main__":
    geoportal = Dane_Z_Geoportal(srid="2180")

    # 1. Pobranie po pełnym ID działki (TERYT)
    dane = geoportal.pobierz_dzialke_uldk("220204_5.0013.37/3")
    for dzialka in dane:
        print(dzialka)

    # 2. Opcjonalnie: pobranie po nazwie miejscowości i numerze działki
    # dane_nazwa = geoportal.pobierz_dzialke_uldk("Warszawa 1/1", szukaj_po_nazwie=True)


