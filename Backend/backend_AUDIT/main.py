"""Platform_Audit API (:8190). Run: uvicorn backend_AUDIT.main:create_app --factory --port 8190"""
from __future__ import annotations

import hmac
import os
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from sqlmodel import Session, text

from . import __version__
from .schemas import IngestRequest
from .store import Store

UI = Path(__file__).resolve().parents[2] / "Frontend" / "frontend_AUDIT" / "index.html"


def create_app(store: Store | None = None, service_token: str | None = None) -> FastAPI:
    store = store or Store()
    token = service_token if service_token is not None else os.environ.get("AUDIT_SERVICE_TOKEN")
    sdk_reports: dict[str, dict] = {}
    app = FastAPI(title="Platform_Audit", version=__version__)
    app.state.store = store

    def require_service(x_service_token: str | None = Header(default=None)):
        if not token:  # degrade loudly: never run open
            raise HTTPException(503, "AUDIT_SERVICE_TOKEN is not configured")
        if not x_service_token or not hmac.compare_digest(x_service_token, token):
            raise HTTPException(401, "invalid service token")

    @app.get("/health")
    def health():
        return {"status": "ok", "module": "audit", "version": __version__}

    @app.get("/v1/deps")
    def deps():
        try:
            with Session(store.engine) as s:
                s.exec(text("select 1"))
            db = {"name": "database", "ok": True}
        except Exception as e:  # noqa: BLE001
            db = {"name": "database", "ok": False, "detail": repr(e)}
        rows = [db, {"name": "service_auth", "ok": bool(token),
                     "detail": None if token else "AUDIT_SERVICE_TOKEN not set; ingest disabled"}]
        for mod, r in sorted(sdk_reports.items()):
            bad = r.get("dropped", 0) > 0 or r.get("breaker") not in (None, "closed", "none")
            rows.append({"name": f"sdk:{mod}", "ok": not bad, "detail": r})
        return {"status": "ok" if all(r["ok"] for r in rows) else "degraded", "deps": rows}

    @app.post("/v1/ingest", dependencies=[Depends(require_service)])
    def ingest(req: IngestRequest):
        if req.sdk and req.sdk.get("module"):
            sdk_reports[str(req.sdk["module"])] = req.sdk
        return store.ingest(req.records)

    @app.get("/v1/verify", dependencies=[Depends(require_service)])
    def verify(trace_id: str | None = None):
        breaks = store.verify_chain(trace_id)
        return {"intact": not breaks, "breaks": breaks}

    @app.get("/v1/traces", dependencies=[Depends(require_service)])
    def traces(limit: int = 100):
        return store.list_traces(min(limit, 500))

    @app.get("/v1/traces/{trace_id}", dependencies=[Depends(require_service)])
    def trace(trace_id: str):
        t = store.get_trace(trace_id)
        if t is None:
            raise HTTPException(404, "unknown trace")
        return t

    @app.get("/", include_in_schema=False)
    def ui():
        return FileResponse(UI)

    return app
