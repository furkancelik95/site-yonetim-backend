"""Site bilgisi — `GET /sites/{slug}` (docs/06 §2.4): site + açık modüller + kullanıcının
o sitedeki izinleri. Erişimi olmayan kullanıcı 404 alır.

Yaşam döngüsü (backend #95, C-17/C-22): kurulum durumu ve kurulumdaki sitede ilerleme özeti
(sayılar + sıradaki adımın etiketi) modül izni gerektirmeden döner; kontrol listesinin ayrıntı
metni (bölüm adları vb.) yalnız `GET …/setup`'ta (`modules.manage`)."""

import datetime as dt
import uuid
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from site_yonetim.api.deps import SiteContextDep, TodayDep
from site_yonetim.api.v1.me import RoleGrantOut, ScopedPermissionOut
from site_yonetim.domain.access import AccessMode
from site_yonetim.domain.invitations import SiteLifecycle
from site_yonetim.domain.site_lifecycle import setup_progress
from site_yonetim.services import setup as setup_svc

router = APIRouter(prefix="/sites", tags=["site"])


class SetupStepOut(BaseModel):
    key: str
    label: str
    link: str | None = Field(description="ilgili ekran: `/s/{slug}/{link}`")


class SiteSetupOut(BaseModel):
    """Kurulum ilerlemesi — yalnız sayılar ve sıradaki adım; ayrıntı `GET …/setup`'ta."""

    ready: bool = Field(description="zorunlu maddelerin hepsi tamam (canlıya alınabilir)")
    completed: int
    total: int
    required_completed: int
    required_total: int
    next_step: SetupStepOut | None = Field(
        description="ilk eksik zorunlu madde (yoksa isteğe bağlı)"
    )


class SiteResponse(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    property_kind: str
    city: str | None
    district: str | None
    role: str = Field(description="ana rol (en üst düzey) — geriye uyum")
    roles: list[RoleGrantOut] = Field(description="şu an etkin bütün roller (P18)")
    permissions: list[str] = Field(description="tesis geneli + blokla sınırlı izinler (birleşim)")
    scoped_permissions: list[ScopedPermissionOut]
    modules: list[str]
    access_mode: AccessMode = Field(
        description="member · support_session (destek oturumu) · view_as (sakin olarak "
        "görüntüleme; istek `X-View-As-Session` başlığıyla)"
    )
    read_only: bool = Field(
        description="salt okunur: yazma istekleri 403 `read_only` (pasif sitede `site_inactive`)"
    )
    access_ends_at: dt.datetime | None = Field(description="oturumun bitişi (salt okunur erişim)")
    view_as_person_name: str | None = Field(description="görüntülenen sakinin adı (view_as)")
    lifecycle_status: Literal["setup", "live"] = Field(
        description="setup: kurulumda (sakin daveti kapalı) · live: canlı"
    )
    went_live_at: dt.datetime | None
    is_active: bool = Field(description="false: site pasif — yazma istekleri 403 `site_inactive`")
    deactivated_at: dt.datetime | None
    setup: SiteSetupOut | None = Field(
        description="yalnız kurulumdaki sitede: ilerleme ve sıradaki adım (modül izni gerekmez)"
    )


async def _setup(ctx: SiteContextDep, today: dt.date) -> SiteSetupOut | None:
    if ctx.site.lifecycle_status != SiteLifecycle.SETUP.value:
        return None
    progress = setup_progress(await setup_svc.checklist(ctx.session, ctx.site, today))
    step = progress.next_step
    return SiteSetupOut(
        ready=progress.ready,
        completed=progress.completed,
        total=progress.total,
        required_completed=progress.required_completed,
        required_total=progress.required_total,
        next_step=SetupStepOut(key=step.key, label=step.label, link=step.link) if step else None,
    )


@router.get("/{slug}", summary="Site bilgisi, açık modüller ve izinler")
async def get_site(ctx: SiteContextDep, today: TodayDep) -> SiteResponse:
    site = ctx.site
    inactive = site.deactivated_at is not None
    return SiteResponse(
        id=site.id,
        name=site.name,
        slug=site.slug,
        property_kind=site.property_kind,
        city=site.city,
        district=site.district,
        role=ctx.access.role,
        roles=[RoleGrantOut.of(g) for g in ctx.access.roles],
        permissions=sorted(p.value for p in ctx.access.usable_permissions),
        scoped_permissions=[
            ScopedPermissionOut(permission=p.value, block_ids=sorted(blocks))
            for p, blocks in sorted(ctx.access.scoped.items())
        ],
        modules=sorted(m.value for m in ctx.modules),
        access_mode=ctx.access.mode,
        read_only=ctx.access.read_only or inactive,
        access_ends_at=ctx.access.ends_at,
        view_as_person_name=ctx.view_as_person_name,
        lifecycle_status=site.lifecycle_status,  # type: ignore[arg-type]
        went_live_at=site.went_live_at,
        is_active=not inactive,
        deactivated_at=site.deactivated_at,
        setup=await _setup(ctx, today),
    )
