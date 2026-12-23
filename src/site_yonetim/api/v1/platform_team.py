"""Platform ekibi — kullanıcılar, roller, destek personelinin site ataması (test notları B-PY-01,
B-MF-02, B-MF-03; backend #102). **Platform ekibi dışı 404**; ekip içinde
`platform.users.manage` (platform yöneticisi) yoksa 403. Rol kataloğu her ekip üyesine açık.

- Yeni ekip üyesi davetle açılır (P16c): 72 saatlik tek kullanımlık bağlantı; **parola yanıtta
  dönmez**. Önizleme bağlantısı yalnız test gelen kutusu açıkken (`preview_url`).
- Rol izinleri `domain/platform_team.py`'de; uçlar rol adına değil izne bakar.
- Site ataması kiracı verisidir: okuma bilinçli `all_sites_scope()`, yazma o sitenin kapsamında.
"""

import datetime as dt
import uuid
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field

from site_yonetim.api.deps import (
    ChannelsDep,
    FactoryDep,
    NowDep,
    PlatformActor,
    PlatformMemberDep,
    SessionDep,
    SettingsDep,
    client_ip,
    require_platform,
    user_agent,
)
from site_yonetim.api.schemas import Page, PageParams, Written
from site_yonetim.api.v1.members import MemberInvitationOut
from site_yonetim.core.config import Settings
from site_yonetim.core.errors import ApiError, NotFoundError
from site_yonetim.db.tenancy import all_sites_scope
from site_yonetim.domain.platform_team import (
    PERMISSION_LABELS,
    PLATFORM_ROLES,
    PlatformPermission,
    PlatformRole,
)
from site_yonetim.domain.support import TicketKind
from site_yonetim.models import Site, User
from site_yonetim.services import platform_team as svc
from site_yonetim.services import support as support_svc
from site_yonetim.services import user_invitations
from site_yonetim.services.auth_events import Client
from site_yonetim.services.channels import Channels

router = APIRouter(prefix="/platform", tags=["platform ekibi"])
Paging = Annotated[PageParams, Depends()]
TeamManager = Annotated[PlatformActor, Depends(require_platform(PlatformPermission.USERS_MANAGE))]


def _error(exc: svc.TeamRuleError) -> ApiError:
    if exc.code == "not_found":
        return NotFoundError(exc.message)
    if exc.field:
        return ApiError(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "validation_error",
            exc.message,
            {exc.field: exc.message},
        )
    return ApiError(HTTPStatus.CONFLICT, exc.code, exc.message)


# --- Rol kataloğu ---------------------------------------------------------------------------


class PlatformPermissionOut(BaseModel):
    key: PlatformPermission
    description: str


class PlatformRoleOut(BaseModel):
    key: PlatformRole
    name: str
    description: str
    permissions: list[PlatformPermissionOut]
    ticket_kinds: list[TicketKind] | None = Field(
        description="yalnız bu bilet türleri (A-DS-01); null: bütün türler"
    )
    site_scoped: bool = Field(description="biletleri yalnız atandığı sitelerde görür (B-MF-03)")


@router.get("/roles", summary="Platform ekibi rolleri ve izinleri")
async def list_roles(_: PlatformMemberDep) -> list[PlatformRoleOut]:
    """Sabit, kısa katalog (sayfalanmaz)."""
    return [
        PlatformRoleOut(
            key=role.key,
            name=role.name,
            description=role.description,
            permissions=[
                PlatformPermissionOut(key=p, description=PERMISSION_LABELS[p])
                for p in PlatformPermission
                if p in role.permissions
            ],
            ticket_kinds=sorted(role.ticket_kinds) if role.ticket_kinds is not None else None,
            site_scoped=role.site_scoped,
        )
        for role in PLATFORM_ROLES.values()
    ]


# --- Ekip üyeleri ---------------------------------------------------------------------------


class AssignedSiteOut(BaseModel):
    site_id: uuid.UUID
    site_name: str
    site_slug: str
    assigned_at: dt.datetime
    assigned_by: str


class PlatformUserOut(BaseModel):
    id: uuid.UUID
    full_name: str
    email: str | None
    platform_role: PlatformRole
    role_name: str
    is_active: bool
    invitation_pending: bool = Field(description="parolasını henüz belirlemedi (davet bekliyor)")
    mfa_enabled: bool
    last_login_at: dt.datetime | None
    created_at: dt.datetime
    sites: list[AssignedSiteOut] = Field(description="destek için atandığı siteler (B-MF-03)")


