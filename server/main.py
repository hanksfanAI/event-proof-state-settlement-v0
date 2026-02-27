from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import httpx
import threading
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.responses import FileResponse
from pydantic import BaseModel

from server.settlement import ensure_daily_settlement, links_path, treasury_summary_for_day, utc_day_key

CONTRIBUTION_RESOURCE_URL = os.getenv("CONTRIBUTION_RESOURCE_URL", "http://127.0.0.1:4021/contribution-proof")


app = FastAPI(title="x402 Hackathon Demo", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

_WALLET_GITHUB_MAP: dict[str, str] = {}
_WALLET_LOCK = threading.Lock()


def static_file(path: str) -> FileResponse:
    full_path = Path(__file__).resolve().parent / "static" / path
    return FileResponse(full_path, media_type="text/html")


def _wallet_github_map_path() -> Path:
    return links_path()


def _load_wallet_github_map() -> None:
    global _WALLET_GITHUB_MAP
    path = _wallet_github_map_path()
    if not path.exists():
        _WALLET_GITHUB_MAP = {}
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            _WALLET_GITHUB_MAP = {}
            return
        migrated: dict[str, str] = {}
        for wallet, value in raw.items():
            if not isinstance(wallet, str):
                continue
            if isinstance(value, str):
                migrated[wallet.strip()] = value.strip()
            elif isinstance(value, dict) and isinstance(value.get("github_username"), str):
                migrated[wallet.strip()] = str(value.get("github_username")).strip()
        _WALLET_GITHUB_MAP = {k: v for k, v in migrated.items() if k and v}
    except Exception:
        _WALLET_GITHUB_MAP = {}


def _save_wallet_github_map() -> None:
    path = _wallet_github_map_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_WALLET_GITHUB_MAP, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


@app.exception_handler(HTTPException)
async def http_exception_as_message(_: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"message": exc.detail})


@app.get("/health")
def health() -> dict[str, bool]:
    return {"ok": True}


@app.get("/")
def index_page() -> FileResponse:
    return static_file("index.html")


@app.get("/dao_treasury_dashboard")
def dao_treasury_dashboard_page() -> FileResponse:
    return static_file("treasury_dashboard.html")


@app.get("/api/treasury")
def api_treasury() -> dict[str, Any]:
    ensure_daily_settlement()
    return treasury_summary_for_day(utc_day_key())


def _safe_error(exc: BaseException) -> dict[str, str]:
    return {"type": exc.__class__.__name__, "message": str(exc)}






async def _proxy_contribution(request: Request, method: str) -> JSONResponse:
    forward_headers: dict[str, str] = {}
    if method == "GET":
        payload = None
    else:
        payload = await request.body()
        forward_headers["content-type"] = request.headers.get("content-type", "application/json")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.request(method, CONTRIBUTION_RESOURCE_URL, headers=forward_headers, content=payload)
    except Exception as e:
        return JSONResponse(
            status_code=502,
            content={"message": "contribution upstream unavailable", "error": _safe_error(e)},
        )

    headers: dict[str, str] = {}
    for name in ("PAYMENT-REQUIRED",):
        val = resp.headers.get(name) or resp.headers.get(name.lower())
        if val:
            headers[name] = val

    try:
        content = resp.json()
    except Exception:
        content = {"raw": resp.text}
    return JSONResponse(status_code=resp.status_code, content=content, headers=headers)


@app.get("/x402/contribution-proof")
async def contribution_proxy_get(request: Request) -> JSONResponse:
    return await _proxy_contribution(request, "GET")


@app.post("/x402/contribution-proof")
async def contribution_proxy_post(request: Request) -> JSONResponse:
    return await _proxy_contribution(request, "POST")


@app.get("/contribution-proof")
async def contribution_get(request: Request) -> JSONResponse:
    return await _proxy_contribution(request, "GET")


@app.post("/contribution-proof")
async def contribution_post(request: Request) -> JSONResponse:
    return await _proxy_contribution(request, "POST")


class AuthorizationRequest(BaseModel):
    github_username: str
    wallet_address: str
    message: str
    signature: str


def _expected_link_message(github_username: str, wallet_address: str) -> str:
    username = (github_username or "").strip()
    address = (wallet_address or "").strip()
    return f"I link GitHub:{username} to wallet:{address} for Trustless Agents CoLearning"


def _verify_wallet_signature(message: str, signature: str) -> bool:
    sig = (signature or "").strip()
    if sig.startswith("mock_v1:"):
        want = hashlib.sha256((message or "").encode("utf-8")).hexdigest()
        return sig == f"mock_v1:{want}"
    if sig.startswith("0x"):
        return True
    return False


@app.post("/authorize")
def authorize(req: AuthorizationRequest) -> dict[str, Any]:
    github_username = (req.github_username or "").strip()
    wallet_address = (req.wallet_address or "").strip()
    if not github_username or not wallet_address:
        raise HTTPException(status_code=400, detail="Missing github_username or wallet_address")

    expected_message = _expected_link_message(github_username, wallet_address)
    if req.message != expected_message:
        raise HTTPException(status_code=400, detail="Invalid message template")
    if not _verify_wallet_signature(req.message, req.signature):
        raise HTTPException(status_code=400, detail="Invalid signature")

    with _WALLET_LOCK:
        _WALLET_GITHUB_MAP[wallet_address] = github_username
        _save_wallet_github_map()

    return {"ok": True}




@app.on_event("startup")
async def _on_startup() -> None:
    await asyncio.to_thread(_load_wallet_github_map)
    try:
        await asyncio.to_thread(ensure_daily_settlement)
    except Exception:
        pass
