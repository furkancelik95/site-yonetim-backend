"""Bölüm bazında tek tahsilat (#100 C-21). Açık site kapsamında; transaction'ı çağıran yönetir.

Malik aynı zamanda oturuyorsa (ya da kiracı + malik birlikte ödüyorsa) bölümün hesapları tek
işlemde ödenir. Paranın hesaplar arasında **hangi sırayla** dağıtılacağı ürün kararı bekliyor
(kararlar 22.12.2026, madde 10 — docs/12); bu yüzden sistem dağıtım önermez:

1. Önizleme: bölümün açık hesapları, bakiyeleri ve açık borçları (`preview`).
2. Kayıt: istemci **hesap başına tutarı açıkça** verir (`record`). Her hesap için ayrı tahsilat
   kaydı yazılır — mevcut tahsilat servisi (`payments.record_payment`: FIFO mahsup, cari alacak,
   kasaya giriş) olduğu gibi kullanılır — ve hepsi tek makbuz grubuna (`receipt_group_id`)
   bağlanır. Hepsi ya hep ya hiç: bir hesapta kural ihlali olursa hiçbir tahsilat yazılmaz.

Hesaplar yazmadan önce sıralı kilitlenir (`ledger.lock_accounts`): eşzamanlı tahsilat aynı borcu
iki kez kapatamaz, iki bölüm tahsilatı birbirini kilitlemez.
"""

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from site_yonetim.domain.charging.payments import PaymentMethod
from site_yonetim.domain.finance import FinanceRuleError
from site_yonetim.domain.money import ZERO
from site_yonetim.models import Block, LedgerAccount, LedgerEntry, Unit
from site_yonetim.services import accounts as accounts_svc
from site_yonetim.services import ledger, payments

OPEN_DEBTS_SHOWN = 50  # önizlemede hesap başına gösterilen en eski açık borç sayısı
ITEMS_MAX = 10  # bir bölümde olabilecek açık hesap sayısının üstünde güvenli sınır


@dataclass(frozen=True, slots=True)
class DebtLine:
    entry_id: uuid.UUID
    description: str
    due_date: date
    is_late_fee: bool
    open_amount: Decimal


@dataclass(frozen=True, slots=True)
class AccountPreview:
    row: accounts_svc.AccountRow
    open_total: Decimal
    open_debt_count: int
    open_debts: list[DebtLine]  # en eski OPEN_DEBTS_SHOWN tanesi (mahsup sırasıyla)


@dataclass(frozen=True, slots=True)
class UnitPreview:
    unit_id: uuid.UUID
    unit_name: str
    accounts: list[AccountPreview]


async def unit_name(session: AsyncSession, unit_id: uuid.UUID) -> str | None:
    """Bölümün görünen adı (`A-12`); bölüm bu sitede yoksa None."""
    row = (
        await session.execute(
            select(Unit.number, Block.name)
            .join(Block, and_(Block.id == Unit.block_id, Block.site_id == Unit.site_id))
            .where(Unit.id == unit_id)
        )
    ).first()
    if row is None:
        return None
    number, block = row
    return f"{block}-{number}" if block else str(number)


async def _open_accounts(
    session: AsyncSession, unit_id: uuid.UUID
) -> list[accounts_svc.AccountRow]:
    query = (
        accounts_svc.accounts_query()
        .where(LedgerAccount.unit_id == unit_id, LedgerAccount.is_closed.is_(False))
        .order_by(LedgerAccount.kind, LedgerAccount.reference_code)
    )
    return [accounts_svc.to_row(tuple(r)) for r in await session.execute(query)]


