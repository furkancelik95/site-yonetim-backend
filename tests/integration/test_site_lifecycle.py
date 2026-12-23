"""Kasa/banka hesabı düzenleme (backend #94, C-01) ve site yaşam döngüsü (backend #95: A-ST-01,
A-ST-02, A-ST-04, C-09, C-16, C-17/C-22, C-23) — gerçek PostgreSQL, RLS'e tabi rol."""

import uuid
from datetime import UTC, date, datetime
from typing import Any

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from site_yonetim.db.tenancy import site_scope
from site_yonetim.models import AuditLog, Plan, Site, SiteMembership, SiteRoleAssignment
from site_yonetim.services import finance_jobs
from tests.integration.finance_world import World
from tests.integration.helpers import create_user, login_headers
from tests.integration.p02_helpers import (
    OTHER,
    call,
    new_unit,
    resident,
    scope,
    set_lifecycle,
    staff,
)

Factory = async_sessionmaker[AsyncSession]
IBAN = "TR330006100519786457841326"


async def _accounts(w: World, slug: str = "aksu-konaklari") -> dict[str, dict[str, Any]]:
    body = (await call(w, "GET", "/cash-accounts", slug=slug)).json()
    return {a["name"]: a for a in body["items"]}


def _item(body: dict[str, Any], key: str) -> dict[str, Any]:
    return next(i for i in body["checklist"] if i["key"] == key)


async def _site(w: World) -> Site:
    async with w.factory() as session:
        site = await session.get(Site, w.site_id)
        assert site is not None
        return site


# --- C-01: kasa/banka hesabı düzenleme ------------------------------------------------------


async def test_acilista_olusan_banka_hesabina_iban_eklenir_kurulum_ve_sakin_beslenir(
    world: World,
) -> None:
    bank = (await _accounts(world))["Banka Hesabı"]
    assert bank["iban"] is None
    before = (await world.get("/setup")).json()
    owner = await resident(world, "sakin@test.local", world.person_id)
    assert (await call(world, "GET", "/resident/home", headers=owner)).json()[
        "payment_info"
    ] is None

    patched = await call(
        world,
        "PATCH",
        f"/cash-accounts/{bank['id']}",
        {"iban": "tr33 0006 1005 1978 6457 8413 26", "bank_name": "Ziraat Bankası"},
    )

    assert patched.status_code == 200, patched.text
    data = patched.json()["data"]
    assert (data["iban"], data["bank_name"], data["name"]) == (
        IBAN,
        "Ziraat Bankası",
        "Banka Hesabı",
    )
    assert patched.json()["message"] == "'Banka Hesabı' hesabının bilgileri güncellendi."
    assert _item(before, "bank")["ok"] is False
    assert _item((await world.get("/setup")).json(), "bank")["ok"] is True
    info = (await call(world, "GET", "/resident/home", headers=owner)).json()["payment_info"]
    assert info == {"bank_name": "Ziraat Bankası", "iban": IBAN, "account_holder": "Aksu Konakları"}
    # Mükerrer hesap açılmadı
    assert sorted(await _accounts(world)) == ["Banka Hesabı", "Kasa"]
    with scope(world):
        async with world.factory() as session:
            log = await session.scalar(
                select(AuditLog).where(
                    AuditLog.entity == "sites", AuditLog.entity_id == world.site_id
                )
            )
    assert log is not None
    assert log.after is not None
    assert log.after["iban"] != IBAN  # denetimde maskeli


async def test_hesap_duzenleme_kurallari(world: World) -> None:
    accounts = await _accounts(world)
    bank, cash = accounts["Banka Hesabı"]["id"], accounts["Kasa"]["id"]

    bad = await call(world, "PATCH", f"/cash-accounts/{bank}", {"iban": IBAN[:-1] + "7"})
    short = await call(world, "PATCH", f"/cash-accounts/{bank}", {"iban": "TR12"})
    clash = await call(world, "PATCH", f"/cash-accounts/{bank}", {"name": " kasa "})
    renamed = await call(
        world, "PATCH", f"/cash-accounts/{bank}", {"name": "Ziraat  Vadesiz", "note": "Ana hesap"}
    )
    movement = await world.post(
        "/cash-movements",
        {"cash_account_id": cash, "date": "2026-06-20", "direction": "in", "amount": "50.00",
         "description": "Faiz geliri"},
    )  # fmt: skip
    close_with_balance = await call(world, "PATCH", f"/cash-accounts/{cash}", {"is_active": False})
    close_empty = await call(world, "PATCH", f"/cash-accounts/{bank}", {"is_active": False})
    money_ignored = await call(
        world, "PATCH", f"/cash-accounts/{bank}", {"opening_balance": "999.00", "kind": "cash"}
    )

    assert bad.status_code == 422
    assert bad.json()["error"]["fields"] == {
        "iban": "IBAN kontrol basamağı hatalı; lütfen numarayı kontrol edin."
    }
    assert short.json()["error"]["fields"]["iban"].startswith("IBAN 'TR' ile başlamalı")
    assert (clash.status_code, clash.json()["error"]["code"]) == (409, "cash_account_exists")
    assert renamed.json()["data"]["name"] == "Ziraat Vadesiz"
    assert renamed.json()["data"]["note"] == "Ana hesap"
    assert movement.status_code == 201, movement.text
    assert close_with_balance.status_code == 409
    assert close_with_balance.json()["error"]["code"] == "cash_account_has_balance"
    assert close_empty.json()["data"]["is_active"] is False
    # Tür ve açılış bakiyesi bu uçtan değişmez (şemada yok)
    assert (money_ignored.json()["data"]["kind"], money_ignored.json()["data"]["balance"]) == (
        "bank",
        "0.00",
    )


