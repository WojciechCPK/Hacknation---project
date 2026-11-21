from collections import defaultdict, deque

from model import RateLimiter, RateLimiterConfig, Request


class SlidingWindowLogLimiter(RateLimiter):
    """
    Sliding Window Log: dla każdego klienta trzymamy log znaczników czasu
    zaakceptowanych żądań. Żądanie jest dozwolone, jeśli w ostatnich
    `okno_s` sekundach (licząc od jego timestampu) było mniej niż `limit` żądań.
    """

    def __init__(self, config: RateLimiterConfig):
        super().__init__(config)
        self._logi: dict[str, deque[float]] = defaultdict(deque)

    def _wyczysc(self, client_id: str, teraz: float) -> deque[float]:
        """Usuwa z logu wpisy starsze niż okno."""
        log = self._logi[client_id]
        granica = teraz - self.config.okno_s
        while log and log[0] <= granica:
            log.popleft()
        return log

    def czy_dozwolone(self, request: Request) -> bool:
        log = self._wyczysc(request.client_id, request.timestamp)
        if len(log) < self.config.limit:
            log.append(request.timestamp)
            return True
        return False

    def pozostalo(self, client_id: str, teraz: float) -> int:
        log = self._wyczysc(client_id, teraz)
        return max(0, self.config.limit - len(log))