async def preview(session: AsyncSession, unit_id: uuid.UUID) -> UnitPreview | None:
    name = await unit_name(session, unit_id)
    if name is None:
        return None
    result: list[AccountPreview] = []
    for row in await _open_accounts(session, unit_id):
        debts = await payments.open_debts(session, row.account.id)
        shown = debts[:OPEN_DEBTS_SHOWN]
        rows = await session.execute(
            select(LedgerEntry.id, LedgerEntry.description).where(
                LedgerEntry.id.in_([d.entry_id for d in shown])
            )
        )
        descriptions: dict[uuid.UUID, str] = dict(rows.all())
        result.append(
            AccountPreview(
                row=row,
                open_total=sum((d.open_amount for d in debts), ZERO),
                open_debt_count=len(debts),
                open_debts=[
                    DebtLine(
                        d.entry_id,
                        descriptions.get(d.entry_id, ""),
                        d.due_date,
                        d.is_late_fee,
                        d.open_amount,
                    )
                    for d in shown
                ],
            )
        )
    return UnitPreview(unit_id, name, result)


@dataclass(frozen=True, slots=True)
class Item:
    ledger_account_id: uuid.UUID
    amount: Decimal


@dataclass(frozen=True, slots=True)
class RecordedUnitPayment:
    receipt_group_id: uuid.UUID
    unit_name: str
    parts: list[tuple[accounts_svc.AccountRow, payments.RecordedPayment]]

    @property
    def total(self) -> Decimal:
        return sum((p.payment.amount for _, p in self.parts), ZERO)


async def record(
    session: AsyncSession,
    unit_id: uuid.UUID,
    items: list[Item],
    *,
    day: date,
    method: PaymentMethod,
    reference: str | None,
    note: str | None,
    today: date,
    recorded_by: str,
    cash_account_id: uuid.UUID | None,
) -> RecordedUnitPayment | None:
    """Hesap başına verilen tutarlarla tek işlemde tahsilat; bölüm yoksa None.

    Hata alanları satır numarasıyla döner (`items.{n}.amount`, `items.{n}.ledger_account_id`;
    n 1'den sayar). Ortak alanlar (`date`, `cash_account_id`) olduğu gibi kalır."""
    name = await unit_name(session, unit_id)
    if name is None:
        return None
    if not items:
        raise FinanceRuleError("items_required", "En az bir hesap için tutar girin.", field="items")
    if len(items) > ITEMS_MAX:
        raise FinanceRuleError(
            "too_many_items", f"Tek işlemde en çok {ITEMS_MAX} hesap ödenebilir.", field="items"
        )
    rows = {r.account.id: r for r in await _open_accounts(session, unit_id)}
    seen: set[uuid.UUID] = set()
    for index, item in enumerate(items, start=1):
        field = f"items.{index}.ledger_account_id"
        if item.ledger_account_id in seen:
            raise FinanceRuleError(
                "duplicate_account", "Aynı hesap iki kez yazılamaz; tutarları birleştirin.",
                field=field,
            )  # fmt: skip
        seen.add(item.ledger_account_id)
        if item.ledger_account_id not in rows:
            raise FinanceRuleError(
                "account_not_in_unit",
                f"Bu hesap {name} bölümünün açık hesapları arasında değil.",
                field=field,
            )
    # Hepsi baştan, sıralı kilitlenir: her tahsilat kendi hesabını yeniden kilitler (aynı işlem).
    await ledger.lock_accounts(session, list(seen))
    group = uuid.uuid7()
    parts: list[tuple[accounts_svc.AccountRow, payments.RecordedPayment]] = []
    for index, item in enumerate(items, start=1):
        row = rows[item.ledger_account_id]
        try:
            recorded = await payments.record_payment(
                session,
                row.account,
                amount=item.amount,
                day=day,
                method=method,
                reference=reference,
                note=note,
                today=today,
                recorded_by=recorded_by,
                cash_account_id=cash_account_id,
                receipt_group_id=group,
            )
        except FinanceRuleError as exc:
            if exc.field == "amount":
                raise FinanceRuleError(
                    exc.code, exc.message, field=f"items.{index}.amount", conflict=exc.conflict
                ) from exc
            raise
        parts.append((row, recorded))
    return RecordedUnitPayment(group, name, parts)
