"""Platform ekibi — backend #102 (test notları B-PY-01, B-MF-02/03, A-DS-01, A-PY-04).

Kurgu `finance_world`: Aksu ve Yıldız; yönetici Kerem (iki sitede). Platform yöneticisi Pelin
(rolü boş = yönetici; geriye uyum). Ekip üyeleri doğrudan ya da davetle açılır.
"""

from typing import Any

import pytest

from site_yonetim.models import Plan
from tests.integration.finance_world import World
from tests.integration.helpers import create_user, login_headers

P = "/api/v1/platform"
AKSU = "aksu-konaklari"
YILDIZ = "yildiz-sitesi"
NEW_PASSWORD = "Ekip-parolasi-2026"  # gitleaks:allow — test parolası


@pytest.fixture
async def pelin(world: World) -> dict[str, str]:
    await create_user(
        world.factory, "pelin@platform.local", full_name="Pelin YÖNETİCİ", is_platform_admin=True
    )
    return await login_headers(world.api, "pelin@platform.local")


async def _member(w: World, email: str, role: str, name: str) -> tuple[str, dict[str, str]]:
    user = await create_user(
        w.factory, email, full_name=name, is_platform_admin=True, platform_role=role
    )
    return str(user.id), await login_headers(w.api, email)


async def _ticket(w: World, kind: str, slug: str = AKSU, title: str = "Tahsilat ekranı") -> str:
    body = {
        "title": title,
        "body": "Ekranda hata alıyoruz, yardım rica ederiz.",
        "category": "payment",
        "priority": "normal",
        "kind": kind,
    }
    created = await w.api.post(w.url("/support-tickets", slug), json=body, headers=w.headers)
    assert created.status_code == 201, created.text
    ticket_id: str = created.json()["data"]["id"]
    return ticket_id


async def _tickets(w: World, headers: dict[str, str], **params: Any) -> list[dict[str, Any]]:
    response = await w.api.get(f"{P}/support-tickets", headers=headers, params=params)
    assert response.status_code == 200, response.text
    items: list[dict[str, Any]] = response.json()["items"]
    return items


async def test_platform_kullanicisi_davetle_acilir_parola_donmez(
    world: World, pelin: dict[str, str]
) -> None:
    body = {
        "full_name": "Deniz Destek",
        "email": "Deniz@Platform.Local",
        "platform_role": "support",
    }
    created = await world.api.post(f"{P}/users", json=body, headers=pelin)
    assert created.status_code == 201, created.text
    assert created.headers["cache-control"] == "no-store"
    data = created.json()["data"]
    assert (data["user"]["email"], data["user"]["platform_role"]) == (
        "deniz@platform.local",
        "support",
    )
    assert data["user"]["invitation_pending"] is True
    assert "password" not in str(data).lower().replace("invitation_pending", "")
    assert data["invitation"]["preview_url"]
    dup = await world.api.post(f"{P}/users", json=body, headers=pelin)
    assert (dup.status_code, dup.json()["error"]["code"]) == (409, "email_already_exists")
    bad = await world.api.post(
        f"{P}/users", json={**body, "email": "x", "platform_role": "kral"}, headers=pelin
    )
    assert bad.status_code == 422

    token = data["invitation"]["preview_url"].rsplit("/", 1)[1]
    accepted = await world.api.post(
        f"/api/v1/auth/invitations/{token}/accept", json={"password": NEW_PASSWORD}
    )
    assert accepted.status_code == 200, accepted.text
    deniz = {"Authorization": f"Bearer {accepted.json()['access_token']}"}
    me = (await world.api.get("/api/v1/me", headers=deniz)).json()
    assert me["is_platform_admin"] is True
    assert me["platform_role"] == "support"
    assert "platform.support.tickets" in me["platform_permissions"]
    assert "platform.users.manage" not in me["platform_permissions"]
    listed = (await world.api.get(f"{P}/users", headers=pelin)).json()
    assert {u["email"]: u["invitation_pending"] for u in listed["items"]} == {
        "pelin@platform.local": False,
        "deniz@platform.local": False,
    }
    # Destek rolü ekip yönetemez (403); platform dışı 404
    assert (await world.api.get(f"{P}/users", headers=deniz)).status_code == 403
    assert (await world.api.get(f"{P}/roles", headers=deniz)).status_code == 200
    assert (await world.api.get(f"{P}/users", headers=world.headers)).status_code == 404
    again = await world.api.post(f"{P}/users/{data['user']['id']}/resend-invitation", headers=pelin)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "already_active")


