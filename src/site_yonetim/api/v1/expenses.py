"""Gider ve belge uçları — docs/06 §2.7, docs/04 §9, docs/09 §3.

- Kayıt `multipart/form-data`: alanlar + isteğe bağlı `document` (PDF/JPG/PNG/WEBP, ≤ 10 MB,
  içerik imzası doğrulanır). "Ödendi" ise kasa hesabı zorunlu; kasadan çıkış aynı transaction'da.
- Silme/düzenleme yok: sonradan ödeme ve ters kayıt (`reverse`).
- Belge yalnız yetkili uçtan, `Content-Disposition: inline` ve temiz adla indirilir.
- Süzgeç (A-FN-06): yıl, ay (yılla birlikte), tarih aralığı, kategori, tedarikçi kartı,
  sözleşme — liste, özet ve Excel aynı süzgeci kullanır. Aylık kategori kırılımı (A-BG-02):
  `GET …/expenses/month-summary`.
- Tedarikçi kartı / sözleşme bağı (B-GD-03, B-GD-05) isteğe bağlı; `vendor` metni korunur.
"""

import datetime as dt
import uuid
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from site_yonetim.api.deps import (
    CurrentUserDep,
    NowDep,
    SettingsDep,
    SiteContext,
    TodayDep,
    require_permission,
)
from site_yonetim.api.schemas import Money, Page, PageParams, Written
from site_yonetim.api.v1.finance_common import (
    IdempotencyDep,
    commit_with_key,
    finance_error,
    replayed,
)
from site_yonetim.core.errors import NotFoundError
from site_yonetim.domain.access import Permission
from site_yonetim.domain.files import MAX_FILE_BYTES
from site_yonetim.domain.finance import FinanceRuleError
from site_yonetim.domain.text import format_money_tr, format_period_tr
from site_yonetim.models import CashAccount, Expense, ExpenseCategory, StoredFile
from site_yonetim.models.audit import AuditAction, record
from site_yonetim.services import expenses as svc
from site_yonetim.services import exports
from site_yonetim.services.files import FileStore

router = APIRouter(prefix="/sites/{slug}", tags=["gider"])
ExpensesRead = Annotated[SiteContext, Depends(require_permission(Permission.EXPENSES_READ))]
ExpensesManage = Annotated[SiteContext, Depends(require_permission(Permission.EXPENSES_MANAGE))]
Paging = Annotated[PageParams, Depends()]


def get_file_store(settings: SettingsDep) -> FileStore:
    return FileStore(settings.file_storage_root)


StoreDep = Annotated[FileStore, Depends(get_file_store)]


class ExpenseOut(BaseModel):
    id: uuid.UUID
    expense_category_id: uuid.UUID
    description: str = Field(description="sakinler bu metni görür")
    amount: Money = Field(description="düzeltme kaydında eksi")
    date: dt.date = Field(description="belge tarihi")
    vendor: str | None = Field(description="firma metni; kart seçildiyse kartın adı")
    vendor_id: uuid.UUID | None = Field(default=None, description="tedarikçi kartı (B-GD-03)")
    contract_id: uuid.UUID | None = Field(default=None, description="sözleşme (B-GD-05)")
    document_number: str | None
    note: str | None
    stored_file_id: uuid.UUID | None = Field(description="belge: GET …/files/{id}")
    paid_on: dt.date | None = Field(description="null = kaydedildi ama parası çıkmadı")
    cash_account_id: uuid.UUID | None
    is_paid: bool
    is_reversed: bool = Field(description="ters kaydı atılmış — toplama girmez")
    is_reversal: bool = Field(description="düzeltme kaydı — toplama girmez")
    reversal_of_id: uuid.UUID | None
    created_by_name: str | None
    created_at: dt.datetime

    @classmethod
    def of(cls, e: Expense) -> ExpenseOut:
        return cls(
            id=e.id,
            expense_category_id=e.expense_category_id,
            description=e.description,
            amount=e.amount,
            date=e.date,
            vendor=e.vendor,
            vendor_id=e.vendor_id,
            contract_id=e.contract_id,
            document_number=e.document_number,
            note=e.note,
            stored_file_id=e.stored_file_id,
            paid_on=e.paid_on,
            cash_account_id=e.cash_account_id,
            is_paid=e.paid_on is not None,
            is_reversed=e.is_reversed,
            is_reversal=e.reversal_of_id is not None,
            reversal_of_id=e.reversal_of_id,
            created_by_name=e.created_by_name,
            created_at=e.created_at,
        )


class CategoryTotalOut(BaseModel):
    category_id: uuid.UUID
    name: str
    total: Money
    count: int


