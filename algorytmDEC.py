rekomendacje = []
if dane_środowiskowe.get("odleglosc_od_rowu", 999) < 999:
    rekomendacje.append("Zaleca się wykonanie rowu doprowadzające wody opadowe.")
if dane_środowiskowe.get("zagrożenie_powodziowe", False):
    rekomendacje.append("Zaleca się zastosowanie systemu odprowadzania wód opadowych.")

if dane_środowiskowe.get("zanieczyszczenie_powietrza", 0) > 50:

    rekomendacje.append("Zaleca się zastosowanie filtrów powietrza lub systemu oczyszczania powietrza.")    

"""identyfikator działki ewidencyjnej (TERYT) lub współrzędne punktu na mapie, 
data analizy (bieżąca lub historyczna do 10 lat wstecz), 
rodzaj uprawy, geometria i powierzchnia działki, średnie 
nachylenie terenu, ekspozycja stoku, suma opadów z ostatnich 
30–60 dni, ewapotranspiracja wskaźnikowa (ET0) z ostatnich 
30–60 dni, wieloletnia średnia opadów i ET0 z ostatnich 10 lat,
prognoza opadów na najbliższe 7–14 dni, satelitarny wskaźnik 
uwilgotnienia roślinności (NDWI lub NDMI), satelitarny wskaźnik 
wegetacji (NDVI), kategoria agronomiczna gleby (uziarnienie), 
zawartość próchnicy (węgla organicznego) w glebie, odległość 
działki od cieków wodnych, rowów melioracyjnych i zbiorników."""

if rodzaj_uprawy == "zboża":
    rekomendacje.append("Zaleca się stosowanie nawozów azotowych w dawkach dostosowanych do potrzeb roślin.")  
if rodzaj_uprawy == "warzywa":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin.")
if rodzaj_uprawy == "owoce":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")    
if rodzaj_uprawy == "rośliny strączkowe":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")
if rodzaj_uprawy == "rośliny okopowe":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")        
if rodzaj_uprawy == "rośliny pastewne":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")
if rodzaj_uprawy == "rośliny przemysłowe":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")
if rodzaj_uprawy == "rośliny ozdobne":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")
if rodzaj_uprawy == "rośliny zielarskie":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")
if rodzaj_uprawy == "rośliny energetyczne":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")
if rodzaj_uprawy == "rośliny okopowe":
    rekomendacje.append("Zaleca się stosowanie nawozów organicznych i mineralnych w dawkach dostosowanych do potrzeb roślin oraz regularne monitorowanie stanu zdrowia roślin.")

