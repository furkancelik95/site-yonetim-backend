"""Excel'den bölüm ve kişi aktarımı uçları (docs/06 §2.5, docs/11) ve Daireler tablo modu.

Yükleme **hiçbir kayıt oluşturmaz**: önizleme döner ve dosya geçici depoya yazılır. Onay aynı
dosyayı yeniden doğrular ve tek transaction ile yazar; zaten kayıtlı bölümler varsayılan olarak
atlanır, "var olanı güncelle" (C-06) seçildiyse dolu hücreleri uygulanır. Aktarımı yalnız onu
yükleyen kullanıcı, aynı sitede, 6 saat içinde onaylayabilir.

Tablo modu (C-19) aynı doğrulayıcı, plan ve yazma servisini JSON satırlarla kullanır: önce
`…/units/table/preview` (yazmaz), sonra `…/units/table` (yazar; 7 gün geri alınabilir).
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from functools import cache
from http import HTTPStatus
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError

from site_yonetim.api.deps import (
    CurrentUser,
    CurrentUserDep,
    NowDep,
    SettingsDep,
    SiteContext,
    TodayDep,
    require_permission,
)
from site_yonetim.api.schemas import Written
from site_yonetim.core.errors import ApiError
from site_yonetim.domain.access import Permission
from site_yonetim.domain.imports.unit_validator import (
    Column,
    ImportFileError,
    Issue,
    PersonData,
    Severity,
    UnitRow,
    ValidationResult,
)
from site_yonetim.domain.masking import mask_email, mask_phone_display
from site_yonetim.models.audit import AuditAction, bulk_operation, record
from site_yonetim.services import import_history as history
from site_yonetim.services import imports as svc

router = APIRouter(prefix="/sites/{slug}/imports/units", tags=["excel aktarımı"])

UnitsManage = Annotated[SiteContext, Depends(require_permission(Permission.UNITS_MANAGE))]
XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def get_import_store(settings: SettingsDep) -> svc.ImportStore:
    return svc.ImportStore(settings.import_dir)


StoreDep = Annotated[svc.ImportStore, Depends(get_import_store)]


def _file_error(exc: ImportFileError) -> ApiError:
    status = (
        HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        if exc.code == "file_too_large"
        else HTTPStatus.UNPROCESSABLE_ENTITY
    )
    return ApiError(status, exc.code, exc.message, {"file": exc.message})


# --- Şablon -------------------------------------------------------------------------


@cache
def _template() -> bytes:
    return svc.build_template()


@router.get(
    "/template.xlsx",
    response_class=Response,
    responses={200: {"content": {XLSX_MEDIA_TYPE: {}}, "description": "Boş şablon"}},
)
async def download_template(ctx: UnitsManage) -> Response:
    """Şablon: 'Daireler' (başlıklar + 3 örnek satır) ve 'Açıklama' sayfaları."""
    del ctx
    return Response(
        await run_in_threadpool(_template),
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": 'attachment; filename="daire-aktarim-sablonu.xlsx"'},
    )


# --- Önizleme -----------------------------------------------------------------------


class ImportIssueOut(BaseModel):
    row_number: int | None = Field(
        description="Excel satır numarası (tablo modunda tablo satırı, 1'den); dosya geneli null"
    )
    column: str | None = Field(description="Şablondaki sütun adı (ör. 'Brüt m²')")
    message: str
    severity: Literal["error", "warning"]

    @classmethod
    def of(cls, issue: Issue, offset: int = 0) -> ImportIssueOut:
        return cls(
            row_number=issue.row_number - offset if issue.row_number is not None else None,
            column=issue.column,
            message=issue.message,
            severity=issue.severity.value,
        )


class ImportPersonOut(BaseModel):
    first_name: str
    last_name: str
    phone: str | None = Field(description="Maskeli; yalnız people.contact izniyle, aksi halde null")
    email: str | None = Field(description="Maskeli; yalnız people.contact izniyle, aksi halde null")

    @classmethod
    def of(cls, person: PersonData, *, contact: bool) -> ImportPersonOut:
        return cls(
            first_name=person.first_name,
            last_name=person.last_name,
            phone=mask_phone_display(person.phone) if contact and person.phone else None,
            email=mask_email(person.email) if contact and person.email else None,
        )


class ImportPersonMergeOut(BaseModel):
    """K16: ad + telefon aynı kişiler tek kayıt olur; önizlemede gösterilir."""

    full_name: str
    phone: str | None = Field(description="Maskeli; people.contact yoksa null")
    row_numbers: list[int]
    existing: bool = Field(description="Sitede zaten kayıtlı kişi; yeni kişi açılmaz")


def _area(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


RowActionOut = Literal["create", "update", "unchanged", "skip"]


class ImportRowOut(BaseModel):
    row_number: int
    display_name: str = Field(description="`A-12`")
    block: str
    number: str
    floor: int | None
    unit_type: str | None
    gross_area: str | None = Field(description="m², metin")
    net_area: str | None = Field(description="m², metin")
    land_share_numerator: int | None
    land_share_denominator: int | None
    usage: str
    owner: ImportPersonOut
    tenant: ImportPersonOut | None
    already_exists: bool = Field(description="Sitede zaten kayıtlı")
    action: RowActionOut = Field(
        default="create",
        description="onayda: create (yeni) · update (kayıtlı, güncellenecek) · unchanged "
        "(kayıtlı, değişiklik yok) · skip (kayıtlı, 'var olanı güncelle' kapalı — atlanır)",
    )
    changes: list[str] = Field(
        default_factory=list,
        description="update'te değişecekler: floor, usage, gross_area, net_area, "
        "land_share_numerator, land_share_denominator, unit_type_id, owner, tenant, "
        "owner_contact, tenant_contact",
    )

    @classmethod
    def of(
        cls, row: UnitRow, plan: svc.RowPlan, *, exists: bool, contact: bool, offset: int = 0
    ) -> ImportRowOut:
        return cls(
            row_number=row.row_number - offset,
            display_name=row.display_name,
            block=row.block,
            number=row.number,
            floor=row.floor,
            unit_type=row.unit_type,
            gross_area=_area(row.gross_area),
            net_area=_area(row.net_area),
            land_share_numerator=row.land_share_numerator,
            land_share_denominator=row.land_share_denominator,
            usage=row.usage.value,
            owner=ImportPersonOut.of(row.owner, contact=contact),
            tenant=ImportPersonOut.of(row.tenant, contact=contact) if row.tenant else None,
            already_exists=exists,
            action=plan.action.value,
            changes=plan.changes,
        )


class LandShareOut(BaseModel):
    file_sum: int = Field(description="satırlardaki arsa payı (pay) toplamı")
    file_denominators: list[int] = Field(description="satırlardaki farklı paydalar")
    site_sum_after: int = Field(description="onaydan sonra etkin bölümlerin pay toplamı")
    site_denominator_after: int | None = Field(description="onaydan sonra en sık payda")
    mismatch: bool = Field(description="onaydan sonra toplam paydaya eşit değil")


class UnitRowsPreviewOut(BaseModel):
    total_rows: int = Field(description="Boş olmayan veri satırı")
    importable_count: int = Field(description="Hatasız satır (zaten kayıtlı olanlar dahil)")
    new_count: int = Field(description="Onayda oluşturulacak bölüm")
    existing_count: int = Field(description="Sitede zaten kayıtlı (atlanacak ya da güncellenecek)")
    update_existing: bool = Field(default=False, description="'var olanı güncelle' seçili mi")
    update_count: int = Field(default=0, description="Onayda güncellenecek kayıtlı bölüm")
    unchanged_count: int = Field(default=0, description="Kayıtlı, değişecek bir şey yok")
    error_count: int
    warning_count: int
    rows: list[ImportRowOut]
    issues: list[ImportIssueOut]
    person_merges: list[ImportPersonMergeOut] = Field(
        description="K16: tek kişide birleşecek kayıtlar (ad + telefon aynı)"
    )
    land_share: LandShareOut | None = Field(
        default=None, description="Arsa payı kontrolü (C-06/C-19): paydalar ve toplam"
    )


class ImportPreviewOut(UnitRowsPreviewOut):
    import_id: uuid.UUID | None = Field(
        description="Onay için; yazılacak yeni ya da güncellenecek bölüm yoksa null (onay "
        "düğmesi kapalı)"
    )
    expires_at: datetime | None


def _preview_fields(preview: svc.Preview, *, contact: bool, offset: int = 0) -> dict[str, object]:
    result = preview.result
    issues = [*preview.notices, *result.issues]
    new_count = preview.count(svc.RowAction.CREATE)
    share = preview.land_share
    return {
        "total_rows": result.total_rows,
        "importable_count": result.importable_count,
        "new_count": new_count,
        "existing_count": result.importable_count - new_count,
        "update_existing": preview.update_existing,
        "update_count": preview.count(svc.RowAction.UPDATE),
        "unchanged_count": preview.count(svc.RowAction.UNCHANGED),
        "error_count": result.error_count,
        "warning_count": sum(1 for i in issues if i.severity is Severity.WARNING),
        "rows": [
            ImportRowOut.of(
                row,
                preview.plan_of(row),
                exists=row.key in preview.existing,
                contact=contact,
                offset=offset,
            )
            for row in result.rows
        ],
        "issues": [ImportIssueOut.of(i, offset) for i in issues],
        "person_merges": [
            ImportPersonMergeOut(
                full_name=m.full_name,
                phone=mask_phone_display(m.phone) if contact else None,
                row_numbers=[n - offset for n in m.row_numbers],
                existing=m.existing,
            )
            for m in preview.merges
        ],
        "land_share": LandShareOut(
            file_sum=share.file_sum,
            file_denominators=share.file_denominators,
            site_sum_after=share.site_sum_after,
            site_denominator_after=share.site_denominator_after,
            mismatch=share.mismatch,
        )
        if share
        else None,
    }


@router.post("", response_model=ImportPreviewOut)
async def upload_units(
    ctx: UnitsManage,
    current: CurrentUserDep,
    store: StoreDep,
    now: NowDep,
    today: TodayDep,
    file: Annotated[UploadFile, File(description=".xlsx, en fazla 5 MB")],
    update_existing: Annotated[
        bool,
        Form(
            description="var olanı güncelle (C-06): kayıtlı bölümün dolu hücreleri uygulanır; "
            "varsayılan false — kayıtlı bölüm atlanır"
        ),
    ] = False,
) -> ImportPreviewOut:
    """Dosyayı doğrular ve önizleme döner. **Hiçbir kayıt oluşturulmaz.** Seçim dosyayla
    saklanır; onay önizlenen davranışı uygular."""
    data = await file.read(svc.MAX_UPLOAD_BYTES + 1)
    try:
        svc.check_upload(file.filename, data)
        result = await run_in_threadpool(svc.read_and_validate, data)
    except ImportFileError as exc:
        raise _file_error(exc) from exc
    preview = await svc.build_preview(
        ctx.session, ctx.site, result, today=today, update_existing=update_existing
    )
    options = {"update_existing": True} if update_existing else None
    pending = (
        await run_in_threadpool(store.save, ctx.site.id, current.user.id, data, now, options)
        if preview.writable
        else None
    )
    return ImportPreviewOut(
        import_id=pending.import_id if pending else None,
        expires_at=pending.expires_at if pending else None,
        **_preview_fields(preview, contact=ctx.access.can(Permission.PEOPLE_CONTACT)),  # type: ignore[arg-type]
    )


# --- Onay ---------------------------------------------------------------------------


class ImportResultOut(BaseModel):
    created_units: int
    created_people: int
    created_accounts: int
    created_blocks: int
    created_unit_types: int
    skipped: list[str] = Field(description="Zaten kayıtlı olduğu için atlanan bölümler (`A-5`)")
    updated_units: int = Field(default=0, description="Güncellenen kayıtlı bölüm")
    updated: list[str] = Field(default_factory=list, description="Güncellenen bölümler (`A-2`)")
    unchanged: list[str] = Field(default_factory=list, description="Kayıtlı, değişiklik yok")
    conflicts: list[str] = Field(
        default_factory=list,
        description="Malik/kiracı farklı olduğu için kişisi değiştirilmeyen bölümler",
    )

    @classmethod
    def of(cls, outcome: svc.ImportOutcome) -> ImportResultOut:
        return cls(
            created_units=outcome.created_units,
            created_people=outcome.created_people,
            created_accounts=outcome.created_accounts,
            created_blocks=outcome.created_blocks,
            created_unit_types=outcome.created_unit_types,
            skipped=outcome.skipped,
            updated_units=outcome.updated_units,
            updated=outcome.updated,
            unchanged=outcome.unchanged,
            conflicts=outcome.conflicts,
        )


_CONFLICT_MESSAGE = (
    "Aktarım sırasında sitedeki bölümler değişti. Önizlemeyi yenilemek için dosyayı yeniden "
    "yükleyin."
)


async def _write(
    ctx: SiteContext,
    rows: list[UnitRow],
    *,
    batch_id: uuid.UUID,
    file_name: str | None,
    update_existing: bool,
    current: CurrentUser,
    today: date,
    now: datetime,
) -> svc.ImportOutcome:
    """Excel onayı ve tablo modu kaydı: tek transaction, tek denetim olayı, 7 gün geri alma."""
    with bulk_operation():  # binlerce satır: tek "import" olayı yazılır
        outcome = await svc.apply_import(
            ctx.session,
            rows,
            start_date=svc.import_start_date(today),
            update_existing=update_existing,
            today=today,
            now=now,
            actor_name=current.user.full_name,
            user_id=current.user.id,
        )
        await ctx.session.flush()
    record(
        ctx.session, AuditAction.IMPORT, "units", batch_id,
        {
            "created_units": outcome.created_units,
            "updated_units": outcome.updated,
            "created_people": outcome.created_people,
            "reused_people": outcome.reused_people,
            "created_accounts": outcome.created_accounts,
            "skipped": outcome.skipped,
            "conflicts": outcome.conflicts,
            "source": "table" if file_name == svc.TABLE_FILE_NAME else "excel",
        },
    )  # fmt: skip
    if outcome.created_units or outcome.updated_units:
        await history.record_units_batch(
            ctx.session,
            batch_id=batch_id,
            file_name=file_name,
            row_count=len(rows),
            created=outcome.created_ids,
            user_id=current.user.id,
            user_name=current.user.full_name,
            now=now,
        )
    return outcome


@router.post("/{import_id}/confirm", response_model=Written[ImportResultOut])
async def confirm_units(
    import_id: uuid.UUID,
    ctx: UnitsManage,
    current: CurrentUserDep,
    store: StoreDep,
    now: NowDep,
    today: TodayDep,
) -> Written[ImportResultOut]:
    """Önizlenen aktarımı tek transaction ile yazar; aynı aktarım ikinci kez onaylanamaz.
    "Var olanı güncelle" önizlemede seçildiyse kayıtlı bölümler de güncellenir."""
    options = store.read_options(ctx.site.id, current.user.id, import_id)
    with store.claim(ctx.site.id, current.user.id, import_id, now) as data:
        if data is None:
            raise ApiError(
                HTTPStatus.NOT_FOUND,
                "import_not_found",
                "Aktarım bulunamadı ya da süresi doldu. Dosyayı yeniden yükleyin.",
            )
        try:
            result = await run_in_threadpool(svc.read_and_validate, data)
        except ImportFileError as exc:  # pragma: no cover - yüklemede zaten doğrulandı
            raise _file_error(exc) from exc
        try:
            outcome = await _write(
                ctx,
                result.rows,
                batch_id=import_id,
                file_name=None,
                update_existing=bool(options.get("update_existing")),
                current=current,
                today=today,
                now=now,
            )
            await ctx.session.commit()
        except IntegrityError as exc:
            await ctx.session.rollback()
            raise ApiError(HTTPStatus.CONFLICT, "import_conflict", _CONFLICT_MESSAGE) from exc
    return Written(data=ImportResultOut.of(outcome), message=outcome.message)


# --- Tablo modu (C-19): satır satır doğrulayan toplu ekle / güncelle ------------------------

table_router = APIRouter(prefix="/sites/{slug}/units/table", tags=["excel aktarımı"])

CellIn = Annotated[str | int | None, Field(default=None)]


class UnitTableRowIn(BaseModel):
    """Bir tablo satırı. Değerler Excel'den yapıştırıldığı gibi (metin) gelebilir; sayılar
    Excel aktarımındaki kurallarla okunur (`104,5` · `1.234` · `3,0`)."""

    block: CellIn
    number: CellIn
    floor: CellIn
    unit_type: CellIn
    gross_area: CellIn
    net_area: CellIn
    land_share_numerator: CellIn
    land_share_denominator: CellIn
    usage: CellIn = Field(default=None, description="Konut · Ticari · Depo · Otopark (ya da kod)")
    owner_first_name: CellIn
    owner_last_name: CellIn
    owner_phone: CellIn
    owner_email: CellIn
    tenant_first_name: CellIn
    tenant_last_name: CellIn
    tenant_phone: CellIn
    tenant_email: CellIn

    @field_validator("*", mode="after")
    @classmethod
    def _length(cls, value: str | int | None) -> str | int | None:
        if isinstance(value, str) and len(value) > svc.TABLE_CELL_MAX:
            raise ValueError(f"En fazla {svc.TABLE_CELL_MAX} karakter.")
        return value


class UnitTableIn(BaseModel):
    rows: list[UnitTableRowIn] = Field(
        min_length=1,
        max_length=svc.MAX_TABLE_ROWS,
        description=f"en fazla {svc.MAX_TABLE_ROWS} satır; boş satırlar atlanır",
    )
    update_existing: bool = Field(
        default=True, description="kayıtlı bölümleri güncelle (false: kayıtlı bölüm atlanır)"
    )


_TABLE_COLUMNS: dict[str, Column] = {
    "block": Column.BLOCK,
    "number": Column.NUMBER,
    "floor": Column.FLOOR,
    "unit_type": Column.UNIT_TYPE,
    "gross_area": Column.GROSS_AREA,
    "net_area": Column.NET_AREA,
    "land_share_numerator": Column.LAND_NUMERATOR,
    "land_share_denominator": Column.LAND_DENOMINATOR,
    "usage": Column.USAGE,
    "owner_first_name": Column.OWNER_FIRST,
    "owner_last_name": Column.OWNER_LAST,
    "owner_phone": Column.OWNER_PHONE,
    "owner_email": Column.OWNER_EMAIL,
    "tenant_first_name": Column.TENANT_FIRST,
    "tenant_last_name": Column.TENANT_LAST,
    "tenant_phone": Column.TENANT_PHONE,
    "tenant_email": Column.TENANT_EMAIL,
}


def _table_result(body: UnitTableIn) -> ValidationResult:
    rows = [
        {_TABLE_COLUMNS[name]: value for name, value in row.model_dump().items()}
        for row in body.rows
    ]
    return svc.validate_table(rows)


class UnitTablePreviewOut(UnitRowsPreviewOut):
    """Satır numaraları tablodaki sıradır (1'den); hatalı satırlar `issues`'da."""


@table_router.post("/preview", summary="Tablo modu: satır satır doğrula (kaydetmez)")
async def preview_table(
    ctx: UnitsManage, body: UnitTableIn, today: TodayDep
) -> UnitTablePreviewOut:
    """Excel aktarımıyla aynı doğrulama ve plan: hücre hataları/uyarıları, satır başına
    `create/update/unchanged/skip`, arsa payı toplamı ve payda uyarısı. **Hiçbir şey yazılmaz.**"""
    preview = await svc.build_preview(
        ctx.session,
        ctx.site,
        _table_result(body),
        today=today,
        update_existing=body.update_existing,
    )
    return UnitTablePreviewOut(
        **_preview_fields(  # type: ignore[arg-type]
            preview, contact=ctx.access.can(Permission.PEOPLE_CONTACT), offset=svc.TABLE_ROW_OFFSET
        )
    )


class UnitTableRowResultOut(BaseModel):
    row_number: int
    display_name: str | None
    action: RowActionOut | Literal["error"] = Field(
        description="create · update · unchanged · skip · error (hatalı satır yazılmadı)"
    )


class UnitTableResultOut(ImportResultOut):
    import_id: uuid.UUID | None = Field(
        description="aktarım geçmişindeki kayıt — 7 gün içinde geri alınabilir; yazılan yoksa null"
    )
    error_count: int
    rows: list[UnitTableRowResultOut]
    issues: list[ImportIssueOut]


@table_router.post("", summary="Tablo modu: toplu ekle / güncelle")
async def save_table(
    ctx: UnitsManage,
    body: UnitTableIn,
    current: CurrentUserDep,
    today: TodayDep,
    now: NowDep,
) -> Written[UnitTableResultOut]:
    """Önizlemeyle aynı kurallarla yeniden doğrular ve tek transaction ile yazar. Hatalı satırlar
    yazılmaz (diğerleri yazılır — Excel aktarımı ilkesi); sonuç satır satır döner. Kayıt aktarım
    geçmişine "Tablo modu" olarak düşer ve 7 gün içinde geri alınabilir."""
    result = _table_result(body)
    batch_id = uuid.uuid7()
    try:
        outcome = await _write(
            ctx,
            result.rows,
            batch_id=batch_id,
            file_name=svc.TABLE_FILE_NAME,
            update_existing=body.update_existing,
            current=current,
            today=today,
            now=now,
        )
        await ctx.session.commit()
    except IntegrityError as exc:
        await ctx.session.rollback()
        raise ApiError(
            HTTPStatus.CONFLICT,
            "import_conflict",
            "Kayıt sırasında sitedeki bölümler değişti; tabloyu yeniden doğrulayıp kaydedin.",
        ) from exc
    offset = svc.TABLE_ROW_OFFSET
    names = {row.row_number: row.display_name for row in result.rows}
    failed = sorted(
        {i.row_number for i in result.issues if i.severity is Severity.ERROR and i.row_number}
    )
    rows = [
        UnitTableRowResultOut(
            row_number=number - offset, display_name=names[number], action=action.value
        )
        for number, action in outcome.row_actions.items()
    ] + [
        UnitTableRowResultOut(row_number=number - offset, display_name=None, action="error")
        for number in failed
    ]
    written = bool(outcome.created_units or outcome.updated_units)
    return Written(
        data=UnitTableResultOut(
            **ImportResultOut.of(outcome).model_dump(),
            import_id=batch_id if written else None,
            error_count=len(failed),
            rows=sorted(rows, key=lambda r: r.row_number),
            issues=[ImportIssueOut.of(i, offset) for i in result.issues],
        ),
        message=outcome.message
        + (
            f" {len(failed)} hatalı satır kaydedilmedi; düzeltip yeniden kaydedin."
            if failed
            else ""
        ),
    )