async def test_iban_baska_hesaba_tasininca_ve_hesap_kapaninca_odeme_bilgisi_izler(
    world: World,
) -> None:
    bank = (await _accounts(world))["Banka Hesabı"]["id"]
    await call(world, "PATCH", f"/cash-accounts/{bank}", {"iban": IBAN, "bank_name": "Ziraat"})
    second = await world.post(
        "/cash-accounts",
        {"name": "Vakıf", "kind": "bank", "iban": "TR320010009999901234567890",
         "bank_name": "Vakıfbank"},
    )  # fmt: skip
    assert second.status_code == 201, second.text
    assert ((await _site(world)).iban, (await _site(world)).bank_name) == (IBAN, "Ziraat")

    await call(world, "PATCH", f"/cash-accounts/{bank}", {"is_active": False})
    after_close = await _site(world)
    await call(world, "PATCH", f"/cash-accounts/{second.json()['data']['id']}", {"iban": ""})
    after_clear = await _site(world)

    assert (after_close.iban, after_close.bank_name) == (
        "TR320010009999901234567890",
        "Vakıfbank",
    )
    assert (after_clear.iban, after_clear.bank_name) == (None, None)


async def test_hesap_duzenleme_yetki_ve_izolasyon(world: World) -> None:
    guard = await staff(world, "guvenlik@test.local", "Güvenlik")
    bank = (await _accounts(world))["Banka Hesabı"]["id"]
    other_bank = (await _accounts(world, OTHER))["Banka Hesabı"]["id"]

    forbidden = await call(world, "PATCH", f"/cash-accounts/{bank}", {"note": "x"}, headers=guard)
    foreign = await call(world, "PATCH", f"/cash-accounts/{other_bank}", {"note": "x"})
    stranger = await call(
        world, "PATCH", f"/cash-accounts/{bank}", {"note": "x"}, headers=guard, slug=OTHER
    )

    assert forbidden.status_code == 403
    assert foreign.status_code == 404  # başka sitenin hesabı bu sitede "yok"
    assert stranger.status_code == 404  # erişimi olmayan site


# --- C-17 / C-22: GET /sites/{slug} kurulum durumu ----------------------------------------


async def test_site_bilgisi_kurulum_ozetini_modul_izni_olmadan_dondurur(world: World) -> None:
    live = (await world.get("")).json()
    await set_lifecycle(world, "setup")
    await new_unit(world, "2", owner=None)
    guard = await staff(world, "guvenlik@test.local", "Güvenlik")

    manager = (await world.get("")).json()
    seen_by_guard = (await call(world, "GET", "", headers=guard)).json()

    assert (live["lifecycle_status"], live["setup"], live["is_active"]) == ("live", None, True)
    assert manager["lifecycle_status"] == "setup"
    setup = manager["setup"]
    assert setup["ready"] is False
    assert setup["total"] == 12
    assert setup["required_total"] == 8
    assert setup["next_step"] == {
        "key": "owners",
        "label": "Her bölümün en az bir maliki var",
        "link": "daireler",
    }
    assert seen_by_guard["setup"] == setup
    assert (await call(world, "GET", "/setup", headers=guard)).status_code == 403
    # Ayrıntı (bölüm adları) bu uçta yok
    assert "A-2" not in str(seen_by_guard)


# --- A-ST-02: arsa payı sorunlu bölümler -----------------------------------------------------


