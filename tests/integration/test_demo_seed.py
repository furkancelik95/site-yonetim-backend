"""Demo verisi ve site kurulumu — docs/10 (gerçek PostgreSQL, RLS'e tabi rol)."""

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import httpx2
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from site_yonetim import cli
from site_yonetim.api.deps import get_today
from site_yonetim.api.v1.expenses import get_file_store
from site_yonetim.core.config import Settings, get_settings
from site_yonetim.db.tenancy import all_sites_scope, site_scope
from site_yonetim.main import create_app
from site_yonetim.models import (
    AccountBalance,
    AdHocCharge,
    Announcement,
    Block,
    BudgetPlan,
    CashAccount,
    CashBalance,
    CashMovement,
    Charge,
    ChargeRun,
    Expense,
    LedgerAccount,
    LedgerEntry,
    Organization,
    Outage,
    Package,
    Payment,
    PaymentAllocation,
    PaymentPlan,
    Period,
    Permit,
    Person,
    Plan,
    PurchaseRequest,
    Request,
    RequestEvent,
    ServiceQuote,
    ServiceTariff,
    Site,
    SiteModule,
    StockItem,
    Unit,
    UnitType,
    User,
    Vendor,
    VendorInvoice,
)
from site_yonetim.seed.demo import DemoSeedRefusedError, seed_demo
from site_yonetim.seed.demo_data import DEMO_PASSWORD, SITES, occupancy_for
from site_yonetim.services.files import FileStore
from site_yonetim.services.provisioning import ProvisioningError, provision_site
from tests.conftest import SettingsFactory
from tests.integration.conftest import DatabaseUrls, login_headers

Factory = async_sessionmaker[AsyncSession]


# Demo verisi bu günle kurulur; API'nin "bugün"ü de aynı gün olmalı — yoksa süreli kayıtlar
# (duyurunun geçerlilik sonu, beklenen ziyaretçi…) testin çalıştığı güne göre değişir.
SEED_DAY = date(2026, 9, 30)


@pytest.fixture
def seed_day(api_app: FastAPI) -> date:
    api_app.dependency_overrides[get_today] = lambda: SEED_DAY
    return SEED_DAY


@pytest.fixture
def dev_settings(make_settings: SettingsFactory, tmp_path: Path) -> Settings:
    return make_settings(
        environment="development", seed_demo_data=True, file_storage_root=tmp_path / "files"
    )


async def _count(factory: Factory, model: type[object]) -> int:
    async with factory() as session:
        return (await session.scalar(select(func.count()).select_from(model))) or 0


async def test_demo_verisi_yuklenir(
    dev_settings: Settings, session_factory: Factory, admin_engine: object
) -> None:
    assert await seed_demo(dev_settings, session_factory) is True

    async with session_factory() as session:
        sites = {s.slug: s for s in await session.scalars(select(Site))}
        org = await session.scalar(select(Organization))
    assert set(sites) == {"aksu-konaklari", "yildiz-sitesi", "mimoza-apartmani"}
    assert org is not None
    assert org.tax_number == "1234567890"
    assert all(site.organization_id == org.id for site in sites.values())
    assert await _count(session_factory, Plan) == 4
    assert await _count(session_factory, User) == 8  # 7 personel + sakin

    with all_sites_scope():
        assert await _count(session_factory, Unit) == 84
        tenants = sum(1 for spec in SITES for o in occupancy_for(spec) if o.tenant)
        assert await _count(session_factory, Person) == 84 + tenants
        # her malik: -M ve (kiracı eklenmeden önce) -O; her kiracı: -K. Kiracı gelince malikin
        # -O'su kapanır (docs/03 §5): her bölümde tek açık oturan hesabı.
        assert await _count(session_factory, LedgerAccount) == 84 * 2 + tenants
        assert tenants > 0
        async with session_factory() as session:
            closed = list(
                await session.scalars(select(LedgerAccount).where(LedgerAccount.is_closed))
            )
            open_occupants = dict(
                (
                    await session.execute(
                        select(LedgerAccount.unit_id, func.count())
                        .where(LedgerAccount.kind == "occupant", ~LedgerAccount.is_closed)
                        .group_by(LedgerAccount.unit_id)
                    )
                ).all()
            )
        assert len(closed) == tenants
        assert all(a.kind == "occupant" and a.reference_code.endswith("-O") for a in closed)
        assert len(open_occupants) == 84
        assert set(open_occupants.values()) == {1}
        assert await _count(session_factory, Block) == 6
        assert await _count(session_factory, UnitType) == 9  # site başına 3

    with site_scope(sites["aksu-konaklari"].id):
        async with session_factory() as session:
            enabled = set(
                await session.scalars(select(SiteModule.module_key).where(SiteModule.enabled))
            )
    assert enabled == {
        "finance", "announcements", "requests", "documents",
        "reservations", "visitors", "packages", "valet",
        "general-assembly", "surveys", "staff",
    }  # fmt: skip
    # Satın alma (servis istekleri 62–67): açık, teklifli, siparişli talepler; eşleşen ve fark
    # çıkan birer fatura; kabulde stoğa giren ampuller.
    with site_scope(sites["aksu-konaklari"].id):
        async with session_factory() as session:
            statuses = sorted(await session.scalars(select(PurchaseRequest.status)))
            invoices = sorted(await session.scalars(select(VendorInvoice.status)))
            vendors = await session.scalar(select(func.count()).select_from(Vendor))
            stock = await session.scalar(select(StockItem.quantity))
    assert statuses == ["ordered", "ordered", "quoting", "quoting"]
    assert invoices == ["diff_pending", "matched"]
    assert vendors == 4
    assert stock == Decimal("40.000")


