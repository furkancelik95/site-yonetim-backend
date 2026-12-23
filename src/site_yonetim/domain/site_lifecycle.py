"""Site yaşam döngüsü — saf kurallar (backend #95: A-ST-01, A-ST-04, C-17/C-22, C-23).

- **Silme** yalnız hiç canlıya alınmamış (kurulumdaki) sitede, platform yöneticisi adres ekini
  (slug) yeniden yazarak onaylar. Finansal kayıt silinmez (docs/04 §8): silme **yumuşaktır**
  (site gizlenir, satırlar yerinde kalır).
- **Pasife alma** koşulları ürün kararı bekliyor (test notları kararlar #4). Kural uydurulmaz;
  muhafazakâr varsayılan: ön kontroldeki her açık süreç **engelleyicidir**, veri silinmez, site
  yeniden aktife alınabilir.
- **Kurulum özeti** (`GET /sites/{slug}`): yalnız ilerleme sayıları ve sıradaki adımın etiketi
  — kontrol listesinin ayrıntı metni (bölüm adları vb.) modül izni olmayana gösterilmez.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Protocol

from site_yonetim.domain.modules import CORE_MODULES, ModuleKey, plan_allows

REASON_MIN, REASON_MAX = 3, 500
DELETED_SLUG_MARK = "silindi"


class SiteLifecycleError(Exception):
    """Kural ihlali. `conflict`: 409 (durum), değilse 422 (`field` alanına bağlı)."""

    def __init__(
        self, code: str, message: str, *, field: str | None = None, conflict: bool = True
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.conflict = conflict


def clean_reason(reason: str) -> str:
    text = " ".join(reason.split())
    if not REASON_MIN <= len(text) <= REASON_MAX:
        raise SiteLifecycleError(
            "invalid_reason",
            f"Gerekçe {REASON_MIN}–{REASON_MAX} karakter olmalı.",
            field="reason",
            conflict=False,
        )
    return text


# --- Silme -------------------------------------------------------------------------------


def can_delete(*, lifecycle_status: str, went_live_at: object | None) -> bool:
    """Yalnız kurulumdaki ve hiç canlıya alınmamış site silinebilir."""
    return lifecycle_status == "setup" and went_live_at is None


def check_deletable(
    *, slug: str, confirm_slug: str, lifecycle_status: str, went_live_at: object | None
) -> None:
    if not can_delete(lifecycle_status=lifecycle_status, went_live_at=went_live_at):
        raise SiteLifecycleError(
            "site_live",
            "Canlıya alınmış site silinemez; finansal kayıtlar yasal süre boyunca saklanır. "
            "Siteyi kapatmak için pasife alın.",
        )
    if confirm_slug.strip().lower() != slug:
        raise SiteLifecycleError(
            "slug_mismatch",
            f"Onay için sitenin adres ekini aynen yazın: {slug}",
            field="confirm_slug",
            conflict=False,
        )


def deleted_slug(slug: str, suffix: str) -> str:
    """Silinen sitenin adres eki: asıl ek yeniden kullanılabilsin diye değişir (60 karakter,
    `docs/04` §11 biçimi). `deleted_slug("lale-evleri", "1a2b3c4d")` →
    `lale-evleri-silindi-1a2b3c4d`."""
    tail = f"-{DELETED_SLUG_MARK}-{suffix}"
    return slug[: 60 - len(tail)].rstrip("-") + tail


def deleted_name_key(name_key: str, suffix: str) -> str:
    """Silinen sitenin ad anahtarı: aynı adla yeni site açılabilsin (görünen ad değişmez)."""
    return f"{name_key} ({DELETED_SLUG_MARK} {suffix})"


# --- Açılışta modül seçimi (C-16) --------------------------------------------------------


def check_opening_modules(
    selected: Iterable[ModuleKey], plan_modules: Iterable[str] | None
) -> frozenset[ModuleKey]:
    """Açılışta seçilen modüller: planda olmayan açılamaz (422 `module_not_in_plan`);
    çekirdek (`finance`) seçilmese de açıktır. Döner: açık olacak modüller."""
    chosen = frozenset(selected)
    allowed = plan_allows(plan_modules)
    outside = sorted(k.value for k in chosen - allowed)
    if outside:
        raise SiteLifecycleError(
            "module_not_in_plan",
            f"Seçilen plan şu modülleri içermiyor: {', '.join(outside)}. Planı değiştirin ya da "
            "bu modülleri seçmeyin.",
            field="modules",
            conflict=False,
        )
    return chosen | CORE_MODULES


# --- Pasife alma ön kontrolü -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DeactivationCheck:
    key: str
    label: str
    count: int
    blocking: bool = True  # karar #4 bekleniyor: hepsi engelleyici (muhafazakâr varsayılan)

    @property
    def blocks(self) -> bool:
        return self.blocking and self.count > 0


# Ön kontrol maddeleri ve etiketleri (sıra ekrandaki sıradır). Yalnız sayı döner: platform
# yöneticisi borç/sakin verisini görmez (docs/05 §5).
DEACTIVATION_CHECKS: tuple[tuple[str, str], ...] = (
    ("open_receivables", "Açık borcu olan cari hesap"),
    ("open_credits", "Alacaklı (avanslı) cari hesap — iade ya da mahsup bekliyor"),
    ("cash_balances", "Bakiyesi sıfır olmayan kasa/banka hesabı"),
    ("unpaid_expenses", "Ödenmemiş gider"),
    ("draft_charge_runs", "Kesinleşmemiş tahakkuk taslağı"),
    ("pending_approvals", "Bekleyen onay talebi"),
    ("open_requests", "Açık talep"),
    ("pending_registrations", "Bekleyen sakin kayıt başvurusu"),
)


def deactivation_checks(counts: dict[str, int]) -> list[DeactivationCheck]:
    return [DeactivationCheck(key, label, counts.get(key, 0)) for key, label in DEACTIVATION_CHECKS]


def check_deactivatable(checks: Sequence[DeactivationCheck], *, already_inactive: bool) -> None:
    if already_inactive:
        raise SiteLifecycleError("already_inactive", "Site zaten pasif.")
    blockers = [c for c in checks if c.blocks]
    if blockers:
        listed = "; ".join(f"{c.label}: {c.count}" for c in blockers)
        raise SiteLifecycleError(
            "deactivation_blocked",
            f"Açık süreçler kapanmadan site pasife alınamaz — {listed}. Site yönetimiyle bu "
            "kayıtları kapatın, sonra yeniden deneyin.",
        )


def check_activatable(*, inactive: bool) -> None:
    if not inactive:
        raise SiteLifecycleError("not_inactive", "Site zaten aktif.")


# --- Kurulum özeti (C-17 / C-22) ---------------------------------------------------------


class ChecklistLike(Protocol):
    @property
    def key(self) -> str: ...
    @property
    def label(self) -> str: ...
    @property
    def ok(self) -> bool: ...
    @property
    def link(self) -> str | None: ...
    @property
    def required(self) -> bool: ...


@dataclass(frozen=True, slots=True)
class SetupStep:
    key: str
    label: str
    link: str | None


@dataclass(frozen=True, slots=True)
class SetupProgress:
    ready: bool
    completed: int
    total: int
    required_completed: int
    required_total: int
    next_step: SetupStep | None


def setup_progress(items: Sequence[ChecklistLike]) -> SetupProgress:
    """Sıradaki adım: listede ilk eksik **zorunlu** madde; zorunlular tamamsa ilk eksik
    isteğe bağlı madde; hepsi tamamsa yok."""
    required = [i for i in items if i.required]
    pending = [i for i in required if not i.ok] or [i for i in items if not i.ok]
    step = pending[0] if pending else None
    return SetupProgress(
        ready=all(i.ok for i in required),
        completed=sum(1 for i in items if i.ok),
        total=len(items),
        required_completed=sum(1 for i in required if i.ok),
        required_total=len(required),
        next_step=SetupStep(step.key, step.label, step.link) if step else None,
    )