async def _land_share(w: World, unit: str, num: int, den: int) -> httpx2.Response:
    return await call(
        w,
        "PATCH",
        f"/units/{unit}/attributes",
        {"effective_from": "2026-06-01", "land_share_numerator": num,
         "land_share_denominator": den},
    )  # fmt: skip


async def test_arsa_payi_sorunlu_bolumler_listelenir(world: World) -> None:
    await _land_share(world, world.unit_id, 10, 100)
    second = await new_unit(world, "2")
    third = await new_unit(world, "3")
    await _land_share(world, second, 20, 100)
    await _land_share(world, third, 5, 50)
    await new_unit(world, "4")

    summary = (await world.get("/structure/summary")).json()
    setup = (await world.get("/setup")).json()

    assert summary["land_share_issue_count"] == 2
    assert [(u["display_name"], u["issue"]) for u in summary["land_share_issues"]] == [
        ("A-3", "denominator_mismatch"),
        ("A-4", "missing"),
    ]
    assert summary["land_share_issues"][0]["land_share_denominator"] == 50
    land = _item(setup, "land_share")
    assert [(u["display_name"], u["issue"]) for u in land["units"]] == [
        ("A-3", "land_share_denominator"),
        ("A-4", "land_share_missing"),
    ]
    assert "1 bölümde payda farklı" in land["detail"]
    assert _item(setup, "owners")["units"] == []


# --- C-09: kurulumdaki sitede geçmiş yürürlük tarihi ----------------------------------------


async def test_kurulumda_arsa_payi_gecmis_tarihle_girilir_canlida_girilmez(world: World) -> None:
    body = {"effective_from": "2026-01-01", "land_share_numerator": 10,
            "land_share_denominator": 100}  # fmt: skip
    url = f"/units/{world.unit_id}/attributes"

    live = await call(world, "PATCH", url, body)
    await set_lifecycle(world, "setup")
    setup = await call(world, "PATCH", url, body)

    assert live.status_code == 422
    assert live.json()["error"]["code"] == "period_locked"
    assert setup.status_code == 200, setup.text
    assert setup.json()["data"]["land_share_numerator"] == 10
    history = (await world.get(f"{url.rsplit('/', 1)[0]}/attribute-history")).json()
    assert history[0]["effective_from"] == "2026-01-01"


# --- Platform: pasife alma (A-ST-04) ----------------------------------------------------------


@pytest.fixture
async def admin(world: World) -> dict[str, str]:
    await create_user(world.factory, "platform@test.local", is_platform_admin=True)
    return await login_headers(world.api, "platform@test.local")


def _platform(world: World, admin: dict[str, str], method: str, path: str, body: object = None):  # type: ignore[no-untyped-def]
    return world.api.request(
        method, f"/api/v1/platform/sites/{world.site_id}{path}", json=body, headers=admin
    )


async def test_pasife_alma_on_kontrol_engel_ve_geri_alma(
    world: World, admin: dict[str, str]
) -> None:
    kasa = (await _accounts(world))["Kasa"]["id"]
    clean = (await _platform(world, admin, "GET", "/deactivation-check")).json()
    movement = await world.post(
        "/cash-movements",
        {"cash_account_id": kasa, "date": "2026-06-20", "direction": "in", "amount": "75.00",
         "description": "Kira geliri"},
    )  # fmt: skip
    blocked_check = (await _platform(world, admin, "GET", "/deactivation-check")).json()
    blocked = await _platform(world, admin, "POST", "/deactivate", {"reason": "Sözleşme bitti"})
    await world.post(
        f"/cash-movements/{movement.json()['data']['id']}/reverse", {"reason": "Yanlış kayıt"}
    )
    done = await _platform(world, admin, "POST", "/deactivate", {"reason": "Sözleşme bitti"})
    site_info = (await world.get("")).json()
    write = await world.post("/blocks", {"name": "B"})
    read = await world.get("/cash-accounts")
    again = await _platform(world, admin, "POST", "/deactivate", {"reason": "Sözleşme bitti"})
    jobs = await finance_jobs.run_all(world.factory, now=datetime.now(UTC), today=date(2026, 6, 30))
    back = await _platform(world, admin, "POST", "/activate", {})
    write_after = await world.post("/blocks", {"name": "B"})
    not_inactive = await _platform(world, admin, "POST", "/activate", {})

    assert clean["can_deactivate"] is True, clean
    assert {c["key"]: c["count"] for c in clean["checks"]}["cash_balances"] == 0
    assert "karar" in clean["decision_note"]
    assert blocked_check["can_deactivate"] is False
    assert {c["key"]: c["count"] for c in blocked_check["checks"]}["cash_balances"] == 1
    assert "75.00" not in str(blocked_check)  # yalnız sayı; tutar yok (docs/05 §5)
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (409, "deactivation_blocked")
    assert "Bakiyesi sıfır olmayan kasa/banka hesabı: 1" in blocked.json()["error"]["message"]
    assert done.status_code == 200, done.text
    assert done.json()["data"]["is_active"] is False
    assert done.json()["data"]["deactivation_reason"] == "Sözleşme bitti"
    assert (site_info["is_active"], site_info["read_only"]) == (False, True)
    assert (write.status_code, write.json()["error"]["code"]) == (403, "site_inactive")
    assert read.status_code == 200
    assert again.json()["error"]["code"] == "already_inactive"
    assert world.site_id not in {site_id for site_id, _ in jobs}
    assert world.other_site_id in {site_id for site_id, _ in jobs}
    assert back.status_code == 200
    assert back.json()["data"]["is_active"] is True
    assert write_after.status_code == 201
    assert not_inactive.json()["error"]["code"] == "not_inactive"
    with scope(world):
        async with world.factory() as session:
            reasons = list(
                await session.scalars(
                    select(AuditLog.reason).where(
                        AuditLog.entity == "sites", AuditLog.entity_id == world.site_id
                    )
                )
            )
    assert "Site pasife alındı: Sözleşme bitti" in reasons
    assert "Site yeniden aktife alındı" in reasons


