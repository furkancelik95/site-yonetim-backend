"""Platform müşteri yönetimi — müşteri ayrıntısı (müşteri → siteler → plan, sözleşme), sözleşme
tarihleri ve bitişe yaklaşan sözleşmeler, görüşme kaydı ve takvim (test notları B-PY-02,
B-PY-03, B-PY-06; backend #102).

**Platform ekibi dışı 404.** Okuma `platform.customers.read` (yönetici, müşteri ilişkileri,
muhasebe), yazma `platform.customers.manage` (yönetici, müşteri ilişkileri); yoksa 403.
Müşterinin borç/sakin verisi yok; yalnız kullanım ölçüsü (bölüm sayısı, plan tavanı).

Paket/fiyat/indirim, ücretsiz paket/demo süresi ürün kararı bekliyor (kararlar 22.12.2026,
madde 11) — burada yok.
"""

import datetime as dt
import uuid
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, Field, field_validator

from site_yonetim.api.deps import PlatformActor, SessionDep, TodayDep, require_platform
from site_yonetim.api.schemas import Page, PageParams, Written
from site_yonetim.core.errors import ApiError, NotFoundError
from site_yonetim.domain.platform_team import (
    EXPIRING_DAYS_DEFAULT,
    EXPIRING_DAYS_MAX,
    MEETING_NOTE_MAX,
    MEETING_NOTE_MIN,
    PlatformPermission,
    days_left,
)
from site_yonetim.domain.support import SUPPORT_TIER_LABELS, SupportTier
from site_yonetim.models import CustomerMeeting, Organization, Plan, Site
from site_yonetim.services import platform_customers as svc

router = APIRouter(prefix="/platform", tags=["platform müşteri"])
Paging = Annotated[PageParams, Depends()]
Reader = Annotated[PlatformActor, Depends(require_platform(PlatformPermission.CUSTOMERS_READ))]
Manager = Annotated[PlatformActor, Depends(require_platform(PlatformPermission.CUSTOMERS_MANAGE))]


def _form_error(exc: svc.CustomerRuleError) -> ApiError:
    return ApiError(
        HTTPStatus.UNPROCESSABLE_ENTITY,
        "validation_error",
        next(iter(exc.fields.values())),
        exc.fields,
    )


class PlanRefOut(BaseModel):
    id: uuid.UUID
    name: str
    max_units: int | None
    support_tier: SupportTier
    support_tier_label: str


def _plan(plan: Plan | None) -> PlanRefOut | None:
    if plan is None:
        return None
    tier = SupportTier(plan.support_tier)
    return PlanRefOut(
        id=plan.id,
        name=plan.name,
        max_units=plan.max_units,
        support_tier=tier,
        support_tier_label=SUPPORT_TIER_LABELS[tier],
    )


class ContractTermsOut(BaseModel):
    start_date: dt.date | None
    end_date: dt.date | None
    days_left: int | None = Field(description="bitişe kalan gün; geçmişse negatif, yoksa null")
    expiring: bool = Field(description="bitişe 30 gün ya da daha az kaldı (geçmemiş)")
    expired: bool


def _contract(site: Site, today: dt.date) -> ContractTermsOut:
    left = days_left(site.contract_end_date, today)
    return ContractTermsOut(
        start_date=site.contract_start_date,
        end_date=site.contract_end_date,
        days_left=left,
        expiring=left is not None and 0 <= left <= EXPIRING_DAYS_DEFAULT,
        expired=left is not None and left < 0,
    )


# --- Müşteri ayrıntısı (B-PY-02) --------------------------------------------------------------


class CustomerContactOut(BaseModel):
    user_id: uuid.UUID
    full_name: str
    email: str | None
    role: str = Field(description="şirket rolü: Sahip · Yönetici · Muhasebe · İzleyici")
    is_active: bool


class CustomerSiteOut(BaseModel):
    id: uuid.UUID
    name: str
    slug: str
    lifecycle_status: str = Field(description="setup · live")
    plan: PlanRefOut | None
    units: int
    over_cap: bool = Field(description="bölüm sayısı plan tavanını aştı (kullanım durmaz, uyarı)")
    contract: ContractTermsOut


