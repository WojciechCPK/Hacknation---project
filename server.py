# server.py - rate limiter jako bramka przed właściwym serwerem
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request as HttpRequest
from fastapi.responses import JSONResponse, Response

from limiters import SlidingWindowLogLimiter
from model import RateLimiterConfig, Request

UPSTREAM = "http://localhost:9000"   # adres właściwej aplikacji
# nagłówki, których nie wolno przekazywać 1:1 przez proxy
HOP = {"host", "connection", "keep-alive", "transfer-encoding", "te", "trailer",
       "upgrade", "proxy-authorization", "proxy-authenticate",
       "content-length", "content-encoding"}

limiter = SlidingWindowLogLimiter(RateLimiterConfig(limit=5, okno_s=10.0))


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(base_url=UPSTREAM, timeout=30)  # jeden klient na cały serwer
    yield
    await app.state.http.aclose()


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def rate_limit(http_req: HttpRequest, call_next):
    client_id = http_req.client.host if http_req.client else "unknown"
    teraz = time.monotonic()
    if not limiter.czy_dozwolone(Request(client_id, teraz, http_req.url.path)):
        return JSONResponse(status_code=429, content={"detail": "Too Many Requests"},
                            headers={"X-RateLimit-Remaining": "0"})
    response = await call_next(http_req)
    response.headers["X-RateLimit-Remaining"] = str(limiter.pozostalo(client_id, teraz))
    return response


@app.api_route("/{path:path}",
               methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])
async def proxy(path: str, request: HttpRequest):
    try:
        r = await request.app.state.http.request(
            request.method, "/" + path,
            params=request.query_params.multi_items(),
            headers={k: v for k, v in request.headers.items() if k.lower() not in HOP},
            content=await request.body(),
        )
    except httpx.RequestError:
        return JSONResponse(status_code=502, content={"detail": "Serwer docelowy nie odpowiada"})
    return Response(r.content, status_code=r.status_code,
                    headers={k: v for k, v in r.headers.items() if k.lower() not in HOP})