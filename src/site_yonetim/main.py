"""Uygulama fabrikası. Çalıştırma: `uvicorn site_yonetim.main:app`."""

import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from site_yonetim.api.v1.finance_common import finance_error
from site_yonetim.api.v1.router import API_V1_PREFIX, api_router
from site_yonetim.core.config import Environment, Settings, get_settings
from site_yonetim.core.errors import ApiError, api_error_response, install_error_handlers
from site_yonetim.core.logging import configure_logging
from site_yonetim.core.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
)
from site_yonetim.db.session import create_engine_from_settings, create_session_factory
from site_yonetim.domain.files import MAX_FILE_BYTES
from site_yonetim.domain.finance import FinanceRuleError
from site_yonetim.seed.demo import seed_demo
from site_yonetim.services.approvals import ApprovalError
from site_yonetim.services.channels import channels_from_settings
from site_yonetim.services.imports import MAX_UPLOAD_BYTES

logger = logging.getLogger(__name__)

OPENAPI_URL = f"{API_V1_PREFIX}/openapi.json"
DOCS_URL = f"{API_V1_PREFIX}/docs"

# JSON istekleri için 1 MB bol bol yeter; Excel yüklemesine dosya + multipart payı.
MAX_BODY_BYTES = 1024 * 1024
_UPLOAD_LIMITS = (
    (re.compile(rf"{API_V1_PREFIX}/sites/[^/]+/imports/units"), MAX_UPLOAD_BYTES + 64 * 1024),
    (re.compile(rf"{API_V1_PREFIX}/sites/[^/]+/bank-imports$"), MAX_UPLOAD_BYTES + 64 * 1024),
    (re.compile(rf"{API_V1_PREFIX}/sites/[^/]+/expenses"), MAX_FILE_BYTES + 64 * 1024),
    (re.compile(rf"{API_V1_PREFIX}/sites/[^/]+/documents$"), MAX_FILE_BYTES + 64 * 1024),
    # Satın alma belgeleri: teklif, kabul fotoğrafı/irsaliye, fatura; tedarikçi teklif belgesi
    (
        re.compile(
            rf"{API_V1_PREFIX}/sites/[^/]+/(purchase-quotes|purchase-receipts|vendor-invoices)/[^/]+/file"
        ),
        MAX_FILE_BYTES + 64 * 1024,
    ),
    (re.compile(rf"{API_V1_PREFIX}/public/quote-links/[^/]+/file"), MAX_FILE_BYTES + 64 * 1024),
)


def warm_routes(app: FastAPI) -> int:
    """Yönlendirme bağlamını açılışta kurar; kurulan alt yönlendirici sayısını döner.

    FastAPI (0.14x) iç içe yönlendiricilerin uç bağımlılık ağacını ilk eşleşen istekte tembel
    kurar; 360+ uçta bu, her sürecin ilk site isteğine ~1 sn (yavaş makinede 2–3 sn) ekliyordu
    (test raporu #6: raporlar ilk açılışta 3+ sn). Sonuç FastAPI'nin kendi alanlarında kalır —
    yeni önbellek yok. İç API'dir: yöntemler yoksa (sürüm değişti) sessizce hiçbir şey yapmaz.
    """
    count = 0
    stack: list[object] = list(app.router.routes)
    while stack:
        route = stack.pop()
        candidates = getattr(route, "effective_candidates", None)
        if not callable(candidates):
            continue
        stack.extend(candidates())
        low_priority = getattr(route, "effective_low_priority_routes", None)
        if callable(low_priority):
            low_priority()
        count += 1
    return count


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Veritabanı tanımlıysa motor açılışta kurulur, kapanışta bırakılır."""
    settings: Settings = app.state.settings
    if settings.environment is not Environment.TEST:  # testler her seferinde uygulama kurar
        warm_routes(app)
    if settings.database_url is not None:
        engine = create_engine_from_settings(settings)
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        if settings.demo_data_allowed:  # yalnız development + SEED_DEMO_DATA=true
            try:
                await seed_demo(settings, app.state.session_factory)
            except Exception:
                logger.exception("Demo verisi yüklenemedi (göçler çalıştırıldı mı?)")
    try:
        yield
    finally:
        if app.state.engine is not None:
            await app.state.engine.dispose()


async def _finance_rule_error(_: Request, error: Exception) -> JSONResponse:
    return api_error_response(finance_error(cast(FinanceRuleError, error)))


async def _approval_error(_: Request, error: Exception) -> JSONResponse:
    exc = cast(ApprovalError, error)
    return api_error_response(ApiError(exc.status, exc.code, exc.message))


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    docs_enabled = settings.api_docs_enabled
    app = FastAPI(
        title="Site Yönetim API",
        version="0.1.0",
        # Frontend tipleri OpenAPI şemasından üretir (docs/06-api-sozlesmesi.md).
        openapi_url=OPENAPI_URL if docs_enabled else None,
        docs_url=DOCS_URL if docs_enabled else None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        lifespan=_lifespan,
    )
    app.state.settings = settings
    app.state.engine = None
    app.state.session_factory = None
    app.state.channels = channels_from_settings(settings)

    install_error_handlers(app)
    # Finans kuralı (ör. dönem kilidi `period_locked`) her uçta aynı yanıta çevrilir; uç kendisi
    # yakalamasa da (aktarım geri alma, ücretli hizmet, tadilat depozitosu) 409/422 döner.
    app.add_exception_handler(FinanceRuleError, _finance_rule_error)
    # Onay mekanizması hatası (ör. `no_eligible_approver`: adımı onaylayacak başka kullanıcı yok)
    # onaya bağlı her akışta aynı biçimde döner; uç kendisi yakalamasa da 500 olmaz.
    app.add_exception_handler(ApprovalError, _approval_error)
    app.include_router(api_router)

    # Sıra: en son eklenen en dışta çalışır.
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=MAX_BODY_BYTES, overrides=_UPLOAD_LIMITS)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,  # yenileme jetonu httpOnly çerezde (docs/05-yetki.md §8)
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Idempotency-Key",
            "X-Request-ID",
            "X-View-As-Session",  # sakin olarak görüntüleme (PLT-12)
        ],
        expose_headers=["X-Request-ID"],
        max_age=600,
    )
    app.add_middleware(
        SecurityHeadersMiddleware,
        hsts=settings.is_production,
        docs_paths=frozenset({DOCS_URL}),
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)
    app.add_middleware(RequestContextMiddleware)
    return app


app = create_app()
