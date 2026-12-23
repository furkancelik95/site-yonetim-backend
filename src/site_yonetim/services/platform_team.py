"""Platform ekibi — kullanıcı, rol, site ataması ve bilet görünürlüğü (B-PY-01, B-MF-02/03,
A-DS-01; backend #102). Kurallar `domain/platform_team.py`'de.

- Yeni ekip üyesi **davetle** açılır (P16c `user_invitations`): parola yanıtta dönmez; kişi
  72 saatlik bağlantıdan parolasını belirler. Ekip üyesi iki adımlı doğrulamaya tabidir.
- Site ataması kiracı verisidir (`support_assignments`): okuma bilinçli `all_sites_scope()`,
  yazma o sitenin kapsamında (`support.in_site`).
- Bilet görünürlüğü: rolün bilet türleri ve (bütün siteleri görmüyorsa) atandığı siteler ya da
  kendisine atanmış biletler.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import ColumnElement, and_, false, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from site_yonetim.domain.access import UserKind
from site_yonetim.domain.members import check_full_name
from site_yonetim.domain.platform_team import (
    PLATFORM_ROLES,
    PlatformPermission,
    PlatformRole,
    PlatformRoleDef,
    role_of,
)
from site_yonetim.domain.support import TicketKind
from site_yonetim.domain.validation import normalize_email_address
from site_yonetim.models import AuthSession, Site, SupportAssignment, SupportTicket, User
from site_yonetim.services import user_invitations
from site_yonetim.services.auth_events import Client
from site_yonetim.services.channels import Channels


class TeamRuleError(Exception):
    """`status`: 409 çakışma, 422 alan hatası (`field` dolu), 404 bulunamadı."""

    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field


@dataclass(frozen=True, slots=True)
class Inviter:
    web_url: str
    channels: Channels
    client: Client


def member_role(user: User) -> PlatformRoleDef:
    role = role_of(user.is_platform_admin, user.platform_role)
    if role is None:  # pragma: no cover - çağıran yalnız ekip üyesi verir
        raise TeamRuleError("not_found", "Platform kullanıcısı bulunamadı.")
    return role


# --- Ekip üyeleri -------------------------------------------------------------------------


async def list_members(session: AsyncSession, *, offset: int, limit: int) -> tuple[list[User], int]:
    where = User.is_platform_admin
    total = await session.scalar(select(func.count()).select_from(User).where(where)) or 0
    rows = list(
        await session.scalars(
            select(User).where(where).order_by(User.full_name, User.id).offset(offset).limit(limit)
        )
    )
    return rows, total


async def get_member(session: AsyncSession, user_id: uuid.UUID, *, lock: bool = False) -> User:
    query = select(User).where(User.id == user_id, User.is_platform_admin)
    user = await session.scalar(query.with_for_update() if lock else query)
    if user is None:
        raise TeamRuleError("not_found", "Platform kullanıcısı bulunamadı.")
    return user


@dataclass(frozen=True, slots=True)
class CreatedMember:
    user: User
    invitation: user_invitations.SentInvitation


async def create_member(
    session: AsyncSession,
    *,
    full_name: str,
    email: str,
    role: PlatformRole,
    invited_by: str,
    now: datetime,
    inviter: Inviter,
) -> CreatedMember:
    """Yeni platform kullanıcısı + davet. E-posta başka bir hesapta kayıtlıysa 409 (mevcut bir
    müşteri hesabı platform ekibine taşınmaz)."""
    errors: dict[str, str] = {}
    try:
        name = check_full_name(full_name)
    except ValueError as exc:
        errors["full_name"] = str(exc)
    try:
        address = normalize_email_address(email)
    except ValueError:
        errors["email"] = "Geçerli bir e-posta adresi girin."
    if errors:
        field, message = next(iter(errors.items()))
        raise TeamRuleError("validation_error", message, field)
    if await session.scalar(select(User.id).where(User.email == address)):
        raise TeamRuleError(
            "email_already_exists",
            "Bu e-posta ile kayıtlı bir kullanıcı zaten var. Farklı bir e-posta girin.",
        )
    user = User(
        email=address,
        full_name=name,
        password_hash=None,
        kind=UserKind.STAFF.value,
        is_platform_admin=True,
        platform_role=role.value,
    )
    session.add(user)
    await session.flush()
    sent = await user_invitations.invite(
        session,
        user,
        site_name=None,
        role_label=f"platform ekibinde {PLATFORM_ROLES[role].name}",
        invited_by_name=invited_by,
        now=now,
        web_url=inviter.web_url,
        channels=inviter.channels,
        client=inviter.client,
    )
    return CreatedMember(user, sent)


async def resend_invitation(
    session: AsyncSession, user: User, *, invited_by: str, now: datetime, inviter: Inviter
) -> user_invitations.SentInvitation:
    if user.password_hash is not None:
        raise TeamRuleError("already_active", "Kullanıcı parolasını belirlemiş; davet gerekmiyor.")
    return await user_invitations.invite(
        session,
        user,
        site_name=None,
        role_label=f"platform ekibinde {member_role(user).name}",
        invited_by_name=invited_by,
        now=now,
        web_url=inviter.web_url,
        channels=inviter.channels,
        client=inviter.client,
    )


async def _other_active_admins(session: AsyncSession, user_id: uuid.UUID) -> int:
    is_admin = or_(User.platform_role.is_(None), User.platform_role == PlatformRole.ADMIN.value)
    return (
        await session.scalar(
            select(func.count())
            .select_from(User)
            .where(User.is_platform_admin, User.is_active, is_admin, User.id != user_id)
        )
        or 0
    )


async def update_member(
    session: AsyncSession,
    user: User,
    *,
    role: PlatformRole | None,
    is_active: bool | None,
    actor_id: uuid.UUID,
    now: datetime,
) -> None:
    """Rol değişikliği ve pasife alma. Kendi kaydı değişmez; son etkin platform yöneticisi
    rolünü kaybedemez ya da pasife alınamaz. Pasife alma oturumlarını hemen sonlandırır."""
    if user.id == actor_id:
        raise TeamRuleError("self_change", "Kendi rolünüzü ya da durumunuzu değiştiremezsiniz.")
    was_admin = member_role(user).can(PlatformPermission.USERS_MANAGE) and user.is_active
    stays_admin = (
        (role is None and member_role(user).can(PlatformPermission.USERS_MANAGE))
        or (role is not None and PLATFORM_ROLES[role].can(PlatformPermission.USERS_MANAGE))
    ) and (user.is_active if is_active is None else is_active)
    if was_admin and not stays_admin and await _other_active_admins(session, user.id) == 0:
        raise TeamRuleError(
            "last_admin",
            "En az bir etkin platform yöneticisi kalmalı. Önce başka birine bu rolü verin.",
        )
    if role is not None:
        user.platform_role = role.value
    if is_active is not None and is_active != user.is_active:
        user.is_active = is_active
        if not is_active:
            await session.execute(
                update(AuthSession)
                .where(AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=now)
            )
    await session.flush()


# --- Site atamaları (B-MF-03) — `all_sites_scope()` içinde okunur ------------------------


@dataclass(frozen=True, slots=True)
class AssignedSite:
    assignment_id: uuid.UUID
    site_id: uuid.UUID
    site_name: str
    site_slug: str
    assigned_at: datetime
    assigned_by: str


async def sites_of(
    session: AsyncSession, user_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[AssignedSite]]:
    found: dict[uuid.UUID, list[AssignedSite]] = {u: [] for u in user_ids}
    if not user_ids:
        return found
    rows = await session.execute(
        select(SupportAssignment, Site)
        .join(Site, Site.id == SupportAssignment.site_id)
        .where(SupportAssignment.user_id.in_(user_ids), SupportAssignment.removed_at.is_(None))
        .order_by(Site.name, Site.id)
    )
    for assignment, site in rows:
        found[assignment.user_id].append(
            AssignedSite(
                assignment.id,
                site.id,
                site.name,
                site.slug,
                assignment.created_at,
                assignment.assigned_by_name,
            )
        )
    return found


async def assigned_site_ids(session: AsyncSession, user_id: uuid.UUID) -> set[uuid.UUID]:
    rows = await session.scalars(
        select(SupportAssignment.site_id).where(
            SupportAssignment.user_id == user_id, SupportAssignment.removed_at.is_(None)
        )
    )
    return set(rows)


async def assign_site(session: AsyncSession, user: User, *, assigned_by: str) -> SupportAssignment:
    """Site kapsamındaki oturumda: kişiyi siteye ata. Rolü bilet yanıtlamıyorsa 422; zaten
    atanmışsa 409."""
    if not user.is_active or not member_role(user).can(PlatformPermission.SUPPORT_TICKETS):
        raise TeamRuleError(
            "not_support_member",
            "Siteye yalnız destek biletlerini yanıtlayan etkin ekip üyesi atanabilir.",
            "user_id",
        )
    exists = await session.scalar(
        select(SupportAssignment.id).where(
            SupportAssignment.user_id == user.id, SupportAssignment.removed_at.is_(None)
        )
    )
    if exists is not None:
        raise TeamRuleError("already_assigned", "Kişi bu siteye zaten atanmış.")
    row = SupportAssignment(user_id=user.id, assigned_by_name=assigned_by)
    session.add(row)
    await session.flush()
    return row


async def unassign_site(
    session: AsyncSession, user_id: uuid.UUID, *, removed_by: str, now: datetime
) -> None:
    """Site kapsamındaki oturumda: atamayı kapatır (silinmez)."""
    row = await session.scalar(
        select(SupportAssignment)
        .where(SupportAssignment.user_id == user_id, SupportAssignment.removed_at.is_(None))
        .with_for_update()
    )
    if row is None:
        raise TeamRuleError("not_found", "Kişi bu siteye atanmamış.")
    row.removed_at = now
    row.removed_by_name = removed_by
    await session.flush()


# --- Bilet görünürlüğü ve atama ------------------------------------------------------------


def ticket_visibility(
    role: PlatformRoleDef, user_id: uuid.UUID, sites: set[uuid.UUID]
) -> list[ColumnElement[bool]]:
    """Platform bilet listesine eklenecek koşullar (boş liste: hepsi)."""
    where: list[ColumnElement[bool]] = []
    if not role.can(PlatformPermission.SUPPORT_TICKETS):
        return [false()]
    if role.ticket_kinds is not None:
        where.append(SupportTicket.kind.in_(sorted(k.value for k in role.ticket_kinds)))
    if role.site_scoped:
        mine = SupportTicket.assigned_to_id == user_id
        where.append(or_(SupportTicket.site_id.in_(sorted(sites)), mine) if sites else mine)
    return where


def can_see_ticket(
    role: PlatformRoleDef, user_id: uuid.UUID, sites: set[uuid.UUID], ticket: SupportTicket
) -> bool:
    if not role.can(PlatformPermission.SUPPORT_TICKETS):
        return False
    if role.ticket_kinds is not None and TicketKind(ticket.kind) not in role.ticket_kinds:
        return False
    return not role.site_scoped or ticket.site_id in sites or ticket.assigned_to_id == user_id


def may_handle(role: PlatformRoleDef, kind: TicketKind, *, assigned_here: bool) -> bool:
    """Kişi bu sitenin bu türdeki biletini üstlenebilir mi?"""
    if not role.can(PlatformPermission.SUPPORT_TICKETS):
        return False
    if role.ticket_kinds is not None and kind not in role.ticket_kinds:
        return False
    return assigned_here or not role.site_scoped


async def check_assignee(session: AsyncSession, user_id: uuid.UUID, ticket: SupportTicket) -> User:
    """`all_sites_scope()` içinde: bileti üstlenebilecek etkin ekip üyesi (422 değilse)."""
    user = await session.scalar(select(User).where(User.id == user_id, User.is_platform_admin))
    message = (
        "Seçilen kişi bu bileti üstlenemez: destek ekibinde değil, bu bilet türüne bakmıyor "
        "ya da bu siteye atanmamış."
    )
    if user is None or not user.is_active:
        raise TeamRuleError("invalid_assignee", message, "user_id")
    here = ticket.site_id in await assigned_site_ids(session, user.id)
    if not may_handle(member_role(user), TicketKind(ticket.kind), assigned_here=here):
        raise TeamRuleError("invalid_assignee", message, "user_id")
    return user


async def auto_assignee(session: AsyncSession, kind: TicketKind) -> User | None:
    """Site kapsamındaki oturumda: yeni bilet sitenin en eski atanmış, etkin ve bu türe bakan
    destek personeline düşer (B-MF-03: "talepler site bazında ilgili kişiye düşmeli")."""
    rows = await session.execute(
        select(User)
        .join(SupportAssignment, SupportAssignment.user_id == User.id)
        .where(and_(SupportAssignment.removed_at.is_(None), User.is_active, User.is_platform_admin))
        .order_by(SupportAssignment.created_at, SupportAssignment.id)
    )
    for (user,) in rows:
        if may_handle(member_role(user), kind, assigned_here=True):
            return user
    return None
