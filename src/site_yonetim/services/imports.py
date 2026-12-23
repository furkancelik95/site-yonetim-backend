"""Excel'den bölüm ve kişi aktarımı — dosya, geçici depo, önizleme, yazma (docs/11).

Akış iki adımlıdır: **yükle → önizle** (hiçbir kayıt oluşmaz, dosya geçici depoya yazılır) ve
**onayla → tek transaction ile yaz**. Onaylanmamış dosyalar 6 saat sonra silinir.

Güvenlik (docs/09 §3): uzantı + ZIP imzası, en fazla 5 MB; açılmış boyut ve girdi sayısı
sınırlı (zip bombası); XML defusedxml ile ayrıştırılır (XXE/entity bombası); yalnız hücre
değerleri okunur (formül çalıştırılmaz, makro okunmaz). Geçici dosya adı sunucu üretir;
kullanıcının verdiği ad diske hiç girmez.
"""

import json
import os
import uuid
import warnings
import zipfile
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from io import BytesIO
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from site_yonetim.domain.imports.numbers import CellValue
from site_yonetim.domain.imports.unit_validator import (
    Column,
    ImportFileError,
    Issue,
    PersonData,
    Severity,
    UnitRow,
    ValidationResult,
    unit_key,
    validate_sheet,
)
from site_yonetim.domain.structure import (
    PartyRole,
    accounts_to_open,
    most_common_count,
    reference_base,
    reference_code,
)
from site_yonetim.domain.text import tr_lower
from site_yonetim.models import (
    Block,
    LedgerAccount,
    LedgerEntry,
    Person,
    Plan,
    Site,
    Unit,
    UnitParty,
    UnitType,
)
from site_yonetim.services import structure

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ZIP_ENTRIES = 500
MAX_COLUMNS = 60
PENDING_TTL = timedelta(hours=6)
ZIP_SIGNATURE = b"PK\x03\x04"
SHEET_NAME = "Daireler"
_PENDING_SUFFIX = ".xlsx"
_CLAIM_SUFFIX = ".claim"
_OPTIONS_SUFFIX = ".options.json"
# Bozuk arşiv/XML: ParseError SyntaxError'dan, defusedxml'in varlık yasağı ValueError'dan türer.
_PARSE_ERRORS = (zipfile.BadZipFile, KeyError, ValueError, SyntaxError, OSError)


# --- Dosya kontrolü ve okuma ------------------------------------------------------


def check_upload(filename: str | None, data: bytes) -> None:
    """Uzantı, boyut ve içerik imzası. İçerik imzası uzantıdan bağımsız doğrulanır."""
    if not (filename or "").lower().endswith(".xlsx"):
        raise ImportFileError(
            "invalid_file_type", "Yalnız .xlsx uzantılı Excel dosyası yüklenebilir."
        )
    if len(data) > MAX_UPLOAD_BYTES:
        raise ImportFileError("file_too_large", "Dosya en fazla 5 MB olabilir.")
    if not data.startswith(ZIP_SIGNATURE):
        raise ImportFileError(
            "invalid_file_content",
            "Dosya geçerli bir Excel (.xlsx) dosyası değil. Excel'de 'Farklı Kaydet → "
            "Excel Çalışma Kitabı (.xlsx)' ile kaydedip yeniden deneyin.",
        )


def _check_archive(data: bytes) -> None:
    """Zip bombasına karşı: girdi sayısı ve **beyan edilen** açılmış boyut sınırı.

    `zipfile` okurken beyan edilen boyutun ötesine geçmez; beyanı büyük olan reddedilir.
    """
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise _unreadable() from exc
    if len(entries) > MAX_ZIP_ENTRIES or sum(e.file_size for e in entries) > (
        MAX_UNCOMPRESSED_BYTES
    ):
        raise ImportFileError(
            "file_too_complex",
            "Dosya açıldığında çok büyük; lütfen yalnız daire listesini aktarın.",
        )
    if not any(e.filename == "xl/workbook.xml" for e in entries):
        raise _unreadable()


def _unreadable() -> ImportFileError:
    return ImportFileError(
        "invalid_file_content",
        "Dosya okunamadı. Şablonu indirip verileri ona kopyalayarak yeniden deneyin.",
    )


@contextmanager
def open_sheet(data: bytes) -> Iterator[Iterator[tuple[CellValue, ...]]]:
    """Aktarım sayfasının satırları (`Daireler`, yoksa ilk sayfa), yalnız değerler."""
    _check_archive(data)
    with warnings.catch_warnings():
        # openpyxl desteklemediği uzantılar için uyarı basar (veri doğrulama, koşullu biçim).
        warnings.simplefilter("ignore")
        try:
            workbook = openpyxl.load_workbook(
                BytesIO(data), read_only=True, data_only=True, keep_links=False
            )
        except (InvalidFileException, *_PARSE_ERRORS) as exc:
            raise _unreadable() from exc
    try:
        names = workbook.sheetnames
        sheet = workbook[SHEET_NAME] if SHEET_NAME in names else workbook.worksheets[0]
        yield sheet.iter_rows(max_col=MAX_COLUMNS, values_only=True)  # type: ignore[misc]
    finally:
        workbook.close()


def read_and_validate(data: bytes) -> ValidationResult:
    """CPU'ya bağlı ve senkron — uç nokta bunu iş parçacığında çağırır."""
    with open_sheet(data) as rows:
        try:
            return validate_sheet(rows)
        except _PARSE_ERRORS as exc:
            # Satırlar okundukça ayrıştırılır; bozuk sayfa XML'i burada ortaya çıkar.
            raise _unreadable() from exc


# --- Tablo modu (C-19) ------------------------------------------------------------