async def test_platform_yasam_dongusu_uclari_yalniz_platform_yoneticisine(
    world: World, admin: dict[str, str]
) -> None:
    for method, path, body in (
        ("GET", "/deactivation-check", None),
        ("POST", "/deactivate", {"reason": "Deneme"}),
        ("POST", "/activate", {}),
        ("POST", "/delete", {"confirm_slug": "aksu-konaklari", "reason": "Deneme"}),
    ):
        response = await _platform(world, world.headers, method, path, body)
        assert response.status_code == 404, path  # site yöneticisi platform ucunu görmez
    missing = await world.api.get(
        f"/api/v1/platform/sites/{uuid.uuid4()}/deactivation-check", headers=admin
    )
    assert missing.status_code == 404


# --- Platform: silme (A-ST-01 / C-23) --------------------------------------------------------


async def test_kurulumdaki_site_yumusak_silinir_canli_silinmez(
    world: World, admin: dict[str, str]
) -> None:
    delete = {"confirm_slug": "aksu-konaklari", "reason": "Test sitesi temizliği"}
    live = await _platform(world, admin, "POST", "/delete", delete)
    await set_lifecycle(world, "setup")
    wrong = await _platform(world, admin, "POST", "/delete", {**delete, "confirm_slug": "aksu"})
    done = await _platform(world, admin, "POST", "/delete", delete)
    overview = (await world.api.get("/api/v1/platform/overview", headers=admin)).json()
    me = (await world.api.get("/api/v1/me", headers=world.headers)).json()
    gone = await world.get("")
    again = await _platform(world, admin, "POST", "/delete", delete)

    assert (live.status_code, live.json()["error"]["code"]) == (409, "site_live")
    assert wrong.status_code == 422
    assert wrong.json()["error"]["fields"]["confirm_slug"].endswith("aksu-konaklari")
    assert done.status_code == 200, done.text
    assert done.json()["data"]["slug"] == "aksu-konaklari"
    assert [s["slug"] for s in overview["sites"]["items"]] == ["yildiz-sitesi"]
    assert overview["site_count"] == 1
    assert [s["slug"] for s in me["sites"]] == ["yildiz-sitesi"]
    assert gone.status_code == 404
    assert again.status_code == 404
    # Kayıtlar yerinde (yumuşak silme); ad ve adres eki yeniden kullanılabilir
    site = await _site(world)
    assert site.deleted_at is not None
    assert site.slug.startswith("aksu-konaklari-silindi-")
    with site_scope(world.site_id):
        async with world.factory() as session:
            log = await session.scalar(
                select(AuditLog).where(AuditLog.entity == "sites", AuditLog.action == "delete")
            )
            members = list(await session.scalars(select(SiteMembership)))
    assert log is not None
    assert log.after is not None
    assert log.after["slug"] == "aksu-konaklari"
    assert log.reason == "Kurulumdaki site silindi: Test sitesi temizliği"
    assert members  # üyelik satırları silinmedi
    async with world.factory() as session, session.begin():
        session.add(Plan(name="Başlangıç", allowed_modules=["finance"]))
    plan_id = (await world.api.get("/api/v1/platform/plans", headers=admin)).json()["items"][0][
        "id"
    ]
    recreated = await world.api.post(
        "/api/v1/platform/sites",
        headers=admin,
        json={"name": "Aksu Konakları", "plan_id": plan_id},
    )
    assert recreated.status_code == 201, recreated.text
    assert recreated.json()["data"]["slug"] == "aksu-konaklari"


