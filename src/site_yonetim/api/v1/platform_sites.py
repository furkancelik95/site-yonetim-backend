"""Platform: site yaşam döngüsü — backend #95 (A-ST-01, A-ST-04, C-23). **Yalnız platform
yöneticisi; başkası 404.**

- Pasife alma ön kontrolü: açık süreçlerin **sayıları** (borç/sakin verisi yok — docs/05 §5).
- Pasife alma: engelleyici süreç varsa 409 `deactivation_blocked`. Koşullar ürün kararı
  bekliyor (kararlar #4 — docs/12); varsayılan engelleyici. Veri silinmez; yeniden aktife alınır.
- Silme: yalnız hiç canlıya alınmamış site, adres eki yeniden yazılarak; **yumuşak silme**
  (finansal kayıt silinmez — docs/04 §8). Hepsi sitenin denetim kaydına yazılır.
"""

import datetime as dt
import uuid
from http import HTTPStatus
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from site_yonetim.api.deps import NowDep, PlatformAdminDep, SessionDep
from site_yonetim.api.schemas import Written
from site_yonetim.core.errors import ApiError, NotFoundError
from site_yonetim.db.tenancy import site_scope
from site_yonetim.domain.site_lifecycle import DeactivationCheck, SiteLifecycleError, can_delete
from site_yonetim.models import Site
from site_yonetim.services import site_lifecycle as svc

router = APIRouter(prefix="/platform/sites", tags=["platform"])

DECISION_NOTE = (
    "Pasife alma koşulları ürün kararı bekliyor (test notları kararlar #4). Şimdilik her açık "
    "süreç engelleyicidir; veri silinmez, site yeniden aktife alınabilir."
)


def _error(exc: SiteLifecycleError) -> ApiError:
    if exc.conflict:
        return ApiError(HTTPStatus.CONFLICT, exc.code, exc.message)
    fields = {exc.field: exc.message} if exc.field else None
    return ApiError(HTTPStatus.UNPROCESSABLE_ENTITY, exc.code, exc.message, fields)


async def _site(session: SessionDep, site_id: uuid.UUID) -> Site:
    """Silinmiş site de "yok"tur (404)."""
    site = await session.get(Site, site_id, with_for_update=True)
    if site is None or site.deleted_at is not None:
        raise NotFoundError("Site bulunamadı.")
    return site


class SiteLifecycleOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    lifecycle_status: Literal["setup", "live"]
    went_live_at: dt.datetime | None
    is_active: bool
    deactivated_at: dt.datetime | None
    deactivation_reason: str | None
    can_delete: bool

    @classmethod
    def of(cls, site: Site) -> SiteLifecycleOut:
        return cls(
            id=site.id,
            name=site.name,
            slug=site.slug,
            lifecycle_status=site.lifecycle_status,  # type: ignore[arg-type]
            went_live_at=site.went_live_at,
            is_active=site.deactivated_at is None,
            deactivated_at=site.deactivated_at,
            deactivation_reason=site.deactivation_reason,
            can_delete=can_delete(
                lifecycle_status=site.lifecycle_status, went_live_at=site.went_live_at
            ),
        )


class DeactivationCheckOut(BaseModel):
    key: str = Field(
        description="open_receivables · open_credits · cash_balances · unpaid_expenses · "
        "draft_charge_runs · pending_approvals · open_requests · pending_registrations"
    )
    label: str
    count: int
    blocking: bool = Field(description="sayı > 0 iken pasife almayı engeller")


class DeactivationPrecheckOut(BaseModel):
    site: SiteLifecycleOut
    can_deactivate: bool = Field(description="engelleyici süreç yok ve site aktif")
    checks: list[DeactivationCheckOut]
    decision_note: str = Field(description="ürün kararı bekleyen kural (kararlar #4)")


def _checks(items: list[DeactivationCheck]) -> list[DeactivationCheckOut]:
    return [
        DeactivationCheckOut(key=c.key, label=c.label, count=c.count, blocking=c.blocking)
        for c in items
    ]


