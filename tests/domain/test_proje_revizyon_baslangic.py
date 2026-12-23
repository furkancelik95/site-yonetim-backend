"""İşletme projesi başlangıç ayı, red, revizyon ve vade ileri alma — saf kurallar.

Kaynak: test notları (#98) — C-10 başlangıç ayı, C-11 geçmişte kalan vade, B-IP-03 revizyon,
B-IP-04 red gerekçesi. Kurallar docs/04 §3, §7.2 ve docs/12'de.
"""

from datetime import date
from decimal import Decimal

import pytest

from site_yonetim.domain.charging.budget import check_reject, check_revise, check_start_month
from site_yonetim.domain.charging.periods import (
    YearMonth,
    charge_months,
    default_due_date,
    due_shift_note,
    is_item_due,
    period_amount,
)
from site_yonetim.domain.finance import BudgetStatus, FinanceRuleError, Frequency

# --- C-10: başlangıç ayı -------------------------------------------------------------


def test_baslangic_ayi_yoksa_takvim_eskisiyle_ayni() -> None:
    assert charge_months(Frequency.MONTHLY) == tuple(range(1, 13))
    assert charge_months(Frequency.QUARTERLY) == (1, 4, 7, 10)
    assert charge_months(Frequency.YEARLY) == (1,)
    for month in range(1, 13):
        assert period_amount(Decimal(1000), Frequency.MONTHLY, month) == period_amount(
            Decimal(1000), Frequency.MONTHLY, month, 1
        )
    assert period_amount(Decimal(1000), Frequency.QUARTERLY, 5) == Decimal("250.00")


def test_temmuz_baslangicinda_yillik_tutar_kalan_alti_aya_bolunur() -> None:
    """Lale Evleri örneği: Personel 60.000 TL, Temmuz başlangıç → ayda 10.000 (12'ye değil 6'ya)."""
    parts = [period_amount(Decimal(60000), Frequency.MONTHLY, m, 7) for m in range(7, 13)]
    assert parts == [Decimal("10000.00")] * 6
    assert charge_months(Frequency.MONTHLY, 7) == (7, 8, 9, 10, 11, 12)


@pytest.mark.parametrize(
    ("annual", "start"),
    [("1000.00", 7), ("100.00", 6), ("0.05", 10), ("999.99", 4), ("1234.56", 2)],
)
def test_kurus_kaybi_yok_kalan_aylarda_toplam_korunur(annual: str, start: int) -> None:
    amount = Decimal(annual)
    for frequency in (Frequency.MONTHLY, Frequency.QUARTERLY):
        months = charge_months(frequency, start)
        total = sum((period_amount(amount, frequency, m, start) for m in months), Decimal(0))
        assert total == amount, (frequency, start)


def test_kurus_farki_ilk_aylara() -> None:
    # 1.000 TL / 6 ay (Temmuz–Aralık) → 166,67 × 4 + 166,66 × 2
    parts = [period_amount(Decimal(1000), Frequency.MONTHLY, m, 7) for m in range(7, 13)]
    assert parts == [Decimal("166.67")] * 4 + [Decimal("166.66")] * 2


def test_uc_aylik_ve_yillik_takvim_baslangica_kayar() -> None:
    assert charge_months(Frequency.QUARTERLY, 5) == (5, 7, 10)
    assert charge_months(Frequency.QUARTERLY, 7) == (7, 10)
    assert charge_months(Frequency.YEARLY, 7) == (7,)
    # 3 kesim → 900 / 3; Haziran (ara ay) Mayıs dilimindedir
    assert period_amount(Decimal(900), Frequency.QUARTERLY, 5, 5) == Decimal("300.00")
    assert period_amount(Decimal(900), Frequency.QUARTERLY, 10, 5) == Decimal("300.00")


def test_baslangictan_once_hicbir_kalem_kesilmez() -> None:
    def due(frequency: Frequency, period: YearMonth) -> bool:
        return is_item_due(frequency, period, fiscal_year=2026, charged_before=False, start_month=7)

    assert not due(Frequency.MONTHLY, YearMonth(2026, 6))
    assert due(Frequency.MONTHLY, YearMonth(2026, 7))
    assert not due(Frequency.ONE_TIME, YearMonth(2026, 3))
    assert due(Frequency.ONE_TIME, YearMonth(2026, 9))
    assert not due(Frequency.YEARLY, YearMonth(2026, 1))
    assert due(Frequency.YEARLY, YearMonth(2026, 7))
    assert due(Frequency.QUARTERLY, YearMonth(2026, 7))
    assert not due(Frequency.QUARTERLY, YearMonth(2026, 8))
    # Başlangıç ayı yalnız mali yılda geçerli: sonraki yılın Ocak'ı normal takvim.
    assert due(Frequency.MONTHLY, YearMonth(2027, 1))
    assert due(Frequency.QUARTERLY, YearMonth(2027, 1))


