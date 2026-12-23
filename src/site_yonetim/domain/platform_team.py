"""Platform ekibi ve müşteri yönetimi — saf kurallar (test notları B-PY-01..03/06, B-MF-02/03,
A-DS-01; backend #102).

- **Platform ekibi** (`users.is_platform_admin = true`): platform paneline girer, hiçbir sitenin
  üyesi değildir (docs/05 §5). Ekip üyesinin işi **rolüne bağlı izinlerle** sınırlanır; uçlar rol
  adına değil izne bakar. Rolü boş eski kayıt platform yöneticisidir (geriye uyum).
- **Destek ekibi site ataması** (B-MF-03): siteleri bütün tesisleri görmeyen destek personeli
  yalnız kendisine atanan sitelerin biletlerini görür ve o sitelere oturum ister. Bilet açılınca
  sitenin atanmış destek personeline düşer.
- **Bilet alanı** (A-DS-01): rol bilet türleriyle sınırlanabilir (yazılım geliştirme ekibi yalnız
  yazılım biletlerini görür).
- **Sözleşme** (B-PY-06): site başına başlangıç/bitiş tarihi; bitişe `days` gün ya da daha az
  kalan sözleşmeler uyarı listesindedir (varsayılan 30 gün).

Paket/fiyat/indirim, ücretsiz paket/demo süresi ve platform şirketinin gelir-gideri ürün kararı
bekliyor (kararlar 22.12.2026, madde 11) — burada yok.
"""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from site_yonetim.domain.support import TicketKind


class PlatformPermission(StrEnum):
    # Ayrı izne bağlanmamış her platform işi (test gelen kutusu, site yaşam döngüsü …). Yalnız
    # platform yöneticisi rolünde; yeni bir platform ucu varsayılan olarak buna bağlanır.
    ADMIN = "platform.admin"
    OVERVIEW_READ = "platform.overview.read"  # özet, planlar (yalnız kullanım ölçüsü)
    CUSTOMERS_READ = "platform.customers.read"  # müşteri ayrıntısı, sözleşme, görüşme, takvim
    CUSTOMERS_MANAGE = "platform.customers.manage"  # müşteri/site aç, plan, sözleşme, görüşme
    SUPPORT_TICKETS = "platform.support.tickets"  # bilet yanıtı, destek oturumu talebi
    SUPPORT_ALL_SITES = "platform.support.all_sites"  # yoksa yalnız atandığı sitelerin biletleri
    SUPPORT_ASSIGN = "platform.support.assign"  # bilete kişi atama
    KNOWLEDGE_MANAGE = "platform.knowledge.manage"  # bilgi bankası yazma
    INDEX_VALUES_MANAGE = "platform.index_values.manage"  # TÜFE/ÜFE endeksi
    USERS_MANAGE = "platform.users.manage"  # ekip üyeleri, roller, site atamaları


PERMISSION_LABELS: dict[PlatformPermission, str] = {
    PlatformPermission.ADMIN: "Platform yönetimi (diğer bütün platform işleri)",
    PlatformPermission.OVERVIEW_READ: "Platform özeti ve planlar",
    PlatformPermission.CUSTOMERS_READ: "Müşteri, sözleşme ve görüşme kayıtlarını görme",
    PlatformPermission.CUSTOMERS_MANAGE: "Müşteri/site açma, plan, sözleşme ve görüşme kaydı",
    PlatformPermission.SUPPORT_TICKETS: "Destek biletlerini yanıtlama, destek oturumu isteme",
    PlatformPermission.SUPPORT_ALL_SITES: "Bütün sitelerin biletleri (yoksa yalnız atananlar)",
    PlatformPermission.SUPPORT_ASSIGN: "Bilete destek personeli atama",
    PlatformPermission.KNOWLEDGE_MANAGE: "Bilgi bankası yazma",
    PlatformPermission.INDEX_VALUES_MANAGE: "TÜFE/ÜFE endeks değerleri",
    PlatformPermission.USERS_MANAGE: "Platform ekibi, roller ve site atamaları",
}


class PlatformRole(StrEnum):
    ADMIN = "admin"
    SUPPORT = "support"
    DEVELOPER = "developer"
    ACCOUNTING = "accounting"
    SALES = "sales"


@dataclass(frozen=True, slots=True)
class PlatformRoleDef:
    key: PlatformRole
    name: str
    description: str
    permissions: frozenset[PlatformPermission]
    ticket_kinds: frozenset[TicketKind] | None = None  # None: bütün türler

    def can(self, permission: PlatformPermission) -> bool:
        return permission in self.permissions

    @property
    def site_scoped(self) -> bool:
        """Biletleri yalnız atandığı sitelerde görür."""
        return self.can(PlatformPermission.SUPPORT_TICKETS) and not self.can(
            PlatformPermission.SUPPORT_ALL_SITES
        )