async def test_son_yonetici_ve_kendi_rolu_korunur(world: World, pelin: dict[str, str]) -> None:
    me = (await world.api.get("/api/v1/me", headers=pelin)).json()
    assert me["platform_role"] is None or me["platform_role"] == "admin"
    own = await world.api.patch(
        f"{P}/users/{me['user_id']}", json={"platform_role": "support"}, headers=pelin
    )
    assert own.status_code == 409
    sales_id, sales = await _member(world, "satis@platform.local", "sales", "Selin SATIŞ")
    off = await world.api.patch(f"{P}/users/{sales_id}", json={"is_active": False}, headers=pelin)
    assert off.status_code == 200, off.text
    assert off.json()["data"]["is_active"] is False
    # Pasif üyenin oturumları kapanır
    assert (await world.api.get("/api/v1/me", headers=sales)).status_code == 401


async def test_rol_izinleri_alan_disi_403(world: World, pelin: dict[str, str]) -> None:
    _, accounting = await _member(world, "muhasebe@platform.local", "accounting", "Ayla MUHASEBE")
    _, support = await _member(world, "destek@platform.local", "support", "Deniz DESTEK")
    # Muhasebe: plan ve genel bakış okur, biletleri ve müşteri yazmayı göremez
    assert (await world.api.get(f"{P}/plans", headers=accounting)).status_code == 200
    assert (await world.api.get(f"{P}/support-tickets", headers=accounting)).status_code == 403
    denied = await world.api.post(f"{P}/customers", json={}, headers=accounting)
    assert denied.status_code == 403
    assert "platform rolünüzün" in denied.json()["error"]["message"]
    # Destek: müşteri ayrıntısı ve bilgi bankası yönetimi dışında değil; kullanıcı yönetemez
    assert (await world.api.get(f"{P}/knowledge-articles", headers=support)).status_code == 200
    assert (await world.api.get(f"{P}/contracts/expiring", headers=support)).status_code == 403
    assert (await world.api.post(f"{P}/users", json={}, headers=support)).status_code == 403
    roles = (await world.api.get(f"{P}/roles", headers=pelin)).json()
    assert {r["key"]: r["site_scoped"] for r in roles} == {
        "admin": False,
        "support": True,
        "developer": False,
        "accounting": False,
        "sales": False,
    }


