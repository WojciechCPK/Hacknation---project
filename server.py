# Uruchomienie:  uv run uvicorn server:app --reload
import time

from fastapi import FastAPI, Request as HttpRequest
from fastapi.responses import JSONResponse

from limiters import SlidingWindowLogLimiter
from model import RateLimiterConfig, Request

app = FastAPI()
limiter = SlidingWindowLogLimiter(RateLimiterConfig(limit=5, okno_s=10.0))


@app.middleware("http")
async def rate_limit(http_req: HttpRequest, call_next):
    client_id = http_req.client.host if http_req.client else "unknown"
    teraz = time.monotonic()
    req = Request(client_id, teraz, http_req.url.path)

    if not limiter.czy_dozwolone(req):
        return JSONResponse(
            status_code=429,
            content={"detail": "Too Many Requests"},
            headers={"X-RateLimit-Remaining": "0"},
        )

    response = await call_next(http_req)
    response.headers["X-RateLimit-Remaining"] = str(limiter.pozostalo(client_id, teraz))
    return response


@app.get("/api/dane")
async def dane():
    return {"dane": "ok"}