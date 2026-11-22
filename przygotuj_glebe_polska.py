"""Jednorazowo tworzy lokalny plik gleby dla Polski: dane/gleba_polska.tif.

Dane: ISRIC SoilGrids v2.0 (licencja CC BY 4.0), średnia z głębokości 0-5, 5-15 i 15-30 cm.
Pasma: 1 = ił (clay), 2 = piasek (sand), 3 = węgiel organiczny (soc); surowe wartości SoilGrids
(ił i piasek w g/kg, czyli % x 10; soc w dg/kg, czyli g/kg x 10), układ SoilGrids (Homolosine).

Uruchomienie (raz, potem plik commitujemy do repozytorium):
    uv run python przygotuj_glebe_polska.py            # 500 m (krok 2), kilka MB
    uv run python przygotuj_glebe_polska.py --krok 1   # pełne 250 m, większy plik
Po utworzeniu pliku gis_extractors.Dane_Glebowe czyta glebę lokalnie (milisekundy, bez internetu).
"""
import argparse
import os
import time
from typing import Any, Dict

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.transform import Affine
from rasterio.windows import from_bounds

from gis_extractors import Dane_Glebowe, Dane_Satelitarne

# Polska z zapasem (lon, lat)
LON_MIN, LON_MAX, LAT_MIN, LAT_MAX = 13.9, 24.3, 48.9, 55.0


def granice_igh() -> tuple:
    """Prostokąt w układzie SoilGrids obejmujący Polskę (próbkujemy brzegi, bo układ jest krzywoliniowy)."""
    do_igh = Transformer.from_crs("EPSG:4326", Dane_Glebowe.UKLAD_IGH, always_xy=True)
    punkty = []
    for i in range(51):
        t = i / 50
        lon = LON_MIN + t * (LON_MAX - LON_MIN)
        lat = LAT_MIN + t * (LAT_MAX - LAT_MIN)
        punkty += [(lon, LAT_MIN), (lon, LAT_MAX), (LON_MIN, lat), (LON_MAX, lat)]
    xs, ys = zip(*(do_igh.transform(lo, la) for lo, la in punkty))
    return min(xs), min(ys), max(xs), max(ys)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--krok", type=int, default=2, help="1 = 250 m, 2 = 500 m (domyślnie), 4 = 1 km")
    parser.add_argument("--wyjscie", default=Dane_Glebowe.PLIK_LOKALNY)
    args = parser.parse_args()

    x0, y0, x1, y1 = granice_igh()
    pasma = []
    profil = None
    env: Dict[str, Any] = {**Dane_Satelitarne.GDAL_OPCJE, "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".vrt,.tif",
           "GDAL_HTTP_TIMEOUT": "120"}
    with rasterio.Env(**env):
        for wlasciwosc in Dane_Glebowe.WLASCIWOSCI:
            warstwy = []
            for glebokosc in Dane_Glebowe.GLEBOKOSCI:
                url = Dane_Glebowe.PLIK_VRT.format(wlasciwosc=wlasciwosc, glebokosc=glebokosc)
                t = time.time()
                with rasterio.open(url) as src:
                    okno = from_bounds(x0, y0, x1, y1, src.transform).round_offsets().round_lengths()
                    wys, szer = int(okno.height) // args.krok, int(okno.width) // args.krok
                    dane = src.read(1, window=okno, out_shape=(wys, szer), masked=True,
                                    resampling=Resampling.average)
                    if profil is None:
                        transform = src.window_transform(okno) * Affine.scale(okno.width / szer, okno.height / wys)
                        profil = {"crs": src.crs, "transform": transform, "width": szer, "height": wys}
                warstwy.append(dane)
                print(f"{wlasciwosc} {glebokosc}: {szer} x {wys} px, {time.time() - t:.1f} s")
            srednia = np.ma.mean(np.ma.stack(warstwy), axis=0)
            pasma.append(np.ma.filled(np.ma.round(srednia), Dane_Glebowe.NODATA).astype("int16"))

    assert profil is not None
    os.makedirs(os.path.dirname(args.wyjscie), exist_ok=True)
    with rasterio.open(args.wyjscie, "w", driver="GTiff", count=3, dtype="int16", nodata=Dane_Glebowe.NODATA,
                       compress="deflate", predictor=2, tiled=True, blockxsize=256, blockysize=256,
                       **profil) as dst:
        for i, pasmo in enumerate(pasma, start=1):
            dst.write(pasmo, i)
        dst.update_tags(zrodlo="ISRIC SoilGrids v2.0, CC BY 4.0", pasma="1=clay 2=sand 3=soc, srednia 0-30 cm, x10",
                        krok=str(args.krok))
    print(f"Zapisano {args.wyjscie} ({os.path.getsize(args.wyjscie) / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