class ExpenseSummaryOut(BaseModel):
    total: Money = Field(description="gerçekleşen gider (geri alınan ve düzeltmeler hariç)")
    unpaid_total: Money
    unpaid_count: int
    by_category: list[CategoryTotalOut]


class ExpensePage(Page[ExpenseOut]):
    summary: ExpenseSummaryOut


def _summary_out(summary: svc.Summary) -> ExpenseSummaryOut:
    return ExpenseSummaryOut(
        total=summary.total,
        unpaid_total=summary.unpaid_total,
        unpaid_count=summary.unpaid_count,
        by_category=[
            CategoryTotalOut(category_id=c.category_id, name=c.name, total=c.total, count=c.count)
            for c in summary.by_category
        ],
    )


def expense_filter(
    year: Annotated[int | None, Query(ge=2000, le=2100)] = None,
    month: Annotated[int | None, Query(ge=1, le=12, description="1–12; `year` ile")] = None,
    date_from: Annotated[dt.date | None, Query(description="belge tarihi ≥")] = None,
    date_to: Annotated[dt.date | None, Query(description="belge tarihi ≤")] = None,
    category_id: uuid.UUID | None = None,
    vendor_id: Annotated[uuid.UUID | None, Query(description="tedarikçi kartı")] = None,
    contract_id: Annotated[uuid.UUID | None, Query(description="sözleşme")] = None,
) -> svc.ExpenseFilter:
    try:
        return svc.ExpenseFilter(
            year=year,
            month=month,
            date_from=date_from,
            date_to=date_to,
            category_id=category_id,
            vendor_id=vendor_id,
            contract_id=contract_id,
        ).check()
    except FinanceRuleError as exc:
        raise finance_error(exc) from exc


Filters = Annotated[svc.ExpenseFilter, Depends(expense_filter)]


@router.get("/expenses", summary="Giderler (yeni üstte) ve özet")
async def list_expenses(
    ctx: ExpensesRead,
    paging: Paging,
    filters: Filters,
    paid: Literal["all", "paid", "unpaid"] = "all",
) -> ExpensePage:
    query = svc.list_query(filters, paid=paid)
    total = await ctx.session.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(await ctx.session.scalars(query.offset(paging.offset).limit(paging.page_size)))
    summary = await svc.summary(ctx.session, filters)
    return ExpensePage(
        items=[ExpenseOut.of(e) for e in rows],
        page=paging.page,
        page_size=paging.page_size,
        total=total,
        summary=_summary_out(summary),
    )


class ExpenseMonthSummaryOut(ExpenseSummaryOut):
    year: int
    month: int
    period: str = Field(description="`12/2026`")


@router.get(
    "/expenses/month-summary",
    summary="Ayın gider toplamı ve kategori kırılımı (boşsa bu ay)",
)
async def month_summary(
    ctx: ExpensesRead,
    today: TodayDep,
    year: Annotated[int | None, Query(ge=2000, le=2100, description="boşsa bu yıl")] = None,
    month: Annotated[int | None, Query(ge=1, le=12, description="boşsa bu ay")] = None,
) -> ExpenseMonthSummaryOut:
    """A-BG-02: "Bu ay giderleri" kartı — gerçekleşen gider (geri alınan ve düzeltmeler hariç),
    ödenmemiş kısım ve kategori kırılımı; toplamlar veritabanında."""
    y = year or today.year
    m = month or (today.month if year is None or year == today.year else 1)
    summary = await svc.summary(ctx.session, svc.ExpenseFilter(year=y, month=m))
    return ExpenseMonthSummaryOut(
        **_summary_out(summary).model_dump(), year=y, month=m, period=format_period_tr(y, m)
    )


async def _expense(ctx: SiteContext, expense_id: uuid.UUID, *, lock: bool = False) -> Expense:
    expense = await svc.get(ctx.session, expense_id, lock=lock)
    if expense is None:
        raise NotFoundError("Gider bulunamadı.")
    return expense


