# Uruchomienie:  uv run pytest test.py   (albo: uv run python test.py)
from limiters import SlidingWindowLogLimiter
from model import RateLimiterConfig, Request


def nowy(limit=5, okno=10.0):
    return SlidingWindowLogLimiter(RateLimiterConfig(limit=limit, okno_s=okno))


def test_repr():
    r = Request("192.168.0.5", 1234.0, "/api/dane")
    assert repr(r) == "Żądanie od 192.168.0.5 -> /api/dane @ t=1234.00"


def test_limit_w_oknie():
    lim = nowy()
    wyniki = [lim.czy_dozwolone(Request("a", t, "/")) for t in range(6)]
    assert wyniki == [True] * 5 + [False]


def test_okno_przesuwa_sie():
    lim = nowy()
    for t in range(5):                         # t = 0..4
        lim.czy_dozwolone(Request("a", t, "/"))
    assert not lim.czy_dozwolone(Request("a", 9.9, "/"))
    assert lim.czy_dozwolone(Request("a", 10.0, "/"))  # wpis z t=0 wypadł z okna


def test_klienci_niezalezni():
    lim = nowy(limit=1)
    assert lim.czy_dozwolone(Request("a", 0, "/"))
    assert lim.czy_dozwolone(Request("b", 0, "/"))
    assert not lim.czy_dozwolone(Request("a", 1, "/"))


def test_pozostalo():
    lim = nowy()
    lim.czy_dozwolone(Request("a", 0, "/"))
    assert lim.pozostalo("a", 0) == 4


if __name__ == "__main__":
    for nazwa, f in list(globals().items()):
        if nazwa.startswith("test_"):
            f()
            print("OK", nazwa)