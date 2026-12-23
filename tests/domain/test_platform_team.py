"""Platform ekibi rolleri, sözleşme ve görüşme kuralları — saf (backend #102: B-MF-02/03,
B-PY-03, B-PY-06, A-DS-01)."""

from datetime import date

import pytest

from site_yonetim.domain.platform_team import (
    PLATFORM_ROLES,
    ContractError,
    PlatformPermission,
    PlatformRole,
    check_contract,
    check_meeting,
    days_left,
    is_expiring,
    role_of,
)
from site_yonetim.domain.support import (
    SUPPORT_TIER_LABELS,
    TICKET_KIND_LABELS,
    SupportTier,
    TicketKind,
)

TODAY = date(2026, 12, 23)


def test_ekip_disi_kullanicinin_rolu_yok() -> None:
    assert role_of(False, "admin") is None


def test_rolu_bos_eski_platform_yoneticisi_tam_yetkili() -> None:
    role = role_of(True, None)
    assert role is not None
    assert role.key is PlatformRole.ADMIN
    assert role.permissions == frozenset(PlatformPermission)


def test_taninmayan_rol_hic_izin_vermez() -> None:
    role = role_of(True, "hacker")
    assert role is not None
    assert role.permissions == frozenset()


def test_her_rol_yalniz_kendi_alanina_erisir() -> None:
    support = PLATFORM_ROLES[PlatformRole.SUPPORT]
    accounting = PLATFORM_ROLES[PlatformRole.ACCOUNTING]
    developer = PLATFORM_ROLES[PlatformRole.DEVELOPER]
    sales = PLATFORM_ROLES[PlatformRole.SALES]
    assert support.site_scoped
    assert not developer.site_scoped
    assert developer.ticket_kinds == frozenset({TicketKind.SOFTWARE})
    assert not accounting.can(PlatformPermission.SUPPORT_TICKETS)
    assert accounting.can(PlatformPermission.INDEX_VALUES_MANAGE)
    assert not accounting.can(PlatformPermission.CUSTOMERS_MANAGE)
    assert sales.can(PlatformPermission.CUSTOMERS_MANAGE)
    # Kullanıcı yönetimi ve sınıflandırılmamış platform işleri yalnız yöneticide
    for role in (support, accounting, developer, sales):
        assert not role.can(PlatformPermission.USERS_MANAGE)
        assert not role.can(PlatformPermission.ADMIN)
        assert role.can(PlatformPermission.OVERVIEW_READ)


def test_etiketler_eksiksiz() -> None:
    assert set(TICKET_KIND_LABELS) == set(TicketKind)
    assert set(SUPPORT_TIER_LABELS) == set(SupportTier)


def test_sozlesme_bitisi_baslangictan_once_olamaz() -> None:
    check_contract(date(2026, 1, 1), date(2026, 1, 1))
    check_contract(None, date(2026, 1, 1))
    with pytest.raises(ContractError) as exc:
        check_contract(date(2026, 2, 1), date(2026, 1, 31))
    assert exc.value.field == "contract_end_date"


@pytest.mark.parametrize(
    ("end", "left", "expiring"),
    [
        (None, None, False),
        (date(2026, 12, 23), 0, True),  # bugün biten
        (date(2027, 1, 22), 30, True),  # eşik dahil
        (date(2027, 1, 23), 31, False),
        (date(2026, 12, 22), -1, False),  # süresi geçmiş ayrı
    ],
)
def test_bitise_kalan_gun_ve_uyari(end: date | None, left: int | None, expiring: bool) -> None:
    assert days_left(end, TODAY) == left
    assert is_expiring(end, TODAY) is expiring


def test_gorusme_kurallari() -> None:
    assert check_meeting(TODAY, date(2027, 1, 10), TODAY) == {}
    assert set(check_meeting(date(2026, 12, 24), None, TODAY)) == {"met_on"}
    assert set(check_meeting(TODAY, TODAY, TODAY)) == {"next_meeting_on"}
