"""Site yapısı servisleri: blok, bölüm, kişi, bölüm–kişi ilişkisi (docs/03 §3–§5).

Hepsi **açık site kapsamında** çağrılır (uç noktada `site_context`); filtre ve damga kiracı
katmanından gelir. Silme yok: bölüm `is_active=False`, ilişki `end_date` ile biter.
Toplama ve sayma veritabanında; sayfa başına sabit sayıda sorgu (N+1 yok, docs/08 §3).
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from site_yonetim.domain.finance import LedgerSource, PeriodStatus
from site_yonetim.domain.invitations import HouseholdStatus
from site_yonetim.domain.structure import (
    FULL_SHARE,
    SHARE_TOLERANCE,
    VERSIONED_FIELDS,
    AccountKind,
    PartyRole,
    StructureRuleError,
    UnitUsage,
    accounts_to_open,
    check_owner_share,
    check_party_end,
    earliest_effective_date,
    is_active_on,
    month_start,
    most_common_count,
    owner_occupant_closable,
    owner_occupant_close_from,
    reference_base,
    reference_code,
    setup_effective_floor,
)
from site_yonetim.domain.text import tr_lower
from site_yonetim.models import (
    Block,
    CommonArea,
    HouseholdMember,
    LedgerAccount,
    LedgerEntry,
    Period,
    Person,
    Unit,
    UnitAttributeChange,
    UnitParty,
    UnitType,
)
from site_yonetim.models.audit import AuditAction, record


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


# --- Blok ---------------------------------------------------------------------


async def get_block(session: AsyncSession, block_id: uuid.UUID) -> Block | None:
    block: Block | None = await session.scalar(select(Block).where(Block.id == block_id))
    return block


async def ensure_block_name_free(
    session: AsyncSession, name: str, *, except_id: uuid.UUID | None = None
) -> None:
    # PostgreSQL lower() Türkçe I/İ'yi bilmez; sitedeki blok sayısı küçük, Python'da karşılaştır.
    key = tr_lower(" ".join(name.split()))
    rows = await session.execute(select(Block.id, Block.name))
    if any(tr_lower(" ".join(n.split())) == key and i != except_id for i, n in rows):
        raise StructureRuleError(
            "block_already_exists", "name", "Bu sitede aynı adlı bir blok zaten var."
        )


# --- Bölüm --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CurrentParties:
    owners: list[Person]
    tenants: list[Person]


async def current_parties(
    session: AsyncSession, unit_ids: list[uuid.UUID], today: date
) -> dict[uuid.UUID, CurrentParties]:
    """Verilen bölümlerin bugünkü malik ve kiracıları — tek sorgu."""
    result: dict[uuid.UUID, CurrentParties] = defaultdict(lambda: CurrentParties([], []))
    if not unit_ids:
        return result
    rows = await session.execute(
        select(UnitParty.unit_id, UnitParty.role, Person)
        .join(Person, and_(Person.id == UnitParty.person_id, Person.site_id == UnitParty.site_id))
        .where(
            UnitParty.unit_id.in_(unit_ids),
            UnitParty.role.in_([PartyRole.OWNER.value, PartyRole.TENANT.value]),
            UnitParty.start_date <= today,
            or_(UnitParty.end_date.is_(None), UnitParty.end_date >= today),
        )
        .order_by(Person.last_name, Person.first_name)
    )
    for unit_id, role, person in rows:
        bucket = result[unit_id]
        (bucket.owners if role == PartyRole.OWNER.value else bucket.tenants).append(person)
    return result


def units_query(
    *,
    block_id: uuid.UUID | None,
    is_active: bool | None,
    q: str | None,
    usage: UnitUsage | None = None,
) -> Select[Unit, Block, UnitType]:
    query = (
        select(Unit, Block, UnitType)
        .join(Block, and_(Block.id == Unit.block_id, Block.site_id == Unit.site_id))
        .outerjoin(
            UnitType, and_(UnitType.id == Unit.unit_type_id, UnitType.site_id == Unit.site_id)
        )
    )
    if block_id is not None:
        query = query.where(Unit.block_id == block_id)
    if is_active is not None:
        query = query.where(Unit.is_active.is_(is_active))
    if usage is not None:  # A-BB-04: konut / ticari / depo / otopark
        query = query.where(Unit.usage == usage.value)
    if q:
        term = q.strip()
        compact = term.replace("-", "").replace(" ", "")
        query = query.where(
            or_(
                Unit.number.ilike(_like(term)),
                func.concat(Block.name, Unit.number).ilike(_like(compact)),
                Unit.commercial_title.ilike(_like(term)),
            )
        )
    # Doğal sıra: blok sırası, sonra "2" < "10"
    return query.order_by(Block.sort_order, Block.name, func.length(Unit.number), Unit.number)


async def ensure_unit_number_free(
    session: AsyncSession, block_id: uuid.UUID, number: str, *, except_id: uuid.UUID | None = None
) -> None:
    query = select(Unit.id).where(Unit.block_id == block_id, Unit.number == number)
    if except_id is not None:
        query = query.where(Unit.id != except_id)
    if await session.scalar(query):
        raise StructureRuleError(
            "unit_already_exists", "number", "Bu blokta aynı numaralı bir bölüm zaten var."
        )


async def require_block(session: AsyncSession, block_id: uuid.UUID) -> Block:
    block = await get_block(session, block_id)
    if block is None:  # başka sitenin bloğu da burada "yok"tur
        raise StructureRuleError("block_not_found", "block_id", "Seçilen blok bulunamadı.")
    return block


async def require_unit_type(session: AsyncSession, unit_type_id: uuid.UUID) -> UnitType:
    unit_type = await session.scalar(select(UnitType).where(UnitType.id == unit_type_id))
    if unit_type is None:
        raise StructureRuleError(
            "unit_type_not_found", "unit_type_id", "Seçilen daire tipi bulunamadı."
        )
    return unit_type


def check_land_share(numerator: int | None, denominator: int | None) -> None:
    if (numerator is None) != (denominator is None):
        field = "land_share_denominator" if denominator is None else "land_share_numerator"
        raise StructureRuleError(
            "land_share_incomplete", field, "Arsa payı için pay ve payda birlikte girilmeli."
        )
    if numerator is not None and denominator is not None and not 0 < numerator <= denominator:
        raise StructureRuleError(
            "land_share_invalid",
            "land_share_numerator",
            "Arsa payı, paydadan büyük olamaz ve sıfırdan büyük olmalı.",
        )


# --- Kişi ---------------------------------------------------------------------


def people_query(q: str | None) -> Select[Person]:
    query = select(Person).where(Person.merged_into_id.is_(None))  # birleşen kişi görünmez
    if q:
        query = query.where(Person.search_name.like(_like(tr_lower(" ".join(q.split())))))
    return query.order_by(Person.last_name, Person.first_name, Person.id)


async def require_person(session: AsyncSession, person_id: uuid.UUID) -> Person:
    person = await session.scalar(
        select(Person).where(Person.id == person_id, Person.merged_into_id.is_(None))
    )
    if person is None:
        raise StructureRuleError("person_not_found", "person_id", "Seçilen kişi bulunamadı.")
    return person


# --- Bölüm–kişi ilişkisi -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PendingOccupantClose:
    """Kiracı eklendi ama malikin `-O` hesabı henüz kapanmadı; günlük yapı işi kapatacak."""

    account: LedgerAccount
    close_from: date  # en erken kapanış: kiracı başlangıç ayının ertesi ayının 1'i
    has_balance: bool  # bakiye sıfır değil: sıfırlanana kadar açık kalır


@dataclass(frozen=True, slots=True)
class AddedParty:
    party: UnitParty
    opened_accounts: list[LedgerAccount]
    # Kiracı eklenince hemen sonlandırılan malik oturan (`-O`) hesapları (docs/03 §5)
    closed_accounts: list[LedgerAccount] = field(default_factory=list)
    # Şimdilik açık kalan, günlük yapı işinin kapatacağı malik oturan hesapları
    kept_open_accounts: list[PendingOccupantClose] = field(default_factory=list)
    # Kişinin bu bölümdeki kapalı oturan hesabı yeniden açıldıysa (aynı kişi yeniden eklendi)
    reopened_accounts: list[LedgerAccount] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class EndedParty:
    party: UnitParty
    # Kiracı çıkınca maliğe yeniden açılan (ya da ilk kez açılan) oturan hesapları
    reopened_accounts: list[LedgerAccount] = field(default_factory=list)


ZERO_BALANCE = Decimal(0)
OCCUPANT_CLOSED_REASON = (
    "Bölümde kiracı (oturan) var ve başlangıç ayı geçti; malikin oturan hesabı sonlandırıldı."
)
OCCUPANT_REOPENED_REASON = "Bölümde etkin kiracı kalmadı; malik yeniden oturan, hesabı açıldı."


async def _active_parties(
    session: AsyncSession, unit_id: uuid.UUID, role: PartyRole, day: date
) -> list[UnitParty]:
    rows = await session.scalars(
        select(UnitParty).where(
            UnitParty.unit_id == unit_id,
            UnitParty.role == role.value,
            UnitParty.start_date <= day,
            or_(UnitParty.end_date.is_(None), UnitParty.end_date >= day),
        )
    )
    return list(rows)


async def add_party(
    session: AsyncSession,
    *,
    unit: Unit,
    block: Block,
    person: Person,
    role: PartyRole,
    start_date: date,
    share_percent: Decimal = FULL_SHARE,
    today: date | None = None,
) -> AddedParty:
    """Bölüme malik/kiracı/oturan/vekil ekler ve gereken cari hesapları açar (docs/03 §5).

    `today`: kiracı başlangıcı geçmiş bir aydaysa malikin bakiyesiz `-O` hesabını hemen
    kapatmak için. Verilmezse kapanışı günlük yapı işi yapar.
    """
    if role is PartyRole.OWNER:
        owners = await _active_parties(session, unit.id, PartyRole.OWNER, start_date)
        if any(p.person_id == person.id for p in owners):
            raise StructureRuleError(
                "party_already_active", "person_id", "Bu kişi zaten bu bölümün maliki."
            )
        check_owner_share((p.share_percent for p in owners), share_percent)
    elif any(
        p.person_id == person.id for p in await _active_parties(session, unit.id, role, start_date)
    ):
        raise StructureRuleError(
            "party_already_active", "person_id", "Bu kişinin bu bölümde aynı rolde etkin kaydı var."
        )

    party = UnitParty(
        unit_id=unit.id,
        person_id=person.id,
        role=role.value,
        share_percent=share_percent if role is PartyRole.OWNER else FULL_SHARE,
        start_date=start_date,
    )
    session.add(party)

    has_tenant = bool(await _active_parties(session, unit.id, PartyRole.TENANT, start_date))
    opened, reopened = await _open_accounts(
        session,
        unit=unit,
        block=block,
        person_id=person.id,
        accounts=accounts_to_open(role, unit_has_active_tenant=has_tenant),
    )
    closed: list[LedgerAccount] = []
    kept: list[PendingOccupantClose] = []
    if role is PartyRole.TENANT:
        closed, kept = await _review_owner_occupants(session, unit.id, person.id, start_date, today)
    await session.flush()
    return AddedParty(party, opened, closed, kept, reopened)


async def end_party(session: AsyncSession, party: UnitParty, end_date: date) -> EndedParty:
    """Kiracı çıkışı vb.: kayıt silinmez, bitiş tarihi girilir (docs/03 §4).

    Çıkan kiracıysa ve ertesi gün bölümde etkin kiracı kalmıyorsa malik yeniden oturandır:
    malikin oturan (`-O`) hesabı mevcut kuralla açılır — kapatılmışsa yeniden açılır, hiç
    yoksa yeni kodla açılır (docs/03 §5, docs/04 §4.5 "kiracı çıktıysa malikin oturan hesabı").
    """
    check_party_end(party.start_date, party.end_date, end_date)
    party.end_date = end_date
    await session.flush()
    reopened: list[LedgerAccount] = []
    if party.role == PartyRole.TENANT.value:
        day = end_date + timedelta(days=1)
        if not await _active_parties(session, party.unit_id, PartyRole.TENANT, day):
            unit = await session.get(Unit, party.unit_id)
            block = await session.get(Block, unit.block_id) if unit is not None else None
            if unit is not None and block is not None:
                for owner in await _active_parties(session, unit.id, PartyRole.OWNER, day):
                    opened, again = await _open_accounts(
                        session,
                        unit=unit,
                        block=block,
                        person_id=owner.person_id,
                        accounts=accounts_to_open(PartyRole.OWNER, unit_has_active_tenant=False),
                    )
                    reopened.extend(
                        a for a in [*opened, *again] if a.kind == AccountKind.OCCUPANT.value
                    )
                await session.flush()
    return EndedParty(party, reopened)


@dataclass(frozen=True, slots=True)
class ReinstatedParty:
    party: UnitParty
    previous_end: date
    # Malik geri geldi ve bölümde kiracı yok: kapalı oturan (`-O`) hesabı yeniden açıldı
    reopened_accounts: list[LedgerAccount] = field(default_factory=list)
    opened_accounts: list[LedgerAccount] = field(default_factory=list)
    # Kiracı geri geldi: çıkışta yeniden açılan malik `-O` hesabı kurala göre yeniden kapandı …
    closed_accounts: list[LedgerAccount] = field(default_factory=list)
    # … ya da (başlangıç ayı geçmedi / bakiye var) günlük yapı işi kapatacak
    kept_open_accounts: list[PendingOccupantClose] = field(default_factory=list)
    # Bitişten sonraki aylara yazılmış tahakkuk satırı: tutarlar değişmez, düzeltme elle
    charges_after_end: int = 0


async def reinstate_party(
    session: AsyncSession, party: UnitParty, *, today: date
) -> ReinstatedParty:
    """Yanlışlıkla sona erdirilen ilişkiyi geri alır (A-KS-02): bitiş tarihi kaldırılır.

    Cari hesap etkileri bitişin tersine, mevcut kurallarla çevrilir (docs/03 §5):
    - **Kiracı:** çıkışta malike yeniden açılan oturan (`-O`) hesabı, kiracı eklenmiş gibi
      kapanır — başlangıç ayı geçtiyse ve bakiye sıfırsa hemen, değilse günlük yapı işiyle.
    - **Malik:** gereken hesaplar (kiracı yoksa `-O`) kapalıysa aynı kodla yeniden açılır.
    Finansal kayıt değişmez: bitişten sonraki aylara yazılmış tahakkuklar sayılır ve bildirilir
    (K9 kıst payı yeniden dağıtılmaz; gerekirse tahakkuk düzeltmesi). Kapanmış döneme düşen
    geri alma, aynı kişinin sonradan açılmış aynı rol kaydı ve %100'ü aşan malik hissesi
    engellenir.
    """
    if party.end_date is None:
        raise StructureRuleError(
            "party_not_ended", None, "Bu ilişki sona erdirilmemiş; geri alınacak bir şey yok."
        )
    previous_end = party.end_date
    resume = previous_end + timedelta(days=1)
    earliest = await earliest_effective(session, today)
    if resume < earliest:
        raise StructureRuleError(
            "period_locked",
            "end_date",
            f"İlişki {resume:%d.%m.%Y} tarihinden itibaren geri açılacaktı ama bu tarih kapanmış "
            f"bir döneme düşüyor (en erken {earliest:%d.%m.%Y}). Geri alınamaz; gerekirse "
            "ilişkiyi yeni başlangıç tarihiyle yeniden ekleyin.",
        )
    role = PartyRole(party.role)
    if role is PartyRole.RESIDENT:
        member = await session.scalar(
            select(HouseholdMember.id)
            .where(
                HouseholdMember.unit_id == party.unit_id,
                HouseholdMember.person_id == party.person_id,
            )
            .limit(1)
        )
        if member is not None:
            raise StructureRuleError(
                "household_member",
                None,
                "Bu oturan kaydı hane üyeliğinden geliyor; hane üyesini yeniden davet edin.",
            )
    later = list(
        await session.scalars(
            select(UnitParty).where(
                UnitParty.unit_id == party.unit_id,
                UnitParty.role == party.role,
                UnitParty.id != party.id,
                or_(UnitParty.end_date.is_(None), UnitParty.end_date >= resume),
            )
        )
    )
    if any(p.person_id == party.person_id for p in later):
        raise StructureRuleError(
            "party_already_active",
            "person_id",
            "Bu kişinin bölümde aynı rolde sonradan açılmış bir kaydı var; geri almak yerine o "
            "kaydı kullanın.",
        )
    if role is PartyRole.OWNER:
        days = {resume} | {p.start_date for p in later if p.start_date > resume}
        busiest = max(
            sum(
                (p.share_percent for p in later if is_active_on(p.start_date, p.end_date, day)),
                Decimal(0),
            )
            for day in days
        )
        if busiest + party.share_percent > FULL_SHARE:
            raise StructureRuleError(
                "owner_shares_exceed",
                "share_percent",
                "Bölüme sonradan malik eklenmiş; bu ilişki geri alınırsa hisse toplamı %100'ü "
                "aşar. Önce sonraki malik kaydını düzeltin.",
            )
    party.end_date = None
    await session.flush()

    unit = await session.get(Unit, party.unit_id)
    block = await session.get(Block, unit.block_id) if unit is not None else None
    if unit is None or block is None:  # pragma: no cover — FK
        raise StructureRuleError("unit_not_found", None, "Bölüm bulunamadı.")
    opened: list[LedgerAccount] = []
    reopened: list[LedgerAccount] = []
    closed: list[LedgerAccount] = []
    kept: list[PendingOccupantClose] = []
    if role in (PartyRole.OWNER, PartyRole.TENANT):
        has_tenant = bool(await _active_parties(session, unit.id, PartyRole.TENANT, today))
        opened, reopened = await _open_accounts(
            session,
            unit=unit,
            block=block,
            person_id=party.person_id,
            accounts=accounts_to_open(role, unit_has_active_tenant=has_tenant),
        )
    if role is PartyRole.TENANT:
        closed, kept = await _review_owner_occupants(
            session, unit.id, party.person_id, party.start_date, today
        )
    charges = await session.scalar(
        select(func.count())
        .select_from(LedgerEntry)
        .join(
            LedgerAccount,
            and_(
                LedgerAccount.id == LedgerEntry.account_id,
                LedgerAccount.site_id == LedgerEntry.site_id,
            ),
        )
        .where(
            LedgerAccount.unit_id == unit.id,
            LedgerEntry.source == LedgerSource.CHARGE.value,
            LedgerEntry.reversal_of_entry_id.is_(None),
            LedgerEntry.date >= month_start(resume),
        )
    )
    await session.flush()
    return ReinstatedParty(party, previous_end, reopened, opened, closed, kept, charges or 0)


async def _open_accounts(
    session: AsyncSession,
    *,
    unit: Unit,
    block: Block,
    person_id: uuid.UUID,
    accounts: Iterable[tuple[AccountKind, str]],
) -> tuple[list[LedgerAccount], list[LedgerAccount]]:
    """Gereken cari hesapları açar → (yeni açılanlar, yeniden açılan kapalı oturan hesaplar).

    Kişinin aynı türde hesabı varsa yenisi açılmaz (aynı kişi yeniden eklendi). Kiracı
    eklenince kapatılmış malik oturan hesabı, malik yeniden oturan olunca aynı hesapla
    (aynı referans koduyla) yeniden açılır; borç geçmişi tek hesapta kalır.
    """
    base = reference_base(block.name, unit.number)
    taken = set(
        await session.scalars(
            select(LedgerAccount.reference_code).where(
                LedgerAccount.reference_code.like(f"{base}-%")
            )
        )
    )
    existing = {
        a.kind: a
        for a in await session.scalars(
            select(LedgerAccount).where(
                LedgerAccount.unit_id == unit.id, LedgerAccount.person_id == person_id
            )
        )
    }
    opened: list[LedgerAccount] = []
    reopened: list[LedgerAccount] = []
    for kind, letter in accounts:
        current = existing.get(kind.value)
        if current is not None:
            if kind is AccountKind.OCCUPANT and current.is_closed:
                current.is_closed = False
                _audit_account(session, current, closed=False)
                reopened.append(current)
            continue
        code = reference_code(base, letter, taken)
        taken.add(code)
        account = LedgerAccount(
            unit_id=unit.id, person_id=person_id, kind=kind.value, reference_code=code
        )
        session.add(account)
        opened.append(account)
    return opened, reopened


async def _review_owner_occupants(
    session: AsyncSession,
    unit_id: uuid.UUID,
    tenant_person_id: uuid.UUID,
    tenant_start: date,
    today: date | None,
) -> tuple[list[LedgerAccount], list[PendingOccupantClose]]:
    """Kiracı (oturan) eklendi: malikin açık oturan (`-O`) hesabının kapanışı (docs/03 §5).

    Hesap hemen kapanmaz: kiracının başlangıç ayı bitene kadar kıst (K9, docs/04 §4.5) malik
    payı bu hesaba yazılabilmeli. Başlangıç geçmiş bir aydaysa ve bakiye sıfırsa hemen kapanır
    (`today` verildiyse); değilse günlük yapı işi (`close_due_owner_occupants`) kapatır.
    Sonlandırma mevcut hesap kapatma alanıyla (`is_closed`): kapalı hesaba tahakkuk, tahsilat,
    devir ve belge yazılmaz. Bakiyesi sıfır olmayan hesap açık kalır (borç tahsil edilebilsin).
    → (hemen kapatılanlar, kapanacaklar)
    """
    owners = select(UnitParty.person_id).where(
        UnitParty.unit_id == unit_id,
        UnitParty.role == PartyRole.OWNER.value,
        UnitParty.start_date <= tenant_start,
        or_(UnitParty.end_date.is_(None), UnitParty.end_date >= tenant_start),
    )
    accounts = list(
        await session.scalars(
            select(LedgerAccount)
            .where(
                LedgerAccount.unit_id == unit_id,
                LedgerAccount.kind == AccountKind.OCCUPANT.value,
                LedgerAccount.is_closed.is_(False),
                LedgerAccount.person_id != tenant_person_id,
                LedgerAccount.person_id.in_(owners),
            )
            .order_by(LedgerAccount.reference_code)
        )
    )
    if not accounts:
        return [], []
    balances = dict(
        (
            await session.execute(
                select(LedgerEntry.account_id, func.sum(LedgerEntry.debit - LedgerEntry.credit))
                .where(LedgerEntry.account_id.in_([a.id for a in accounts]))
                .group_by(LedgerEntry.account_id)
            )
        ).all()
    )
    closed: list[LedgerAccount] = []
    pending: list[PendingOccupantClose] = []
    for account in accounts:
        zero = balances.get(account.id, ZERO_BALANCE) == ZERO_BALANCE
        if (
            today is not None
            and tenant_start <= today
            and owner_occupant_closable(
                today=today, tenant_start=tenant_start, balance_is_zero=zero
            )
        ):
            _close_account(session, account)
            closed.append(account)
        else:
            pending.append(
                PendingOccupantClose(
                    account, owner_occupant_close_from(tenant_start), has_balance=not zero
                )
            )
    return closed, pending


async def close_due_owner_occupants(session: AsyncSession, today: date) -> list[LedgerAccount]:
    """Günlük yapı işi (`run-structure-jobs`): kapanma günü gelen malik `-O` hesaplarını kapatır.

    Koşullar (docs/03 §5): bölümde bugün etkin bir kiracı var ve başlangıç ayı geçti
    (`start_date` < bu ayın 1'i), hesabın sahibi bugün etkin malik, bakiye sıfır. Bakiyesi olan
    hesap açık kalır; iş her gün yeniden dener. Site kapsamında çağrılır.
    """
    accounts = list(
        await session.scalars(
            due_owner_occupants_query(today).order_by(LedgerAccount.reference_code)
        )
    )
    for account in accounts:
        _close_account(session, account)
    await session.flush()
    return accounts


def due_owner_occupants_query(today: date) -> Select[LedgerAccount]:
    """Kapanma koşulu sağlanan malik `-O` hesapları (bkz. `close_due_owner_occupants`)."""
    tenant = aliased(UnitParty)
    owner = aliased(UnitParty)
    tenant_due = (
        select(tenant.id)
        .where(
            tenant.site_id == LedgerAccount.site_id,
            tenant.unit_id == LedgerAccount.unit_id,
            tenant.role == PartyRole.TENANT.value,
            tenant.person_id != LedgerAccount.person_id,
            tenant.start_date < month_start(today),
            or_(tenant.end_date.is_(None), tenant.end_date >= today),
        )
        .correlate(LedgerAccount)
        .exists()
    )
    owner_now = (
        select(owner.id)
        .where(
            owner.site_id == LedgerAccount.site_id,
            owner.unit_id == LedgerAccount.unit_id,
            owner.person_id == LedgerAccount.person_id,
            owner.role == PartyRole.OWNER.value,
            owner.start_date <= today,
            or_(owner.end_date.is_(None), owner.end_date >= today),
        )
        .correlate(LedgerAccount)
        .exists()
    )
    balance = (
        select(func.coalesce(func.sum(LedgerEntry.debit - LedgerEntry.credit), ZERO_BALANCE))
        .where(
            LedgerEntry.site_id == LedgerAccount.site_id,
            LedgerEntry.account_id == LedgerAccount.id,
        )
        .correlate(LedgerAccount)
        .scalar_subquery()
    )
    return select(LedgerAccount).where(
        LedgerAccount.kind == AccountKind.OCCUPANT.value,
        LedgerAccount.is_closed.is_(False),
        tenant_due,
        owner_now,
        balance == ZERO_BALANCE,
    )


def _close_account(session: AsyncSession, account: LedgerAccount) -> None:
    account.is_closed = True
    _audit_account(session, account, closed=True)


def _audit_account(session: AsyncSession, account: LedgerAccount, *, closed: bool) -> None:
    """Hesap kapama/açma denetim kaydı (`ledger_accounts` otomatik denetlenen tablo değil;
    model değişikliği olmayan olay gibi `record()` ile, aynı transaction'da)."""
    record(
        session,
        AuditAction.UPDATE,
        "ledger_accounts",
        account.id,
        {
            "reference_code": account.reference_code,
            "kind": account.kind,
            "is_closed": closed,
        },
        reason=OCCUPANT_CLOSED_REASON if closed else OCCUPANT_REOPENED_REASON,
    )


async def household_count(session: AsyncSession, unit_id: uuid.UUID, today: date) -> int:
    """Hane üyesi sayısı (A-BB-01): bugün etkin kiracı ve oturanlar ile bitmemiş hane üyeleri.

    Hane üyesi daveti kabul edilince kişi "oturan" ilişkisiyle de eklenir; aynı kişi bir kez
    sayılır (`UNION`). Henüz kabul edilmemiş davet (kişisi yok) kendi satırıyla sayılır. Malik
    sayılmaz ("dolu bölüm" tanımı karar bekliyor — A-BB-05)."""
    parties = select(UnitParty.person_id.label("key")).where(
        UnitParty.unit_id == unit_id,
        UnitParty.role.in_([PartyRole.TENANT.value, PartyRole.RESIDENT.value]),
        UnitParty.start_date <= today,
        or_(UnitParty.end_date.is_(None), UnitParty.end_date >= today),
    )
    members = select(
        func.coalesce(HouseholdMember.person_id, HouseholdMember.id).label("key")
    ).where(
        HouseholdMember.unit_id == unit_id,
        HouseholdMember.status != HouseholdStatus.ENDED.value,
    )
    keys = parties.union(members).subquery()
    return int(await session.scalar(select(func.count()).select_from(keys)) or 0)


async def unit_accounts(session: AsyncSession, unit_id: uuid.UUID) -> list[LedgerAccount]:
    rows = await session.scalars(
        select(LedgerAccount)
        .where(LedgerAccount.unit_id == unit_id)
        .order_by(LedgerAccount.reference_code)
    )
    return list(rows)


# --- Ad tekilliği (ortak alan, bölüm tipi) --------------------------------------------


def name_key(name: str) -> str:
    return tr_lower(" ".join(name.split()))


async def ensure_unit_type_name_free(
    session: AsyncSession, name: str, *, except_id: uuid.UUID | None = None
) -> None:
    rows = await session.execute(select(UnitType.id, UnitType.name))
    if any(name_key(n) == name_key(name) and i != except_id for i, n in rows):
        raise StructureRuleError("unit_type_exists", "name", "Bu adla bir bölüm tipi var.")


async def ensure_common_area_name_free(
    session: AsyncSession, name: str, *, except_id: uuid.UUID | None = None
) -> None:
    rows = await session.execute(select(CommonArea.id, CommonArea.name))
    if any(name_key(n) == name_key(name) and i != except_id for i, n in rows):
        raise StructureRuleError("common_area_exists", "name", "Bu adla bir ortak alan var.")


# --- Yürürlük tarihli öznitelikler (YAP-02 S3) ----------------------------------------


async def closed_months(session: AsyncSession) -> list[tuple[int, int]]:
    rows = await session.execute(
        select(Period.year, Period.month).where(
            Period.status.in_([PeriodStatus.CLOSING.value, PeriodStatus.LOCKED.value])
        )
    )
    return [(y, m) for y, m in rows]


async def earliest_effective(session: AsyncSession, today: date) -> date:
    return earliest_effective_date(today, await closed_months(session))


async def attribute_effective_floor(
    session: AsyncSession, today: date, *, in_setup: bool
) -> date | None:
    """Öznitelik yürürlük tarihinin alt sınırı: canlı sitede içinde bulunulan ay başı (kapalı
    aylar atlanır); kurulumdaki sitede (C-09) yalnız kapanmış son dönemden sonrası."""
    if in_setup:
        return setup_effective_floor(await closed_months(session))
    return await earliest_effective(session, today)


def attr_text(name: str, value: Any) -> Any:
    """Değeri geçmişte saklanacak JSON biçimine çevirir (m² metin, kimlik metin)."""
    if value is None:
        return None
    if name in ("gross_area", "net_area"):
        return f"{Decimal(value):.2f}"
    if name == "unit_type_id":
        return str(value)
    return int(value)


def _attr_value(name: str, value: Any) -> Any:
    """Geçmişteki JSON değeri bölüm sütununa yazılacak tipe çevirir."""
    if value is None:
        return None
    if name in ("gross_area", "net_area"):
        return Decimal(value)
    if name == "unit_type_id":
        return uuid.UUID(value)
    return int(value)


def attribute_changes(unit: Unit, requested: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Gönderilen ve gerçekten değişen alanlar: `{alan: {"from": eski, "to": yeni}}`."""
    changes: dict[str, dict[str, Any]] = {}
    for name in VERSIONED_FIELDS:
        if name not in requested:
            continue
        old = attr_text(name, getattr(unit, name))
        new = attr_text(name, requested[name])
        if old != new:
            changes[name] = {"from": old, "to": new}
    return changes


def apply_changes(unit: Unit, changes: dict[str, dict[str, Any]]) -> None:
    for name, change in changes.items():
        if name in VERSIONED_FIELDS:
            setattr(unit, name, _attr_value(name, change["to"]))


async def record_attribute_change(
    session: AsyncSession,
    unit: Unit,
    changes: dict[str, dict[str, Any]],
    *,
    effective_from: date,
    today: date,
    now: datetime,
    actor_name: str | None,
    user_id: uuid.UUID | None,
) -> UnitAttributeChange:
    """Geçmiş satırı yazar; yürürlük tarihi bugün ya da önceyse (açık ay içi) hemen uygular."""
    applied = effective_from <= today
    change = UnitAttributeChange(
        unit_id=unit.id,
        effective_from=effective_from,
        changes=changes,
        changed_by_name=actor_name,
        user_id=user_id,
        applied=applied,
        applied_at=now if applied else None,
    )
    session.add(change)
    if applied:
        apply_changes(unit, changes)
    await session.flush()
    return change


async def apply_due_attribute_changes(session: AsyncSession, today: date, now: datetime) -> int:
    """Tarihi gelen ileri tarihli değişiklikleri sırasıyla uygular (zamanlanmış iş ve tahakkuk
    öncesi). Uygulanan satır sayısını döner."""
    pending = list(
        await session.scalars(
            select(UnitAttributeChange)
            .where(
                UnitAttributeChange.applied.is_(False),
                UnitAttributeChange.effective_from <= today,
            )
            .order_by(UnitAttributeChange.effective_from, UnitAttributeChange.created_at)
        )
    )
    if not pending:
        return 0
    unit_ids = {c.unit_id for c in pending}
    units = {u.id: u for u in await session.scalars(select(Unit).where(Unit.id.in_(unit_ids)))}
    for change in pending:
        unit = units.get(change.unit_id)
        if unit is not None:
            apply_changes(unit, change.changes)
        change.applied = True
        change.applied_at = now
    await session.flush()
    return len(pending)


# --- Yapı özeti (istek 19; canlıya geçiş kontrol listesi buradan beslenir) -------------


@dataclass(frozen=True, slots=True)
class UnitRef:
    id: uuid.UUID
    display_name: str


@dataclass(frozen=True, slots=True)
class ShareGap:
    id: uuid.UUID
    display_name: str
    total: Decimal


@dataclass(frozen=True, slots=True)
class LandShareIssue:
    """Arsa payı sorunlu bölüm (A-ST-02): `missing` pay/payda girilmemiş · `denominator_mismatch`
    paydası sitedeki en sık paydadan farklı."""

    id: uuid.UUID
    display_name: str
    issue: str
    numerator: int | None
    denominator: int | None


LAND_SHARE_ISSUE_LIMIT = 100


@dataclass(slots=True)
class StructureSummary:
    unit_count: int = 0
    active_unit_count: int = 0
    block_count: int = 0
    land_share_sum: int = 0
    land_share_denominator: int | None = None
    units_without_land_share: int = 0
    units_without_owner: list[UnitRef] = field(default_factory=list)
    units_shares_incomplete: list[ShareGap] = field(default_factory=list)
    common_area_count: int = 0
    land_share_issues: list[LandShareIssue] = field(default_factory=list)  # ilk 100
    land_share_issue_count: int = 0

    @property
    def land_share_mismatch(self) -> bool:
        return (
            self.land_share_denominator is not None
            and self.land_share_sum != self.land_share_denominator
        )


def owner_share_totals(today: date) -> Select[uuid.UUID, Decimal]:
    """Bölüm başına bugünkü maliklerin hisse toplamı."""
    return (
        select(UnitParty.unit_id, func.sum(UnitParty.share_percent).label("total"))
        .where(
            UnitParty.role == PartyRole.OWNER.value,
            UnitParty.start_date <= today,
            or_(UnitParty.end_date.is_(None), UnitParty.end_date >= today),
        )
        .group_by(UnitParty.unit_id)
    )


async def structure_summary(session: AsyncSession, today: date) -> StructureSummary:
    """Etkin bölümler üzerinden; sayım ve toplamlar veritabanında (docs/08)."""
    summary = StructureSummary()
    summary.unit_count = await session.scalar(select(func.count()).select_from(Unit)) or 0
    summary.block_count = await session.scalar(select(func.count()).select_from(Block)) or 0
    summary.common_area_count = (
        await session.scalar(
            select(func.count()).select_from(CommonArea).where(CommonArea.is_active)
        )
        or 0
    )
    active, share_sum, without_share = (
        await session.execute(
            select(
                func.count(),
                func.coalesce(func.sum(Unit.land_share_numerator), 0),
                func.count().filter(Unit.land_share_numerator.is_(None)),
            ).where(Unit.is_active)
        )
    ).one()
    summary.active_unit_count = int(active or 0)
    summary.land_share_sum = int(share_sum or 0)
    summary.units_without_land_share = int(without_share or 0)
    denominators = await session.execute(
        select(Unit.land_share_denominator, func.count())
        .where(Unit.is_active, Unit.land_share_denominator.is_not(None))
        .group_by(Unit.land_share_denominator)
    )
    summary.land_share_denominator = most_common_count(
        {int(d): int(n) for d, n in denominators if d is not None}
    )
    shares = owner_share_totals(today).subquery()
    rows = await session.execute(
        select(Unit.id, Unit.number, Block.name, shares.c.total)
        .join(Block, and_(Block.id == Unit.block_id, Block.site_id == Unit.site_id))
        .outerjoin(shares, shares.c.unit_id == Unit.id)
        .where(
            Unit.is_active,
            or_(
                shares.c.total.is_(None),
                func.abs(shares.c.total - FULL_SHARE) > SHARE_TOLERANCE,
            ),
        )
        .order_by(Block.sort_order, Block.name, func.length(Unit.number), Unit.number)
    )
    for unit_id, number, block_name, total in rows:
        name = f"{block_name}-{number}" if block_name else number
        if total is None:
            summary.units_without_owner.append(UnitRef(unit_id, name))
        else:
            summary.units_shares_incomplete.append(ShareGap(unit_id, name, Decimal(total)))
    await _land_share_issues(session, summary)
    return summary


async def _land_share_issues(session: AsyncSession, summary: StructureSummary) -> None:
    """Arsa payı sorunlu etkin bölümler (A-ST-02): sayı tümü, liste ilk 100 (blok/no sırası)."""
    missing = or_(Unit.land_share_numerator.is_(None), Unit.land_share_denominator.is_(None))
    denominator = summary.land_share_denominator
    problem = (
        or_(missing, Unit.land_share_denominator != denominator)
        if denominator is not None
        else missing
    )
    summary.land_share_issue_count = (
        await session.scalar(select(func.count()).select_from(Unit).where(Unit.is_active, problem))
        or 0
    )
    if not summary.land_share_issue_count:
        return
    rows = await session.execute(
        select(
            Unit.id, Unit.number, Block.name, Unit.land_share_numerator,
            Unit.land_share_denominator,
        )
        .join(Block, and_(Block.id == Unit.block_id, Block.site_id == Unit.site_id))
        .where(Unit.is_active, problem)
        .order_by(Block.sort_order, Block.name, func.length(Unit.number), Unit.number)
        .limit(LAND_SHARE_ISSUE_LIMIT)
    )  # fmt: skip
    for unit_id, number, block_name, numerator, denom in rows:
        summary.land_share_issues.append(
            LandShareIssue(
                unit_id,
                f"{block_name}-{number}" if block_name else number,
                "missing" if numerator is None or denom is None else "denominator_mismatch",
                numerator,
                denom,
            )
        )


# --- Toplu düzenleme (YAP-02: tip, kullanım, durum) ------------------------------------


@dataclass(frozen=True, slots=True)
class BulkFailure:
    unit_id: uuid.UUID
    message: str


async def bulk_update(
    session: AsyncSession, unit_ids: Iterable[uuid.UUID], changes: dict[str, Any]
) -> tuple[int, list[BulkFailure]]:
    """Satır satır uygular; bulunamayan bölüm `failed`'e düşer, diğerleri geri alınmaz."""
    ids = list(dict.fromkeys(unit_ids))
    units = {u.id: u for u in await session.scalars(select(Unit).where(Unit.id.in_(ids)))}
    failed: list[BulkFailure] = []
    updated = 0
    for unit_id in ids:
        unit = units.get(unit_id)
        if unit is None:  # başka sitenin bölümü de burada "yok"tur
            failed.append(BulkFailure(unit_id, "Bölüm bulunamadı."))
            continue
        for key, value in changes.items():
            setattr(unit, key, value)
        updated += 1
    await session.flush()
    return updated, failed