async def test_demo_talepleri_zaman_sirasinda(
    dev_settings: Settings, session_factory: Factory, admin_engine: object
) -> None:
    """Açılış < atama < durum değişiklikleri; çözüm açılıştan önce olamaz (SLA raporu)."""
    await seed_demo(dev_settings, session_factory)
    with all_sites_scope():
        async with session_factory() as session:
            requests = list(await session.scalars(select(Request)))
            events = list(await session.scalars(select(RequestEvent).order_by(RequestEvent.id)))
    assert requests
    by_request: dict[object, list[RequestEvent]] = {}
    for event in events:
        by_request.setdefault(event.request_id, []).append(event)
    for request in requests:
        if request.resolved_at is not None:
            assert request.resolved_at > request.created_at, request.title
        history = by_request[request.id]
        assert history[0].created_at == request.created_at
        times = [e.created_at for e in history]
        assert times == sorted(times), request.title


async def test_ikinci_calistirma_hicbir_sey_yapmaz(
    dev_settings: Settings, session_factory: Factory, admin_engine: object
) -> None:
    await seed_demo(dev_settings, session_factory)

    assert await seed_demo(dev_settings, session_factory) is False
    assert await _count(session_factory, User) == 8  # 7 personel + sakin


@pytest.mark.parametrize("environment", ["production", "test"])
async def test_gelistirme_disinda_hicbir_sey_yazilmaz(
    make_settings: SettingsFactory, session_factory: Factory, admin_engine: object, environment: str
) -> None:
    settings = make_settings(environment=environment, seed_demo_data=True, jwt_secret="x" * 40)

    with pytest.raises(DemoSeedRefusedError):
        await seed_demo(settings, session_factory)
    assert await _count(session_factory, User) == 0


async def test_demo_hesaplariyla_giris_ve_roller(
    dev_settings: Settings, session_factory: Factory, api: httpx2.AsyncClient
) -> None:
    await seed_demo(dev_settings, session_factory)

    async def sites_of(email: str) -> dict[str, str]:
        me = await api.get("/api/v1/me", headers=await login_headers(api, email, DEMO_PASSWORD))
        return {s["slug"]: s["role"] for s in me.json()["sites"]}

    assert await sites_of("yonetici@demo.local") == dict.fromkeys(
        ["aksu-konaklari", "yildiz-sitesi", "mimoza-apartmani"], "Yönetici"
    )
    assert set((await sites_of("muhasebe@demo.local")).values()) == {"Muhasebe"}
    assert await sites_of("mimoza@demo.local") == {"mimoza-apartmani": "Yönetici"}
    assert await sites_of("guvenlik@demo.local") == {"aksu-konaklari": "Güvenlik"}
    assert await sites_of("denetci@demo.local") == {"aksu-konaklari": "Denetçi"}
    assert await sites_of("teknik@demo.local") == {"aksu-konaklari": "Teknik Personel"}
    assert await sites_of("platform@demo.local") == {}