MAX_TABLE_ROWS = 500  # bir kayıtta en fazla satır (daha büyük liste Excel aktarımıyla)
TABLE_CELL_MAX = 100
TABLE_ROW_OFFSET = 1  # doğrulayıcı başlığı 1. satır sayar: tablo satırı = numara − 1
TABLE_FILE_NAME = "Tablo modu"


def validate_table(rows: list[dict[Column, CellValue]]) -> ValidationResult:
    """Tablo satırları Excel aktarımıyla **aynı** doğrulayıcıdan geçer (başlık şablondaki
    sütun adları). Satır numarası tablodaki sıra + `TABLE_ROW_OFFSET`."""
    header: tuple[CellValue, ...] = tuple(c.value for c in Column)
    cells = [tuple(row.get(c) for c in Column) for row in rows]
    return validate_sheet([header, *cells], max_rows=MAX_TABLE_ROWS)


# --- Şablon (docs/11 §2) ----------------------------------------------------------

_EXAMPLE_ROWS: tuple[tuple[object, ...], ...] = (
    ("A", "1", 1, "2+1", 104.5, 86, 40, 10000, "Konut", "Ayşe", "Yılmaz", "5321234567",
     "ayse@ornek.com", None, None, None, None),
    ("A", "2", 1, "1+1", 68, 56.4, 26, 10000, "Konut", "Mehmet", "Kaya", "05339876543",
     None, "Elif", "Demir", "5445556677", None),
    ("B", "Z1", 0, "Dükkan", 120, 110, 54, 10000, "Ticari", "Ali", "Çelik", "+905367778899",
     None, None, None, None, None),
)  # fmt: skip

_HELP_LINES = (
    ("Excel'den daire ve sakin aktarımı", True),
    ("", False),
    ("Verileri 'Daireler' sayfasına yazın; örnek satırları silin.", False),
    ("Sütun sırası önemli değil, başlık adına bakılır.", False),
    ("Zorunlu: Daire No, Malik Ad, Malik Soyad. Diğerleri boş bırakılabilir.", False),
    ("Arsa payı: pay ve payda birlikte girilir (ör. 40 / 10000).", False),
    ("Kullanım: Konut, Ticari (dükkan, ofis), Depo, Otopark. Boşsa konut.", False),
    ("Telefon: 5 ile başlayan 10 haneli cep numarası (0532…, +90… de olur).", False),
    ("Metrekare: 104,5 ya da 104.5 yazılabilir.", False),
    ("Kiracı yoksa kiracı sütunlarını boş bırakın.", False),
    ("", False),
    ("Yükledikten sonra önizleme gösterilir; onaylamadan hiçbir kayıt oluşmaz.", False),
    ("Sistemde zaten kayıtlı bölümler (aynı blok + numara) atlanır.", False),
    ("Yüklerken 'Var olanı güncelle' seçilirse dolu hücreler kayıtlı bölüme uygulanır.", False),
    ("En fazla 5 MB ve 5.000 satır.", False),
)


