"""Cari hesap işlemleri — frontend servis istekleri 02 (devir bakiye, issue #25) ve 03 (iade,
issue #26); hesaba bağlı bekleyen onaylar (#97 A-FN-01).

Para yazar: `Idempotency-Key` kabul eder (iadede zorunlu); tekrar gönderimde ilk yanıt döner.
İşlem denetim kaydına tek satır olarak yazılır (defter satırları türetilmiş, `models/audit.py`).
"""

import datetime as dt
import uuid
from http import HTTPStatus
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from site_yonetim.api.deps import (
    CurrentUserDep,
    NowDep,
    SiteContext,
    TodayDep,
    require_permission,
)
from site_yonetim.api.schemas import ApprovalPendingOut, Money, Page, PageParams, Written
from site_yonetim.api.v1.approvals import RequestListItem, list_item
from site_yonetim.api.v1.finance_common import (
    FinanceRead,
    IdempotencyDep,
    commit_with_key,
    finance_error,
    replayed,
)
from site_yonetim.core.errors import ApiError, ForbiddenError, NotFoundError
from site_yonetim.domain.access import Permission
from site_yonetim.domain.finance import FinanceRuleError
from site_yonetim.domain.text import format_money_tr
from site_yonetim.models.audit import AuditAction, record
from site_yonetim.services import accounts as account_svc
from site_yonetim.services import opening_balances as opening_svc
from site_yonetim.services import refunds as refund_svc
from site_yonetim.services.approvals import ApprovalError, Person
from site_yonetim.services.opening_balances import OpeningDirection

router = APIRouter(prefix="/sites/{slug}", tags=["tahsilat ve cari"])
PaymentRecord = Annotated[
    SiteContext, Depends(require_permission(Permission.FINANCE_PAYMENT_RECORD))
]


class OpeningBalanceIn(BaseModel):
    amount: Money
    direction: OpeningDirection = Field(description="debit: sakin borçlu · credit: alacaklı")
    date: dt.date = Field(description="genelde sisteme geçiş tarihi; gelecekte olamaz")
    description: str | None = Field(default=None, max_length=200)


class OpeningBalanceOut(BaseModel):
    id: uuid.UUID = Field(description="defter hareketi (ekstrede `source: opening`)")
    amount: Money
    direction: OpeningDirection
    date: dt.date
    description: str | None


@router.post(
    "/accounts/{account_id}/opening-balance",
    status_code=status.HTTP_201_CREATED,
    summary="Devir bakiye (hesap başına bir kez)",
    response_model=Written[OpeningBalanceOut],
)
async def record_opening_balance(
    account_id: uuid.UUID,
    body: OpeningBalanceIn,
    ctx: PaymentRecord,
    idem: IdempotencyDep,
    today: TodayDep,
    now: NowDep,
) -> Written[OpeningBalanceOut] | JSONResponse:
    """İkinci deneme 409 `already_exists`; tutar ≤ 0 ya da ileri tarih 422."""
    if (stored := await idem.replay(ctx.session, now)) is not None:
        return replayed(stored.status_code, stored.body)
    row = await account_svc.account_row(ctx.session, account_id)
    if row is None:  # başka sitenin hesabı da burada "yok"tur
        raise NotFoundError("Hesap bulunamadı.")
    note = " ".join(body.description.split()) or None if body.description else None
    try:
        entry = await opening_svc.record(
            ctx.session,
            row.account,
            amount=body.amount,
            direction=body.direction,
            day=body.date,
            note=note,
            today=today,
        )
    except FinanceRuleError as exc:
        raise finance_error(exc) from exc
    data = OpeningBalanceOut(
        id=entry.id,
        amount=body.amount,
        direction=body.direction,
        date=body.date,
        description=note,
    )
    detail = data.model_dump(mode="json", exclude={"id"})
    record(ctx.session, AuditAction.CREATE, "opening_balances", entry.id,
           {"ledger_account_id": row.account.id, **detail})  # fmt: skip
    side = "borç" if body.direction is OpeningDirection.DEBIT else "alacak"
    written = Written(
        data=data, message=f"{format_money_tr(body.amount)} devir {side} olarak işlendi."
    )
    await commit_with_key(ctx.session, idem, status.HTTP_201_CREATED, written)
    return written


# --- İade ---------------------------------------------------------------------------


class RefundIn(BaseModel):
    ledger_account_id: uuid.UUID
    amount: Money
    date: dt.date
    cash_account_id: uuid.UUID = Field(description="paranın çıktığı kasa/banka hesabı")
    reason: str | None = Field(default=None, max_length=500, description="zorunlu")