async def test_demo_teknik_personelin_kapsaminda_acik_talep_var(
    dev_settings: Settings, session_factory: Factory, api: httpx2.AsyncClient
) -> None:
    """Teknik şablon yalnız kendine atananları görür (`requests.assigned`); demo sıfırlamadan
    sonra teknik hesabın talep listesi boş kalmamalı."""
    await seed_demo(dev_settings, session_factory)
    headers = await login_headers(api, "teknik@demo.local", DEMO_PASSWORD)
    me = (await api.get("/api/v1/me", headers=headers)).json()
    listed = await api.get("/api/v1/sites/aksu-konaklari/requests", headers=headers)
    assert listed.status_code == 200, listed.text
    mine = listed.json()["items"]
    active = {"open", "assigned", "in_progress", "waiting"}
    assert any(r["status"] in active and r["assignee_id"] == me["user_id"] for r in mine)


async def test_uygulama_acilisinda_gelistirmede_yuklenir(
    dev_settings: Settings, database_urls: DatabaseUrls, admin_engine: object
) -> None:
    app = create_app(dev_settings.model_copy(update={"database_url": SecretStr(database_urls.app)}))
    async with app.router.lifespan_context(app):
        factory = app.state.session_factory
        assert await _count(factory, Organization) == 1


def test_komut_satiri_gelistirme_disinda_reddeder(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "test")
    get_settings.cache_clear()
    try:
        assert cli.main(["seed-demo"]) == 2
    finally:
        get_settings.cache_clear()
    assert "development" in capsys.readouterr().err


