"""İşletme projesi (bütçe) durum geçişleri — saf (docs/04 §3, KMK m.37).

draft ──tebliğ──> notified ──7 gün itiraz süresi──> finalized ──yenisi kesinleşince──> superseded
  └──────red──────────┴──> rejected (gerekçe zorunlu)

Revizyon (B-IP-03): kesinleşmiş ya da reddedilmiş proje revize edilince **yeni sürüm** açılır
(`previous_plan_id`), kalemler taşınır, süreç taslaktan baştan başlar; eskisi yerinde kalır.
"""

from datetime import date, timedelta

from site_yonetim.domain.finance import BudgetStatus, FinanceRuleError
from site_yonetim.domain.text import format_date_tr

OBJECTION_DAYS = 7


def ensure_editable(status: BudgetStatus) -> None:
    """Kalemler yalnız taslakta değişir; tebliğ edilen proje sakinlere gönderilmiş belgedir."""
    if status is not BudgetStatus.DRAFT:
        raise FinanceRuleError(
            "budget_not_editable",
            "Yalnız taslak işletme projesinin kalemleri değiştirilebilir. Kesinleşmiş proje "
            "değiştirilemez; değişiklik gerekiyorsa yeni proje hazırlayın.",
            conflict=True,
        )


def objection_deadline(notified_on: date) -> date:
    return notified_on + timedelta(days=OBJECTION_DAYS)


def check_notify(status: BudgetStatus, item_count: int, notified_on: date, today: date) -> date:
    """Tebliğ: taslaktan, en az bir kalemle, ileri tarih olmadan. İtiraz son günü döner."""
    if status is not BudgetStatus.DRAFT:
        raise FinanceRuleError(
            "budget_not_draft", "Yalnız taslak işletme projesi tebliğ edilebilir.", conflict=True
        )
    if item_count == 0:
        raise FinanceRuleError(
            "budget_empty",
            "Kalemi olmayan işletme projesi tebliğ edilemez. Önce kalem ekleyin.",
            conflict=True,
        )
    if notified_on > today:
        raise FinanceRuleError(
            "notified_in_future", "Tebliğ tarihi ileri bir tarih olamaz.", field="notified_on"
        )
    return objection_deadline(notified_on)


def check_finalize(status: BudgetStatus, deadline: date | None, today: date) -> None:
    """Kesinleşme: tebliğden sonra, 7 günlük itiraz süresi **dolduktan** sonra (son gün hariç)."""
    if status is not BudgetStatus.NOTIFIED or deadline is None:
        raise FinanceRuleError(
            "budget_not_notified",
            "İşletme projesi kesinleşmeden önce kat maliklerine tebliğ edilmeli.",
            conflict=True,
        )
    if today <= deadline:
        raise FinanceRuleError(
            "objection_period_open",
            f"İtiraz süresi {format_date_tr(deadline)} günü doluyor; proje ertesi gün "
            "kesinleştirilebilir.",
            conflict=True,
        )


# --- Red ve revizyon (B-IP-03, B-IP-04; test notları 08.12.2026) -----------------------

REJECT_NOTE_MIN, REJECT_NOTE_MAX = 3, 500
REJECTABLE = frozenset({BudgetStatus.DRAFT, BudgetStatus.NOTIFIED})
REVISABLE = frozenset({BudgetStatus.FINALIZED, BudgetStatus.REJECTED})


def check_start_month(start_month: int) -> int:
    """C-10: yıl ortasında başlayan sitede projenin ilk ayı (1–12)."""
    if not 1 <= start_month <= 12:
        raise FinanceRuleError(
            "invalid_start_month", "Başlangıç ayı 1 ile 12 arasında olmalı.", field="start_month"
        )
    return start_month


def check_reject(status: BudgetStatus, *, finalize_pending: bool, note: str) -> str:
    """Red: taslak ya da tebliğ edilmiş (itiraz süresindeki) proje; gerekçe açıklaması zorunlu.

    Kesinleşmiş proje İİK m.68 belgesidir, reddedilmez — revize edilir. Kesinleştirmesi onay
    bekleyen proje önce onay talebi sonuçlanmadan reddedilmez (onay sonrası kesinleşmesin).
    Temizlenmiş açıklamayı döner."""
    if status not in REJECTABLE:
        message = (
            "Kesinleşmiş işletme projesi reddedilemez; değişiklik gerekiyorsa revize edin."
            if status is BudgetStatus.FINALIZED
            else "Yalnız taslak ya da tebliğ edilmiş işletme projesi reddedilebilir."
        )
        raise FinanceRuleError("budget_not_rejectable", message, conflict=True)
    if finalize_pending:
        raise FinanceRuleError(
            "finalize_pending",
            "Bu projenin kesinleştirmesi onay bekliyor; önce onay talebini sonuçlandırın.",
            conflict=True,
        )
    text = " ".join(note.split())
    if not REJECT_NOTE_MIN <= len(text) <= REJECT_NOTE_MAX:
        raise FinanceRuleError(
            "invalid_note",
            f"Red gerekçesini {REJECT_NOTE_MIN}–{REJECT_NOTE_MAX} karakterle açıklayın.",
            field="note",
        )
    return text


def check_revise(status: BudgetStatus, *, successor_version: int | None) -> None:
    """Revizyon: üzerine yazılmaz, yeni sürüm açılır. Yalnız kesinleşmiş ya da reddedilmiş proje
    revize edilir; tebliğ edilmiş proje itiraz süresinde beklenir (kesinleşir ya da reddedilir).
    Bir sürümün tek revizyonu olur — zincir doğrusal kalır."""
    if successor_version is not None:
        raise FinanceRuleError(
            "budget_already_revised",
            f"Bu projenin revizyonu zaten açılmış (sürüm {successor_version}); o sürümle devam "
            "edin.",
            conflict=True,
        )
    if status in REVISABLE:
        return
    message = {
        BudgetStatus.DRAFT: "Taslak proje doğrudan düzenlenebilir; revizyon gerekmez.",
        BudgetStatus.NOTIFIED: "Tebliğ edilmiş proje yalnız kesinleştikten ya da reddedildikten "
        "sonra revize edilebilir.",
        BudgetStatus.SUPERSEDED: "Bu projenin yerini daha yeni bir proje aldı; geçerli projeyi "
        "revize edin.",
    }.get(status, "Bu proje revize edilemez.")
    raise FinanceRuleError("budget_not_revisable", message, conflict=True)
