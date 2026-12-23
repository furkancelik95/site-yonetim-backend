"""Platform ve kiracı tabloları — docs/03-veri-modeli.md §1. Hepsi GLOBAL (site_id yok)."""

import uuid
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, validates

from site_yonetim.db.base import Base, enum_check
from site_yonetim.domain.support import SupportTier
from site_yonetim.domain.text import tr_lower


class PropertyKind(StrEnum):
    RESIDENTIAL = "residential"
    MIXED = "mixed"
    OFFICE = "office"
    SHOPPING_CENTER = "shopping_center"


class Plan(Base):
    __tablename__ = "plans"
    __table_args__ = (
        CheckConstraint(enum_check("support_tier", SupportTier), name="support_tier"),
    )

    name: Mapped[str] = mapped_column(Text, unique=True)
    max_units: Mapped[int | None]  # NULL = sınırsız
    max_storage_mb: Mapped[int | None]
    allowed_modules: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)
    sort_order: Mapped[int] = mapped_column(default=0)
    # Paket destek seviyesi (Ürün Dokümanı 3.2): bilet SLA'sı ve kritik biletin nöbet hattı
    support_tier: Mapped[str] = mapped_column(
        Text, default=SupportTier.BUSINESS_HOURS.value, server_default="business_hours"
    )


class Organization(Base):
    """Yönetim şirketi."""

    __tablename__ = "organizations"
    __table_args__ = (CheckConstraint("char_length(name) BETWEEN 3 AND 150", name="name_length"),)

    name: Mapped[str] = mapped_column(Text)
    tax_number: Mapped[str | None] = mapped_column(Text)  # VKN
    plan_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plans.id"))


class Site(Base):
    """Kiracı (tenant) — izolasyon sınırı."""

    __tablename__ = "sites"
    __table_args__ = (
        CheckConstraint(enum_check("property_kind", PropertyKind), name="property_kind"),
        CheckConstraint("fiscal_year_start_month BETWEEN 1 AND 12", name="fiscal_month"),
        CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name="slug_format"),
        CheckConstraint("lifecycle_status IN ('setup', 'live')", name="lifecycle_status"),
        CheckConstraint(
            "(deactivated_at IS NULL) = (deactivation_reason IS NULL)", name="deactivation_reason"
        ),
        # Yalnız hiç canlıya alınmamış site silinebilir (yumuşak silme — backend #95)
        CheckConstraint(
            "deleted_at IS NULL OR (lifecycle_status = 'setup' AND went_live_at IS NULL)",
            name="deleted_in_setup",
        ),
        CheckConstraint(
            "contract_end_date IS NULL OR contract_start_date IS NULL "
            "OR contract_end_date >= contract_start_date",
            name="contract_dates",
        ),
    )

    name: Mapped[str] = mapped_column(Text)
    # Benzersizlik anahtarı: Türkçe kurallarla küçük harf + tek boşluk ("AKSU KONAKLARI" ile
    # "Aksu Konakları" aynı site). PostgreSQL lower() Türkçeyi bilmediği için uygulamada üretilir.
    name_key: Mapped[str] = mapped_column(Text, unique=True)
    slug: Mapped[str] = mapped_column(String(60), unique=True)
    address: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    district: Mapped[str | None] = mapped_column(Text)
    property_kind: Mapped[str] = mapped_column(Text, default=PropertyKind.RESIDENTIAL.value)
    organization_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("organizations.id"), index=True
    )
    plan_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plans.id"))
    fiscal_year_start_month: Mapped[int] = mapped_column(default=1)
    iban: Mapped[str | None] = mapped_column(Text)
    bank_name: Mapped[str | None] = mapped_column(Text)
    # Tesis yaşam döngüsü (YAP-01): platformun açtığı site "setup"; kontrol listesi tamamlanınca
    # "live". Kurulumdaki sitede sakin daveti ve herkese açık kayıt kapalıdır.
    lifecycle_status: Mapped[str] = mapped_column(Text, default="live", server_default="live")
    went_live_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Pasif site (A-ST-04): veri yerinde, yazma kapalı, finans gece işleri çalışmaz; geri
    # aktife alınabilir. Koşullar ürün kararı bekliyor (docs/12 — varsayılan engelleyici).
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deactivation_reason: Mapped[str | None] = mapped_column(Text)
    # Yumuşak silme (A-ST-01 / C-23): yalnız kurulumdaki site; her listeden ve erişimden düşer,
    # finansal kayıtlar yerinde kalır (docs/04 §8). Ad ve adres eki yeniden kullanılabilsin diye
    # silinirken değiştirilir (asılları denetim kaydında).
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Müşteri sözleşmesi (B-PY-06): site başına; bitişe yaklaşan sözleşmeler platformda uyarı.
    contract_start_date: Mapped[date | None] = mapped_column(Date)
    contract_end_date: Mapped[date | None] = mapped_column(Date, index=True)

    @validates("name")
    def _set_name_key(self, _key: str, value: str) -> str:
        self.name_key = site_name_key(value)
        return value


class CustomerMeeting(Base):
    """[G] Müşteriyle (yönetim şirketi) görüşme kaydı (B-PY-03). Sonraki görüşme tarihi takvime
    düşer; müşterinin en son görüşmesindeki tarih geçerlidir. Kayıt düzenlenmez — düzeltme yeni
    görüşme kaydıdır."""

    __tablename__ = "customer_meetings"
    __table_args__ = (
        CheckConstraint("char_length(note) BETWEEN 3 AND 2000", name="note_length"),
        CheckConstraint(
            "next_meeting_on IS NULL OR next_meeting_on > met_on", name="next_after_met"
        ),
        Index("ix_customer_meetings_org_met", "organization_id", "met_on"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id"))
    met_on: Mapped[date] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text)
    next_meeting_on: Mapped[date | None] = mapped_column(Date)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_by_name: Mapped[str] = mapped_column(Text)


def site_name_key(name: str) -> str:
    return tr_lower(" ".join(name.split()))