def test_baslangic_ayi_dogrulamasi() -> None:
    assert check_start_month(7) == 7
    for bad in (0, 13):
        with pytest.raises(FinanceRuleError) as caught:
            check_start_month(bad)
        assert caught.value.field == "start_month"


# --- C-11: geçmişte kalan varsayılan vade --------------------------------------------


def test_vade_bugunden_once_duserse_vade_gunu_kuralıyla_ileri_alinir() -> None:
    """Lale Evleri: 17.11.2026'da Kasım tahakkuku — varsayılan 10.11 geçmişte → 10.12.2026."""
    due, original = default_due_date(date(2026, 11, 1), 10, date(2026, 11, 17))
    assert (due, original) == (date(2026, 12, 10), date(2026, 11, 10))
    assert original is not None
    assert due_shift_note(original, due) == (
        "Varsayılan son ödeme tarihi 10.11.2026 bugünden önce kaldığı için vade günü kuralıyla "
        "10.12.2026 tarihine alındı."
    )


def test_vade_bugun_ya_da_ileride_ise_degismez() -> None:
    assert default_due_date(date(2026, 11, 1), 10, date(2026, 11, 10)) == (
        date(2026, 11, 10),
        None,
    )
    assert default_due_date(date(2026, 12, 1), 10, date(2026, 11, 17)) == (
        date(2026, 12, 10),
        None,
    )
    # vade günü 20, bugün 17 → aynı ayın 20'si
    assert default_due_date(date(2026, 10, 1), 20, date(2026, 11, 17)) == (
        date(2026, 11, 20),
        date(2026, 10, 20),
    )


# --- B-IP-04: red ---------------------------------------------------------------------


@pytest.mark.parametrize("status", [BudgetStatus.DRAFT, BudgetStatus.NOTIFIED])
def test_taslak_ve_teblig_edilmis_proje_reddedilir(status: BudgetStatus) -> None:
    assert check_reject(status, finalize_pending=False, note="  Sehven  açıldı ") == (
        "Sehven açıldı"
    )


@pytest.mark.parametrize(
    "status", [BudgetStatus.FINALIZED, BudgetStatus.SUPERSEDED, BudgetStatus.REJECTED]
)
def test_kesinlesmis_ve_kapanmis_proje_reddedilmez(status: BudgetStatus) -> None:
    with pytest.raises(FinanceRuleError) as caught:
        check_reject(status, finalize_pending=False, note="Gerekçe")
    assert (caught.value.code, caught.value.conflict) == ("budget_not_rejectable", True)


def test_red_gerekcesi_zorunlu_ve_onay_bekleyen_reddedilmez() -> None:
    with pytest.raises(FinanceRuleError) as caught:
        check_reject(BudgetStatus.NOTIFIED, finalize_pending=False, note="  x ")
    assert caught.value.field == "note"
    with pytest.raises(FinanceRuleError) as caught:
        check_reject(BudgetStatus.NOTIFIED, finalize_pending=True, note="Sakin itirazı")
    assert caught.value.code == "finalize_pending"


# --- B-IP-03: revizyon ----------------------------------------------------------------


@pytest.mark.parametrize("status", [BudgetStatus.FINALIZED, BudgetStatus.REJECTED])
def test_kesinlesmis_ya_da_reddedilmis_proje_revize_edilir(status: BudgetStatus) -> None:
    check_revise(status, successor_version=None)


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (BudgetStatus.DRAFT, "Taslak proje doğrudan düzenlenebilir"),
        (BudgetStatus.NOTIFIED, "yalnız kesinleştikten ya da reddedildikten sonra"),
        (BudgetStatus.SUPERSEDED, "daha yeni bir proje aldı"),
    ],
)
def test_revize_edilemeyen_durumlar(status: BudgetStatus, message: str) -> None:
    with pytest.raises(FinanceRuleError, match=message) as caught:
        check_revise(status, successor_version=None)
    assert caught.value.conflict


def test_bir_surumun_tek_revizyonu_olur() -> None:
    with pytest.raises(FinanceRuleError, match="sürüm 2") as caught:
        check_revise(BudgetStatus.FINALIZED, successor_version=2)
    assert caught.value.code == "budget_already_revised"
