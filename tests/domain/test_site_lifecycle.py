"""Site yaşam döngüsü — saf kurallar (backend #95)."""

from dataclasses import dataclass
from datetime import date

import pytest

from site_yonetim.domain.modules import ModuleKey
from site_yonetim.domain.site_lifecycle import (
    DEACTIVATION_CHECKS,
    SiteLifecycleError,
    can_delete,
    check_activatable,
    check_deactivatable,
    check_deletable,
    check_opening_modules,
    clean_reason,
    deactivation_checks,
    deleted_name_key,
    deleted_slug,
    setup_progress,
)
from site_yonetim.domain.structure import setup_effective_floor


def test_yalniz_kurulumdaki_ve_canliya_alinmamis_site_silinir() -> None:
    assert can_delete(lifecycle_status="setup", went_live_at=None)
    assert not can_delete(lifecycle_status="live", went_live_at=None)
    assert not can_delete(lifecycle_status="setup", went_live_at=date(2026, 1, 1))
    with pytest.raises(SiteLifecycleError) as live:
        check_deletable(
            slug="lale", confirm_slug="lale", lifecycle_status="live", went_live_at=None
        )
    assert (live.value.code, live.value.conflict) == ("site_live", True)


def test_silme_onayi_adres_ekiyle() -> None:
    check_deletable(
        slug="lale-evleri",
        confirm_slug=" Lale-Evleri ",
        lifecycle_status="setup",
        went_live_at=None,
    )
    with pytest.raises(SiteLifecycleError) as caught:
        check_deletable(
            slug="lale-evleri", confirm_slug="lale", lifecycle_status="setup", went_live_at=None
        )
    error = caught.value
    assert (error.code, error.field, error.conflict) == ("slug_mismatch", "confirm_slug", False)
    assert "lale-evleri" in error.message


def test_silinen_sitenin_eki_ve_ad_anahtari_serbest_kalir() -> None:
    assert deleted_slug("lale-evleri", "1a2b3c4d") == "lale-evleri-silindi-1a2b3c4d"
    long = deleted_slug("a" * 60, "1a2b3c4d")
    assert len(long) == 60
    assert long.endswith("-silindi-1a2b3c4d")
    assert deleted_slug("ab-" + "c" * 57, "x").count("--") == 0
    assert deleted_name_key("lale evleri", "1a2b") == "lale evleri (silindi 1a2b)"


def test_gerekce() -> None:
    assert clean_reason("  test   sitesi ") == "test sitesi"
    with pytest.raises(SiteLifecycleError) as caught:
        clean_reason("ab")
    assert (caught.value.field, caught.value.conflict) == ("reason", False)


def test_pasife_alma_her_acik_surec_engelleyici() -> None:
    clean = deactivation_checks({})
    assert [c.key for c in clean] == [key for key, _ in DEACTIVATION_CHECKS]
    assert all(c.blocking and c.count == 0 for c in clean)
    check_deactivatable(clean, already_inactive=False)

    checks = deactivation_checks({"open_receivables": 3, "open_requests": 1})
    with pytest.raises(SiteLifecycleError) as caught:
        check_deactivatable(checks, already_inactive=False)
    assert caught.value.code == "deactivation_blocked"
    assert "Açık borcu olan cari hesap: 3" in caught.value.message
    assert "Açık talep: 1" in caught.value.message
    with pytest.raises(SiteLifecycleError) as again:
        check_deactivatable(clean, already_inactive=True)
    assert again.value.code == "already_inactive"
    with pytest.raises(SiteLifecycleError) as active:
        check_activatable(inactive=False)
    assert active.value.code == "not_inactive"


def test_acilista_modul_secimi_plan_disi_acilamaz() -> None:
    plan = ["finance", "announcements", "requests"]
    chosen = check_opening_modules([ModuleKey.REQUESTS], plan)
    assert chosen == {ModuleKey.REQUESTS, ModuleKey.FINANCE}  # çekirdek her zaman açık
    with pytest.raises(SiteLifecycleError) as caught:
        check_opening_modules([ModuleKey.VISITORS, ModuleKey.STAFF], plan)
    error = caught.value
    assert (error.code, error.field, error.conflict) == ("module_not_in_plan", "modules", False)
    assert "staff, visitors" in error.message


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    ok: bool
    link: str | None
    required: bool


def test_kurulum_ilerlemesi_ve_siradaki_adim() -> None:
    items = [
        Item("structure", "Yapı", True, "daireler", True),
        Item("land_share", "Arsa payı", False, "daireler", False),
        Item("bank", "IBAN", False, "kasa", True),
        Item("kvkk", "KVKK", False, "kayit", True),
    ]
    progress = setup_progress(items)
    assert (progress.ready, progress.completed, progress.total) == (False, 1, 4)
    assert (progress.required_completed, progress.required_total) == (1, 3)
    assert progress.next_step is not None
    assert (progress.next_step.key, progress.next_step.link) == ("bank", "kasa")

    optional_left = setup_progress([items[0], items[1]])
    assert optional_left.ready is True
    assert optional_left.next_step is not None
    assert optional_left.next_step.key == "land_share"
    assert setup_progress([items[0]]).next_step is None


def test_kurulumda_arsa_payi_gecmis_tarih_siniri() -> None:
    assert setup_effective_floor([]) is None  # kapanmış dönem yok: geçmiş tarih serbest
    assert setup_effective_floor([(2026, 3), (2026, 5)]) == date(2026, 6, 1)
    assert setup_effective_floor([(2025, 12)]) == date(2026, 1, 1)
