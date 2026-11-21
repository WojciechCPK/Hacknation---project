from abc import ABC, abstractmethod
from dataclasses import dataclass


class Request:
    """Pojedyncze żądanie HTTP od klienta."""

    def __init__(self, client_id: str, timestamp: float, path: str):
        self.client_id = client_id
        self.timestamp = timestamp
        self.path = path

    def __repr__(self) -> str:
        return f"Żądanie od {self.client_id} -> {self.path} @ t={self.timestamp:.4f}"


@dataclass
class RateLimiterConfig:
    """Parametry limitera: maks. `limit` żądań w oknie `okno_s` sekund."""
    limit: int
    okno_s: float

    def __post_init__(self):
        if self.limit <= 0:
            raise ValueError("limit musi być > 0")
        if self.okno_s <= 0:
            raise ValueError("okno_s musi być > 0")


class RateLimiter(ABC):
    """Abstrakcyjny limiter żądań."""

    def __init__(self, config: RateLimiterConfig):
        self.config = config

    @abstractmethod
    def czy_dozwolone(self, request: Request) -> bool:
        """Zwraca True, jeśli żądanie może zostać obsłużone."""

    @abstractmethod
    def pozostalo(self, client_id: str, teraz: float) -> int:
        """Ile żądań klient może jeszcze wysłać w bieżącym oknie."""