rekomendacje = []
if dane_środowiskowe.get("odleglosc_od_rowu", 999) < 999:
    rekomendacje.append("Zaleca się wykonanie rowu doprowadzające wody opadowe.")
if dane_środowiskowe.get("zagrożenie_powodziowe", False):
    rekomendacje.append("Zaleca się zastosowanie systemu odprowadzania wód opadowych.")

if dane_środowiskowe.get("zanieczyszczenie_powietrza", 0) > 50:
    rekomendacje.append("Zaleca się zastosowanie filtrów powietrza lub systemu oczyszczania powietrza.")        