def _user_out(user: User, sites: list[svc.AssignedSite]) -> PlatformUserOut:
    role = svc.member_role(user)
    return PlatformUserOut(
        id=user.id,
        full_name=user.full_name,
        email=user.email,
        platform_role=role.key,
        role_name=role.name,
        is_active=user.is_active,
        invitation_pending=user.password_hash is None,
        mfa_enabled=user.mfa_enabled_at is not None,
        last_login_at=user.last_login_at,
        created_at=user.created_at,
        sites=[
            AssignedSiteOut(
                site_id=s.site_id,
                site_name=s.site_name,
                site_slug=s.site_slug,
                assigned_at=s.assigned_at,
                assigned_by=s.assigned_by,
            )
            for s in sites
        ],
    )


async def _one(session: SessionDep, user: User) -> PlatformUserOut:
    with all_sites_scope():
        sites = await svc.sites_of(session, [user.id])
    return _user_out(user, sites[user.id])


@router.get("/users", summary="Platform ekibi (sayfalı, ada göre)")
async def list_users(_: TeamManager, session: SessionDep, paging: Paging) -> Page[PlatformUserOut]:
    rows, total = await svc.list_members(session, offset=paging.offset, limit=paging.page_size)
    with all_sites_scope():
        sites = await svc.sites_of(session, [u.id for u in rows])
    return Page(
        items=[_user_out(u, sites[u.id]) for u in rows],
        page=paging.page,
        page_size=paging.page_size,
        total=total,
    )


class PlatformUserIn(BaseModel):
    full_name: str = Field(max_length=200)
    email: str = Field(max_length=320)
    platform_role: PlatformRole


class PlatformUserCreatedOut(BaseModel):
    user: PlatformUserOut
    invitation: MemberInvitationOut


def _invitation(settings: Settings, sent: user_invitations.SentInvitation) -> MemberInvitationOut:
    return MemberInvitationOut(
        expires_at=sent.invitation.expires_at,
        sent_to=sent.sent_to,
        preview_url=sent.url if settings.test_inbox_active else None,
    )


def _inviter(request: Request, settings: Settings, channels: Channels) -> svc.Inviter:
    return svc.Inviter(
        web_url=settings.web_url,
        channels=channels,
        client=Client(ip=client_ip(request), user_agent=user_agent(request)),
    )


@router.post(
    "/users", status_code=status.HTTP_201_CREATED, summary="Platform kullanıcısı aç (davetle)"
)
async def create_user(
    body: PlatformUserIn,
    actor: TeamManager,
    session: SessionDep,
    now: NowDep,
    response: Response,
    request: Request,
    settings: SettingsDep,
    channels: ChannelsDep,
) -> Written[PlatformUserCreatedOut]:
    """Kayıtlı e-posta 409 `email_already_exists`; ad/e-posta hatası 422. Parola yanıtta
    dönmez: kişi davet bağlantısından belirler (B-PY-01)."""
    try:
        created = await svc.create_member(
            session, full_name=body.full_name, email=body.email, role=body.platform_role,
            invited_by=actor.user.full_name, now=now,
            inviter=_inviter(request, settings, channels),
        )  # fmt: skip
    except svc.TeamRuleError as exc:
        raise _error(exc) from exc
    out = PlatformUserCreatedOut(
        user=_user_out(created.user, []), invitation=_invitation(settings, created.invitation)
    )
    await session.commit()
    response.headers["Cache-Control"] = "no-store"  # önizleme bağlantısı önbelleğe düşmesin
    role = PLATFORM_ROLES[body.platform_role].name
    return Written(
        data=out,
        message=f"{created.user.full_name} platform ekibine {role} olarak eklendi; davet "
        f"bağlantısı {', '.join(created.invitation.sent_to)} adresine gönderildi (72 saat "
        "geçerli).",
    )


class PlatformUserPatch(BaseModel):
    platform_role: PlatformRole | None = None
    is_active: bool | None = Field(
        default=None, description="false: erişimi kapat (oturumlar biter)"
    )