class CustomerMeetingOut(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    met_on: dt.date
    note: str
    next_meeting_on: dt.date | None
    created_by: str
    created_at: dt.datetime


def _meeting(m: CustomerMeeting) -> CustomerMeetingOut:
    return CustomerMeetingOut(
        id=m.id,
        organization_id=m.organization_id,
        met_on=m.met_on,
        note=m.note,
        next_meeting_on=m.next_meeting_on,
        created_by=m.created_by_name,
        created_at=m.created_at,
    )


class CustomerDetailOut(BaseModel):
    organization_id: uuid.UUID
    name: str
    tax_number: str | None
    plan: PlanRefOut | None = Field(
        description="müşteri planı (yalnız kayıtta; modül site planından)"
    )
    contacts: list[CustomerContactOut] = Field(description="şirket kullanıcıları")
    sites: list[CustomerSiteOut]
    unit_count: int
    last_meeting: CustomerMeetingOut | None
    next_meeting_on: dt.date | None = Field(description="en son görüşmede planlanan tarih")


@router.get("/customers/{organization_id}", summary="Müşteri ayrıntısı (siteler, plan, sözleşme)")
async def customer_detail(
    organization_id: uuid.UUID, _: Reader, session: SessionDep, today: TodayDep
) -> CustomerDetailOut:
    try:
        detail = await svc.customer_detail(session, organization_id)
    except LookupError:
        raise NotFoundError("Müşteri bulunamadı.") from None
    sites = [
        CustomerSiteOut(
            id=s.site.id,
            name=s.site.name,
            slug=s.site.slug,
            lifecycle_status=s.site.lifecycle_status,
            plan=_plan(s.plan),
            units=s.units,
            over_cap=s.plan is not None
            and s.plan.max_units is not None
            and s.units > s.plan.max_units,
            contract=_contract(s.site, today),
        )
        for s in detail.sites
    ]
    last = detail.last_meeting
    return CustomerDetailOut(
        organization_id=detail.organization.id,
        name=detail.organization.name,
        tax_number=detail.organization.tax_number,
        plan=_plan(detail.plan),
        contacts=[
            CustomerContactOut(
                user_id=c.user.id,
                full_name=c.user.full_name,
                email=c.user.email,
                role=c.role,
                is_active=c.is_active,
            )
            for c in detail.contacts
        ],
        sites=sites,
        unit_count=sum(s.units for s in sites),
        last_meeting=_meeting(last) if last else None,
        next_meeting_on=last.next_meeting_on if last else None,
    )


# --- Sözleşme (B-PY-06) ---------------------------------------------------------------------


class SiteContractIn(BaseModel):
    contract_start_date: dt.date | None = None
    contract_end_date: dt.date | None = None


class SiteContractOut(BaseModel):
    site_id: uuid.UUID
    site_name: str
    contract: ContractTermsOut


@router.put("/sites/{site_id}/contract", summary="Site sözleşme tarihleri")
async def set_contract(
    site_id: uuid.UUID, body: SiteContractIn, _: Manager, session: SessionDep, today: TodayDep
) -> Written[SiteContractOut]:
    """İki tarih birlikte yazılır (boş = temizle). Bitiş başlangıçtan önce olamaz (422
    `fields.contract_end_date`)."""
    site = await session.get(Site, site_id, with_for_update=True)
    if site is None:
        raise NotFoundError("Site bulunamadı.")
    try:
        await svc.set_contract(session, site, body.contract_start_date, body.contract_end_date)
    except svc.CustomerRuleError as exc:
        raise _form_error(exc) from exc
    out = SiteContractOut(site_id=site.id, site_name=site.name, contract=_contract(site, today))
    await session.commit()
    end = site.contract_end_date
    message = (
        f"{site.name} sözleşmesi {end.strftime('%d.%m.%Y')} tarihine kadar kaydedildi."
        if end
        else f"{site.name} sözleşme tarihleri güncellendi."
    )
    return Written(data=out, message=message)


class ExpiringContractOut(BaseModel):
    site_id: uuid.UUID
    site_name: str
    site_slug: str
    organization_id: uuid.UUID | None
    organization_name: str | None
    plan_name: str | None
    contract_start_date: dt.date | None
    contract_end_date: dt.date
    days_left: int = Field(description="bitişe kalan gün (bugün biten 0, geçmiş negatif)")


class ExpiringContractPage(Page[ExpiringContractOut]):
    days: int = Field(description="uyarı eşiği (gün)")


@router.get("/contracts/expiring", summary="Bitişe yaklaşan sözleşmeler")
async def expiring_contracts(
    _: Reader,
    session: SessionDep,
    paging: Paging,
    today: TodayDep,
    days: Annotated[
        int, Query(ge=0, le=EXPIRING_DAYS_MAX, description="eşik (gün), varsayılan 30")
    ] = EXPIRING_DAYS_DEFAULT,
    include_expired: Annotated[
        bool, Query(description="true: süresi geçmiş sözleşmeler de")
    ] = False,
) -> ExpiringContractPage:
    """Bitişi yakın olan önce. Sayım ve süzme veritabanında."""
    query = svc.expiring_query(today, days, include_expired=include_expired)
    total = await svc.count(session, query)
    rows = (await session.execute(query.offset(paging.offset).limit(paging.page_size))).all()
    items: list[ExpiringContractOut] = []
    for site, org, plan in rows:
        end = site.contract_end_date
        if end is None:  # pragma: no cover - sorgu boş bitişi süzer
            continue
        items.append(
            ExpiringContractOut(
                site_id=site.id,
                site_name=site.name,
                site_slug=site.slug,
                organization_id=org.id if org else None,
                organization_name=org.name if org else None,
                plan_name=plan.name if plan else None,
                contract_start_date=site.contract_start_date,
                contract_end_date=end,
                days_left=(end - today).days,
            )
        )
    return ExpiringContractPage(
        items=items, page=paging.page, page_size=paging.page_size, total=total, days=days
    )


# --- Görüşme ve takvim (B-PY-03) ----------------------------------------------------------


class CustomerMeetingIn(BaseModel):
    met_on: dt.date
    note: str = Field(min_length=MEETING_NOTE_MIN, max_length=MEETING_NOTE_MAX)
    next_meeting_on: dt.date | None = None

    @field_validator("note", mode="before")
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


async def _organization(session: SessionDep, organization_id: uuid.UUID) -> Organization:
    org = await session.get(Organization, organization_id)
    if org is None:
        raise NotFoundError("Müşteri bulunamadı.")
    return org


@router.get("/customers/{organization_id}/meetings", summary="Müşteriyle görüşmeler")
async def list_meetings(
    organization_id: uuid.UUID, _: Reader, session: SessionDep, paging: Paging
) -> Page[CustomerMeetingOut]:
    """Yeniden eskiye, sayfalı."""
    await _organization(session, organization_id)
    query = svc.meetings_query(organization_id)
    total = await svc.count(session, query)
    rows = await session.scalars(query.offset(paging.offset).limit(paging.page_size))
    return Page(
        items=[_meeting(m) for m in rows], page=paging.page, page_size=paging.page_size, total=total
    )


@router.post(
    "/customers/{organization_id}/meetings",
    status_code=status.HTTP_201_CREATED,
    summary="Görüşme kaydet",
)
async def add_meeting(
    organization_id: uuid.UUID,
    body: CustomerMeetingIn,
    actor: Manager,
    session: SessionDep,
    today: TodayDep,
) -> Written[CustomerMeetingOut]:
    """Görüşme tarihi bugünden sonra olamaz; sonraki görüşme görüşmeden sonra olmalı (422).
    Kayıt düzenlenmez: düzeltme yeni görüşme kaydıdır."""
    org = await _organization(session, organization_id)
    try:
        meeting = await svc.add_meeting(
            session, org, met_on=body.met_on, note=body.note,
            next_meeting_on=body.next_meeting_on, user_id=actor.user.id,
            user_name=actor.user.full_name, today=today,
        )  # fmt: skip
    except svc.CustomerRuleError as exc:
        raise _form_error(exc) from exc
    await session.refresh(meeting)
    out = _meeting(meeting)
    await session.commit()
    plan = (
        f" Sonraki görüşme {body.next_meeting_on.strftime('%d.%m.%Y')} takvime eklendi."
        if body.next_meeting_on
        else ""
    )
    return Written(data=out, message=f"{org.name} görüşmesi kaydedildi.{plan}")


class CalendarItemOut(BaseModel):
    organization_id: uuid.UUID
    organization_name: str
    next_meeting_on: dt.date
    overdue: bool = Field(description="tarih geçti, yeni görüşme kaydedilmedi")
    last_met_on: dt.date
    last_note: str
    meeting_id: uuid.UUID


@router.get("/meetings/calendar", summary="Görüşme takvimi (planlanan sonraki görüşmeler)")
async def meeting_calendar(
    _: Reader,
    session: SessionDep,
    paging: Paging,
    today: TodayDep,
    date_from: Annotated[
        dt.date | None, Query(alias="from", description="boş: geciken görüşmeler dahil")
    ] = None,
    date_to: Annotated[dt.date | None, Query(alias="to")] = None,
) -> Page[CalendarItemOut]:
    """Her müşterinin en son görüşmesinde planlanan tarih; yakın olan önce."""
    query = svc.calendar_query(date_from, date_to)
    total = await svc.count(session, query)
    rows = (await session.execute(query.offset(paging.offset).limit(paging.page_size))).all()
    items = [
        CalendarItemOut(
            organization_id=org.id,
            organization_name=org.name,
            next_meeting_on=m.next_meeting_on,
            overdue=m.next_meeting_on < today,
            last_met_on=m.met_on,
            last_note=m.note,
            meeting_id=m.id,
        )
        for m, org in rows
        if m.next_meeting_on is not None
    ]
    return Page(items=items, page=paging.page, page_size=paging.page_size, total=total)
