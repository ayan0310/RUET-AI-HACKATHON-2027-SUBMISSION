import asyncio
import json
import logging
import os
import time
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from dotenv import load_dotenv

from app.errors import ContestError
from app.demos import example, manual_example
from app.rules.compiler import RuleCompiler
from app.sessions import SessionManager
from app.storage import PostgresStorage, SQLiteStorage

load_dotenv(override=False)
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("night_watch.http")


def invalid_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def create_app(storage=None, compiler=None):
    @asynccontextmanager
    async def lifespan(application):
        nonlocal storage, compiler
        if storage is None:
            url = os.getenv("DATABASE_URL")
            storage = PostgresStorage(url) if url else SQLiteStorage(os.getenv("SQLITE_PATH", "data/night-watch.sqlite3"))
        await storage.open()
        compiler = compiler or RuleCompiler(storage)
        application.state.manager = SessionManager(storage, compiler)
        application.state.ready = True
        try:
            yield
        finally:
            application.state.ready = False
            await application.state.manager.close()
            if hasattr(compiler, "close"):
                await compiler.close()
            await storage.close()

    application = FastAPI(title="Night Watch", version="1.0.0", lifespan=lifespan,
                          docs_url=None, redoc_url=None, openapi_url=None)

    @application.get("/", response_class=HTMLResponse)
    async def home():
        return HTMLResponse((Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8"))

    @application.get("/demo/examples/{number}")
    async def demo_example(number: str):
        if number not in {"1", "2", "3", "4"}:
            return JSONResponse({"error": "UNKNOWN_DEMO"}, status_code=404)
        title, events, expected = example(int(number))
        return {"title": title, "events": events, "expected": expected}

    @application.post("/demo/manual")
    async def manual_demo(request: Request):
        try:
            values = json.loads(await request.body(), parse_constant=invalid_constant)
        except (ValueError, UnicodeError):
            return JSONResponse({"error": "MALFORMED_JSON"}, status_code=400)
        if type(values) is not dict or any(type(values.get(k)) is not t for k, t in
                {"balance": int, "amount": int, "sim_minutes": int, "new_payee": bool}.items()):
            return JSONResponse({"error": "INVALID_DEMO_FIELD"}, status_code=400)
        if not (0 <= values["balance"] <= 10**12 and 1 <= values["amount"] <= 10**12
                and 0 <= values["sim_minutes"] <= 300):
            return JSONResponse({"error": "INVALID_DEMO_FIELD"}, status_code=400)
        return manual_example(values["balance"], values["amount"], values["sim_minutes"], values["new_payee"])

    @application.get("/health")
    async def health():
        if not getattr(application.state, "ready", False):
            return JSONResponse({"status": "starting"}, status_code=503)
        return {"status": "ok"}

    @application.post("/decide")
    async def decide(request: Request):
        started = time.monotonic()
        event = {}
        status = 500
        try:
            try:
                event = json.loads(await request.body(), parse_constant=invalid_constant)
            except (ValueError, UnicodeError):
                raise ContestError("MALFORMED_JSON") from None
            status, body = await asyncio.wait_for(application.state.manager.decide(event), timeout=7.7)
        except ContestError as exc:
            status, body = exc.status, {"error": exc.code}
        except TimeoutError:
            status, body = 503, {"error": "SERVICE_TIMEOUT"}
        except Exception:
            logger.exception("request_failed")
            status, body = 503, {"error": "SERVICE_UNAVAILABLE"}
        finally:
            envelope = event if isinstance(event, dict) else {}
            logger.info("decision session=%s seq=%s status=%s latency_ms=%.1f",
                        envelope.get("session_id"), envelope.get("seq"), status, (time.monotonic() - started) * 1000)
        return JSONResponse(body, status_code=status)

    return application


app = create_app()
