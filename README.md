# Wodopój – źródło trafnych decyzji!

![Wodopój](grafika/wodopoj-logo.png)

**Wodopój** to asystent wody na działce. Prototyp na Hacknation 2026 (zadanie KOWR „Zatrzymaj wodę, chroń plony”).
Rolnik wskazuje działkę ewidencyjną (numer albo kliknięcie na mapie), uprawę i datę, a aplikacja
pobiera dane meteorologiczne, satelitarne, glebowe, hydrologiczne i terenowe, ocenia sytuację wodną
działki i podaje rekomendacje retencyjne, agrotechniczne i dotyczące nawadniania.

Zespół: _[uzupełnić nazwę zespołu i skład]_

---

## 1. Uruchomienie

Wymagania: Python 3.14 (wersja z `.python-version`), [uv](https://docs.astral.sh/uv/), dostęp do internetu.

```bash
cd hacknation            # folder z plikiem server.py
uv sync                  # instalacja zależności z uv.lock
uv run uvicorn server:app --reload
```

Aplikacja: http://localhost:8000

Wdrożenie na Render (Web Service, plan Free):

| Ustawienie | Wartość |
|---|---|
| Build Command | `uv sync --locked` |
| Start Command | `uv run uvicorn server:app --host 0.0.0.0 --port $PORT` |
| Zmienna środowiskowa (opcjonalna) | `SATELITA_KANALY_NARAZ=0` – kanały Sentinel-2 pobierane po kolei zamiast naraz (gdy na wolnym łączu tak jest szybciej) |
| Zmienna środowiskowa (zalecana) | `KONTAKT_APLIKACJI` = e-mail zespołu – trafia do nagłówka User-Agent zapytań do OpenStreetMap, Overpass i MET Norway, które proszą o kontakt i bez niego spowalniają albo blokują zapytania |

Testy silnika rekomendacji (bez internetu): `uv run python test_brak_danych.py`

Plik gleby dla Polski (raz, przed wdrożeniem; potem commit pliku `dane/gleba_polska.tif`):

```bash
uv run python przygotuj_glebe_polska.py        # 500 m, kilka MB; --krok 1 = pełne 250 m
```

Bez tego pliku gleba pobiera się na żywo z SoilGrids. Ich REST API jest w wersji beta i bywa niedostępne, wtedy aplikacja czyta te same dane wprost z plików ISRIC.

## 2. Funkcjonalności

1. **Wskazanie działki**: numer ewidencyjny (z podpowiedzią formatu i walidacją kodu TERYT) albo kliknięcie na mapie / wyszukanie adresu (`indexadv.html`).
2. **Wybór uprawy** z listy gatunków Krajowego Rejestru COBORU i **daty analizy** (od dziś do 10 lat wstecz).
3. **Raport** (`wykresy.html`) w kolejności wymaganej przez zadanie:
   - ocena sytuacji wodnej: bilans wodny 60 dni (opad − ETc) na tle normy 10-letniej, wykres, NDVI/NDMI, podatność gleby, uzasadnienia;
   - rekomendacje retencyjne (cieki i rowy, spadki terenu) i agrotechniczne (zależne od grupy upraw i próchnicy);
   - rekomendacja nawadniania (opcjonalna, po zaznaczeniu „Mam instalację nawadniającą”);
   - źródła danych, ograniczenia i braki danych, tabela danych wejściowych.
4. **Wydruk / zapis do PDF** z przeglądarki oraz zapis każdej analizy w `analizy.db` (SQLite).
5. Lista działek trzymana tylko w bieżącej sesji przeglądarki (`sessionStorage`), bez danych osobowych.

## 3. Architektura

```
przeglądarka                                  serwer (FastAPI, server.py)
─────────────                                 ───────────────────────────
index.html  ─┐                                GET /api/analiza/strumien  (postęp na żywo + raport)
indexadv.html├─ „Analizuj” ─> wykresy.html ─>   ├─ data_extractor.przetworz_ankiete()
             │                                  │    ├─ Dane_Dzialki          (ULDK → WFS EGiB → cache)
             └─ mapa ─> GET /api/uldk/punkt     │    ├─ Dane_Meteorologiczne  (Open-Meteo → NASA POWER, MET Norway)
                                                │    └─ gis_extractors        (NMT, Sentinel-2, SoilGrids, OSM)  ← równolegle
                                                ├─ algorytmDEC.WaterDecisionEngine  (reguły → raport)
                                                └─ JSON → wykresy.html
```

- `server.py`: endpointy, walidacja, limit zapytań do analizy (`limiters.py`, 5 / 10 s na IP), mapowanie błędów (404 – działka nie istnieje, 502 – źródło nie odpowiada).
  - `GET /api/analiza/strumien`: analiza z postępem na żywo (Server-Sent Events), używana przez `wykresy.html`;
  - `GET /api/analiza`: ta sama analiza jednym JSON-em;
  - `GET /api/przelicz`: przełącznik nawadniania, przelicza tylko silnik na danych z pamięci serwera;
  - `GET /api/przygotuj`: po wybraniu działki serwer pobiera w tle glebę, rzeźbę i hydrologię (a przy znanej dacie także pogodę i satelitę) do cache;
  - `GET /api/uldk/punkt`: numer działki dla punktu z mapy.
- `data_extractor.py`, `gis_extractors.py`: pobieranie danych; każde źródło ma zapas i cache w plikach `*_cache.json`.
- `algorytmDEC.py`: silnik decyzyjny oparty na regułach (bez modeli AI), z profilami 11 grup upraw (Kc, miesiące krytyczne, wrażliwość na suszę, dawki).
- `databases.py`: modele danych (`AnalizaDzialki`), walidacja daty, zapis do SQLite.

### Kontrakt danych: brak danych = `None`

Gdy źródło nie odpowiedziało albo danej nie ma (np. `prognoza_opadow_7_14d` dla daty historycznej,
`kategoria_gleby` w zabudowie), moduły pobierania zwracają **`None`, nigdy `0.0`**.

Zasady dla każdego, kto rozwija rekomendacje albo raport:
- przed porównaniem lub działaniem zawsze `if x is not None`;
- listy `ostrzezenia_i_braki` i `zrodla_danych` trafiają w całości do stopki raportu;
- przy braku wszystkich kluczowych danych silnik zwraca „BRAK DANYCH DO OCENY” zamiast zgadywać.

Pilnuje tego `test_brak_danych.py`.

## 4. Źródła danych i zakres

| Kategoria | Źródło | Zakres w aplikacji |
|---|---|---|
| Działka (granice, powierzchnia) | **ULDK GUGiK** (`uldk.gugik.gov.pl`); zapasowo **zbiorcza usługa WFS EGiB** (geoportal.gov.pl) | geometria EPSG:2180, środek działki, numer działki po kliknięciu |
| Meteorologia | **Open-Meteo** (Archive / Forecast API) | opady i ET₀: 60 dni przed datą, ta sama pora roku w 10 poprzednich latach, prognoza 14 dni |
| Meteorologia – zapas | **NASA POWER** (Agroclimatology), **MET Norway / Yr.no** (Locationforecast) | gdy Open-Meteo zwraca limit 429 |
| Satelita | **Sentinel-2 L2A** przez **Earth Search** (Element 84, AWS) | NDVI, NDMI z najbliższej bezchmurnej sceny przed datą |
| Gleba | **ISRIC SoilGrids v2.0**: lokalny plik dla Polski `dane/gleba_polska.tif` → REST API (`rest.isric.org`) → pliki SoilGrids czytane wprost z `files.isric.org` | uziarnienie i węgiel organiczny 0–30 cm → kategoria gleby, próchnica, szacowana pojemność wodna |
| Ukształtowanie terenu | **NMT GUGiK** (`services.gugik.gov.pl/nmt`); zapasowo **OpenTopoData EU-DEM 25 m**, **Open-Meteo Elevation** | nachylenie i ekspozycja (siatka 3×3 punkty) |
| Hydrologia | **OpenStreetMap** (OSM API, a zapasowo Overpass API: overpass-api.de, private.coffee, kumi.systems) | odległość od granicy działki do najbliższego cieku, rowu lub zbiornika (do 1,5–2 km) |
| Mapa i adresy | podkłady **Esri World Street Map / World Imagery**, **OpenStreetMap**; geokodowanie **Photon (komoot)**, **BigDataCloud** | tylko interfejs (`indexadv.html`) |
| Uprawy | lista gatunków z **Krajowego Rejestru COBORU** wbudowana w `index.html` / `indexadv.html` | podpowiedzi i walidacja nazwy uprawy |

## 5. Dane pobierane na bieżąco i przygotowane wcześniej

- **Na bieżąco, przy każdej analizie**: wszystkie dane z tabeli powyżej. Wynik i rekomendacje są liczone przez aplikację z tych danych, a nie wyświetlane z gotowych tekstów.
- **Cache**: odpowiedzi źródeł są zapisywane lokalnie (`dzialki_cache.json`, `meteo_cache.json`, `rzezba_cache.json`, `satelita_cache.json`, `gleba_cache.json`, `hydro_cache.json`) i używane ponownie dla tej samej działki i daty. Pliki powstają przy pierwszej analizie (na Renderze znikają przy każdym wdrożeniu).
- **Dzienne dane pogodowe** (opady, ET₀) są zapisywane per komórka siatki 0,1° (ok. 11 km) w folderze `meteo_dni/`. Sąsiednie działki i kolejne daty korzystają z tych samych dni, więc 10 lat danych pobiera się raz na komórkę, a nie przy każdej analizie. Najświeższe 7 dni nie są zapisywane, bo archiwa uzupełniają je z opóźnieniem.
- **Przygotowane wcześniej (statyczne)**:
  - `dane/gleba_polska.tif`: wycinek SoilGrids v2.0 dla Polski (ił, piasek, węgiel organiczny, średnia 0–30 cm), tworzony skryptem `przygotuj_glebe_polska.py` z plików ISRIC, _[uzupełnić datę utworzenia]_;
  - lista gatunków COBORU w plikach HTML, _[uzupełnić datę pobrania]_;
  - profile 11 grup upraw w `algorytmDEC.py` (współczynniki Kc, miesiące krytyczne, dawki, zalecenia), opracowane przez zespół na podstawie literatury agronomicznej, _[uzupełnić źródła i datę]_;
  - tabela pojemności wodnej dla kategorii gleby (`SOIL_AWC_MAP`), wartości orientacyjne.

## 6. Biblioteki, komponenty, usługi i narzędzia AI

| Element | Rola | Licencja |
|---|---|---|
| FastAPI | serwer HTTP / API | MIT |
| Uvicorn | serwer ASGI | BSD-3-Clause |
| Requests | zapytania HTTP | Apache-2.0 |
| Shapely | geometria działek | BSD-3-Clause |
| pyproj | układy współrzędnych (EPSG:2180 ↔ 4326) | MIT |
| rasterio | odczyt pikseli Sentinel-2 (COG) | BSD-3-Clause |
| Atkinson Hyperlegible (pliki w `czcionki/`, z pakietu @fontsource 5.3.0) | krój pisma interfejsu, serwowany lokalnie | SIL Open Font License 1.1 (`czcionki/OFL.txt`) |

**Sztuczna inteligencja:** aplikacja nie używa modeli AI. Ocena i rekomendacje pochodzą z jawnych reguł
w `algorytmDEC.py`. Przy pisaniu kodu, przeglądach i dokumentacji zespół korzystał z asystentów AI
(m.in. Claude, Anthropic), _[uzupełnić pozostałe narzędzia i zakres]_.

## 7. Licencje i warunki korzystania z danych

| Źródło | Licencja / warunki | Uwagi |
|---|---|---|
| ULDK, NMT, WFS EGiB (GUGiK) | usługi powszechnie dostępne i nieodpłatne, także do zastosowań komercyjnych i naukowych | przy dużej liczbie zapytań z jednego IP usługi zwracają zaślepkę zamiast danych |
| Open-Meteo | dane **CC BY 4.0**; darmowe API **tylko do użytku niekomercyjnego** | limit: 10 000 zapytań / dzień, 5 000 / h, 600 / min |
| NASA POWER | brak ograniczeń użycia, prośba o cytowanie projektu NASA POWER | |
| MET Norway / Yr.no | **CC BY 4.0** i **NLOD 2.0**, wymagane uznanie autorstwa „MET Norway” | zapytania muszą mieć identyfikujący nagłówek User-Agent |
| Sentinel-2 (Copernicus) przez Earth Search | dostęp do danych Sentinel jest bezpłatny, pełny i otwarty (warunki Copernicus) | |
| ISRIC SoilGrids v2.0 | **CC BY 4.0** | REST API w wersji beta, fair use: 5 zapytań / minutę, możliwe przerwy; wycinek `dane/gleba_polska.tif` udostępniany na tej samej licencji, z atrybucją „ISRIC – World Soil Information, SoilGrids” |
| OpenTopoData (EU-DEM 25 m) | publiczne API: maks. 1 zapytanie / s, 1000 / dzień | dane EU-DEM: Copernicus, _[uzupełnić warunki]_ |
| OpenStreetMap (dane, Overpass, kafelki) | dane **ODbL**, wymagana atrybucja „© OpenStreetMap” | kafelki `tile.openstreetmap.org` według Tile Usage Policy, bez intensywnego użycia |
| Esri World Street Map / World Imagery | warunki Esri (Master Agreement / Terms of Use), wymagana atrybucja „© Esri” | _[do sprawdzenia przed wdrożeniem produkcyjnym]_ |
| Photon (komoot) | publiczny serwer demo, „rozsądna liczba zapytań”; dane OSM (ODbL) | |
| BigDataCloud (reverse geocode client) | darmowe, fair use: tylko dla bieżącej lokalizacji urządzenia, wołane z przeglądarki | nasze użycie (punkt kliknięty na mapie) może wykraczać poza fair use |

## 8. Znane ograniczenia

- Dane meteo i glebowe pochodzą z modeli siatkowych (ok. 10 km dla meteo, 250 m dla SoilGrids), nie z pomiarów na działce. Pogoda jest pobierana dla środka komórki siatki 0,1°, w której leży działka.
- Ostatnie 60 dni i norma 10-letnia zawsze pochodzą z jednego źródła. Gdy Open-Meteo jest niedostępne (np. limit zapytań), oba okresy liczone są z NASA POWER (ET₀ wzorem Hargreavesa-Samaniego, siatka ok. 50 km), a raport informuje o tym w ograniczeniach.
- Pojemność wodna gleby jest szacowana z kategorii gleby i próchnicy (wartość orientacyjna).
- Dla dat historycznych nie ma prognozy opadów, więc rekomendacja nawadniania opiera się tylko na bilansie wstecznym.
- Zachmurzenie może uniemożliwić wyliczenie NDVI/NDMI dla danej daty.
- Usługi GUGiK potrafią czasowo blokować IP po wielu zapytaniach. Cache ogranicza liczbę zapytań, a na pokaz na żywo najlepiej użyć innej sieci (hotspot) albo serwera zewnętrznego.
- Darmowy Render: serwer usypia po bezczynności (pierwsze wejście trwa dłużej), a pliki cache i `analizy.db` znikają przy wdrożeniu.
- Darmowe API mają limity (Open-Meteo, OpenTopoData, SoilGrids), co ogranicza skalę bez płatnych planów albo własnego hostingu danych.

## 9. Weryfikacja wyników

- Każdy raport zawiera tabelę **danych wejściowych** (opady, ET₀, NDVI, NDMI, gleba, nachylenie, odległość od wody, lata z niedoborem) oraz listę **źródeł** i **braków danych**, więc wynik da się odtworzyć i porównać z danymi referencyjnymi.
- Bilans wodny i porównanie z normą 10-letnią można sprawdzić ręcznie w Open-Meteo Historical Weather dla tych samych współrzędnych i dat.
- Granice i powierzchnię działki można porównać z geoportal.gov.pl (wyszukiwanie po identyfikatorze).
- `test_brak_danych.py` sprawdza, że silnik działa przy brakujących danych i nie podaje pozornie precyzyjnych wyników.

## 10. Prezentacja na żywo (etap 2)

Nowy numer działki podany przez jury nie będzie w cache, a wspólne Wi-Fi hackathonu może dostać od ULDK
zaślepkę anty-botową. Na czas pokazu:
1. przełącz laptop na **hotspot z telefonu** albo pokazuj wersję z **Rendera** (inne IP);
2. przed pokazem przelicz raz kilka przykładowych działek, żeby trafiły do cache;
3. w razie błędu 502 strona pokaże powód. Odczekaj chwilę albo zmień sieć.
