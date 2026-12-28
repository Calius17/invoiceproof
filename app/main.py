"""FastAPI application entry point for invoiceproof."""

from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.documents import router as documents_router
from app.api.health import router as health_router
from app.api.records import router as records_router
from app.api.search import router as search_router
from app.config import get_settings
from app.parsing.sniff import UploadValidationError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="invoiceproof",
        version="0.1.0",
        description="AI-powered document intelligence API for invoices and receipts.",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Total-Pages"],
    )

    @app.exception_handler(UploadValidationError)
    async def upload_validation_handler(_request: Request, exc: UploadValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message}},
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(
        _request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        errors = exc.errors()
        first = errors[0] if errors else {}
        loc = ".".join(str(part) for part in first.get("loc", ()))
        msg = first.get("msg", "Invalid request parameters.")
        summary = f"{loc}: {msg}" if loc else msg
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": summary,
                }
            },
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "code" in exc.detail and "message" in exc.detail:
            payload = {"error": exc.detail}
        else:
            payload = {"error": {"code": f"HTTP_{exc.status_code}", "message": str(exc.detail)}}
        return JSONResponse(status_code=exc.status_code, content=payload)

    # Unauthenticated health endpoint (/health and /api/v1/health)
    app.include_router(health_router)
    app.include_router(health_router, prefix="/api/v1", include_in_schema=False)

    # Authenticated document, record, and search endpoints (root and /api/v1)
    app.include_router(documents_router)
    app.include_router(documents_router, prefix="/api/v1", include_in_schema=False)
    app.include_router(records_router)
    app.include_router(records_router, prefix="/api/v1", include_in_schema=False)
    app.include_router(search_router)
    app.include_router(search_router, prefix="/api/v1", include_in_schema=False)

    return app


app = create_app()