async def test_destek_personeli_yalniz_atandigi_sitelerin_biletlerini_gorur(
    world: World, pelin: dict[str, str]
) -> None:
    deniz_id, deniz = await _member(world, "deniz@platform.local", "support", "Deniz DESTEK")
    _, dev = await _member(world, "can@platform.local", "developer", "Can GELİŞTİRİCİ")
    before = await _ticket(world, "process", title="Atama öncesi bilet")
    assert await _tickets(world, deniz) == []

    aksu_id = str(world.site_id)
    assigned = await world.api.post(
        f"{P}/users/{deniz_id}/sites", json={"site_id": aksu_id}, headers=pelin
    )
    assert assigned.status_code == 201, assigned.text
    assert [s["site_slug"] for s in assigned.json()["data"]["sites"]] == [AKSU]
    dup = await world.api.post(
        f"{P}/users/{deniz_id}/sites", json={"site_id": aksu_id}, headers=pelin
    )
    assert dup.status_code == 409
    # Bilet yanıtlamayan rol (muhasebe) siteye atanamaz
    accounting_id, _ = await _member(world, "ayla@platform.local", "accounting", "Ayla MUHASEBE")
    not_support = await world.api.post(
        f"{P}/users/{accounting_id}/sites", json={"site_id": aksu_id}, headers=pelin
    )
    assert not_support.status_code == 422
    assert "user_id" in not_support.json()["error"]["fields"]

    # Yeni süreç bileti siteye atanmış destek personeline kendiliğinden düşer
    auto = await _ticket(world, "process", title="Yeni süreç bileti")
    yildiz = await _ticket(world, "process", YILDIZ, title="Yıldız bileti")
    software = await _ticket(world, "software", title="Yazılım hatası")
    mine = {t["id"]: t for t in await _tickets(world, deniz)}
    assert set(mine) == {before, auto, software}
    assert mine[auto]["assigned_to_name"] == "Deniz DESTEK"
    assert mine[before]["assigned_to_id"] is None
    assert {t["id"] for t in await _tickets(world, deniz, mine="true")} == {auto, software}
    # Geliştirici yalnız yazılım biletlerini görür (bütün siteler); yönetici hepsini
    assert [t["id"] for t in await _tickets(world, dev)] == [software]
    assert len(await _tickets(world, pelin)) == 4
    assert [t["id"] for t in await _tickets(world, pelin, kind="software")] == [software]

    # Görünürlük dışındaki bilet 404; destek personeli yalnız kendi sitesi için oturum ister
    reply = await world.api.post(
        f"{P}/support-tickets/{yildiz}/messages", json={"body": "Bakıyoruz."}, headers=deniz
    )
    assert reply.status_code == 404
    session_req = {"site_slug": YILDIZ, "reason": "Yıldız bileti incelemesi", "hours": 2}
    denied = await world.api.post(f"{P}/support-sessions", json=session_req, headers=deniz)
    assert denied.status_code == 403
    # Atama: yönetici atar; destek rolü atayamaz; yanlış kişi 422
    wrong = await world.api.post(
        f"{P}/support-tickets/{yildiz}/assign", json={"user_id": deniz_id}, headers=pelin
    )
    assert (wrong.status_code, list(wrong.json()["error"]["fields"])) == (422, ["user_id"])
    ok = await world.api.post(
        f"{P}/support-tickets/{before}/assign", json={"user_id": deniz_id}, headers=pelin
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["data"]["assigned_to_name"] == "Deniz DESTEK"
    nope = await world.api.post(
        f"{P}/support-tickets/{before}/assign", json={"user_id": None}, headers=deniz
    )
    assert nope.status_code == 403
    # Atama kaldırılınca site biletleri görünmez, kendisine atanmış olanlar kalır
    removed = await world.api.delete(f"{P}/users/{deniz_id}/sites/{aksu_id}", headers=pelin)
    assert removed.status_code == 200, removed.text
    assert {t["id"] for t in await _tickets(world, deniz)} == {before, auto, software}

    # Site tarafı: tür alanı ve süzgeci
    site_list = (await world.get("/support-tickets", params={"kind": "software"})).json()
    assert [(t["id"], t["kind_label"]) for t in site_list["items"]] == [
        (software, "Yazılım geliştirme (hata / yeni özellik)")
    ]


async def test_plan_destek_seviyesi(world: World, pelin: dict[str, str]) -> None:
    async with world.factory() as session, session.begin():
        session.add(
            Plan(name="Pro", max_units=None, allowed_modules=["finance"], support_tier="full_24_7")
        )
    plans = (await world.api.get(f"{P}/plans", headers=pelin)).json()["items"]
    pro = next(p for p in plans if p["name"] == "Pro")
    assert (pro["support_tier"], pro["support_tier_label"]) == ("full_24_7", "Tam 7/24 destek")


async def test_platform_disi_kullanici_ekip_uclarinda_404(world: World) -> None:
    for method, path in (("GET", "/roles"), ("GET", "/users"), ("POST", "/users")):
        response = await world.api.request(method, f"{P}{path}", headers=world.headers, json={})
        assert response.status_code == 404, path