# --- Platform: genel bakış alanları ve açılışta yönetici/modül (C-16) -----------------------


@pytest.fixture
async def plans(world: World) -> dict[str, str]:
    async with world.factory() as session, session.begin():
        rows = [
            Plan(name="Başlangıç", allowed_modules=["finance", "announcements", "requests"]),
            Plan(
                name="Standart",
                allowed_modules=["finance", "announcements", "requests", "documents", "visitors"],
            ),
        ]
        session.add_all(rows)
    return {p.name: str(p.id) for p in rows}


async def test_site_acilisinda_modul_secimi_ve_yonetici_atamasi(
    world: World, admin: dict[str, str], plans: dict[str, str]
) -> None:
    existing = await create_user(world.factory, "mudur@test.local", full_name="Selin ARSLAN")
    url = "/api/v1/platform/sites"
    outside = await world.api.post(
        url, headers=admin,
        json={"name": "Lale Evleri", "plan_id": plans["Başlangıç"], "modules": ["visitors"]},
    )  # fmt: skip
    bad_manager = await world.api.post(
        url, headers=admin,
        json={"name": "Lale Evleri", "plan_id": plans["Başlangıç"],
              "manager": {"full_name": "Can Demir", "email": "gecersiz"}},
    )  # fmt: skip
    created = await world.api.post(
        url, headers=admin,
        json={"name": "Lale Evleri", "plan_id": plans["Standart"], "city": "İzmir",
              "district": "Bornova", "address": "Lale Sk. 1", "property_kind": "mixed",
              "modules": ["visitors", "requests"],
              "manager": {"full_name": "Selin Arslan", "email": "Mudur@Test.local"}},
    )  # fmt: skip
    invited = await world.api.post(
        url, headers=admin,
        json={"name": "Gül Evleri", "plan_id": plans["Standart"],
              "manager": {"full_name": "Yeni Yönetici", "email": "yeni@test.local"}},
    )  # fmt: skip

    assert outside.status_code == 422
    assert outside.json()["error"]["code"] == "module_not_in_plan"
    assert "visitors" in outside.json()["error"]["fields"]["modules"]
    assert bad_manager.status_code == 422
    assert "manager.email" in bad_manager.json()["error"]["fields"]
    assert created.status_code == 201, created.text
    data = created.json()["data"]
    assert data["slug"] == "lale-evleri"  # önceki başarısız denemeler hiçbir şey yazmadı
    assert data["modules"] == ["finance", "requests", "visitors"]
    assert data["manager"]["user_id"] == str(existing.id)
    assert data["manager"]["invitation"] is None  # kayıtlı kullanıcı: davet yok
    assert "Selin ARSLAN site yöneticisi olarak eklendi." in created.json()["message"]
    manager = await login_headers(world.api, "mudur@test.local")
    site = (await world.api.get("/api/v1/sites/lale-evleri", headers=manager)).json()
    assert (site["role"], site["lifecycle_status"]) == ("Yönetici", "setup")
    assert site["setup"]["next_step"]["key"] == "structure"
    assert invited.status_code == 201, invited.text
    assert invited.json()["data"]["manager"]["invitation"]["sent_to"]
    assert invited.headers["cache-control"] == "no-store"
    assert invited.json()["data"]["modules"] == [
        "announcements",
        "documents",
        "finance",
        "requests",
    ]

    overview = (await world.api.get("/api/v1/platform/overview", headers=admin)).json()
    lale = next(s for s in overview["sites"]["items"] if s["slug"] == "lale-evleri")
    assert {k: lale[k] for k in ("property_kind", "address", "city", "district")} == {
        "property_kind": "mixed", "address": "Lale Sk. 1", "city": "İzmir", "district": "Bornova",
    }  # fmt: skip
    assert (lale["lifecycle_status"], lale["is_active"], lale["can_delete"]) == (
        "setup",
        True,
        True,
    )
    aksu = next(s for s in overview["sites"]["items"] if s["slug"] == "aksu-konaklari")
    assert (aksu["lifecycle_status"], aksu["can_delete"]) == ("live", False)
    async with world.factory() as session:
        lale_id = uuid.UUID(data["id"])
        with site_scope(lale_id):
            roles = list(await session.scalars(select(SiteRoleAssignment.role_key)))
    assert roles == ["manager"]