@router.get("/{site_id}/deactivation-check", summary="Pasife alma ön kontrolü (sayılar)")
async def deactivation_check(
    site_id: uuid.UUID, _: PlatformAdminDep, session: SessionDep
) -> DeactivationPrecheckOut:
    site = await _site(session, site_id)
    with site_scope(site.id):
        checks = await svc.precheck(session)
    out = DeactivationPrecheckOut(
        site=SiteLifecycleOut.of(site),
        can_deactivate=site.deactivated_at is None and not any(c.blocks for c in checks),
        checks=_checks(checks),
        decision_note=DECISION_NOTE,
    )
    await session.rollback()  # satır kilidi bırakılsın
    return out


class SiteDeactivateIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class SiteActivateIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


@router.post("/{site_id}/deactivate", summary="Siteyi pasife al (veri silinmez)")
async def deactivate(
    site_id: uuid.UUID,
    body: SiteDeactivateIn,
    _: PlatformAdminDep,
    session: SessionDep,
    now: NowDep,
) -> Written[SiteLifecycleOut]:
    site = await _site(session, site_id)
    with site_scope(site.id):
        try:
            await svc.deactivate(session, site, reason=body.reason, now=now)
        except SiteLifecycleError as exc:
            raise _error(exc) from None
        out = SiteLifecycleOut.of(site)
        await session.commit()
    return Written(
        data=out,
        message=f"{site.name} pasife alındı. Kayıtlar korunur ve yalnız görüntülenebilir; "
        "otomatik tahakkuk ve gider işleri durdu. Yeniden aktife alınabilir.",
    )


@router.post("/{site_id}/activate", summary="Siteyi yeniden aktife al")
async def activate(
    site_id: uuid.UUID, body: SiteActivateIn, _: PlatformAdminDep, session: SessionDep
) -> Written[SiteLifecycleOut]:
    site = await _site(session, site_id)
    with site_scope(site.id):
        try:
            await svc.activate(session, site, reason=body.reason)
        except SiteLifecycleError as exc:
            raise _error(exc) from None
        out = SiteLifecycleOut.of(site)
        await session.commit()
    return Written(
        data=out,
        message=f"{site.name} yeniden aktif. Otomatik işler bir sonraki çalışmada kaldığı "
        "yerden devam eder.",
    )


class SiteDeleteIn(BaseModel):
    confirm_slug: str = Field(
        max_length=60, description="onay: sitenin adres ekini aynen yazın (ör. lale-evleri)"
    )
    reason: str = Field(min_length=3, max_length=500)


class SiteDeletedOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str = Field(description="silinmeden önceki adres eki (artık yeniden kullanılabilir)")
    deleted_at: dt.datetime


@router.post("/{site_id}/delete", summary="Kurulumdaki siteyi sil (yumuşak silme)")
async def delete_site(
    site_id: uuid.UUID, body: SiteDeleteIn, _: PlatformAdminDep, session: SessionDep, now: NowDep
) -> Written[SiteDeletedOut]:
    """Yalnız hiç canlıya alınmamış site (409 `site_live`); `confirm_slug` sitenin adres ekiyle
    aynı olmalı (422 `slug_mismatch`). Site her listeden ve erişimden düşer; kayıtlar
    (finansal dahil) silinmez, denetim kaydına yazılır. Ad ve adres eki yeniden kullanılabilir."""
    site = await _site(session, site_id)
    with site_scope(site.id):
        try:
            original_slug = await svc.delete_site(
                session, site, confirm_slug=body.confirm_slug, reason=body.reason, now=now
            )
        except SiteLifecycleError as exc:
            raise _error(exc) from None
        out = SiteDeletedOut(id=site.id, name=site.name, slug=original_slug, deleted_at=now)
        await session.commit()
    return Written(
        data=out,
        message=f"{site.name} silindi; platform listesinden ve kullanıcı menülerinden kalktı. "
        "Kayıtlar yasal saklama için arşivde tutulur.",
    )
