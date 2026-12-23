"""Site yaşam döngüsü: pasife alma ön kontrolü, pasife/aktife alma, kurulumdaki sitenin
yumuşak silinmesi (backend #95). Kurallar `domain/site_lifecycle.py`'de.

Her işlem **o sitenin kapsamında** çalışır (çağıran `site_scope(site.id)` açar): sayımlar
sitenin kendi kayıtlarıdır, denetim satırı sitenin denetim kaydına yazılır. Commit çağırana ait.
Platform yöneticisi borç/sakin verisini görmez (docs/05 §5): ön kontrol yalnız **sayı** döner.
"""

import uuid
from datetime import datetime

from sqlalchemy import Select, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from site_yonetim.domain.access import TEMPLATE_KEYS, SiteRole
from site_yonetim.domain.approvals import ApprovalStatus
from site_yonetim.domain.finance import ChargeRunStatus
from site_yonetim.domain.modules import CORE_MODULES, ModuleKey
from site_yonetim.domain.money import EPSILON
from site_yonetim.domain.operations import ACTIVE_STATUSES
from site_yonetim.domain.site_lifecycle import (
    DeactivationCheck,
    check_activatable,
    check_deactivatable,
    check_deletable,
    clean_reason,
    deactivation_checks,
    deleted_name_key,
    deleted_slug,
)
from site_yonetim.models import (
    AccountBalance,
    ApprovalRequest,
    CashAccount,
    CashBalance,
    ChargeRun,
    Expense,
    Registration,
    Request,
    Site,
)
from site_yonetim.models.audit import AuditAction, record
from site_yonetim.services import members as members_svc
from site_yonetim.services import roles as roles_svc
from site_yonetim.services.sites import set_module_enabled


async def deactivation_counts(session: AsyncSession) -> dict[str, int]:
    """Açık süreç sayıları — her biri tek sorgu, veritabanında sayılır."""
    queries: dict[str, Select[int]] = {
        "open_receivables": select(func.count())
        .select_from(AccountBalance)
        .where(AccountBalance.balance > EPSILON),
        "open_credits": select(func.count())
        .select_from(AccountBalance)
        .where(AccountBalance.balance < -EPSILON),
        "cash_balances": select(func.count())
        .select_from(CashBalance)
        .join(
            CashAccount,
            and_(
                CashAccount.id == CashBalance.cash_account_id,
                CashAccount.site_id == CashBalance.site_id,
            ),
        )
        .where(func.abs(CashBalance.balance) > EPSILON),
        "unpaid_expenses": select(func.count())
        .select_from(Expense)
        .where(
            Expense.paid_on.is_(None),
            Expense.is_reversed.is_(False),
            Expense.reversal_of_id.is_(None),
        ),
        "draft_charge_runs": select(func.count())
        .select_from(ChargeRun)
        .where(
            ChargeRun.status.in_(
                [
                    ChargeRunStatus.DRAFT.value,
                    ChargeRunStatus.APPROVAL_PENDING.value,
                    ChargeRunStatus.APPROVED.value,
                ]
            )
        ),
        "pending_approvals": select(func.count())
        .select_from(ApprovalRequest)
        .where(
            ApprovalRequest.status.in_(
                [ApprovalStatus.PENDING.value, ApprovalStatus.REVISION_REQUESTED.value]
            )
        ),
        "open_requests": select(func.count())
        .select_from(Request)
        .where(Request.status.in_([s.value for s in ACTIVE_STATUSES])),
        "pending_registrations": select(func.count())
        .select_from(Registration)
        .where(Registration.status == "pending"),
    }
    return {key: int(await session.scalar(query) or 0) for key, query in queries.items()}


async def precheck(session: AsyncSession) -> list[DeactivationCheck]:
    return deactivation_checks(await deactivation_counts(session))


async def deactivate(
    session: AsyncSession, site: Site, *, reason: str, now: datetime
) -> list[DeactivationCheck]:
    """Engelleyici süreç varsa `SiteLifecycleError` (409); veri silinmez."""
    text = clean_reason(reason)
    checks = await precheck(session)
    check_deactivatable(checks, already_inactive=site.deactivated_at is not None)
    site.deactivated_at = now
    site.deactivation_reason = text
    await session.flush()
    record(
        session, AuditAction.UPDATE, "sites", site.id,
        {"deactivated_at": now.isoformat()}, reason=f"Site pasife alındı: {text}",
    )  # fmt: skip
    return checks


async def activate(session: AsyncSession, site: Site, *, reason: str | None) -> None:
    check_activatable(inactive=site.deactivated_at is not None)
    text = clean_reason(reason) if reason else None
    site.deactivated_at = None
    site.deactivation_reason = None
    await session.flush()
    record(
        session, AuditAction.UPDATE, "sites", site.id, {"deactivated_at": None},
        reason="Site yeniden aktife alındı" + (f": {text}" if text else ""),
    )  # fmt: skip


async def delete_site(
    session: AsyncSession, site: Site, *, confirm_slug: str, reason: str, now: datetime
) -> str:
    """Kurulumdaki siteyi yumuşak siler; asıl adres ekini döner.

    Satırlar yerinde kalır (finansal kayıt silinmez — docs/04 §8, docs/09 §5); site her
    listeden, erişimden ve gece işlerinden düşer. Ad ve adres eki yeniden kullanılabilsin diye
    ad anahtarı ve ek değişir; asılları denetim kaydındadır."""
    check_deletable(
        slug=site.slug,
        confirm_slug=confirm_slug,
        lifecycle_status=site.lifecycle_status,
        went_live_at=site.went_live_at,
    )
    text = clean_reason(reason)
    original_slug, original_name = site.slug, site.name
    suffix = uuid.uuid4().hex[:8]
    site.deleted_at = now
    site.slug = deleted_slug(site.slug, suffix)
    site.name_key = deleted_name_key(site.name_key, suffix)
    await session.flush()
    record(
        session, AuditAction.DELETE, "sites", site.id,
        {"name": original_name, "slug": original_slug, "deleted_at": now.isoformat(),
         "soft_delete": True},
        reason=f"Kurulumdaki site silindi: {text}",
    )  # fmt: skip
    return original_slug


# --- Site açılışı: modül seçimi ve yönetici ataması (C-16) -------------------------------


async def apply_opening_modules(
    session: AsyncSession, site: Site, enabled: frozenset[ModuleKey]
) -> None:
    """Açılışta seçilen modüller açık, diğerleri kapalı (veri yok; plan kuralı
    `set_module_enabled` içinde yeniden denetlenir). Çekirdek her zaman açık."""
    for key in ModuleKey:
        if key in CORE_MODULES:
            continue
        await set_module_enabled(session, site, key, enable=key in enabled)


async def assign_opening_manager(
    session: AsyncSession,
    site: Site,
    *,
    full_name: str,
    email: str,
    actor: members_svc.Actor,
    now: datetime,
    inviter: members_svc.Inviter,
) -> members_svc.Added:
    """Site yöneticisi (`manager` şablonu): yeni e-posta → kullanıcı + 72 saatlik davet,
    kayıtlı e-posta → mevcut kullanıcıya rol (Kullanıcılar ekranındaki akışın aynısı)."""
    return await members_svc.add_member(
        session,
        site,
        full_name=full_name,
        email=email,
        assignment=roles_svc.AssignmentInput(role_key=TEMPLATE_KEYS[SiteRole.MANAGER]),
        actor=actor,
        now=now,
        inviter=inviter,
    )