def test_komut_satiri_yukler_sonra_atlar(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    database_urls: DatabaseUrls,
    admin_engine: object,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("FILE_STORAGE_ROOT", str(tmp_path))
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("SEED_DEMO_DATA", "true")
    monkeypatch.setenv("DATABASE_URL", database_urls.app)
    monkeypatch.setenv("LOG_LEVEL", "WARNING")
    get_settings.cache_clear()
    try:
        assert cli.main(["seed-demo"]) == 0
        assert cli.main(["seed-demo"]) == 0
    finally:
        get_settings.cache_clear()
    out = capsys.readouterr().out
    assert "Demo verisi yüklendi." in out
    assert "zaten var" in out


# --- Site kurulumu (docs/10 §3) -------------------------------------------------


async def test_site_kurulumu_slug_uretir_ve_varsayilanlari_kurar(
    session_factory: Factory, admin_engine: object
) -> None:
    async with session_factory() as session, session.begin():
        site = await provision_site(session, name="  Çamlıca   Konutları ")

    assert (site.name, site.slug) == ("Çamlıca Konutları", "camlica-konutlari")
    with site_scope(site.id):
        async with session_factory() as session:
            types = [
                (t.name, str(t.weight))
                for t in await session.scalars(select(UnitType).order_by(UnitType.sort_order))
            ]
            modules = await session.scalar(select(func.count()).select_from(SiteModule))
    assert types == [("1+1", "1.0000"), ("2+1", "1.3500"), ("3+1", "1.7000")]
    assert modules == 12


@pytest.mark.parametrize(
    ("name", "slug", "code"),
    [("AB", None, "invalid_site_name"), ("Çok Güzel Site", "-!", "invalid_slug")],
)
async def test_site_kurulumu_gecersiz_girdi(
    session_factory: Factory, admin_engine: object, name: str, slug: str | None, code: str
) -> None:
    async with session_factory() as session:
        with pytest.raises(ProvisioningError) as exc:
            await provision_site(session, name=name, slug=slug)
    assert exc.value.code == code


async def test_site_kurulumu_ayni_ad_ya_da_slug_reddedilir(
    session_factory: Factory, admin_engine: object
) -> None:
    async with session_factory() as session, session.begin():
        await provision_site(session, name="Aksu Konakları")

    for name, slug in (("AKSU KONAKLARI", "baska-ek"), ("Başka Ad", "aksu-konaklari")):
        async with session_factory() as session:
            with pytest.raises(ProvisioningError) as exc:
                await provision_site(session, name=name, slug=slug)
        assert exc.value.code == "site_already_exists"


async def test_demo_finansi_motordan_gecer(
    dev_settings: Settings, session_factory: Factory, admin_engine: object
) -> None:
    """docs/10 §1.4: kesinleşmiş proje + son 6 ayın tahakkuku; tutarlar elle yazılmaz."""
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    async with session_factory() as session:
        sites = {s.slug: s.id for s in await session.scalars(select(Site))}
    for spec in SITES:
        with site_scope(sites[spec.slug]):
            async with session_factory() as session:
                plans = (await session.scalars(select(BudgetPlan))).all()
                runs = (
                    await session.execute(
                        select(Period.month, func.sum(Charge.amount))
                        .join(ChargeRun, ChargeRun.period_id == Period.id)
                        .join(Charge, Charge.charge_run_id == ChargeRun.id)
                        .group_by(Period.month)
                        .order_by(Period.month)
                    )
                ).all()
                ledger_total = await session.scalar(
                    select(func.sum(LedgerEntry.debit - LedgerEntry.credit))
                )
                summary_total = await session.scalar(select(func.sum(AccountBalance.balance)))
        assert [p.status for p in plans] == ["finalized"]
        assert [month for month, _ in runs] == [4, 5, 6, 7, 8, 9]
        # Asansörsüz sitede (Mimoza) yıllık bütçe kalan kalemlere oranlanır; aylık kalem her ay
        # ayrı yuvarlanır (K3) — kuruş farkı olabilir.
        assert all(abs(total - spec.monthly_budget) < Decimal("0.10") for _, total in runs), runs
        assert ledger_total == summary_total  # özet bakiye defterle tutar


async def test_demo_tahsilat_ve_sakin(
    dev_settings: Settings,
    session_factory: Factory,
    admin_engine: object,
    api: httpx2.AsyncClient,
    seed_day: date,
) -> None:
    """docs/10 §1.4, §2: tahsilatlar FIFO'dan geçer; sakin en borçlu oturan hesabın kişisidir."""
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    async with session_factory() as session:
        sites = {s.slug: s.id for s in await session.scalars(select(Site))}
    rates = {}
    for spec in SITES:
        with site_scope(sites[spec.slug]):
            async with session_factory() as session:
                charged = await session.scalar(select(func.sum(Charge.amount)))
                paid = await session.scalar(select(func.sum(Payment.amount)))
                allocated = await session.scalar(select(func.sum(PaymentAllocation.amount)))
                summary = await session.scalar(select(func.sum(AccountBalance.balance)))
                # Ücretli rezervasyonlar (SR 60) ve dönem dışı ücretler cariye ayrıca yazılır.
                reserved = await session.scalar(
                    select(
                        func.coalesce(func.sum(LedgerEntry.debit - LedgerEntry.credit), 0)
                    ).where(LedgerEntry.source == "reservation")
                )
                ad_hoc = await session.scalar(
                    select(
                        func.coalesce(func.sum(LedgerEntry.debit - LedgerEntry.credit), 0)
                    ).where(LedgerEntry.source == "ad_hoc_charge")
                )
        assert charged is not None
        assert paid is not None
        assert paid == allocated  # demo tahsilatı borç tutarında: avans yok
        assert summary == charged - paid + reserved + ad_hoc  # dönem dışı ücretler (P03a demo)
        with site_scope(sites[spec.slug]):
            async with session_factory() as session:
                locked = await session.scalar(
                    select(func.count()).select_from(Period).where(Period.status == "locked")
                )
                plans = await session.scalar(select(func.count()).select_from(PaymentPlan))
                extras = await session.scalar(select(func.count()).select_from(AdHocCharge))
        assert (locked, extras) == (1, 4)  # en eski demo ayı kilitli; dört dönem dışı ücret
        assert plans
        rates[spec.slug] = paid / charged
    assert rates["aksu-konaklari"] > rates["yildiz-sitesi"] > rates["mimoza-apartmani"]

    headers = await login_headers(api, "sakin@demo.local", DEMO_PASSWORD)
    me = (await api.get("/api/v1/me", headers=headers)).json()
    [aksu] = me["sites"]
    assert aksu["role"] == "Sakin"
    with site_scope(sites["aksu-konaklari"]):
        async with session_factory() as session:
            worst = await session.scalar(
                select(LedgerAccount)
                .join(AccountBalance, AccountBalance.account_id == LedgerAccount.id)
                .where(LedgerAccount.kind == "occupant")
                .order_by(AccountBalance.balance.desc(), LedgerAccount.reference_code)
                .limit(1)
            )
    assert worst is not None
    statement = await api.get(
        f"/api/v1/sites/aksu-konaklari/accounts/{worst.id}/statement", headers=headers
    )
    assert statement.status_code == 200
    assert Decimal(statement.json()["account"]["balance"]) > 0


async def test_demo_duyuru_ve_talep(
    dev_settings: Settings,
    session_factory: Factory,
    admin_engine: object,
    api: httpx2.AsyncClient,
    seed_day: date,
) -> None:
    """docs/10 §1.4: duyurular ve farklı durum/öncelikte talepler; sakin yalnız yürürlükteki
    duyuruları görür."""
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    async with session_factory() as session:
        sites = {s.slug: s.id for s in await session.scalars(select(Site))}
    for slug in sites.values():
        with site_scope(slug):
            async with session_factory() as session:
                statuses = set(await session.scalars(select(Request.status)))
                announcement_count = await session.scalar(
                    select(func.count()).select_from(Announcement)
                )
                extras = [
                    await session.scalar(select(func.count()).select_from(model))
                    for model in (Outage, Permit, ServiceQuote, ServiceTariff)
                ]
                pending = await session.scalar(
                    select(Request.auto_close_at).where(Request.status == "resolved")
                )
        assert statuses == {"open", "assigned", "in_progress", "waiting", "resolved", "closed"}
        assert extras == [1, 1, 1, 3]  # ana olay, tadilat başvurusu, teklif, tarife (SR 49–52)
        assert pending is not None
        assert pending.date() > SEED_DAY  # sakin onayı bekliyor
        # Aksu: + iki genel kurul çağrısı (geçmiş ve yaklaşan; servis istekleri 75–77)
        assert announcement_count == (7 if slug == sites["aksu-konaklari"] else 5)  # + okuma onaylı

    resident = await login_headers(api, "sakin@demo.local", DEMO_PASSWORD)
    listed = (await api.get("/api/v1/sites/aksu-konaklari/announcements", headers=resident)).json()
    assert [a["title"] for a in listed["items"]] == [
        "Olağan genel kurul toplantısı",  # sabit, 3 gün önce
        "Olağanüstü genel kurul toplantı çağrısı",  # malik: okuma onaylı çağrı (75), 5 gün önce
        "Asansör yenileme çalışması — okuma onayı",
        "Planlı su kesintisi",
        "Aidat ödeme hatırlatması",
    ]
    # Test raporu: iki genel kurul duyurusu aynı gün/saatte yayımlanmış görünmesin.
    ordinary, extraordinary = (
        datetime.fromisoformat(a["published_at"]).date() for a in listed["items"][:2]
    )
    assert (SEED_DAY - ordinary).days == 3
    assert (SEED_DAY - extraordinary).days == 5
    manager = await login_headers(api, "yonetici@demo.local", DEMO_PASSWORD)
    requests_page = (await api.get("/api/v1/sites/aksu-konaklari/requests", headers=manager)).json()
    # 6 demo talebi + bugün planı gelen hidrofor bakımının iş emri (HIZ-06)
    assert requests_page["total"] == 7
    base = "/api/v1/sites/aksu-konaklari"
    assets = (await api.get(f"{base}/technical-assets", headers=manager)).json()
    assert len(assets) == 6
    warnings = {a["next_inspection"]["warning"] for a in assets if a["next_inspection"]}
    assert {"7", "30"} <= warnings  # yaklaşan yasal muayeneler (K28, HIZ-07)
    assert (await api.get(f"{base}/assets", headers=manager)).json() == []  # mali demirbaş ayrı
    keys = (await api.get(f"{base}/keys", headers=manager)).json()
    loans = [k for k in keys if k["loan"]]
    assert len(loans) == 2  # biri dışarıda; gecikme gerçek saate göre (sabit demo gününde ikisi)
    assert any(k["overdue"] for k in loans)
    assert len((await api.get(f"{base}/maintenance-runs?status=open", headers=manager)).json()) == 1
    areas = (await api.get(f"{base}/reservable-areas", headers=manager)).json()
    assert {a["name"] for a in areas} >= {"Spor salonu", "Toplantı salonu", "Mangal alanı"}
    booked = (
        await api.get(f"{base}/reservations", params={"page_size": 200}, headers=manager)
    ).json()
    assert {r["status"] for r in booked["items"]} >= {
        "checked_in",
        "no_show",
        "approved",
        "pending",
    }
    waiting = (await api.get(f"{base}/waitlist", headers=manager)).json()
    assert waiting["total"] == 1
    mine = (await api.get(f"{base}/resident/reservations", headers=resident)).json()
    assert len(mine["reservations"]) == 2
    assert len(mine["waitlist"]) == 1


async def test_demo_kasa_ve_gider(
    dev_settings: Settings, session_factory: Factory, admin_engine: object
) -> None:
    """docs/10 §1.4: Banka + Kasa; tahsilat paranın girdiği hesaba, ödenen gider kasadan düşer."""
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    async with session_factory() as session:
        sites = {s.slug: s.id for s in await session.scalars(select(Site))}
    for spec in SITES:
        with site_scope(sites[spec.slug]):
            async with session_factory() as session:
                summary = dict(
                    (
                        await session.execute(
                            select(CashAccount.name, CashBalance.balance).join(
                                CashBalance, CashBalance.cash_account_id == CashAccount.id
                            )
                        )
                    ).all()
                )
                ledger = dict(
                    (
                        await session.execute(
                            select(
                                CashAccount.name,
                                func.sum(CashMovement.inflow - CashMovement.outflow),
                            )
                            .join(CashMovement, CashMovement.cash_account_id == CashAccount.id)
                            .group_by(CashAccount.name)
                        )
                    ).all()
                )
                cash_paid = await session.scalar(
                    select(func.sum(Payment.amount)).where(Payment.method == "cash")
                )
                unpaid = await session.scalar(
                    select(func.count()).select_from(Expense).where(Expense.paid_on.is_(None))
                )
                expense_count = await session.scalar(select(func.count()).select_from(Expense))
        assert set(summary) == {"Banka Hesabı", "Kasa"}
        assert summary == ledger  # özet bakiye = hareket defteri
        assert cash_paid is not None
        assert summary["Kasa"] == Decimal(2500) + cash_paid  # kasadan gider ödenmedi
        assert unpaid
        assert (expense_count or 0) >= 6 * 6


async def test_demo_pano_ozeti_defterle_tutar(
    dev_settings: Settings,
    session_factory: Factory,
    admin_engine: object,
    api: httpx2.AsyncClient,
    seed_day: date,
) -> None:
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    headers = await login_headers(api, "yonetici@demo.local", DEMO_PASSWORD)
    finance = (await api.get("/api/v1/sites/aksu-konaklari/dashboard", headers=headers)).json()[
        "finance"
    ]
    async with session_factory() as session:
        aksu = await session.scalar(select(Site.id).where(Site.slug == "aksu-konaklari"))
    assert aksu is not None
    with site_scope(aksu):
        async with session_factory() as session:
            charged = await session.scalar(select(func.sum(Charge.amount)))
            paid = await session.scalar(select(func.sum(Payment.amount)))
    assert Decimal(finance["total_charged"]) == charged
    assert Decimal(finance["total_collected"]) == paid
    assert finance["debtor_count"] > 0


async def test_demo_kapi_kayitlari(
    dev_settings: Settings,
    session_factory: Factory,
    admin_engine: object,
    api: httpx2.AsyncClient,
    seed_day: date,
) -> None:
    """docs/10 §1.4: güvenlik modülü açık sitelerde kargo ve ziyaretçi kayıtları."""
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    guard = await login_headers(api, "guvenlik@demo.local", DEMO_PASSWORD)
    packages = (await api.get("/api/v1/sites/aksu-konaklari/packages", headers=guard)).json()
    assert packages["total"] == 7  # 5 genel + sakinin bekleyen ve teslim edilmiş kargosu
    assert sum(1 for p in packages["items"] if p["status"] == "delivered") == 3
    # Sakin ekranları (backend #101): kargo geçmişi ve geçişlerim boş değil
    resident = await login_headers(api, "sakin@demo.local", DEMO_PASSWORD)
    base = "/api/v1/sites/aksu-konaklari/resident"
    history = (await api.get(f"{base}/packages/history", headers=resident)).json()
    assert {p["status"] for p in history["items"]} == {"delivered", "waiting"}
    passes = (await api.get(f"{base}/gate-logs", headers=resident)).json()
    assert passes["total"] >= 5
    visitors = (
        await api.get(
            "/api/v1/sites/aksu-konaklari/visitors", params={"date": "2026-09-30"}, headers=guard
        )
    ).json()
    assert visitors["total"] == 4
    async with session_factory() as session:
        mimoza = await session.scalar(select(Site.id).where(Site.slug == "mimoza-apartmani"))
    with site_scope(mimoza):  # type: ignore[arg-type]
        async with session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(Package)) == 0


