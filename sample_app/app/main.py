"""ShopStack: the demo system AIOps Sentinel monitors.

One codebase, four roles chosen by SERVICE_NAME:
  payment-api, orders-api, auth-service, payment-gateway

Each service exposes real Prometheus metrics (/metrics), writes JSON logs to a
shared volume, and offers:
  /chaos/*  fault switches used by live-mode simulations (the faults are real:
            leaked DB connections, busy CPU threads, growing memory, ...)
  /admin/*  recovery endpoints called by AIOps Sentinel's allow-listed actions

Faults that represent persistent state (bad config, broken signing keys, a bad
release, network route, gateway outage) are stored on disk and survive a
container restart; process-level faults (leaks, runaway threads) do not.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import shutil
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import psutil
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

SERVICE = os.environ.get("SERVICE_NAME", "payment-api")
DB_URL = os.environ.get("SHOP_DB_URL", "postgresql+asyncpg://shop:shop@shop-db:5432/shop")
AUTH_URL = os.environ.get("AUTH_URL", "http://auth-service:8000")
PAYMENT_URL = os.environ.get("PAYMENT_URL", "http://payment-api:8000")
GATEWAY_URL = os.environ.get("GATEWAY_URL", "http://payment-gateway:8000")
LOG_DIR = Path(os.environ.get("LOG_DIR", "/var/log/shopstack"))
DATA_DIR = Path(os.environ.get("DATA_DIR", "/var/data"))
MEMORY_LIMIT_MB = float(os.environ.get("MEMORY_LIMIT_MB", "512"))
POOL_SIZE = 5
STATE_FILE = DATA_DIR / f"{SERVICE}-chaos.json"

# ------------------------------------------------------------------ logging (JSON lines)
LOG_DIR.mkdir(parents=True, exist_ok=True)
DATA_DIR.mkdir(parents=True, exist_ok=True)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
                           + f".{int(record.msecs):03d}Z", "service": SERVICE, "level": record.levelname,
                           "logger": record.name, "message": record.getMessage()})


log = logging.getLogger(SERVICE.replace("-", "_"))
log.setLevel(logging.INFO)
_handler = logging.FileHandler(LOG_DIR / f"{SERVICE}.log")
_handler.setFormatter(JsonFormatter())
log.addHandler(_handler)
_console = logging.StreamHandler()
_console.setFormatter(JsonFormatter())
log.addHandler(_console)

# ------------------------------------------------------------------ metrics
REQUESTS = Counter("shop_http_requests_total", "HTTP requests", ["service", "route", "status"])
LATENCY = Histogram("shop_http_request_duration_seconds", "HTTP latency", ["service", "route"],
                    buckets=(0.025, 0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 8, 12))
CPU = Gauge("shop_process_cpu_percent", "Process CPU utilisation (% of one core; a Python process is GIL-bound to ~1 core)", ["service"])
MEMORY = Gauge("shop_process_memory_percent", "RSS as % of the container memory limit", ["service"])
DISK = Gauge("shop_disk_used_percent", "Used % of the data volume", ["service"])
POOL_IN_USE = Gauge("shop_db_pool_in_use", "Checked-out DB connections", ["service"])
POOL_SIZE_G = Gauge("shop_db_pool_size", "DB pool size", ["service"])
DB_UP = Gauge("shop_db_up", "Last DB ping succeeded (1/0)", ["service"])
DB_PING = Gauge("shop_db_ping_ms", "Last DB ping latency in ms", ["service"])
VERSION = Gauge("shop_app_version_info", "Running version", ["service", "version"])


# ------------------------------------------------------------------ chaos state
class Chaos:
    PERSISTENT = {"config_error", "auth_keys_broken", "bad_release", "network_partition", "gateway_down", "fallback"}

    def __init__(self) -> None:
        self.flags: dict[str, Any] = {}
        self.leaked: list[Any] = []
        self.memory: list[bytearray] = []
        self.cpu_stop = threading.Event()
        self.cpu_threads: list[threading.Thread] = []
        self.version = "v2.4.0"
        self.workers = 8
        self.load()

    def load(self) -> None:
        if STATE_FILE.exists():
            data = json.loads(STATE_FILE.read_text())
            self.flags = {k: v for k, v in data.get("flags", {}).items() if k in self.PERSISTENT}
            self.version = data.get("version", "v2.4.0")

    def save(self) -> None:
        persistent = {k: v for k, v in self.flags.items() if k in self.PERSISTENT}
        STATE_FILE.write_text(json.dumps({"flags": persistent, "version": self.version}))

    def on(self, name: str) -> bool:
        return bool(self.flags.get(name))

    def start_cpu_burn(self) -> None:
        self.cpu_stop.clear()

        def burn() -> None:
            while not self.cpu_stop.is_set():
                sum(i * i for i in range(20000))

        for _ in range(2):
            t = threading.Thread(target=burn, daemon=True)
            t.start()
            self.cpu_threads.append(t)


chaos = Chaos()
engine: AsyncEngine | None = None
_session_cache_ok = True
_process = psutil.Process()


def make_engine() -> AsyncEngine:
    return create_async_engine(DB_URL, pool_size=POOL_SIZE, max_overflow=0, pool_timeout=5, pool_pre_ping=True)


async def db_query() -> None:
    """One short query through the pool; honours the network-partition fault."""
    assert engine is not None
    if chaos.on("network_partition"):
        await asyncio.sleep(0.05)
        raise ConnectionError('psycopg.OperationalError: connection to server at "shop-db" (10.0.3.5), port 5432 '
                              "failed: No route to host")
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))


async def sampler() -> None:
    """Refresh resource gauges and the DB ping every 5 seconds."""
    _process.cpu_percent(None)
    while True:
        await asyncio.sleep(5)
        CPU.labels(SERVICE).set(min(100.0, _process.cpu_percent(None)))
        rss_mb = _process.memory_info().rss / 1024 / 1024
        MEMORY.labels(SERVICE).set(min(100.0, 100 * rss_mb / MEMORY_LIMIT_MB))
        usage = shutil.disk_usage(DATA_DIR)
        DISK.labels(SERVICE).set(100 * usage.used / usage.total)
        if engine is not None:
            POOL_IN_USE.labels(SERVICE).set(engine.pool.checkedout())  # type: ignore[attr-defined]
            POOL_SIZE_G.labels(SERVICE).set(POOL_SIZE)
            t0 = time.perf_counter()
            try:
                await asyncio.wait_for(db_query(), timeout=3)
                DB_UP.labels(SERVICE).set(1)
                DB_PING.labels(SERVICE).set((time.perf_counter() - t0) * 1000)
            except Exception:
                DB_UP.labels(SERVICE).set(0)
        VERSION.clear()
        VERSION.labels(SERVICE, chaos.version).set(1)
        if chaos.on("disk_fill"):
            fill_disk_step()


def fill_disk_step() -> None:
    usage = shutil.disk_usage(DATA_DIR)
    if usage.free < 8 * 1024 * 1024:
        log.error("OSError: [Errno 28] No space left on device: '/var/log/orders/app.log'")
        return
    (DATA_DIR / "junk").mkdir(exist_ok=True)
    with open(DATA_DIR / "junk" / f"debug-{time.time_ns()}.log", "wb") as fh:
        fh.write(os.urandom(min(12 * 1024 * 1024, usage.free - 6 * 1024 * 1024)))
    pct = 100 * (usage.used / usage.total)
    if pct > 85:
        log.warning(f"Disk usage at {pct:.0f}% on /var")


@asynccontextmanager
async def lifespan(app: FastAPI):  # type: ignore[no-untyped-def]
    global engine
    if SERVICE != "payment-gateway":
        engine = make_engine()
    log.info(f"Starting {SERVICE} version {chaos.version}")
    task = asyncio.create_task(sampler())
    yield
    task.cancel()
    chaos.cpu_stop.set()
    if engine is not None:
        await engine.dispose()


app = FastAPI(title=f"ShopStack {SERVICE}", lifespan=lifespan)
_semaphore = asyncio.Semaphore(chaos.workers)


@app.middleware("http")
async def observe(request: Request, call_next):  # type: ignore[no-untyped-def]
    route = request.url.path
    if route in {"/metrics", "/health"} or route.startswith(("/chaos", "/admin")):
        return await call_next(request)
    t0 = time.perf_counter()
    status = 500
    try:
        async with _semaphore:
            response = await call_next(request)
        status = response.status_code
        return response
    except Exception as exc:  # unhandled errors become 500s with a logged message
        log.error(str(exc))
        return JSONResponse({"error": "internal"}, status_code=500)
    finally:
        elapsed = time.perf_counter() - t0
        REQUESTS.labels(SERVICE, route, str(status)).inc()
        LATENCY.labels(SERVICE, route).observe(elapsed)
        if status >= 500:
            log.error(f"{request.method} {route} {status} Internal Server Error in {elapsed * 1000:.0f}ms")
        elif elapsed > 1.0:
            log.warning(f"{request.method} {route} {status} slow response in {elapsed * 1000:.0f}ms")


@app.get("/metrics")
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"service": SERVICE, "status": "ok", "version": chaos.version,
            "flags": sorted(k for k, v in chaos.flags.items() if v)}


# ------------------------------------------------------------------ business endpoints
@app.post("/v1/token/validate")
async def validate_token() -> dict[str, Any]:  # auth-service
    if chaos.on("auth_keys_broken"):
        log.error("JWT signature verification failed: key id 'k-2026-11' not found in JWKS")
        raise HTTPException(401, "invalid token")
    if chaos.on("slow_cache") or not _session_cache_ok:
        delay = random.uniform(1.2, 2.4)
        log.warning(f"Session cache unavailable, falling back to database lookup ({delay * 1000:.0f} ms)")
        await asyncio.sleep(delay)
    await db_query()
    return {"valid": True}


@app.post("/v1/charges")
async def charge() -> dict[str, Any]:  # payment-gateway
    if chaos.on("gateway_down"):
        await asyncio.sleep(8)
    await asyncio.sleep(random.uniform(0.15, 0.4))
    return {"status": "captured"}


@app.post("/v1/pay")
async def pay() -> dict[str, Any]:  # payment-api
    if chaos.on("config_error"):
        log.error("ConfigError: missing required key 'PAYMENT_CURRENCY_MAP' in /etc/payment/payment.yaml")
        raise HTTPException(500, "configuration error")
    if chaos.version == "v2.4.1" and random.random() < 0.4:
        log.error("AttributeError: 'NoneType' object has no attribute 'card_token' (payment/handlers.py:212, "
                  "build v2.4.1)")
        raise HTTPException(500, "internal error")
    if chaos.on("pool_leak") and engine is not None:
        try:
            conn = await engine.connect()  # deliberately never returned to the pool
            chaos.leaked.append(conn)
        except Exception as exc:
            log.error(f"sqlalchemy.exc.TimeoutError: QueuePool limit of size {POOL_SIZE} overflow 0 reached, "
                      f"connection timed out, timeout 5.00 ({type(exc).__name__})")
            raise HTTPException(500, "database unavailable") from exc
    try:
        await db_query()
    except ConnectionError as exc:
        log.error(str(exc))
        raise HTTPException(500, "database unreachable") from exc
    async with httpx.AsyncClient(timeout=5.0) as client:
        t0 = time.perf_counter()
        auth = await client.post(f"{AUTH_URL}/v1/token/validate")
        took = (time.perf_counter() - t0) * 1000
        if took > 1000:
            log.warning(f"Upstream auth-service responded in {took:.0f} ms (budget 1000 ms)")
        if auth.status_code == 401:
            log.error("auth-service rejected service token: 401 Unauthorized")
            raise HTTPException(500, "authentication failed")
        if not chaos.on("fallback"):
            try:
                await client.post(f"{GATEWAY_URL}/v1/charges")
            except httpx.ReadTimeout as exc:
                log.error("httpx.ReadTimeout: payment-gateway did not respond within 5.0s (POST /v1/charges)")
                raise HTTPException(500, "gateway timeout") from exc
    return {"status": "paid"}


@app.get("/v1/orders")
async def orders() -> dict[str, Any]:  # orders-api
    if chaos.on("memory_leak"):
        chaos.memory.append(bytearray(256 * 1024))
        rss = _process.memory_info().rss / 1024 / 1024
        if rss / MEMORY_LIMIT_MB > 0.75:
            log.warning(f"GC pause {random.randint(400, 1200)}ms, heap usage {100 * rss / MEMORY_LIMIT_MB:.0f}%")
        if rss / MEMORY_LIMIT_MB > 0.9:
            log.error("MemoryError: unable to allocate buffer for response cache")
            raise HTTPException(500, "out of memory")
    if chaos.on("cpu_burn") and random.random() < 0.3:
        log.warning("Worker heartbeat delayed 2.1s - event loop blocked")
    if chaos.on("disk_fill") and shutil.disk_usage(DATA_DIR).free < 8 * 1024 * 1024:
        log.error("OSError: [Errno 28] No space left on device: '/var/log/orders/app.log'")
        raise HTTPException(500, "disk full")
    await db_query()
    if random.random() < 0.3:
        async with httpx.AsyncClient(timeout=6.0) as client:
            r = await client.post(f"{PAYMENT_URL}/v1/pay")
            if r.status_code >= 500:
                log.warning(f"payment-api returned HTTP {r.status_code} for order ord_{random.randint(10000, 99999)}")
    return {"orders": []}


# ------------------------------------------------------------------ chaos switches (live simulations)
@app.post("/chaos/{fault}")
async def inject(fault: str) -> dict[str, Any]:
    allowed = {"config_error", "pool_leak", "cpu_burn", "memory_leak", "slow_cache", "auth_keys_broken",
               "disk_fill", "network_partition", "gateway_down", "bad_release"}
    if fault not in allowed:
        raise HTTPException(404, "unknown fault")
    chaos.flags[fault] = True
    if fault == "cpu_burn":
        chaos.start_cpu_burn()
    if fault == "bad_release":
        chaos.version = "v2.4.1"
        log.info(f"Starting {SERVICE} version v2.4.1 (build 1187)")
    if fault == "config_error":
        log.info("Configuration reloaded from /etc/payment/payment.yaml (sha 7f3a9c)")
    chaos.save()
    return {"service": SERVICE, "fault": fault, "active": True}


@app.post("/chaos-reset")
async def chaos_reset() -> dict[str, Any]:
    await clear_all()
    return {"service": SERVICE, "reset": True}


async def clear_all() -> None:
    chaos.flags.clear()
    chaos.cpu_stop.set()
    chaos.memory.clear()
    for conn in chaos.leaked:
        await conn.close()
    chaos.leaked.clear()
    chaos.version = "v2.4.0"
    shutil.rmtree(DATA_DIR / "junk", ignore_errors=True)
    chaos.save()


# ------------------------------------------------------------------ recovery endpoints (allow-listed actions)
@app.post("/admin/cache/clear")
async def clear_cache() -> dict[str, Any]:
    global _session_cache_ok
    chaos.flags.pop("slow_cache", None)
    _session_cache_ok = True
    return {"ok": True, "detail": f"{SERVICE} cache cleared"}


@app.post("/admin/db-pool/reset")
async def reset_pool() -> dict[str, Any]:
    global engine
    chaos.flags.pop("pool_leak", None)
    for conn in chaos.leaked:
        try:
            await conn.close()
        except Exception:
            pass
    chaos.leaked.clear()
    if engine is not None:
        await engine.dispose()
        engine = make_engine()
    return {"ok": True, "detail": f"{SERVICE} connection pool reset"}


SCRIPTS = {
    "restore_config": "config_error",
    "rotate_signing_key": "auth_keys_broken",
    "reset_network_route": "network_partition",
    "enable_payment_fallback": None,
    "cleanup_disk": "disk_fill",
}


@app.post("/admin/scripts/{name}")
async def run_script(name: str) -> dict[str, Any]:
    if name not in SCRIPTS:
        raise HTTPException(404, "unknown script")
    flag = SCRIPTS[name]
    if flag:
        chaos.flags.pop(flag, None)
    if name == "enable_payment_fallback":
        chaos.flags["fallback"] = True
    if name == "cleanup_disk":
        shutil.rmtree(DATA_DIR / "junk", ignore_errors=True)
    chaos.save()
    return {"ok": True, "detail": f"script {name} completed on {SERVICE}"}


@app.post("/admin/version/{version}")
async def set_version(version: str) -> dict[str, Any]:
    if version not in {"v2.4.0", "v2.4.1", "v2.3.2"}:
        raise HTTPException(400, "unknown version")
    chaos.version = version
    chaos.save()
    log.info(f"Starting {SERVICE} version {version}")
    return {"ok": True, "detail": f"{SERVICE} now running {version}"}


@app.post("/admin/workers/{count}")
async def set_workers(count: int) -> dict[str, Any]:
    """'Scaling' in the local demo: change request concurrency (Compose replicas can't be changed at runtime)."""
    global _semaphore
    if not 1 <= count <= 32:
        raise HTTPException(400, "count out of range")
    chaos.workers = count
    _semaphore = asyncio.Semaphore(count)
    if chaos.on("cpu_burn"):
        chaos.flags.pop("cpu_burn", None)
        chaos.cpu_stop.set()
    return {"ok": True, "detail": f"{SERVICE} concurrency set to {count} workers"}