@router.patch("/users/{user_id}", summary="Platform kullanıcısının rolü / erişimi")
async def update_user(
    user_id: uuid.UUID,
    body: PlatformUserPatch,
    actor: TeamManager,
    session: SessionDep,
    now: NowDep,
) -> Written[PlatformUserOut]:
    """409 `self_change` (kendi kaydı), `last_admin` (son etkin platform yöneticisi)."""
    try:
        user = await svc.get_member(session, user_id, lock=True)
        await svc.update_member(
            session, user, role=body.platform_role, is_active=body.is_active,
            actor_id=actor.user.id, now=now,
        )  # fmt: skip
    except svc.TeamRuleError as exc:
        raise _error(exc) from exc
    out = await _one(session, user)
    await session.commit()
    state = "" if user.is_active else " Erişimi kapatıldı; açık oturumları sonlandırıldı."
    return Written(data=out, message=f"{user.full_name}: {out.role_name}.{state}")


@router.post(
    "/users/{user_id}/resend-invitation", summary="Daveti yeniden gönder (eskisi geçersiz)"
)
async def resend_invitation(
    user_id: uuid.UUID,
    actor: TeamManager,
    session: SessionDep,
    now: NowDep,
    response: Response,
    request: Request,
    settings: SettingsDep,
    channels: ChannelsDep,
) -> Written[MemberInvitationOut]:
    try:
        user = await svc.get_member(session, user_id)
        sent = await svc.resend_invitation(
            session, user, invited_by=actor.user.full_name, now=now,
            inviter=_inviter(request, settings, channels),
        )  # fmt: skip
    except svc.TeamRuleError as exc:
        raise _error(exc) from exc
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return Written(
        data=_invitation(settings, sent),
        message=f"Yeni davet bağlantısı {', '.join(sent.sent_to)} adresine gönderildi; "
        "önceki bağlantı geçersiz.",
    )


# --- Site ataması (B-MF-03) -----------------------------------------------------------------


class SiteAssignIn(BaseModel):
    site_id: uuid.UUID


async def _site(session: SessionDep, site_id: uuid.UUID) -> Site:
    site = await session.get(Site, site_id)
    if site is None:
        message = "Site bulunamadı."
        raise ApiError(
            HTTPStatus.UNPROCESSABLE_ENTITY, "validation_error", message, {"site_id": message}
        )
    return site


@router.post(
    "/users/{user_id}/sites",
    status_code=status.HTTP_201_CREATED,
    summary="Destek personelini siteye ata",
)
async def assign_site(
    user_id: uuid.UUID,
    body: SiteAssignIn,
    actor: TeamManager,
    session: SessionDep,
    factory: FactoryDep,
) -> Written[PlatformUserOut]:
    """Yalnız bilet yanıtlayan etkin ekip üyesi (422 `fields.user_id`); zaten atanmış 409
    `already_assigned`. O sitenin yeni biletleri bu kişiye düşer (en eski atanan önce)."""
    try:
        user = await svc.get_member(session, user_id)
        site = await _site(session, body.site_id)
        async with support_svc.in_site(factory, site.id) as site_session:
            await svc.assign_site(site_session, user, assigned_by=actor.user.full_name)
            await site_session.commit()
    except svc.TeamRuleError as exc:
        raise _error(exc) from exc
    out = await _one(session, user)
    return Written(data=out, message=f"{user.full_name} {site.name} için destek personeli.")


@router.delete("/users/{user_id}/sites/{site_id}", summary="Site atamasını kaldır")
async def unassign_site(
    user_id: uuid.UUID,
    site_id: uuid.UUID,
    actor: TeamManager,
    session: SessionDep,
    factory: FactoryDep,
    now: NowDep,
) -> Written[PlatformUserOut]:
    """Atama silinmez, kapanır (geçmiş kalır). Kişiye atanmış açık biletler kişide kalır;
    gerekirse yeniden atanır."""
    try:
        user = await svc.get_member(session, user_id)
        site = await session.get(Site, site_id)
        if site is None:
            raise svc.TeamRuleError("not_found", "Site bulunamadı.")
        async with support_svc.in_site(factory, site.id) as site_session:
            await svc.unassign_site(site_session, user.id, removed_by=actor.user.full_name, now=now)
            await site_session.commit()
    except svc.TeamRuleError as exc:
        raise _error(exc) from exc
    out = await _one(session, user)
    return Written(data=out, message=f"{user.full_name} artık {site.name} sitesine atanmış değil.")