async def test_demo_belgeler(
    dev_settings: Settings,
    session_factory: Factory,
    admin_engine: object,
    api: httpx2.AsyncClient,
    api_app: FastAPI,
    seed_day: date,
) -> None:
    """Servis isteği 78: ekran boş görünmesin — sürümlü plan, süresi yaklaşan/dolan belgeler,
    gizli belge ve sakinin bölümüne özel belge; dosyalar geçerli küçük PDF."""
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    api_app.dependency_overrides[get_file_store] = lambda: FileStore(dev_settings.file_storage_root)
    base = "/api/v1/sites/aksu-konaklari"
    manager = await login_headers(api, "yonetici@demo.local", DEMO_PASSWORD)
    listed = (await api.get(f"{base}/documents", headers=manager)).json()
    assert listed["total"] == 10
    by_title = {d["title"]: d for d in listed["items"]}
    assert by_title["Yönetim planı"]["version"] == 2
    assert {d["warning"] for d in listed["items"]} >= {"60", "30", "expired"}
    assert by_title["Hukuk görüşü — icra takibi"]["confidentiality"] == "secret"
    plan = by_title["Yönetim planı"]
    pdf = await api.get(f"{base}/documents/{plan['id']}/versions/1/download", headers=manager)
    assert pdf.content.startswith(b"%PDF-1.4")
    assert pdf.content.rstrip().endswith(b"%%EOF")

    resident = await login_headers(api, "sakin@demo.local", DEMO_PASSWORD)
    mine = (await api.get(f"{base}/resident/documents", headers=resident)).json()["items"]
    titles = {d["title"] for d in mine}
    assert {"Yönetim planı", "Site kuralları", "Tadilat izin belgesi"} <= titles
    assert not titles & {"Bina sigorta poliçesi", "Hukuk görüşü — icra takibi"}