P = PlatformPermission
PLATFORM_ROLES: dict[PlatformRole, PlatformRoleDef] = {
    PlatformRole.ADMIN: PlatformRoleDef(
        PlatformRole.ADMIN,
        "Platform yöneticisi",
        "Bütün platform işleri; ekip üyelerini ve rollerini yönetir.",
        frozenset(PlatformPermission),
    ),
    PlatformRole.SUPPORT: PlatformRoleDef(
        PlatformRole.SUPPORT,
        "Destek ekibi",
        "Yalnız kendisine atanan sitelerin biletlerini yanıtlar, o sitelere destek oturumu "
        "ister; bilgi bankasını yazar.",
        frozenset({P.OVERVIEW_READ, P.SUPPORT_TICKETS, P.KNOWLEDGE_MANAGE}),
    ),
    PlatformRole.DEVELOPER: PlatformRoleDef(
        PlatformRole.DEVELOPER,
        "Yazılım geliştirme",
        "Bütün sitelerin yalnız yazılım (hata/geliştirme) biletlerini görür ve yanıtlar.",
        frozenset({P.OVERVIEW_READ, P.SUPPORT_TICKETS, P.SUPPORT_ALL_SITES}),
        frozenset({TicketKind.SOFTWARE}),
    ),
    PlatformRole.ACCOUNTING: PlatformRoleDef(
        PlatformRole.ACCOUNTING,
        "Muhasebe",
        "Müşteri, plan ve sözleşme bilgisini görür; endeks değerlerini girer. Bilet ve kullanıcı "
        "yönetimi yok.",
        frozenset({P.OVERVIEW_READ, P.CUSTOMERS_READ, P.INDEX_VALUES_MANAGE}),
    ),
    PlatformRole.SALES: PlatformRoleDef(
        PlatformRole.SALES,
        "Müşteri ilişkileri",
        "Müşteri ve site açar, plan ve sözleşme tarihlerini günceller, görüşmeleri kaydeder.",
        frozenset({P.OVERVIEW_READ, P.CUSTOMERS_READ, P.CUSTOMERS_MANAGE}),
    ),
}
_NO_ROLE = PlatformRoleDef(PlatformRole.SUPPORT, "Tanımsız rol", "", frozenset(), frozenset())
del P


def role_of(is_platform_admin: bool, platform_role: str | None) -> PlatformRoleDef | None:
    """Ekip üyesinin rolü; ekip üyesi değilse None. Rolü boş (eski) kayıt → platform yöneticisi;
    tanınmayan rol hiçbir izin vermez (veritabanı kısıtı zaten engeller)."""
    if not is_platform_admin:
        return None
    if platform_role is None:
        return PLATFORM_ROLES[PlatformRole.ADMIN]
    try:
        return PLATFORM_ROLES[PlatformRole(platform_role)]
    except ValueError:
        return _NO_ROLE


# --- Sözleşme ---------------------------------------------------------------------------

EXPIRING_DAYS_DEFAULT = 30
EXPIRING_DAYS_MAX = 365


class ContractError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


def check_contract(start: date | None, end: date | None) -> None:
    if start is not None and end is not None and end < start:
        raise ContractError("contract_end_date", "Bitiş tarihi başlangıç tarihinden önce olamaz.")


def days_left(end: date | None, today: date) -> int | None:
    """Bitişe kalan gün (bugün biten → 0, geçmiş → negatif); tarih yoksa None."""
    return None if end is None else (end - today).days


def is_expiring(end: date | None, today: date, days: int = EXPIRING_DAYS_DEFAULT) -> bool:
    """Bitişe `days` gün ya da daha az kaldı (bugün dahil); süresi geçmiş sözleşme ayrı
    (`days_left < 0`)."""
    left = days_left(end, today)
    return left is not None and 0 <= left <= days


# --- Müşteri görüşmesi --------------------------------------------------------------------

MEETING_NOTE_MIN, MEETING_NOTE_MAX = 3, 2000


def check_meeting(met_on: date, next_meeting_on: date | None, today: date) -> dict[str, str]:
    """Görüşme ileri tarihli olamaz; sonraki görüşme görüşmeden sonra olmalı."""
    errors: dict[str, str] = {}
    if met_on > today:
        errors["met_on"] = (
            "Görüşme tarihi bugünden sonra olamaz; planlanan görüşmeyi 'sonraki görüşme' "
            "olarak girin."
        )
    if next_meeting_on is not None and next_meeting_on <= met_on:
        errors["next_meeting_on"] = "Sonraki görüşme tarihi görüşme tarihinden sonra olmalı."
    return errors
