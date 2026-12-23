"""Platform müşteri yönetimi — müşteri ayrıntısı, sözleşme tarihleri, bitişe yaklaşan
sözleşmeler, görüşme kaydı ve takvim (test notları B-PY-02, B-PY-03, B-PY-06; backend #102).
Kurallar `domain/platform_team.py`'de.

Platform ekibi müşterinin borç/sakin verisini görmez (docs/05 §5): yalnız müşteri, site, plan,
bölüm sayısı (kullanım ölçüsü), sözleşme ve görüşme kaydı. Bölüm sayısı kiracı verisinden
bilinçli `all_sites_scope()` ile sayılır.
"""

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from site_yonetim.db.tenancy import all_sites_scope
from site_yonetim.domain.platform_team import check_contract, check_meeting
from site_yonetim.models import (
    CustomerMeeting,
    Organization,
    OrganizationMembership,
    Plan,
    Site,
    User,
)
from site_yonetim.services.portfolio import unit_counts


class CustomerRuleError(Exception):
    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__(next(iter(fields.values())))
        self.fields = fields


@dataclass(frozen=True, slots=True)
class CustomerSite:
    site: Site
    plan: Plan | None
    units: int


@dataclass(frozen=True, slots=True)
class Contact:
    user: User
    role: str
    is_active: bool


@dataclass(frozen=True, slots=True)
class CustomerDetail:
    organization: Organization
    plan: Plan | None
    contacts: list[Contact]
    sites: list[CustomerSite]
    last_meeting: CustomerMeeting | None


async def customer_detail(session: AsyncSession, organization_id: uuid.UUID) -> CustomerDetail:
    org = await session.get(Organization, organization_id)
    if org is None:
        raise LookupError
    plan = await session.get(Plan, org.plan_id) if org.plan_id else None
    contacts = [
        Contact(user, membership.role, membership.is_active and user.is_active)
        for membership, user in await session.execute(
            select(OrganizationMembership, User)
            .join(User, User.id == OrganizationMembership.user_id)
            .where(OrganizationMembership.organization_id == org.id)
            .order_by(User.full_name, User.id)
        )
    ]
    rows = list(
        await session.execute(
            select(Site, Plan)
            .outerjoin(Plan, Plan.id == Site.plan_id)
            .where(Site.organization_id == org.id)
            .order_by(Site.name, Site.id)
        )
    )
    with all_sites_scope():
        units = await unit_counts(session, [site.id for site, _ in rows])
    last = await session.scalar(
        select(CustomerMeeting)
        .where(CustomerMeeting.organization_id == org.id)
        .order_by(CustomerMeeting.met_on.desc(), CustomerMeeting.created_at.desc())
        .limit(1)
    )
    return CustomerDetail(
        org,
        plan,
        contacts,
        [CustomerSite(site, site_plan, units.get(site.id, 0)) for site, site_plan in rows],
        last,
    )


# --- Sözleşme (B-PY-06) --------------------------------------------------------------------


async def set_contract(
    session: AsyncSession, site: Site, start: date | None, end: date | None
) -> None:
    try:
        check_contract(start, end)
    except ValueError as exc:
        field = getattr(exc, "field", "contract_end_date")
        raise CustomerRuleError({field: str(exc)}) from exc
    site.contract_start_date = start
    site.contract_end_date = end
    await session.flush()


def expiring_query(
    today: date, days: int, *, include_expired: bool
) -> Select[Site, Organization, Plan]:
    """Bitişe `days` gün ya da daha az kalan sözleşmeler (bitişi yakın olan önce); istenirse
    süresi geçmişler de."""
    query = (
        select(Site, Organization, Plan)
        .outerjoin(Organization, Organization.id == Site.organization_id)
        .outerjoin(Plan, Plan.id == Site.plan_id)
        .where(
            Site.contract_end_date.is_not(None),
            Site.contract_end_date <= today + timedelta(days=days),
        )
        .order_by(Site.contract_end_date, Site.name, Site.id)
    )
    if not include_expired:
        query = query.where(Site.contract_end_date >= today)
    return query


# --- Görüşme ve takvim (B-PY-03) -----------------------------------------------------------


async def add_meeting(
    session: AsyncSession,
    organization: Organization,
    *,
    met_on: date,
    note: str,
    next_meeting_on: date | None,
    user_id: uuid.UUID,
    user_name: str,
    today: date,
) -> CustomerMeeting:
    errors = check_meeting(met_on, next_meeting_on, today)
    if errors:
        raise CustomerRuleError(errors)
    meeting = CustomerMeeting(
        organization_id=organization.id,
        met_on=met_on,
        note=note,
        next_meeting_on=next_meeting_on,
        created_by_id=user_id,
        created_by_name=user_name,
    )
    session.add(meeting)
    await session.flush()
    return meeting


def meetings_query(organization_id: uuid.UUID) -> Select[CustomerMeeting]:
    return (
        select(CustomerMeeting)
        .where(CustomerMeeting.organization_id == organization_id)
        .order_by(
            CustomerMeeting.met_on.desc(), CustomerMeeting.created_at.desc(), CustomerMeeting.id
        )
    )


def calendar_query(
    date_from: date | None, date_to: date | None
) -> Select[CustomerMeeting, Organization]:
    """Her müşterinin **en son** görüşmesindeki "sonraki görüşme" tarihi (sonraki görüşme
    yapılıp kaydedilince eskisi takvimden düşer); tarihe göre, yakın olan önce."""
    latest = (
        select(CustomerMeeting.id)
        .ext(distinct_on(CustomerMeeting.organization_id))
        .order_by(
            CustomerMeeting.organization_id,
            CustomerMeeting.met_on.desc(),
            CustomerMeeting.created_at.desc(),
        )
        .subquery()
    )
    query = (
        select(CustomerMeeting, Organization)
        .join(latest, latest.c.id == CustomerMeeting.id)
        .join(Organization, Organization.id == CustomerMeeting.organization_id)
        .where(CustomerMeeting.next_meeting_on.is_not(None))
        .order_by(CustomerMeeting.next_meeting_on, Organization.name, Organization.id)
    )
    if date_from is not None:
        query = query.where(CustomerMeeting.next_meeting_on >= date_from)
    if date_to is not None:
        query = query.where(CustomerMeeting.next_meeting_on <= date_to)
    return query


async def count(session: AsyncSession, query: Select[*tuple[Any, ...]]) -> int:
    total = await session.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    return total or 0