async def test_demo_sozlesme_performansi(
    dev_settings: Settings,
    session_factory: Factory,
    admin_engine: object,
    api: httpx2.AsyncClient,
    seed_day: date,
) -> None:
    """Servis istekleri 68–70: temizlik ve güvenlik sözleşmesinin KPI'ları, geçen ayın karnesi,
    onay bekleyen ceza, onaylı endeks artışı ve karar bekleyen artış; platformda endeks tablosu."""
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    base = "/api/v1/sites/aksu-konaklari"
    manager = await login_headers(api, "yonetici@demo.local", DEMO_PASSWORD)
    contracts = {
        c["category"]: c for c in (await api.get(f"{base}/contracts", headers=manager)).json()
    }
    cleaning, security = contracts["cleaning"], contracts["security"]
    perf = (await api.get(f"{base}/contracts/{cleaning['id']}/performance", headers=manager)).json()
    assert [k["source"] for k in perf["kpis"]] == ["inspection", "tasks"]
    assert perf["escalation_preview"]["status"] == "due"
    assert perf["last_scorecards"][0]["penalty_status"] == "pending"
    card = (
        await api.get(f"{base}/contracts/{cleaning['id']}/scorecards/2026-08", headers=manager)
    ).json()
    assert (card["status"], card["penalty"]["amount"]) == ("finalized", "1000.00")
    accountant = await login_headers(api, "muhasebe@demo.local", DEMO_PASSWORD)
    approved = await api.post(
        f"{base}/contracts/{cleaning['id']}/scorecards/2026-08/penalty",
        json={"decision": "approve"},
        headers=accountant,
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["data"]["expected_invoice"] == "19000.00"
    detail = (await api.get(f"{base}/contracts/{security['id']}", headers=manager)).json()
    assert [h["source"] for h in detail["amount_history"]] == ["initial", "escalation"]
    assert detail["amount"] == detail["latest_amount"] != "85000.00"
    platform = await login_headers(api, "platform@demo.local", DEMO_PASSWORD)
    index = (await api.get("/api/v1/platform/index-values", headers=platform)).json()
    assert (index["total"], index["items"][0]["period"]) == (13, "2026-09")
    # Müşteri yönetimi (backend #102): Aksu sözleşmesi bitişe yakın, görüşme takvimde
    expiring = (await api.get("/api/v1/platform/contracts/expiring", headers=platform)).json()
    assert [(c["site_slug"], c["days_left"]) for c in expiring["items"]] == [("aksu-konaklari", 20)]
    calendar = (await api.get("/api/v1/platform/meetings/calendar", headers=platform)).json()
    assert [(c["next_meeting_on"], c["overdue"]) for c in calendar["items"]] == [
        ("2026-10-09", False)
    ]


async def test_demo_genel_kurul(
    api: httpx2.AsyncClient,
    dev_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    seed_day: date,
) -> None:
    """Servis istekleri 75–77: geçmiş genel kurul tutanaklı ve karar defterinde; yaklaşan genel
    kurulun çağrısı gönderilmiş."""
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    manager = await login_headers(api, "yonetici@demo.local", DEMO_PASSWORD)
    base = "/api/v1/sites/aksu-konaklari"
    meetings = (await api.get(f"{base}/meetings", headers=manager)).json()["items"]
    assert [(m["kind"], m["status"]) for m in meetings] == [
        ("general_extraordinary", "planned"),
        ("general_ordinary", "held"),
    ]
    upcoming, past = meetings
    held = (await api.get(f"{base}/meetings/{past['id']}/assembly", headers=manager)).json()
    assert held["minutes"]["finalized_at"] is not None
    assert held["quorum"]["ok"] is True
    results = [held["votes"][i["id"]]["result"]["accepted"] for i in past["agenda"]]
    assert results == [True, True, True, False]  # 4/5 bariyer maddesi RET
    book = (await api.get(f"{base}/decision-book", headers=manager)).json()
    assert [e["no"] for e in book["items"]] == [3, 2, 1]
    coming = (await api.get(f"{base}/meetings/{upcoming['id']}/assembly", headers=manager)).json()
    assert coming["invitation"]["recipients"] > 0
    assert 0 < coming["invitation"]["read"] < coming["invitation"]["recipients"]
    assert coming["attendance"] == []


async def test_demo_arsa_paylari_toplami_paydaya_esit(
    dev_settings: Settings, session_factory: Factory, admin_engine: object
) -> None:
    """Test raporu: her sitede bölümlerin arsa payı toplamı paydaya eşit, payda tek (docs/10 §1.4).

    Payda tohumdan türetilir; değişirse demo tahakkukundaki "Arsa payı a / b" açıklamaları da
    değişir — bilinçli olsun diye değerler sabit.
    """
    await seed_demo(dev_settings, session_factory, today=SEED_DAY)
    async with session_factory() as session:
        sites = {s.slug: s.id for s in await session.scalars(select(Site))}
    totals = {}
    for slug, site_id in sites.items():
        with site_scope(site_id):
            async with session_factory() as session:
                row = (
                    await session.execute(
                        select(
                            func.sum(Unit.land_share_numerator),
                            func.min(Unit.land_share_denominator),
                            func.max(Unit.land_share_denominator),
                            func.count().filter(Unit.land_share_numerator.is_(None)),
                        )
                    )
                ).one()
        numerator_sum, low, high, missing = row
        assert missing == 0, slug
        assert low == high, slug  # sitede tek payda
        assert numerator_sum == low, slug
        totals[slug] = numerator_sum
    assert totals == {
        "aksu-konaklari": 51253,
        "yildiz-sitesi": 27159,
        "mimoza-apartmani": 13654,
    }
