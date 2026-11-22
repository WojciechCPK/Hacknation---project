# Wodopój – źródło trafnych decyzji!

![Wodopój](grafika/wodopoj-logo.png)

**Wodopój** to asystent gospodarowania wodą na działce rolnej. Powstał na Hacknation 2026 w odpowiedzi na zadanie KOWR „Zatrzymaj wodę, chroń plony”.

**Zespół:** _[SAŁATKI]_
Bartosz Filipkowski, Szymon Grada, Jakub Sałata, Wojciech Przybyłowski, Jan Ropel, Mateusz Malmon

**Działająca wersja:** https://projekt-4d2l.onrender.com
(darmowy serwer Render usypia po 15 minutach bez ruchu, więc pierwsze wejście może potrwać ok. minuty)

---

## Spis treści

1. [Opis rozwiązania](#1-opis-rozwiązania)
2. [Uruchomienie](#2-uruchomienie)
3. [Funkcjonalności](#3-funkcjonalności)
4. [Architektura](#4-architektura)
5. [Źródła i zakres danych](#5-źródła-i-zakres-danych)
6. [Dane pobierane na bieżąco i przygotowane wcześniej](#6-dane-pobierane-na-bieżąco-i-przygotowane-wcześniej)
7. [Biblioteki, usługi i narzędzia AI](#7-biblioteki-usługi-i-narzędzia-ai)
8. [Licencje i warunki korzystania](#8-licencje-i-warunki-korzystania)
9. [Metoda i podstawy naukowe](#9-metoda-i-podstawy-naukowe)
10. [Znane ograniczenia](#10-znane-ograniczenia)
11. [Weryfikacja wyników](#11-weryfikacja-wyników)
12. [Skalowalność i koszty](#12-skalowalność-i-koszty)
13. [Bezpieczeństwo i prywatność](#13-bezpieczeństwo-i-prywatność)
14. [Aplikacja mobilna](#14-aplikacja-mobilna)
15. [Prezentacja na żywo](#15-prezentacja-na-żywo)
16. [Zgodność z wymaganiami zadania](#16-zgodność-z-wymaganiami-zadania)

---

## 1. Opis rozwiązania

**Problem.** Susza rolnicza w Polsce pojawia się coraz częściej, a rolnik rzadko ma pod ręką dane, które pokazują, ile wody brakuje na konkretnej działce i co z tym zrobić. Takie dane istnieją: pogoda, zdjęcia satelitarne, mapy gleb, rzeźba terenu i sieć rowów. Są jednak rozproszone w wielu serwisach i wymagają znajomości GIS.

**Rozwiązanie.** Rolnik podaje numer działki ewidencyjnej albo klika na mapie, wybiera uprawę i datę. Wodopój w ciągu kilkunastu sekund pobiera dane z publicznych źródeł, ocenia sytuację wodną działki na tle ostatnich 10 lat i przygotowuje raport z rekomendacjami. Każde zalecenie ma uzasadnienie liczbowe.

**Jak wykorzystujemy dane.**
- Pogoda (opady i ewapotranspiracja) z 60 dni przed datą analizy jest porównywana z tym samym okresem w 10 poprzednich latach.
- Zdjęcia Sentinel-2 dają wskaźniki zieleni (NDVI) i uwodnienia roślin (NDMI).
- Gleba (SoilGrids) wyznacza kategorię gleby i jej zdolność zatrzymywania wody.
- Rzeźba terenu (NMT GUGiK) pokazuje spadki i ekspozycję.
- Sieć cieków i rowów (OpenStreetMap) pokazuje, gdzie można zatrzymać wodę.

Silnik reguł łączy te dane z profilem uprawy (współczynnik Kc, miesiące krytyczne, wrażliwość na suszę).

**Korzyści dla rolnika.**
- Jedna strona i trzy pola zamiast kilku serwisów GIS.
- Wiadomo, czy jest problem, skąd się bierze i jak wypada na tle lat poprzednich.
- Konkretne działania: zatrzymanie wody w rowach, ograniczenie odpływu, zabiegi zwiększające retencję glebową oraz termin i dawka nawadniania.
- Uczciwy raport: brak danych jest opisany wprost, bez pozornej precyzji.
- Raport można wydrukować lub zapisać do PDF.

---

## 2. Uruchomienie

### Wersja online (bez instalacji)

Otwórz https://projekt-4d2l.onrender.com w dowolnej przeglądarce (Chrome, Firefox, Edge, Safari, Opera), także na telefonie.

### Lokalnie

Wymagania: Python 3.14 (wersja z `.python-version`), [uv](https://docs.astral.sh/uv/) i dostęp do internetu.

```bash
git clone <adres repozytorium>
cd hacknation              # folder z plikiem server.py
uv sync                    # instalacja zależności z uv.lock
uv run uvicorn server:app --reload
```

Aplikacja działa pod adresem http://localhost:8000.

### Wdrożenie na Render (Web Service)

| Ustawienie | Wartość |
|---|---|
| Build Command | `uv sync --locked` |
| Start Command | `uv run uvicorn server:app --host 0.0.0.0 --port $PORT` |
| `KONTAKT_APLIKACJI` (zalecana) | e-mail zespołu. Trafia do nagłówka User-Agent w zapytaniach do OpenStreetMap, Overpass i MET Norway. Te usługi wymagają kontaktu, a bez niego spowalniają lub blokują zapytania. |
| `SATELITA_KANALY_NARAZ=0` (opcjonalna) | kanały Sentinel-2 pobierane po kolei zamiast równolegle (pomaga na wolnym łączu) |

### Plik gleby dla Polski (opcjonalnie, jednorazowo)

```bash
uv run python przygotuj_glebe_polska.py     # krok 500 m, kilka MB; --krok 1 = pełna rozdzielczość 250 m
```

Skrypt tworzy `dane/gleba_polska.tif`. Bez tego pliku dane glebowe są pobierane na bieżąco z SoilGrids, więc wynik jest taki sam. Plik przyspiesza analizę i uniezależnia ją od dostępności API.

### Testy

```bash
uv run python test_brak_danych.py           # albo: uv run pytest test_brak_danych.py
```

Testy działają bez internetu i sprawdzają, czy silnik poprawnie obsługuje brakujące dane.

### Jak korzystać (dla rolnika)

1. Na stronie głównej wpisz numer działki, np. `143404_1.0052.208`, albo otwórz **mapę** i kliknij swoją działkę (można też wyszukać adres).
2. Wybierz uprawę z listy i datę analizy. Domyślna data to dzisiaj, można cofnąć się do 10 lat.
3. Kliknij **Analizuj**. Na ekranie widać, które dane są właśnie pobierane.
4. Przeczytaj raport. Jeśli masz instalację nawadniającą, zaznacz to, a zalecenia przeliczą się od razu.
5. Kliknij **Drukuj / zapisz PDF**.

---

## 3. Funkcjonalności

1. **Wskazanie działki**
   - Numer ewidencyjny z podpowiedzią formatu i walidacją kodu TERYT (`index.html`).
   - Kliknięcie na mapie, ortofotomapa i wyszukiwarka adresów (`indexadv.html`).
2. **Wybór uprawy** z listy 156 gatunków Krajowego rejestru COBORU. Każdy gatunek jest przypisany do jednej z 11 grup o wspólnym profilu wodnym.
3. **Wybór daty analizy**: dowolny dzień z ostatnich 10 lat. Dla dat historycznych raport używa opadów zmierzonych w 14 dniach po dacie, a dla dzisiejszej daty prognozy na 14 dni.
4. **Raport** (`wykresy.html`) w kolejności wymaganej przez zadanie:
   1. **Ocena sytuacji wodnej**
      - Poziom ryzyka suszy: niskie, umiarkowane, wysokie, krytyczne albo „brak danych do oceny”.
      - Bilans wodny 60 dni (opad − potrzeby wodne uprawy) na tle średniej z 10 lat.
      - Liczba lat z niedoborem i miesiące największego niedoboru, z wykresem.
      - NDVI/NDMI z Sentinel-2, kategoria i pojemność wodna gleby.
      - Lista uzasadnień.
   2. **Rekomendacje retencyjne**
      - Zastawki i spowolnienie odpływu w rowach, gdy ciek lub rów jest blisko.
      - Ograniczenie spływu przy spadkach terenu.
      - Zatrzymywanie wody w obrębie działki.
   3. **Rekomendacje agrotechniczne**, zależne od grupy upraw, gleby i próchnicy: międzyplony, mulczowanie, resztki pożniwne, uprawa bezorkowa i inne.
   4. **Nawadnianie** (opcjonalne): czy nawadniać, kiedy i w jakiej dawce. Uwzględnia bilans, pojemność wodną gleby i opady w kolejnych 14 dniach.
   5. **Źródła danych, ograniczenia i braki danych** oraz tabela danych wejściowych.
5. **Postęp na żywo**: lista modułów (działka, pogoda, norma 10-letnia, rzeźba, satelita, gleba, woda) ze statusem każdego z nich.
6. **Wydruk i PDF**: osobny, czytelny układ do druku z logo, datą raportu i niedzieloną tabelą danych. Każda analiza jest też zapisywana w lokalnej bazie `analizy.db` (SQLite).
7. **Pobieranie w tle**: zaraz po wybraniu działki serwer zaczyna pobierać dane niezależne od daty (gleba, rzeźba, woda), więc raport pojawia się szybciej.
8. **Aplikacja mobilna** na Androida (Capacitor), korzystająca z tego samego serwera (sekcja 14).

---

## 4. Architektura

```
przeglądarka / aplikacja Android                serwer (FastAPI, server.py)
────────────────────────────────                ─────────────────────────────────────────────
index.html ─┐                                   GET /api/analiza/strumien   (SSE: postęp + raport)
indexadv.html ├─ „Analizuj” ─> wykresy.html ─>    ├─ data_extractor.przetworz_ankiete()
            │                                     │    ├─ Dane_Dzialki          ULDK → WFS EGiB → cache
            ├─ mapa ──────> GET /api/uldk/punkt   │    ├─ Dane_Meteorologiczne  Open-Meteo → NASA POWER, MET Norway
            └─ wybór działki > GET /api/przygotuj │    └─ gis_extractors        NMT, Sentinel-2, SoilGrids, OSM  (równolegle)
                                                  ├─ algorytmDEC.WaterDecisionEngine   reguły → raport
                                                  └─ JSON → wykresy.html (wykres, tabele, wydruk)
```

| Plik | Rola |
|---|---|
| `server.py` | Endpointy, walidacja, limity zapytań, kody błędów (400 – złe dane, 404 – działka nie istnieje, 429 – za dużo zapytań, 502 – źródło nie odpowiada), kompresja GZip, CORS dla aplikacji mobilnej. |
| `data_extractor.py` | Działka i pogoda, potok analizy (`przetworz_ankiete`): moduły pobierają dane równolegle, a każdy ma budżet czasu. |
| `gis_extractors.py` | Rzeźba terenu, satelita, gleba i hydrologia. Każde źródło ma zapasowe źródło i cache. |
| `algorytmDEC.py` | Silnik decyzyjny oparty na jawnych regułach, z profilami 11 grup upraw. |
| `databases.py` | Modele danych, walidacja daty (maks. 10 lat wstecz), zapis analiz do SQLite. |
| `limiters.py`, `model.py` | Limiter zapytań typu sliding window. |
| `index.html`, `indexadv.html`, `wykresy.html` | Interfejs w czystym HTML/JS (własna mapa kafelkowa i wykres SVG), bez frameworków i bez instalacji. |
| `przygotuj_glebe_polska.py` | Jednorazowe przygotowanie rastra gleby dla Polski. |
| `test_brak_danych.py` | Testy silnika przy brakujących danych. |
| `mobile/` | Projekt Capacitor (Android). |
| `czcionki/`, `grafika/` | Krój Atkinson Hyperlegible (czytelny dla osób słabowidzących) i logo. |

**Endpointy API**

| Endpoint | Działanie |
|---|---|
| `GET /api/analiza/strumien` | Analiza z postępem na żywo (Server-Sent Events). |
| `GET /api/analiza` | Ta sama analiza zwrócona jednym JSON-em (dla integracji z innymi systemami). |
| `GET /api/przelicz` | Przełącznik nawadniania: przelicza tylko silnik na danych z pamięci serwera. |
| `GET /api/przygotuj` | Pobieranie w tle danych dla wybranej działki. |
| `GET /api/uldk/punkt` | Numer działki dla punktu klikniętego na mapie. |

Parametry: `uprawa`, `teryt` albo `lat` i `lon`, `data` (RRRR-MM-DD), `nawadnianie`.

**Czas odpowiedzi.**
- Moduły pobierania działają równolegle. Każdy ma limit czasu: 22 s dla danych dodatkowych i 26 s dla pogody.
- Moduł, który nie zdąży, trafia do braków danych zamiast blokować raport, więc raport jest gotowy w mniej niż 30 s.
- Przy powtórnej analizie i dla sąsiednich działek dane pochodzą z cache, a raport pojawia się w kilka sekund.

**Kontrakt danych: brak danych = `None`.**
- Gdy źródło nie odpowiedziało albo danej nie ma, moduły zwracają `None`, nigdy `0.0`.
- Silnik pomija regułę bez danych, opisuje brak w stopce raportu i nie zgaduje.
- Gdy brakuje wszystkich kluczowych danych, wynik to „BRAK DANYCH DO OCENY”.
- Pilnuje tego `test_brak_danych.py`.

---

## 5. Źródła i zakres danych

| Kategoria | Źródło | Zakres w aplikacji |
|---|---|---|
| Lokalizacja działki | **ULDK GUGiK** (`uldk.gugik.gov.pl`); zapasowo zbiorcza usługa **WFS EGiB** (Geoportal) | geometria działki (EPSG:2180), środek, powierzchnia, numer działki po kliknięciu |
| Meteorologia | **Open-Meteo** Historical Weather i Forecast API | dobowe opady i ET₀ (FAO-56): 60 dni przed datą, te same okresy w 10 poprzednich latach, opady 14 dni po dacie (zmierzone lub prognoza) |
| Meteorologia – zapas | **NASA POWER** (Agroclimatology), **MET Norway** (Locationforecast) | gdy Open-Meteo jest niedostępne lub zwraca limit 429 |
| Satelita | **Sentinel-2 L2A** z katalogu **Earth Search** (Element 84, AWS) | NDVI i NDMI z ostatniej bezchmurnej sceny przed datą analizy |
| Gleba | **ISRIC SoilGrids v2.0**: plik `dane/gleba_polska.tif`, potem REST API, potem pliki `files.isric.org` | ił, piasek, węgiel organiczny (0–30 cm), z których liczymy kategorię gleby, próchnicę i pojemność wodną |
| Ukształtowanie terenu | **NMT GUGiK** (`services.gugik.gov.pl/nmt`); zapasowo **OpenTopoData EU-DEM 25 m** i **Open-Meteo Elevation** | nachylenie i ekspozycja stoku (siatka 3×3 punkty) |
| Hydrologia | **OpenStreetMap**: OSM API, zapasowo Overpass API (3 serwery) | odległość od granicy działki do najbliższego cieku, rowu, kanału lub zbiornika (do 1,5 km), z nazwą i identyfikatorem obiektu |
| Użytkowanie terenu | wynik z SoilGrids (brak gleby oznacza obszar zabudowany lub wodę) i ortofotomapa na mapie | sygnał, że działka nie jest rolna; patrz ograniczenia |
| Uprawy | **Krajowy rejestr COBORU** | lista gatunków i walidacja nazwy uprawy |
| Mapa i adresy | podkłady **Esri World Imagery / World Street Map** i **OpenStreetMap**; geokodowanie **Photon (komoot)** i **BigDataCloud** | tylko interfejs mapy (`indexadv.html`) |

---

## 6. Dane pobierane na bieżąco i przygotowane wcześniej

Wynik i rekomendacje **zawsze oblicza aplikacja** z danych pobranych dla danej działki i daty. Nie wyświetlamy gotowych tekstów przypisanych do działek.

**Pobierane na bieżąco, przy każdej nowej działce lub dacie:** wszystkie dane z tabeli w sekcji 5.

**Zapisywane do ponownego użycia (cache):**
- Pliki `dzialki_cache.json`, `meteo_cache.json`, `rzezba_cache.json`, `satelita_cache.json`, `gleba_cache.json` i `hydro_cache.json` powstają przy pierwszej analizie.
- Dobowe dane pogodowe są zapisywane per komórka siatki 0,1° (ok. 11 km) w folderze `meteo_dni/`. Dzięki temu 10 lat danych pobiera się raz na komórkę.
- Najświeższe 7 dni nie trafia do cache, bo archiwa uzupełniają je z opóźnieniem.
- Wynik „brak sceny satelitarnej” zapisujemy tylko dla dat starszych niż 7 dni.

**Przygotowane wcześniej (statyczne):**

| Dane | Pochodzenie | Data |
|---|---|---|
| Lista 156 gatunków roślin (`index.html`, `indexadv.html`) | Krajowy rejestr COBORU | pobrana w listopadzie 2026 r. |
| Profile 11 grup upraw w `algorytmDEC.py` (Kc, miesiące krytyczne, wrażliwość na suszę, dawki, zalecenia) | opracowane przez zespół; Kc z zakresów FAO-56 dla fazy pełnego rozwoju (Kc mid) | 21–22.11.2026 r. |
| Pojemność wodna kategorii gleb (`SOIL_AWC_MAP`: 85 / 115 / 165 / 210 mm) | wartości orientacyjne zespołu, opisane w sekcji 9 | 21–22.11.2026 r. |
| `dane/gleba_polska.tif` (opcjonalny) | wycinek SoilGrids v2.0 dla Polski, tworzony skryptem `przygotuj_glebe_polska.py` | data uruchomienia skryptu; zbiór SoilGrids v2.0 z 2021 r. |

---

## 7. Biblioteki, usługi i narzędzia AI

**Biblioteki i komponenty**

| Element | Rola | Licencja |
|---|---|---|
| FastAPI | serwer HTTP / API | MIT |
| Uvicorn | serwer ASGI | BSD-3-Clause |
| Requests | zapytania HTTP | Apache-2.0 |
| Shapely | geometria działek, odległość od wody | BSD-3-Clause |
| pyproj | układy współrzędnych (EPSG:2180 ↔ 4326) | MIT |
| rasterio (GDAL) | odczyt Sentinel-2 (COG) i rastra gleby | BSD-3-Clause (GDAL: MIT) |
| Capacitor (`@capacitor/core`, `/android`, `/cli`) | aplikacja Android | MIT |
| Atkinson Hyperlegible (pliki w `czcionki/`, z @fontsource) | krój pisma, serwowany lokalnie | SIL Open Font License 1.1 (`czcionki/OFL.txt`) |
| uv | menedżer zależności | MIT / Apache-2.0 |

Mapa (kafelki, przesuwanie, zoom, znacznik) i wykres bilansu (SVG) są napisane od podstaw w czystym JavaScripcie, bez zewnętrznych bibliotek front-endowych.

**Usługi zewnętrzne:** ULDK, WFS EGiB, NMT (GUGiK), Open-Meteo, NASA POWER, MET Norway, Earth Search (Sentinel-2), ISRIC SoilGrids, OpenTopoData, OpenStreetMap API i Overpass, Photon, BigDataCloud, kafelki Esri i OSM, hosting Render. Warunki korzystania opisuje sekcja 8.

**Modele:** aplikacja nie używa modeli uczenia maszynowego. Jedyne „modele” to modele fizyczne i empiryczne opisane w sekcji 9: Penman-Monteith FAO-56, Hargreaves-Samani, NDVI i NDMI.

**Sztuczna inteligencja.**
- Działająca aplikacja nie korzysta z AI. Ocena i rekomendacje pochodzą z jawnych, deterministycznych reguł w `algorytmDEC.py`.
- Te same dane zawsze dają ten sam wynik, a każde zalecenie ma uzasadnienie liczbowe.
- Podczas tworzenia prototypu zespół korzystał z asystenta **Claude (Anthropic)**: pisanie i przegląd kodu, diagnoza błędów, testy oraz redakcja dokumentacji.
- Zespół przeglądał, uruchamiał i testował każdą zmianę zaproponowaną przez AI przed włączeniem jej do repozytorium.
- Z narzędzia korzystano zgodnie z warunkami Anthropic (Consumer Terms / Usage Policy), które pozostawiają prawa do wygenerowanych treści użytkownikowi.

---

## 8. Licencje i warunki korzystania

| Źródło | Licencja / warunki | Jak spełniamy warunki |
|---|---|---|
| ULDK, NMT, WFS EGiB (GUGiK) | dane i usługi udostępniane nieodpłatnie (ustawa Prawo geodezyjne i kartograficzne), także do zastosowań komercyjnych | cache ogranicza liczbę zapytań; przy wielu zapytaniach z jednego IP usługi zwracają zaślepkę |
| Open-Meteo | dane **CC BY 4.0**; darmowe API tylko do użytku niekomercyjnego, poniżej 10 000 zapytań dziennie, 5 000 na godzinę i 600 na minutę | atrybucja w raporcie; cache per komórka siatki; przy użyciu komercyjnym potrzebny plan płatny (sekcja 12) |
| NASA POWER | dane bez ograniczeń użycia, z prośbą o cytowanie projektu NASA POWER | źródło podane w raporcie |
| MET Norway | **CC BY 4.0** i **NLOD 2.0**, wymagana atrybucja „MET Norway” i identyfikujący User-Agent | atrybucja w raporcie, User-Agent z nazwą aplikacji i kontaktem |
| Sentinel-2 (Copernicus) przez Earth Search | dane Copernicus: pełny, otwarty i bezpłatny dostęp (rozporządzenie delegowane (UE) nr 1159/2013); atrybucja „Contains modified Copernicus Sentinel data” | atrybucja w źródłach raportu |
| ISRIC SoilGrids v2.0 | **CC BY 4.0**; REST API w wersji beta, fair use ok. 5 zapytań na minutę | plik lokalny i cache; wycinek `gleba_polska.tif` na tej samej licencji, z atrybucją „ISRIC – World Soil Information, SoilGrids” |
| OpenTopoData (EU-DEM v1.1) | publiczne API: maks. 1 zapytanie na sekundę i 1000 dziennie; EU-DEM to dane Copernicus z otwartym dostępem, wymagana atrybucja „Produced using Copernicus data and information funded by the European Union – EU-DEM layers” | tylko źródło zapasowe dla NMT GUGiK |
| OpenStreetMap (dane, OSM API, Overpass, kafelki) | dane **ODbL**, atrybucja „© OpenStreetMap contributors”; API, Overpass i kafelki według zasad fair use | atrybucja na mapie i w raporcie, cache hydrologii, identyfikujący User-Agent |
| Esri World Imagery / World Street Map | warunki Esri: atrybucja Esri i dostawców danych, zakaz hurtowego pobierania i redystrybucji kafelków; użycie komercyjne może wymagać licencji | tylko podkład mapy w przeglądarce z atrybucją; przy wdrożeniu zamiana na ortofotomapę Geoportalu lub OSM |
| Photon (komoot) | publiczny serwer demo, „rozsądna liczba zapytań”; dane OSM (ODbL) | wyszukiwanie z opóźnieniem i anulowaniem poprzednich zapytań |
| BigDataCloud (reverse geocode client) | darmowe przy wywołaniu z przeglądarki, fair use | nazwa miejsca po kliknięciu mapy; przy wdrożeniu zamiana na Photon lub Nominatim |
| Krajowy rejestr COBORU | informacja publiczna | lista nazw gatunków |
| Render (hosting) | plan Free bez opłat | koszty planów płatnych w sekcji 12 |

Rolnik nie potrzebuje żadnej płatnej licencji, konta, specjalistycznego sprzętu ani instalacji oprogramowania.

---

## 9. Metoda i podstawy naukowe

**Przebieg analizy (w kolejności wymaganej przez zadanie)**

1. **Rozpoznanie działki:** geometria z ULDK, środek działki, gleba, spadki, odległość od wody.
2. **Ocena sytuacji wodnej:**
   - Bieżący bilans wodny: *P − ETc* z 60 dni przed datą, gdzie *ETc = Kc × ET₀*.
   - Ten sam bilans dla tego samego okresu w każdym z 10 poprzednich lat: średnia, liczba lat z niedoborem, miesiące największego niedoboru.
   - Punkty ryzyka: głęboki (< −100 mm) lub umiarkowany (< −45 mm) deficyt, bilans gorszy od średniej 10-letniej o ponad 50 mm, analiza w miesiącu krytycznym dla grupy upraw, niskie NDMI (< −0,05), niskie NDVI (< 0,45) w miesiącu krytycznym, gleba o małej retencji (< 125 mm), południowa ekspozycja.
   - Suma punktów daje poziom ryzyka: niskie, umiarkowane, wysokie albo krytyczne.
3. **Rekomendacje retencyjne i agrotechniczne:** wynikają z poziomu ryzyka i danych działki, czyli odległości od cieku, spadku, gleby, próchnicy i grupy upraw.
4. **Nawadnianie:** bilans, pojemność wodna gleby, opady w 14 dniach po dacie i zapotrzebowanie uprawy.

Dla uprawy:
- **Kc i miesiące krytyczne** zależą od grupy upraw, więc ta sama pogoda daje różną ocenę dla zbóż ozimych, kukurydzy czy warzyw.
- **NDVI** jest oceniany w miesiącach krytycznych danej grupy, czyli wtedy, gdy niska zieleń oznacza problem, a nie np. ściernisko po żniwach.

| Element | Podstawa | Uproszczenie |
|---|---|---|
| ET₀ | Allen i in. (1998), FAO-56, metoda Penmana-Monteitha (dane Open-Meteo) | przy awarii Open-Meteo wzór Hargreavesa-Samaniego (1985) z NASA POWER; wtedy oba okresy liczone są tą samą metodą, żeby porównanie było uczciwe |
| ETc = Kc × ET₀ | FAO-56, tabele Kc | jeden Kc (faza pełnego rozwoju) na cały okres |
| Bilans 60 dni na tle 10 lat | klimatyczny bilans wodny używany w Systemie Monitoringu Suszy Rolniczej IUNG-PIB, okresy sześciodekadowe (Doroszewski i in. 2012) | *P − ETc* zamiast progów KBW IUNG-PIB dla gatunku i kategorii gleby |
| Kategorie gleb | podział na 4 kategorie podatności na suszę (rozporządzenie MRiRW, Dz.U. 2019 poz. 739) | kategoria z uziarnienia SoilGrids, pojemność wodna orientacyjna z poprawką na próchnicę |
| Gleba | Poggio i in. (2021), SoilGrids 2.0 | model globalny 250 m; próchnica = C org. × 1,724 |
| NDVI, NDMI | Tucker (1979); Gao (1996) | progi orientacyjne zespołu, odczyt w środku działki |
| Działania retencyjne | katalog działań Planu przeciwdziałania skutkom suszy (PGW Wody Polskie) | dobór regułowy, bez modelu hydrologicznego |

**Literatura**

- Allen R.G., Pereira L.S., Raes D., Smith M. (1998). *Crop evapotranspiration – Guidelines for computing crop water requirements.* FAO Irrigation and Drainage Paper 56. FAO, Rzym.
- Hargreaves G.H., Samani Z.A. (1985). Reference crop evapotranspiration from temperature. *Applied Engineering in Agriculture* 1(2), 96–99.
- Doroszewski A., Jóźwicki T., Wróblewska E., Kozyra J. (2012). Podstawy systemu monitoringu suszy rolniczej. *Woda-Środowisko-Obszary Wiejskie* 12(2).
- Rozporządzenie Ministra Rolnictwa i Rozwoju Wsi (Dz.U. 2019 poz. 739) w sprawie metodyki określania suszy rolniczej.
- Poggio L. i in. (2021). SoilGrids 2.0: producing soil information for the globe with quantified spatial uncertainty. *SOIL* 7, 217–240.
- Tucker C.J. (1979). Red and photographic infrared linear combinations for monitoring vegetation. *Remote Sensing of Environment* 8, 127–150.
- Gao B.-C. (1996). NDWI – A normalized difference water index for remote sensing of vegetation liquid water from space. *Remote Sensing of Environment* 58, 257–266.

---

## 10. Znane ograniczenia

- **Rozdzielczość danych.** Pogoda i gleba pochodzą z modeli siatkowych (ok. 10 km dla pogody, 250 m dla gleby), a nie z pomiarów na działce.
- **Źródło zapasowe pogody.** Gdy Open-Meteo jest niedostępne, oba okresy są liczone z NASA POWER (siatka ok. 50 km, wzór Hargreavesa). Raport informuje o tym w ograniczeniach.
- **Satelita.** NDVI i NDMI są odczytywane w środku działki, bez maski chmur dla pojedynczego piksela. Przy dużym zachmurzeniu sceny może jej zabraknąć. Nie porównujemy jeszcze NDVI z wieloletnią normą dla tej działki.
- **Pojemność wodna gleby** jest szacowana z kategorii i próchnicy, a nie mierzona.
- **Hydrologia.** Sieć cieków i rowów pochodzi z OpenStreetMap, czyli danych społecznościowych: brak rowu w OSM nie oznacza, że nie ma go w terenie. Oficjalna Mapa Podziału Hydrograficznego Polski (MPHP10, PGW Wody Polskie, `wody.isok.gov.pl`) nie jest jeszcze zintegrowana i to pierwsze planowane rozwinięcie.
- **Użytkowanie terenu.** Aplikacja nie korzysta jeszcze z osobnej warstwy użytkowania (np. BDOT10k, CORINE). Zabudowę lub wodę wykrywa pośrednio, po braku danych glebowych. Za wybór uprawy odpowiada rolnik.
- **Brak modelu hydrologicznego.** Rekomendacje retencyjne są regułowe i wskazują kierunek działań, a nie projekt techniczny.
- **Dostępność źródeł.** Usługi GUGiK potrafią czasowo blokować IP po wielu zapytaniach. Darmowe API (Open-Meteo, SoilGrids, OpenTopoData, Overpass) mają limity. Moduł, który nie odpowie w budżecie czasu, trafia do braków danych.
- **Hosting.** Darmowy Render usypia po bezczynności, a pliki cache i `analizy.db` znikają przy każdym wdrożeniu.
- **Charakter raportu.** Raport wspiera decyzję, ale nie zastępuje doradcy rolnego ani pomiaru wilgotności gleby w terenie.

---

## 11. Weryfikacja wyników

- Każdy raport zawiera **tabelę danych wejściowych**: opady, ET₀, bilans, NDVI, NDMI, gleba, nachylenie, odległość od wody i lata z niedoborem. Zawiera też listę **źródeł** i **braków danych**, więc wynik da się odtworzyć ręcznie.
- **Pogoda:** sumy opadów i ET₀ można porównać w Open-Meteo Historical Weather dla tych samych współrzędnych i dat.
- **Działka:** granice i powierzchnię można sprawdzić na geoportal.gov.pl.
- **Woda:** raport podaje identyfikator najbliższego obiektu (`OSM way …`), który można otworzyć na openstreetmap.org.
- **Satelita:** data sceny jest podana w raporcie. Scenę można obejrzeć w Copernicus Browser.
- **Susza:** ocenę można porównać z komunikatami Systemu Monitoringu Suszy Rolniczej IUNG-PIB (susza.iung.pulawy.pl) dla tej samej gminy i okresu.
- **Testy:** `test_brak_danych.py` sprawdza, że silnik działa przy brakujących danych i nie podaje pozornie precyzyjnych wyników.
- **Przykładowe raporty** wygenerowane przez prototyp są dołączone do zgłoszenia.

---

## 12. Skalowalność i koszty

Prototyp działa dla dowolnej działki ewidencyjnej w Polsce i dowolnej daty z ostatnich 10 lat. Poniżej opisujemy, jak radzi sobie z limitami i co byłoby potrzebne do obsługi wielu rolników.

### Limity i dostępność źródeł

| Mechanizm | Działanie |
|---|---|
| Cache per moduł | działka, rzeźba, gleba (siatka ok. 250 m), hydrologia, satelita (działka i data); powtórna analiza nie odpytuje usług |
| Pogoda per komórka 0,1° | 10 lat danych pobiera się raz na komórkę (ok. 11 km), a sąsiednie działki i kolejne daty korzystają z tych samych dni |
| Pamięć analiz (1 h) | przełącznik nawadniania przelicza zalecenia bez ponownego pobierania |
| Pobieranie w tle | dane niezależne od daty pobierają się, zanim rolnik kliknie „Analizuj” |
| Jedno pobieranie naraz | kilka zapytań o tę samą działkę wywołuje jedno pobranie, a pozostałe czekają na cache |
| Limit zapytań | 5 analiz na 10 s na adres IP i osobny limit dla pobierania w tle (10 na 60 s) |
| Budżet czasu i źródła zapasowe | każde źródło ma zapas (np. Open-Meteo → NASA POWER, OSM API → 3 serwery Overpass); moduł, który nie zdąży, nie blokuje raportu |

### Aktualizacja danych

| Dane | Aktualizacja |
|---|---|
| Działki (ULDK, EGiB) | na bieżąco przy każdej nowej działce |
| Pogoda | archiwum dobowe uzupełniane przy kolejnych analizach; ostatnie dni i prognoza zawsze na bieżąco |
| Sentinel-2 | nowe sceny co kilka dni; „brak sceny” zapisujemy tylko dla dat starszych niż 7 dni |
| Gleba, rzeźba terenu | dane praktycznie statyczne; aktualizacja przy nowej wersji zbioru |
| Lista upraw, profile | ręcznie, raz w sezonie |

### Co byłoby potrzebne w skali kraju

1. Serwer bez usypiania z kilkoma procesami `uvicorn` za load balancerem oraz cache we wspólnej bazie (Redis lub PostgreSQL/PostGIS) zamiast plików JSON.
2. Dane krajowe przygotowane z góry: gleba (skrypt już jest), NMT, MPHP10 i użytkowanie terenu jako lokalne rastry i tabele. Do tego nocne odświeżanie pogody dla wszystkich komórek siatki nad Polską (ok. 3,5 tys. komórek 0,1°).
3. Satelita z europejskiej infrastruktury Copernicus Data Space (krótszy odczyt) i średnia z całej działki z maską chmur.
4. Kolejka zadań na szczyt sezonu, monitoring limitów źródeł i porozumienia z dostawcami danych (GUGiK, IMGW, IUNG-PIB).

Przy wspólnym cache większość zapytań w skali kraju trafia w dane już pobrane, więc czas odpowiedzi spada do kilku sekund niezależnie od ruchu.

### Szacunkowe koszty (miesięcznie)

| Skala | Infrastruktura | Koszt |
|---|---|---|
| Prototyp / pokaz | Render Free, darmowe API | 0 zł |
| Pilotaż (kilkaset analiz dziennie) | Render Starter (7 USD) i Open-Meteo Standard (29 USD) | ok. 36 USD |
| Region / kraj | Render Standard (25 USD), baza PostgreSQL i Open-Meteo Professional (99 USD) | ok. 150–200 USD (szacunek) |

Alternatywy obniżające koszty:
- **Open-Meteo** jest open source i może działać na własnym serwerze, bez opłat za zapytania.
- **Podkład Esri** można zastąpić bezpłatną ortofotomapą Geoportalu.
- **Pozostałe źródła** (GUGiK, Copernicus, SoilGrids, OSM) są bezpłatne.

---

## 13. Bezpieczeństwo i prywatność

- **Brak danych osobowych.** Aplikacja nie ma kont ani logowania i nie zbiera danych osobowych. Lista działek jest trzymana tylko w bieżącej sesji przeglądarki (`sessionStorage`).
- **Walidacja wejścia.** Format TERYT jest sprawdzany wyrażeniem regularnym, data musi mieścić się w zakresie 10 lat, współrzędne muszą być liczbami. Błędne dane kończą się kodem 400 przed jakimkolwiek pobieraniem.
- **Ochrona przed nadużyciami.** Limit zapytań na IP (429) chroni serwer i limity źródeł danych.
- **Bezpieczne wyświetlanie.** Teksty z zewnętrznych źródeł są wyświetlane po escapowaniu HTML.
- **Brak sekretów w kodzie.** Wszystkie źródła są publiczne i nie wymagają kluczy API. Konfiguracja (kontakt) jest przekazywana zmiennymi środowiskowymi.
- **Szyfrowanie.** Połączenia z usługami zewnętrznymi i wersja online działają po HTTPS.
- **Komunikaty o błędach.** Opisują problem prostym językiem, bez ujawniania szczegółów serwera.

---

## 14. Aplikacja mobilna

Strona działa w przeglądarce telefonu bez instalacji, ma układ responsywny. Dodatkowo `mobile/` zawiera aplikację Android (Capacitor), która korzysta z serwera na Renderze.

```bash
cd mobile
npm install
npm run sync:linux        # Windows: npm run sync:demo
npx cap open android      # budowa APK w Android Studio
```

Skrypt kopiuje pliki strony do `mobile/www`, ustawia adres serwera w `config.js` i synchronizuje projekt Android.

---

## 15. Prezentacja na żywo

Nowej działki podanej przez jury nie ma w cache, a wspólne Wi-Fi hackathonu może dostać od ULDK zaślepkę anty-botową. Na czas pokazu:

1. Kilka minut przed pokazem otwórz wersję online, żeby wybudzić serwer.
2. Pokazuj wersję z Rendera albo przełącz laptop na hotspot z telefonu (inne IP).
3. W razie błędu 502 strona pokaże, które źródło nie odpowiedziało. Odczekaj chwilę albo zmień sieć.

---

## 16. Zgodność z wymaganiami zadania

| Wymaganie | Gdzie |
|---|---|
| Działanie w przeglądarce, także na telefonie | sekcje 2 i 14 |
| Działka po numerze lub z mapy | `index.html`, `indexadv.html` |
| Wybór uprawy | lista COBORU, 11 grup profili |
| Dane z 5 kategorii: meteo, satelita, gleba, hydrologia, przestrzenne | sekcja 5 |
| Ocena bieżąca i historyczna (10 lat), obliczana z pobranych danych | sekcje 6 i 9 |
| Kolejność: ocena → retencja i agrotechnika → nawadnianie | sekcje 3 i 9 |
| Raport: stan, przyczyny, rekomendacje z uzasadnieniem, data, źródła, ograniczenia, braki danych wprost | `wykresy.html`, sekcja 3 |
| Zapis lub wydruk raportu (PDF) | sekcja 3, punkt 6 |
| Dowolna działka w Polsce, dowolna data z 10 lat | sekcje 5, 6 i 12 |
| Wynik w ≤ 30 s | sekcja 4 |
| README zgodne z pkt 4.2 (punkty 1–9) | sekcje 2, 3, 4, 5, 6, 7, 8, 10 i 11 |
| Źródła i licencje (pkt 5.3), AI (pkt 5.1) | sekcje 7 i 8 |
| Dostępność bez płatnych licencji (pkt 5.4) | sekcja 8 |
| Skalowalność i koszty (pkt 5.5) | sekcja 12 |
| Bezpieczeństwo (pkt 5.6) | sekcja 13 |
