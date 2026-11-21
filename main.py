import random
from collections import Counter

from limiters import SlidingWindowLogLimiter
from model import RateLimiterConfig, Request

SEED = 2            # ziarno losowości - wpisz wartość z parametru grupy
LICZBA_ZADAN = 30
KLIENCI = ["192.168.0.5", "192.168.0.9", "192.168.0.12"]


def generuj_zadania(n: int, seed: int) -> list[Request]:
    """n żądań od losowych klientów w losowych odstępach czasu."""
    rng = random.Random(seed)
    t = 0.0
    zadania = []
    for _ in range(n):
        t += rng.uniform(0.0, 1.5)          # losowy odstęp między żądaniami
        zadania.append(Request(rng.choice(KLIENCI), round(t, 2), "/api/dane"))
    return zadania


def main():
    cfg = RateLimiterConfig(limit=5, okno_s=10.0)
    limiter = SlidingWindowLogLimiter(cfg)

    przyjete, odrzucone = Counter(), Counter()
    for req in generuj_zadania(LICZBA_ZADAN, SEED):
        if limiter.czy_dozwolone(req):
            przyjete[req.client_id] += 1
        else:
            odrzucone[req.client_id] += 1

    print(f"Wariant: sliding_window_log | Limit: {cfg.limit} żądań / {cfg.okno_s:g} s")
    for k in KLIENCI:
        print(f"Klient {k}: {przyjete[k]} zaakceptowanych, {odrzucone[k]} odrzucone (429)")


if __name__ == "__main__":
    main()