def build_template() -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.worksheets[0]  # yeni çalışma kitabında her zaman bir sayfa var
    sheet.title = SHEET_NAME
    headers = [c.value for c in Column]
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for example in _EXAMPLE_ROWS:
        sheet.append(list(example))
    sheet.freeze_panes = "A2"
    for index, header in enumerate(headers, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = max(12, len(header) + 4)
    # Telefon ve daire numarası metin olarak kalsın (Excel baştaki 0'ı silmesin).
    for column in (Column.NUMBER, Column.OWNER_PHONE, Column.TENANT_PHONE):
        letter = get_column_letter(headers.index(column.value) + 1)
        sheet.column_dimensions[letter].number_format = "@"

    help_sheet = workbook.create_sheet("Açıklama")
    for text, bold in _HELP_LINES:
        help_sheet.append([text])
        if bold:
            help_sheet.cell(row=help_sheet.max_row, column=1).font = Font(bold=True, size=13)
    help_sheet.column_dimensions["A"].width = 90

    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# --- Geçici depo --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PendingImport:
    import_id: uuid.UUID
    expires_at: datetime


class ImportStore:
    """Onay bekleyen dosyalar: `{kök}/{site_id}/{user_id}/{import_id}.xlsx`.

    Yol bileşenlerinin hepsi sunucunun ürettiği UUID'dir. Bir aktarımı yalnız onu yükleyen
    kullanıcı, aynı sitede onaylayabilir. Birden çok API kopyası çalışıyorsa kök ortak bir
    birim olmalı (docs/11 §1).
    """

    def __init__(self, root: Path) -> None:
        self.root = root

    def _dir(self, site_id: uuid.UUID, user_id: uuid.UUID) -> Path:
        return self.root / site_id.hex / user_id.hex

    def save(
        self,
        site_id: uuid.UUID,
        user_id: uuid.UUID,
        data: bytes,
        now: datetime,
        options: dict[str, Any] | None = None,
    ) -> PendingImport:
        """`options`: önizlemedeki seçimler (ör. `update_existing`); onay aynısını kullanır —
        önizlenmeyen bir davranış onayda uygulanmasın."""
        self.purge_expired(now)
        folder = self._dir(site_id, user_id)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        import_id = uuid.uuid4()  # tahmin edilemez
        stamp = now.timestamp()
        files = [(folder / f"{import_id.hex}{_PENDING_SUFFIX}", data)]
        if options:
            files.append((self._options_path(folder, import_id), json.dumps(options).encode()))
        for path, content in reversed(files):  # seçenek dosyası önce: dosya hiç seçeneksiz kalmaz
            fd = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            os.utime(path, (stamp, stamp))
        return PendingImport(import_id, now + PENDING_TTL)

    @staticmethod
    def _options_path(folder: Path, import_id: uuid.UUID) -> Path:
        return folder / f"{import_id.hex}{_OPTIONS_SUFFIX}"

    def read_options(
        self, site_id: uuid.UUID, user_id: uuid.UUID, import_id: uuid.UUID
    ) -> dict[str, Any]:
        """Önizlemede kaydedilen seçimler; yoksa boş (eski davranış)."""
        path = self._options_path(self._dir(site_id, user_id), import_id)
        try:
            loaded = json.loads(path.read_bytes())
        except FileNotFoundError, ValueError:
            return {}
        return loaded if isinstance(loaded, dict) else {}

    @contextmanager
    def claim(
        self, site_id: uuid.UUID, user_id: uuid.UUID, import_id: uuid.UUID, now: datetime
    ) -> Iterator[bytes | None]:
        """Dosyayı atomik olarak sahiplenir: aynı aktarım iki kez onaylanamaz.

        Blok hatasız biterse dosya silinir; hata olursa geri konur (kullanıcı yeniden dener).
        Dosya yoksa, süresi dolmuşsa ya da başkasınınsa `None` verir.
        """
        folder = self._dir(site_id, user_id)
        pending = folder / f"{import_id.hex}{_PENDING_SUFFIX}"
        claimed = folder / f"{import_id.hex}.{uuid.uuid4().hex}{_CLAIM_SUFFIX}"
        try:
            pending.rename(claimed)
        except FileNotFoundError:
            yield None
            return
        if self._expired(claimed, now):
            claimed.unlink(missing_ok=True)
            yield None
            return
        try:
            yield claimed.read_bytes()
        except BaseException:
            claimed.rename(pending)
            raise
        claimed.unlink(missing_ok=True)
        self._options_path(folder, import_id).unlink(missing_ok=True)

    def purge_expired(self, now: datetime) -> int:
        """Süresi dolmuş (onaylanmamış ya da yarım kalmış) dosyaları siler."""
        if not self.root.is_dir():
            return 0
        removed = 0
        for path in self.root.glob("*/*/*"):
            if path.is_file() and self._expired(path, now):
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    @staticmethod
    def _expired(path: Path, now: datetime) -> bool:
        try:
            modified = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        except FileNotFoundError:
            return True
        return now - modified >= PENDING_TTL


# --- Önizleme -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PersonMerge:
    """K16: ad + telefon aynı olan kişiler tek kayıt olur (birden çok bölüme bağlanır)."""

    full_name: str
    phone: str
    row_numbers: list[int]
    existing: bool  # sitede zaten kayıtlı kişi — yeni kişi açılmaz


class RowAction(StrEnum):
    CREATE = "create"  # yeni bölüm
    UPDATE = "update"  # kayıtlı bölüm, "var olanı güncelle" ile değişecek
    UNCHANGED = "unchanged"  # kayıtlı bölüm, değişecek bir şey yok
    SKIP = "skip"  # kayıtlı bölüm, "var olanı güncelle" kapalı (varsayılan, docs/11 §4)


class PartyAction(StrEnum):
    NONE = "none"  # satırda kişi yok
    ADD = "add"  # bölümde bu rolde açık ilişki yok: eklenecek
    MATCH = "match"  # aynı ad: kayıtlı kişi (iletişim bilgisi güncellenebilir)
    CONFLICT = "conflict"  # bölümde başka kişi var: değiştirilmez, uyarı


@dataclass(slots=True)
class PartyPlan:
    action: PartyAction = PartyAction.NONE
    person: Person | None = None  # MATCH: kayıtlı kişi
    contact: dict[str, str] = field(default_factory=dict)  # MATCH: yeni telefon / e-posta
    start_date: date | None = None  # ADD: ilişki başlangıcı
    current_names: list[str] = field(default_factory=list)  # CONFLICT: kayıtlı kişiler


@dataclass(slots=True)
class RowPlan:
    """Bir satırın onayda ne yapacağı — önizleme ve yazma aynı planı kullanır."""

    row: UnitRow
    action: RowAction
    unit: Unit | None = None
    block_name: str = ""
    changes: list[str] = field(default_factory=list)  # değişecek alanlar (`floor`, `owner`…)
    owner: PartyPlan = field(default_factory=PartyPlan)
    tenant: PartyPlan = field(default_factory=PartyPlan)
    attributes_locked: bool = False  # bu ay kapalı: m², arsa payı, tip değişmez


@dataclass(frozen=True, slots=True)
class LandShareSummary:
    """Arsa payı kontrolü: dosyadaki paylar ve aktarımdan sonra sitenin toplamı."""

    file_sum: int
    file_denominators: list[int]
    site_sum_after: int
    site_denominator_after: int | None  # etkin bölümlerde en sık payda

    @property
    def mismatch(self) -> bool:
        return (
            self.site_denominator_after is not None
            and self.site_sum_after != self.site_denominator_after
        )


@dataclass(slots=True)
class Preview:
    result: ValidationResult
    existing: frozenset[tuple[str, str]]  # sitede zaten kayıtlı bölümler
    plans: dict[int, RowPlan] = field(default_factory=dict)  # satır numarası → plan
    update_existing: bool = False
    notices: list[Issue] = field(default_factory=list)  # dosya geneli ve plan uyarıları
    merges: list[PersonMerge] = field(default_factory=list)
    land_share: LandShareSummary | None = None

    @property
    def new_rows(self) -> list[UnitRow]:
        return [r for r in self.result.rows if r.key not in self.existing]

    def count(self, action: RowAction) -> int:
        return sum(1 for p in self.plans.values() if p.action is action)

    def plan_of(self, row: UnitRow) -> RowPlan:
        return self.plans.get(row.row_number) or RowPlan(row, RowAction.CREATE)

    @property
    def writable(self) -> bool:
        """Onayda yazılacak bir şey var mı (yeni ya da güncellenecek bölüm)."""
        return any(p.action in (RowAction.CREATE, RowAction.UPDATE) for p in self.plans.values())


async def _existing_unit_keys(session: AsyncSession) -> frozenset[tuple[str, str]]:
    rows = await session.execute(
        select(Block.name, Unit.number).join(
            Block, and_(Block.id == Unit.block_id, Block.site_id == Unit.site_id)
        )
    )
    return frozenset(unit_key(block, number) for block, number in rows)


def person_key(data: PersonData) -> tuple[str, str] | None:
    """K16 eşleme anahtarı: Türkçe küçük harf ad soyad + telefon. Telefonsuz kişi eşlenmez."""
    if not data.phone:
        return None
    return (tr_lower(" ".join(f"{data.first_name} {data.last_name}".split())), data.phone)


async def _existing_people(
    session: AsyncSession, keys: set[tuple[str, str]]
) -> dict[tuple[str, str], Person]:
    if not keys:
        return {}
    found: dict[tuple[str, str], Person] = {}
    for person in await session.scalars(
        select(Person)
        .where(Person.phone.in_({phone for _, phone in keys}), Person.merged_into_id.is_(None))
        .order_by(Person.created_at)
    ):
        key = (person.search_name, person.phone or "")
        if key in keys and key not in found:
            found[key] = person
    return found


# --- Kayıtlı bölümü güncelleme planı (C-06 "var olanı güncelle", C-19 tablo modu) ----------


def _name_key(name: str) -> str:
    return tr_lower(" ".join(name.split()))


def plain_changes(unit: Unit, row: UnitRow) -> dict[str, tuple[Any, Any]]:
    """Sürümsüz alanlar (kat, kullanım): `{alan: (eski, yeni)}`. Boş hücre değiştirmez."""
    changes: dict[str, tuple[Any, Any]] = {}
    if row.floor is not None and row.floor != unit.floor:
        changes["floor"] = (unit.floor, row.floor)
    if row.usage_given and row.usage.value != unit.usage:
        changes["usage"] = (unit.usage, row.usage.value)
    return changes


def attribute_request(
    row: UnitRow, unit_types: dict[str, UnitType]
) -> tuple[dict[str, Any], str | None]:
    """Sürümlü alanlar (m², arsa payı, tip — YAP-02 S3) ve kayıtlı olmayan yeni tip adı.
    Boş hücre değiştirmez."""
    requested: dict[str, Any] = {}
    if row.gross_area is not None:
        requested["gross_area"] = row.gross_area
    if row.net_area is not None:
        requested["net_area"] = row.net_area
    if row.land_share_numerator is not None and row.land_share_denominator is not None:
        requested["land_share_numerator"] = row.land_share_numerator
        requested["land_share_denominator"] = row.land_share_denominator
    new_type: str | None = None
    if row.unit_type:
        found = unit_types.get(_name_key(row.unit_type))
        if found is None:
            new_type = row.unit_type
        else:
            requested["unit_type_id"] = found.id
    return requested, new_type


def _party_plan(
    data: PersonData | None,
    role: PartyRole,
    parties: list[tuple[UnitParty, Person]],
    *,
    start: date,
    today: date,
) -> PartyPlan:
    if data is None:
        return PartyPlan()
    mine = [(party, person) for party, person in parties if party.role == role.value]
    open_ = [
        (party, person)
        for party, person in mine
        if party.end_date is None or party.end_date >= today
    ]
    if not open_:
        last_end = max((party.end_date for party, _ in mine if party.end_date), default=None)
        if last_end is not None and last_end >= start:
            start = last_end + timedelta(days=1)  # önceki ilişkiyle çakışmasın
        return PartyPlan(PartyAction.ADD, start_date=start)
    wanted = _name_key(f"{data.first_name} {data.last_name}")
    for _, person in open_:
        if _name_key(person.full_name) == wanted:
            contact = {
                name: value
                for name, value in (("phone", data.phone), ("email", data.email))
                if value and value != getattr(person, name)
            }
            return PartyPlan(PartyAction.MATCH, person=person, contact=contact)
    return PartyPlan(PartyAction.CONFLICT, current_names=sorted({p.full_name for _, p in open_}))


def _conflict_message(row: UnitRow, role: PartyRole, plan: PartyPlan) -> str:
    data = row.owner if role is PartyRole.OWNER else row.tenant
    given = f"{data.first_name} {data.last_name}" if data else ""
    names = ", ".join(plan.current_names)
    if role is PartyRole.OWNER:
        return (
            f"{row.display_name}: kayıtlı malik {names}; dosyadaki malik ({given}) farklı. "
            "Malik değiştirilmedi — satış ya da veraset için bölüm kartındaki 'Malik "
            "değişimi'ni kullanın."
        )
    return (
        f"{row.display_name}: kayıtlı kiracı {names}; dosyadaki kiracı ({given}) farklı. "
        "Kiracı değiştirilmedi — eski kiracının çıkışını girip yeni kiracıyı bölüm kartından "
        "ekleyin."
    )


async def plan_rows(
    session: AsyncSession,
    rows: list[UnitRow],
    *,
    update_existing: bool,
    start_date: date,
    today: date,
) -> tuple[dict[int, RowPlan], list[Issue]]:
    """Her satırın onayda ne yapacağı ve plan uyarıları (sabit sayıda sorgu).

    Kayıtlı bölümde (aynı blok + numara) yalnız **dolu hücreler** uygulanır: kat ve kullanım
    doğrudan; m², arsa payı ve tip bugünden geçerli öznitelik geçmişiyle (YAP-02 S3; ay kapalıysa
    uygulanmaz, uyarı). Malik/kiracı yoksa eklenir; aynı adlı kayıtlı kişiyse iletişim bilgisi
    güncellenir; başka biri kayıtlıysa **değiştirilmez** (satış ve kiracı çıkışı tarihli ayrı
    işlemdir) ve uyarı verilir — dosyadaki kişi sessizce kaybolmaz.
    """
    numbers = {r.number for r in rows}
    existing: dict[tuple[str, str], tuple[Unit, str]] = {}
    if numbers:
        for unit, block_name in await session.execute(
            select(Unit, Block.name)
            .join(Block, and_(Block.id == Unit.block_id, Block.site_id == Unit.site_id))
            .where(Unit.number.in_(numbers))
        ):
            existing[unit_key(block_name, unit.number)] = (unit, block_name)
    plans: dict[int, RowPlan] = {}
    issues: list[Issue] = []
    matched = [r for r in rows if r.key in existing]
    for row in rows:
        if row.key not in existing:
            plans[row.row_number] = RowPlan(row, RowAction.CREATE)
        elif not update_existing:
            unit, block_name = existing[row.key]
            plans[row.row_number] = RowPlan(row, RowAction.SKIP, unit, block_name)
    if not update_existing or not matched:
        return plans, issues

    unit_ids = [existing[r.key][0].id for r in matched]
    unit_types = {_name_key(t.name): t for t in await session.scalars(select(UnitType))}
    parties: dict[uuid.UUID, list[tuple[UnitParty, Person]]] = defaultdict(list)
    for party, person in await session.execute(
        select(UnitParty, Person)
        .join(Person, and_(Person.id == UnitParty.person_id, Person.site_id == UnitParty.site_id))
        .where(
            UnitParty.unit_id.in_(unit_ids),
            UnitParty.role.in_([PartyRole.OWNER.value, PartyRole.TENANT.value]),
        )
    ):
        parties[party.unit_id].append((party, person))
    # Hesap hareketi olan bölümde ilişki geriye dönük başlamaz: tahakkuklar kişiyle tutarlı kalsın.
    with_entries = set(
        await session.scalars(
            select(LedgerAccount.unit_id)
            .join(
                LedgerEntry,
                and_(
                    LedgerEntry.account_id == LedgerAccount.id,
                    LedgerEntry.site_id == LedgerAccount.site_id,
                ),
            )
            .where(LedgerAccount.unit_id.in_(unit_ids))
            .distinct()
        )
    )
    locked = today < await structure.earliest_effective(session, today)
    for row in matched:
        unit, block_name = existing[row.key]
        plan = RowPlan(row, RowAction.UNCHANGED, unit, block_name)
        plan.changes.extend(plain_changes(unit, row))
        requested, new_type = attribute_request(row, unit_types)
        attributes = list(structure.attribute_changes(unit, requested))
        if new_type is not None:
            attributes.append("unit_type_id")
        if attributes and locked:
            plan.attributes_locked = True
            issues.append(
                Issue(
                    row.row_number,
                    None,
                    f"{row.display_name}: bu ay kapalı olduğu için m², arsa payı ve tip "
                    "değişikliği uygulanmayacak; açık ilk aydan geçerli olarak bölüm kartından "
                    "girin.",
                    Severity.WARNING,
                )
            )
        else:
            plan.changes.extend(attributes)
        start = today if unit.id in with_entries else start_date
        for role, data, column in (
            (PartyRole.OWNER, row.owner, Column.OWNER_FIRST),
            (PartyRole.TENANT, row.tenant, Column.TENANT_FIRST),
        ):
            party_plan = _party_plan(data, role, parties[unit.id], start=start, today=today)
            if role is PartyRole.OWNER:
                plan.owner = party_plan
            else:
                plan.tenant = party_plan
            if party_plan.action is PartyAction.ADD:
                plan.changes.append(role.value)
            elif party_plan.action is PartyAction.MATCH and party_plan.contact:
                plan.changes.append(f"{role.value}_contact")
            elif party_plan.action is PartyAction.CONFLICT:
                issues.append(
                    Issue(
                        row.row_number,
                        column.value,
                        _conflict_message(row, role, party_plan),
                        Severity.WARNING,
                    )
                )
        if plan.changes:
            plan.action = RowAction.UPDATE
        plans[row.row_number] = plan
    return plans, issues


def _row_people(row: UnitRow) -> list[PersonData]:
    return [row.owner] + ([row.tenant] if row.tenant is not None else [])


def _people_to_add(plans: dict[int, RowPlan]) -> list[tuple[int, PersonData]]:
    """Onayda kişi olarak yazılacaklar: yeni bölümlerin malik/kiracısı ve kayıtlı bölüme
    eklenecek malik/kiracı."""
    people: list[tuple[int, PersonData]] = []
    for number, plan in sorted(plans.items()):
        row = plan.row
        if plan.action is RowAction.CREATE:
            people.extend((number, d) for d in _row_people(row))
        elif plan.action is RowAction.UPDATE:
            if plan.owner.action is PartyAction.ADD:
                people.append((number, row.owner))
            if plan.tenant.action is PartyAction.ADD and row.tenant is not None:
                people.append((number, row.tenant))
    return people


def _numbers_tr(values: list[int]) -> str:
    return ", ".join(f"{v:,}".replace(",", ".") for v in values)


async def _land_share(
    session: AsyncSession, preview: Preview
) -> tuple[LandShareSummary, list[Issue]]:
    """Dosyadaki paydalar ve aktarımdan sonra sitenin arsa payı toplamı (C-06, C-19)."""
    rows = [r for r in preview.result.rows if r.land_share_numerator is not None]
    denominators = sorted({r.land_share_denominator for r in rows if r.land_share_denominator})
    site_sum = int(
        await session.scalar(
            select(func.coalesce(func.sum(Unit.land_share_numerator), 0)).where(Unit.is_active)
        )
        or 0
    )
    counts: dict[int, int] = {
        int(d): int(n)
        for d, n in await session.execute(
            select(Unit.land_share_denominator, func.count())
            .where(Unit.is_active, Unit.land_share_denominator.is_not(None))
            .group_by(Unit.land_share_denominator)
        )
        if d is not None
    }
    site_denominator = most_common_count(counts)
    for row in rows:
        plan = preview.plan_of(row)
        numerator, denominator = row.land_share_numerator or 0, row.land_share_denominator or 0
        if plan.action is RowAction.CREATE:
            site_sum += numerator
            counts[denominator] = counts.get(denominator, 0) + 1
        elif (
            plan.action is RowAction.UPDATE
            and plan.unit is not None
            and plan.unit.is_active
            and {"land_share_numerator", "land_share_denominator"} & set(plan.changes)
        ):
            old_numerator = plan.unit.land_share_numerator
            old_denominator = plan.unit.land_share_denominator
            if old_numerator is not None and old_denominator is not None:
                site_sum -= old_numerator
                counts[old_denominator] -= 1
            site_sum += numerator
            counts[denominator] = counts.get(denominator, 0) + 1
    summary = LandShareSummary(
        file_sum=sum(r.land_share_numerator or 0 for r in rows),
        file_denominators=denominators,
        site_sum_after=site_sum,
        site_denominator_after=most_common_count({d: n for d, n in counts.items() if n > 0}),
    )
    issues: list[Issue] = []
    if len(denominators) > 1:
        issues.append(
            Issue(
                None,
                Column.LAND_DENOMINATOR.value,
                f"Dosyada farklı arsa payı paydaları var ({_numbers_tr(denominators)}). Bir "
                "sitede arsa payları aynı paydayla yazılır; satırları kontrol edin.",
                Severity.WARNING,
            )
        )
    others = [d for d in denominators if site_denominator is not None and d != site_denominator]
    if others and site_denominator is not None:
        issues.append(
            Issue(
                None,
                Column.LAND_DENOMINATOR.value,
                f"Dosyadaki payda ({_numbers_tr(others)}) sitede kayıtlı paydadan "
                f"({_numbers_tr([site_denominator])}) farklı; arsa payı toplamı tutmayabilir.",
                Severity.WARNING,
            )
        )
    return summary, issues


async def build_preview(
    session: AsyncSession,
    site: Site,
    result: ValidationResult,
    *,
    today: date,
    update_existing: bool = False,
) -> Preview:
    existing = await _existing_unit_keys(session)
    plans, plan_issues = await plan_rows(
        session,
        result.rows,
        update_existing=update_existing,
        start_date=import_start_date(today),
        today=today,
    )
    preview = Preview(result, existing, plans, update_existing)
    groups: dict[tuple[str, str], tuple[PersonData, list[int]]] = {}
    for number, data in _people_to_add(plans):
        key = person_key(data)
        if key is not None:
            groups.setdefault(key, (data, []))[1].append(number)
    known = await _existing_people(session, set(groups))
    for key, (data, numbers) in groups.items():
        if len(numbers) > 1 or key in known:
            preview.merges.append(
                PersonMerge(
                    f"{data.first_name} {data.last_name}",
                    key[1],
                    sorted(set(numbers)),
                    key in known,
                )
            )
    # Öneri (docs/11 §4): plan tavanı aşılacaksa uyar, engelleme.
    max_units = await session.scalar(select(Plan.max_units).where(Plan.id == site.plan_id))
    if max_units is not None:
        after = len(existing) + len(preview.new_rows)
        if after > max_units:
            preview.notices.append(
                Issue(
                    None,
                    None,
                    f"Aktarımdan sonra bölüm sayısı {after} olacak; planınızın sınırı "
                    f"{max_units}. Aktarım yapılır, ancak plan yükseltmesi için platform "
                    "yöneticinizle görüşün.",
                    Severity.WARNING,
                )
            )
    preview.land_share, share_issues = await _land_share(session, preview)
    preview.notices.extend(share_issues)
    preview.notices.extend(plan_issues)
    return preview


# --- Yazma (docs/11 §4) -------------------------------------------------------------


@dataclass(slots=True)
class ImportOutcome:
    created_units: int = 0
    created_people: int = 0
    created_accounts: int = 0
    created_blocks: int = 0
    created_unit_types: int = 0
    skipped: list[str] = field(default_factory=list)
    reused_people: int = 0  # K16: mevcut ya da dosyada tekrarlanan kişi
    created_ids: dict[str, list[Any]] = field(default_factory=dict)  # geri alma için
    updated: list[str] = field(default_factory=list)  # güncellenen kayıtlı bölümler
    unchanged: list[str] = field(default_factory=list)  # kayıtlı, değişecek bir şey yok
    conflicts: list[str] = field(default_factory=list)  # malik/kiracı farklı: değiştirilmedi
    row_actions: dict[int, RowAction] = field(default_factory=dict)  # satır → sonuç

    @property
    def updated_units(self) -> int:
        return len(self.updated)

    @property
    def message(self) -> str:
        parts: list[str] = []
        if self.created_units:
            text = f"{self.created_units} bölüm ve {self.created_people} kişi aktarıldı."
            if self.reused_people:
                text += f" Ad ve telefonu aynı {self.reused_people} kayıt tek kişide birleştirildi."
            parts.append(text)
        if self.updated:
            parts.append(f"{len(self.updated)} kayıtlı bölüm güncellendi.")
        if not parts:
            parts.append("Yeni bölüm aktarılmadı.")
        if self.unchanged:
            parts.append(f"{len(self.unchanged)} kayıtlı bölümde değişiklik yoktu.")
        if self.skipped:
            parts.append(f"{len(self.skipped)} bölüm zaten kayıtlı olduğu için atlandı.")
        if self.conflicts:
            parts.append(
                f"{len(self.conflicts)} bölümde malik ya da kiracı farklı olduğu için "
                "değiştirilmedi (bölüm kartından düzeltin)."
            )
        return " ".join(parts)


def import_start_date(today: date) -> date:
    """Taraf başlangıcı: içinde bulunulan yılın 1 Ocak'ı (docs/11 §4)."""
    return date(today.year, 1, 1)


@dataclass(slots=True)
class _Writer:
    """Bir aktarım koşusunun ortak durumu: bloklar, tipler, kişiler (tek okuma)."""

    session: AsyncSession
    blocks: dict[str, Block]
    unit_types: dict[str, UnitType]
    outcome: ImportOutcome
    block_order: int = -1
    type_order: int = -1
    people_by_key: dict[tuple[str, str], Person] = field(default_factory=dict)
    new_people: list[Person] = field(default_factory=list)
    ids: defaultdict[str, list[Any]] = field(default_factory=lambda: defaultdict(list))

    def block(self, name: str) -> Block:
        block = self.blocks.get(_name_key(name))
        if block is None:
            self.block_order += 1
            block = Block(id=uuid.uuid7(), name=name, sort_order=self.block_order)
            self.blocks[_name_key(name)] = block
            self.session.add(block)
            self.ids["blocks"].append(str(block.id))
            self.outcome.created_blocks += 1
        return block

    def unit_type(self, name: str) -> UnitType:
        unit_type = self.unit_types.get(_name_key(name))
        if unit_type is None:
            self.type_order += 1
            # Ağırlık 1: yönetici sonra düzeltir (docs/11 §4).
            unit_type = UnitType(
                id=uuid.uuid7(), name=name, weight=Decimal(1), sort_order=self.type_order
            )
            self.unit_types[_name_key(name)] = unit_type
            self.session.add(unit_type)
            self.ids["unit_types"].append(str(unit_type.id))
            self.outcome.created_unit_types += 1
        return unit_type

    def person(self, data: PersonData) -> Person:
        """K16: ad + telefon aynıysa kayıtlı ya da bu dosyada açılmış kişi kullanılır."""
        key = person_key(data)
        person = self.people_by_key.get(key) if key else None
        if person is not None:
            self.outcome.reused_people += 1
            return person
        person = Person(
            id=uuid.uuid7(),
            first_name=data.first_name,
            last_name=data.last_name,
            phone=data.phone,
            email=data.email,
        )
        self.session.add(person)
        self.new_people.append(person)
        if key:
            self.people_by_key[key] = person
        return person


async def apply_import(
    session: AsyncSession,
    rows: list[UnitRow],
    *,
    start_date: date,
    update_existing: bool = False,
    today: date | None = None,
    now: datetime | None = None,
    actor_name: str | None = None,
    user_id: uuid.UUID | None = None,
) -> ImportOutcome:
    """Önizlenen satırları yazar. Transaction'ı çağıran yönetir (hepsi ya da hiçbiri).

    Yeni bölümler toplu yazılır (sorgu sayısı satır sayısından bağımsız). `update_existing`
    ile kayıtlı bölümler `plan_rows` planına göre güncellenir; ilişkiler `structure.add_party`
    ile eklenir (cari hesap ve malik `-O` kuralları elle eklemedekiyle aynı). Geri alma için
    eski değerler `created_ids`'e yazılır (`import_history.rollback`).
    """
    today = today or start_date
    now = now or datetime.now(UTC)
    outcome = ImportOutcome()
    plans, _ = await plan_rows(
        session, rows, update_existing=update_existing, start_date=start_date, today=today
    )
    blocks = {_name_key(b.name): b for b in await session.scalars(select(Block))}
    unit_types = {_name_key(t.name): t for t in await session.scalars(select(UnitType))}
    writer = _Writer(
        session,
        blocks,
        unit_types,
        outcome,
        block_order=max((b.sort_order for b in blocks.values()), default=-1),
        type_order=max((t.sort_order for t in unit_types.values()), default=-1),
    )

    new_units: list[tuple[UnitRow, Unit, Block]] = []
    updates: list[RowPlan] = []
    for row in rows:
        plan = plans[row.row_number]
        outcome.row_actions[row.row_number] = plan.action
        if plan.action is RowAction.SKIP:
            outcome.skipped.append(row.display_name)
            continue
        if plan.action is not RowAction.CREATE:
            if plan.action is RowAction.UPDATE:
                updates.append(plan)
            else:
                outcome.unchanged.append(row.display_name)
            if PartyAction.CONFLICT in (plan.owner.action, plan.tenant.action):
                outcome.conflicts.append(row.display_name)
            continue
        block = writer.block(row.block)
        unit_type = writer.unit_type(row.unit_type) if row.unit_type else None
        unit = Unit(
            id=uuid.uuid7(),
            block_id=block.id,
            number=row.number,
            floor=row.floor,
            unit_type_id=unit_type.id if unit_type else None,
            gross_area=row.gross_area,
            net_area=row.net_area,
            land_share_numerator=row.land_share_numerator,
            land_share_denominator=row.land_share_denominator,
            usage=row.usage.value,
        )
        new_units.append((row, unit, block))
    if not new_units and not updates:
        return outcome
    await session.flush()  # bloklar, tipler
    if new_units:
        session.add_all(unit for _, unit, _ in new_units)
        await session.flush()

    keys = {k for _, data in _people_to_add(plans) if (k := person_key(data)) is not None}
    writer.people_by_key = await _existing_people(session, keys)
    parties: list[tuple[Unit, Block, Person, PartyRole, bool]] = []
    for row, unit, block in new_units:
        has_tenant = row.tenant is not None
        parties.append((unit, block, writer.person(row.owner), PartyRole.OWNER, has_tenant))
        if row.tenant is not None:
            parties.append((unit, block, writer.person(row.tenant), PartyRole.TENANT, True))
    update_people: dict[int, dict[PartyRole, Person]] = {}
    for plan in updates:
        chosen: dict[PartyRole, Person] = {}
        if plan.owner.action is PartyAction.ADD:
            chosen[PartyRole.OWNER] = writer.person(plan.row.owner)
        if plan.tenant.action is PartyAction.ADD and plan.row.tenant is not None:
            chosen[PartyRole.TENANT] = writer.person(plan.row.tenant)
        update_people[plan.row.row_number] = chosen
    await session.flush()

    ids = writer.ids
    taken_codes = set(await session.scalars(select(LedgerAccount.reference_code)))
    for unit, block, person, role, has_tenant in parties:
        party = UnitParty(
            id=uuid.uuid7(),
            unit_id=unit.id,
            person_id=person.id,
            role=role.value,
            start_date=start_date,
        )
        session.add(party)
        ids["parties"].append(str(party.id))
        base = reference_base(block.name, unit.number)
        for kind, letter in accounts_to_open(role, unit_has_active_tenant=has_tenant):
            code = reference_code(base, letter, taken_codes)
            taken_codes.add(code)
            account = LedgerAccount(
                id=uuid.uuid7(),
                unit_id=unit.id,
                person_id=person.id,
                kind=kind.value,
                reference_code=code,
            )
            session.add(account)
            ids["accounts"].append(str(account.id))
            outcome.created_accounts += 1
    await session.flush()

    for plan in updates:
        await _apply_update(
            writer,
            plan,
            update_people[plan.row.row_number],
            today=today,
            now=now,
            actor_name=actor_name,
            user_id=user_id,
        )
    await session.flush()

    outcome.created_units = len(new_units)
    outcome.created_people = len(writer.new_people)
    ids["units"] = [str(u.id) for _, u, _ in new_units]
    ids["persons"] = [str(p.id) for p in writer.new_people]
    for key in ("parties", "accounts", "blocks", "unit_types"):
        ids.setdefault(key, [])
    outcome.created_ids = dict(ids)
    return outcome


async def _apply_update(
    writer: _Writer,
    plan: RowPlan,
    people: dict[PartyRole, Person],
    *,
    today: date,
    now: datetime,
    actor_name: str | None,
    user_id: uuid.UUID | None,
) -> None:
    """Kayıtlı bölüme planı uygular; eski değerler geri alma için saklanır."""
    session, row, unit = writer.session, plan.row, plan.unit
    if unit is None:  # pragma: no cover — UPDATE planı her zaman kayıtlı bölüme aittir
        return
    block = writer.blocks[_name_key(plan.block_name)]
    change: dict[str, Any] = {"id": str(unit.id)}
    plain = plain_changes(unit, row)
    if plain:
        change["fields"] = {k: {"from": old, "to": new} for k, (old, new) in plain.items()}
        for name, (_, new) in plain.items():
            setattr(unit, name, new)
    if not plan.attributes_locked:
        requested, new_type = attribute_request(row, writer.unit_types)
        if new_type is not None:
            requested["unit_type_id"] = writer.unit_type(new_type).id
            await session.flush()
        attributes = structure.attribute_changes(unit, requested)
        if attributes:
            await structure.record_attribute_change(
                session,
                unit,
                attributes,
                effective_from=today,
                today=today,
                now=now,
                actor_name=actor_name,
                user_id=user_id,
            )
            change["attributes"] = attributes
    ids = writer.ids
    # Önce kiracı: malik ondan sonra eklenirse kiracılı bölümde `-O` hiç açılmaz (yeni bölümdeki
    # gibi); tersi sırada açılıp hemen kapanırdı.
    for role, party_plan in ((PartyRole.TENANT, plan.tenant), (PartyRole.OWNER, plan.owner)):
        if party_plan.action is PartyAction.MATCH and party_plan.contact:
            person = party_plan.person
            if person is None:  # pragma: no cover — MATCH her zaman kişi taşır
                continue
            ids["person_updates"].append(
                {
                    "id": str(person.id),
                    "fields": {
                        k: {"from": getattr(person, k), "to": v}
                        for k, v in party_plan.contact.items()
                    },
                }
            )
            for name, value in party_plan.contact.items():
                setattr(person, name, value)
        elif party_plan.action is PartyAction.ADD and role in people:
            added = await structure.add_party(
                session,
                unit=unit,
                block=block,
                person=people[role],
                role=role,
                start_date=party_plan.start_date or today,
                today=today,
            )
            ids["parties"].append(str(added.party.id))
            ids["accounts"].extend(str(a.id) for a in added.opened_accounts)
            ids["closed_accounts"].extend(str(a.id) for a in added.closed_accounts)
            ids["reopened_accounts"].extend(str(a.id) for a in added.reopened_accounts)
            writer.outcome.created_accounts += len(added.opened_accounts)
    ids["unit_updates"].append(change)
    ids["updated_units"].append(str(unit.id))
    writer.outcome.updated.append(row.display_name)