@router.get(
    "/expenses/export.xlsx",
    summary="Giderler Excel (aynı filtreler, sayfalama yok)",
    response_class=Response,
    responses={200: {"content": {exports.XLSX_MEDIA_TYPE: {}}}},
)
async def export_expenses(
    ctx: ExpensesRead,
    filters: Filters,
    paid: Literal["all", "paid", "unpaid"] = "all",
) -> Response:
    session = ctx.session
    rows = list(await session.scalars(svc.list_query(filters, paid=paid)))
    categories = dict(
        (await session.execute(select(ExpenseCategory.id, ExpenseCategory.name))).all()
    )
    accounts = dict((await session.execute(select(CashAccount.id, CashAccount.name))).all())

    def status_of(e: Expense) -> str:
        if e.reversal_of_id is not None:
            return "Düzeltme kaydı"
        return "Geri alındı" if e.is_reversed else ""

    data = exports.expense_rows_xlsx(
        [
            (
                e.date,
                e.description,
                categories.get(e.expense_category_id),
                e.vendor,
                e.document_number,
                e.amount,
                e.paid_on is not None,
                e.paid_on,
                accounts.get(e.cash_account_id) if e.cash_account_id else None,
                status_of(e),
            )
            for e in rows
        ]
    )
    name = _export_name(filters)
    extra = {
        "month": filters.month,
        "date_from": filters.date_from.isoformat() if filters.date_from else None,
        "date_to": filters.date_to.isoformat() if filters.date_to else None,
        "vendor_id": filters.vendor_id,
        "contract_id": filters.contract_id,
    }
    logged = {
        "year": filters.year,
        "category_id": filters.category_id,
        "paid": paid,
        "rows": len(rows),
        **{k: v for k, v in extra.items() if v is not None},  # yalnız kullanılan süzgeçler
    }
    record(session, AuditAction.EXPORT, "expenses", None, logged)  # M-24: dışa aktarma
    await session.commit()
    return Response(
        data,
        media_type=exports.XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


def _export_name(filters: svc.ExpenseFilter) -> str:
    """`giderler-2026-12.xlsx` · `giderler-2026.xlsx` · `giderler-2026-11-01_2026-11-30.xlsx`"""
    parts = []
    if filters.year is not None:
        parts.append(f"{filters.year}-{filters.month:02d}" if filters.month else str(filters.year))
    if filters.date_from or filters.date_to:
        start = filters.date_from.isoformat() if filters.date_from else ""
        end = filters.date_to.isoformat() if filters.date_to else ""
        parts.append(f"{start}_{end}")
    return "-".join(["giderler", *parts]) + ".xlsx"


@router.get("/expenses/{expense_id}", summary="Gider")
async def get_expense(expense_id: uuid.UUID, ctx: ExpensesRead) -> ExpenseOut:
    return ExpenseOut.of(await _expense(ctx, expense_id))


@router.post(
    "/expenses",
    status_code=status.HTTP_201_CREATED,
    summary="Gider kaydet (multipart, belge isteğe bağlı)",
    response_model=Written[ExpenseOut],
)
async def create_expense(
    ctx: ExpensesManage,
    expense_category_id: Annotated[uuid.UUID, Form()],
    description: Annotated[str, Form(min_length=3, max_length=200)],
    amount: Annotated[Money, Form(description="metin, `1234.56`")],
    date: Annotated[dt.date, Form(description="belge tarihi")],
    current: CurrentUserDep,
    idem: IdempotencyDep,
    store: StoreDep,
    today: TodayDep,
    now: NowDep,
    vendor: Annotated[str | None, Form(max_length=200)] = None,
    vendor_id: Annotated[
        uuid.UUID | None, Form(description="tedarikçi kartı; verilirse `vendor` kartın adı olur")
    ] = None,
    contract_id: Annotated[
        uuid.UUID | None,
        Form(description="sözleşme; karta bağlıysa tedarikçi onunla aynı olmalı (boşsa dolar)"),
    ] = None,
    document_number: Annotated[str | None, Form(max_length=200)] = None,
    note: Annotated[str | None, Form(max_length=1000)] = None,
    paid: Annotated[bool, Form(description="ödendi olarak kaydet")] = False,
    paid_on: Annotated[dt.date | None, Form()] = None,
    cash_account_id: Annotated[uuid.UUID | None, Form()] = None,
    document: Annotated[
        UploadFile | None, File(description="PDF, JPG, PNG, WEBP · ≤ 10 MB")
    ] = None,
) -> Written[ExpenseOut] | JSONResponse:
    written: str | None = None
    try:
        if (stored := await idem.replay(ctx.session, now)) is not None:
            return replayed(stored.status_code, stored.body)
        upload = None
        if document is not None and (document.filename or document.size):
            upload = svc.Document(document.filename, await document.read(MAX_FILE_BYTES + 1))
        created = await svc.create(
            ctx.session,
            svc.NewExpense(
                expense_category_id=expense_category_id,
                description=description,
                amount=amount,
                day=date,
                vendor=vendor,
                document_number=document_number,
                note=note,
                paid=paid,
                paid_on=paid_on or None,
                cash_account_id=cash_account_id or None,
                vendor_id=vendor_id or None,
                contract_id=contract_id or None,
            ),
            today=today,
            created_by=current.user.full_name,
            document=upload,
            store=store,
        )
        written = created.written_path
        expense = created.expense
        state = "ödendi olarak " if expense.paid_on else ""
        result = Written(
            data=ExpenseOut.of(expense),
            message=f"{format_money_tr(expense.amount)} gider {state}kaydedildi.",
        )
        await commit_with_key(ctx.session, idem, status.HTTP_201_CREATED, result)
    except FinanceRuleError as exc:
        if written:
            store.delete(written)  # reddedilen kayıttan diskte iz kalmaz
        raise finance_error(exc) from exc
    except BaseException:
        if written:
            store.delete(written)
        raise
    return result


class PayIn(BaseModel):
    cash_account_id: uuid.UUID
    paid_on: dt.date


@router.post(
    "/expenses/{expense_id}/pay", summary="Sonradan öde", response_model=Written[ExpenseOut]
)
async def pay_expense(
    expense_id: uuid.UUID,
    ctx: ExpensesManage,
    body: PayIn,
    current: CurrentUserDep,
    idem: IdempotencyDep,
    today: TodayDep,
    now: NowDep,
) -> Written[ExpenseOut] | JSONResponse:
    try:
        if (stored := await idem.replay(ctx.session, now)) is not None:
            return replayed(stored.status_code, stored.body)
        expense = await _expense(ctx, expense_id, lock=True)
        await svc.pay(
            ctx.session,
            expense,
            cash_account_id=body.cash_account_id,
            paid_on=body.paid_on,
            today=today,
            created_by=current.user.full_name,
        )
    except FinanceRuleError as exc:
        raise finance_error(exc) from exc
    result = Written(
        data=ExpenseOut.of(expense),
        message=f"Gider ödendi; {format_money_tr(expense.amount)} kasadan düştü.",
    )
    await commit_with_key(ctx.session, idem, status.HTTP_200_OK, result)
    return result


class ReverseIn(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


@router.post(
    "/expenses/{expense_id}/reverse",
    summary="Geri al (eksi tutarlı düzeltme kaydı)",
    response_model=Written[ExpenseOut],
)
async def reverse_expense(
    expense_id: uuid.UUID,
    ctx: ExpensesManage,
    body: ReverseIn,
    current: CurrentUserDep,
    idem: IdempotencyDep,
    today: TodayDep,
    now: NowDep,
) -> Written[ExpenseOut] | JSONResponse:
    try:
        if (stored := await idem.replay(ctx.session, now)) is not None:
            return replayed(stored.status_code, stored.body)
        expense = await _expense(ctx, expense_id, lock=True)
        correction = await svc.reverse(
            ctx.session, expense, reason=body.reason, today=today, created_by=current.user.full_name
        )
    except FinanceRuleError as exc:
        raise finance_error(exc) from exc
    returned = " ödenen tutar kasaya geri girdi." if expense.paid_on else ""
    result = Written(
        data=ExpenseOut.of(correction),
        message=f"Gider geri alındı (düzeltme kaydı oluşturuldu).{returned}",
    )
    await commit_with_key(ctx.session, idem, status.HTTP_200_OK, result)
    return result


# --- Belge indirme -----------------------------------------------------------------


@router.get(
    "/files/{file_id}",
    summary="Belgeyi indir",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}, "image/*": {}}}},
)
async def download_file(file_id: uuid.UUID, ctx: ExpensesRead, store: StoreDep) -> Response:
    """Belge bağlı olduğu kaydın iznine göre (bugün yalnız gider: `expenses.read`)."""
    row = await svc.stored_file(ctx.session, file_id)
    if row is None or not await svc.is_expense_document(ctx.session, file_id):
        raise NotFoundError("Belge bulunamadı.")
    response = send_document(row, store)
    # Kişisel veri içerebilecek belge indirildi (docs/09 §6).
    record(ctx.session, AuditAction.DOWNLOAD, "stored_files", row.id, {"file_name": row.file_name})
    await ctx.session.commit()
    return response


def send_document(row: StoredFile, store: FileStore) -> Response:
    """Belgeyi `inline` ve temizlenmiş adla döndürür; diskte yoksa 404."""
    try:
        data = store.read(row.storage_path)
    except (FileNotFoundError, ValueError) as exc:
        raise NotFoundError("Belge bulunamadı.") from exc
    ascii_name = (
        row.file_name.encode("ascii", "replace").decode().replace("?", "_").replace('"', "_")
    )
    disposition = f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(row.file_name)}"
    return Response(
        data,
        media_type=row.content_type,
        headers={"Content-Disposition": disposition, "Cache-Control": "private, no-store"},
    )