class RefundOut(BaseModel):
    id: uuid.UUID
    ledger_account_id: uuid.UUID
    amount: Money
    date: dt.date
    cash_account_id: uuid.UUID
    reason: str


@router.post(
    "/refunds",
    status_code=status.HTTP_201_CREATED,
    summary="İade (alacaklı bakiyenin sakine geri ödenmesi)",
    response_model=Written[RefundOut] | Written[ApprovalPendingOut],
    responses={202: {"description": "`status: approval_pending` — iade onaya gönderildi"}},
)
async def record_refund(
    body: RefundIn,
    ctx: PaymentRecord,
    current: CurrentUserDep,
    idem: IdempotencyDep,
    today: TodayDep,
    now: NowDep,
    response: Response,
) -> Written[RefundOut] | Written[ApprovalPendingOut] | JSONResponse:
    """Para çıkışı: `finance.payment.record` + `finance.cash.manage`; `Idempotency-Key` zorunlu.
    Alacak yok 409 `no_credit`; alacağı aşan tutar 422 `fields.amount`. İade onay kuralı
    (`refund`) tanımlıysa 202 `approval_pending`: iade onaylanınca yazılır."""
    if not ctx.access.can(Permission.FINANCE_CASH_MANAGE):
        raise ForbiddenError
    if idem.key is None:
        raise ApiError(
            HTTPStatus.UNPROCESSABLE_ENTITY,
            "idempotency_key_required",
            "İade isteği Idempotency-Key başlığıyla gönderilmeli.",
        )
    if (stored := await idem.replay(ctx.session, now)) is not None:
        return replayed(stored.status_code, stored.body)
    row = await account_svc.account_row(ctx.session, body.ledger_account_id)
    if row is None:  # başka sitenin hesabı da burada "yok"tur
        raise NotFoundError("Hesap bulunamadı.")
    try:
        request = await refund_svc.request_if_ruled(
            ctx.session,
            ctx.site,
            row.account,
            amount=body.amount,
            day=body.date,
            cash_account_id=body.cash_account_id,
            reason=body.reason or "",
            requester=Person(current.user.id, current.user.full_name),
            today=today,
            now=now,
        )
        if request is not None:
            pending = Written(
                data=ApprovalPendingOut(approval_request_id=request.id),
                message=f"{format_money_tr(body.amount)} iade onaya gönderildi (talep "
                f"#{request.number}); onaylanınca kaydedilir.",
            )
            response.status_code = status.HTTP_202_ACCEPTED
            await commit_with_key(ctx.session, idem, status.HTTP_202_ACCEPTED, pending)
            return pending
        refund = await refund_svc.record(
            ctx.session,
            row.account,
            amount=body.amount,
            day=body.date,
            cash_account_id=body.cash_account_id,
            reason=body.reason,
            today=today,
            recorded_by=current.user.full_name,
        )
    except FinanceRuleError as exc:
        raise finance_error(exc) from exc
    except ApprovalError as exc:
        raise ApiError(exc.status, exc.code, exc.message) from exc
    written = Written(
        data=RefundOut(
            id=refund.id,
            ledger_account_id=refund.ledger_account_id,
            amount=refund.amount,
            date=refund.date,
            cash_account_id=refund.cash_account_id,
            reason=refund.reason,
        ),
        message=f"{format_money_tr(refund.amount)} iade kaydedildi.",
    )
    await commit_with_key(ctx.session, idem, status.HTTP_201_CREATED, written)
    return written


# --- Hesaba bağlı bekleyen onaylar (A-FN-01) ------------------------------------------


@router.get(
    "/accounts/{account_id}/pending-approvals",
    summary="Cari hesaba bağlı bekleyen onaylar (iade, ödeme planı, ücret, ihtarname, düzeltme)",
)
async def account_pending_approvals(
    account_id: uuid.UUID, ctx: FinanceRead, paging: Annotated[PageParams, Depends()]
) -> Page[RequestListItem]:
    """Sonuçlanmamış (bekleyen ya da revizyondaki) talepler, en yeni üstte. Onaydaki iade
    bakiyeye henüz yansımadığından cari ekranında ayrıca gösterilir. Kararı onay ekranında
    verilir (`/approvals/{id}`)."""
    if await account_svc.account_row(ctx.session, account_id) is None:
        raise NotFoundError("Cari hesap bulunamadı.")
    query = account_svc.pending_approvals_query(account_id)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(await ctx.session.scalars(query.offset(paging.offset).limit(paging.page_size)))
    return Page(
        items=[await list_item(ctx, r) for r in rows],
        page=paging.page,
        page_size=paging.page_size,
        total=total,
    )
