"""Platform müşteri yönetimi — backend #102 (test notları B-PY-02, B-PY-03, B-PY-06).

Müşteri ayrıntısı (siteler → plan, sözleşme), sözleşme tarihleri ve bitişe yaklaşanlar, müşteri
görüşmeleri ve takvim. Bugün 20.06.2026 sabit.
"""

from datetime import date
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from site_yonetim.api.deps import get_today
from site_yonetim.models import Plan
from tests.integration.helpers import create_user, login_headers

Factory = async_sessionmaker[AsyncSession]
P = "/api/v1/platform"
TODAY = date(2026, 6, 20)


@pytest.fixture
async def setup(
    api: httpx2.AsyncClient, api_app: FastAPI, session_factory: Factory, admin_engine: object
) -> dict[str, Any]:
    api_app.dependency_overrides[get_today] = lambda: TODAY
    async with session_factory() as session, session.begin():
        plan = Plan(name="Başlangıç", max_units=30, allowed_modules=["finance"], sort_order=1)
        session.add(plan)
    await create_user(session_factory, "platform@test.local", is_platform_admin=True)
    admin = await login_headers(api, "platform@test.local")
    customer = await api.post(
        f"{P}/customers",
        headers=admin,
        json={
            "name": "Kent Yönetim A.Ş.",
            "tax_number": "1234567890",
            "plan_id": str(plan.id),
            "admin_full_name": "Kerem Yıldırım",
            "admin_email": "kerem@kent.example",
        },
    )
    assert customer.status_code == 201, customer.text
    org_id = customer.json()["data"]["organization_id"]
    sites = []
    for name in ("Çamlıca Konutları", "Moda Evleri"):
        site = await api.post(
            f"{P}/sites",
            headers=admin,
            json={
                "name": name,
                "plan_id": str(plan.id),
                "organization_id": org_id,
                "city": "İstanbul",
            },
        )
        assert site.status_code == 201, site.text
        sites.append(site.json()["data"]["id"])
    return {"admin": admin, "org": org_id, "sites": sites}


async def _member(
    api: httpx2.AsyncClient, factory: Factory, email: str, role: str
) -> dict[str, str]:
    await create_user(factory, email, is_platform_admin=True, platform_role=role)
    return await login_headers(api, email)


async def test_musteri_ayrintisi_ve_sozlesme(
    api: httpx2.AsyncClient, setup: dict[str, Any]
) -> None:
    admin, org, (camlica, moda) = setup["admin"], setup["org"], setup["sites"]
    put = await api.put(
        f"{P}/sites/{camlica}/contract",
        json={"contract_start_date": "2026-01-01", "contract_end_date": "2026-07-10"},
        headers=admin,
    )
    assert put.status_code == 200, put.text
    assert put.json()["data"]["contract"] == {
        "start_date": "2026-01-01",
        "end_date": "2026-07-10",
        "days_left": 20,
        "expiring": True,
        "expired": False,
    }
    assert "10.07.2026" in put.json()["message"]
    bad = await api.put(
        f"{P}/sites/{moda}/contract",
        json={"contract_start_date": "2026-05-01", "contract_end_date": "2026-04-01"},
        headers=admin,
    )
    assert bad.status_code == 422
    assert "contract_end_date" in bad.json()["error"]["fields"]
    missing = await api.put(
        f"{P}/sites/0190b8f8-0000-7000-8000-000000000000/contract", json={}, headers=admin
    )
    assert missing.status_code == 404

    detail = (await api.get(f"{P}/customers/{org}", headers=admin)).json()
    assert detail["name"] == "Kent Yönetim A.Ş."
    assert detail["plan"]["support_tier"] == "business_hours"
    assert [(c["full_name"], c["email"]) for c in detail["contacts"]] == [
        ("Kerem Yıldırım", "kerem@kent.example")
    ]
    by_name = {s["name"]: s for s in detail["sites"]}
    assert set(by_name) == {"Çamlıca Konutları", "Moda Evleri"}
    assert by_name["Çamlıca Konutları"]["plan"]["name"] == "Başlangıç"
    assert by_name["Çamlıca Konutları"]["contract"]["end_date"] == "2026-07-10"
    assert by_name["Moda Evleri"]["contract"]["end_date"] is None
    assert (by_name["Moda Evleri"]["units"], by_name["Moda Evleri"]["over_cap"]) == (0, False)
    assert detail["last_meeting"] is None
    nf = await api.get(f"{P}/customers/0190b8f8-0000-7000-8000-000000000000", headers=admin)
    assert nf.status_code == 404


async def test_bitise_yaklasan_sozlesmeler(api: httpx2.AsyncClient, setup: dict[str, Any]) -> None:
    admin, (camlica, moda) = setup["admin"], setup["sites"]
    for site, end in ((camlica, "2026-07-10"), (moda, "2026-06-01")):
        done = await api.put(
            f"{P}/sites/{site}/contract", json={"contract_end_date": end}, headers=admin
        )
        assert done.status_code == 200, done.text

    default = (await api.get(f"{P}/contracts/expiring", headers=admin)).json()
    assert default["days"] == 30
    assert [(i["site_name"], i["days_left"], i["organization_name"]) for i in default["items"]] == [
        ("Çamlıca Konutları", 20, "Kent Yönetim A.Ş.")
    ]
    narrow = (await api.get(f"{P}/contracts/expiring", headers=admin, params={"days": 10})).json()
    assert narrow["total"] == 0
    both = await api.get(f"{P}/contracts/expiring", headers=admin, params={"include_expired": True})
    assert [(i["site_name"], i["days_left"]) for i in both.json()["items"]] == [
        ("Moda Evleri", -19),
        ("Çamlıca Konutları", 20),
    ]
    too_far = await api.get(f"{P}/contracts/expiring", headers=admin, params={"days": 9999})
    assert too_far.status_code == 422


async def test_gorusme_kaydi_ve_takvim(
    api: httpx2.AsyncClient, session_factory: Factory, setup: dict[str, Any]
) -> None:
    admin, org = setup["admin"], setup["org"]
    url = f"{P}/customers/{org}/meetings"
    first = await api.post(
        url,
        json={
            "met_on": "2026-05-10",
            "note": "Yıllık yenileme konuşuldu.",
            "next_meeting_on": "2026-06-01",
        },
        headers=admin,
    )
    assert first.status_code == 201, first.text
    assert "01.06.2026" in first.json()["message"]
    calendar = (await api.get(f"{P}/meetings/calendar", headers=admin)).json()
    assert [(i["next_meeting_on"], i["overdue"]) for i in calendar["items"]] == [
        ("2026-06-01", True)
    ]
    second = await api.post(
        url,
        json={
            "met_on": "2026-06-18",
            "note": "  Ek modül talebi.  ",
            "next_meeting_on": "2026-07-15",
        },
        headers=admin,
    )
    assert second.status_code == 201, second.text
    assert second.json()["data"]["note"] == "Ek modül talebi."
    # Takvimde müşterinin yalnız en son görüşmesinin planı kalır
    calendar = (await api.get(f"{P}/meetings/calendar", headers=admin)).json()
    assert [
        (i["organization_name"], i["next_meeting_on"], i["overdue"], i["last_note"])
        for i in calendar["items"]
    ] == [("Kent Yönetim A.Ş.", "2026-07-15", False, "Ek modül talebi.")]
    window = await api.get(f"{P}/meetings/calendar", headers=admin, params={"from": "2026-08-01"})
    assert window.json()["total"] == 0
    listed = (await api.get(url, headers=admin)).json()
    assert [m["met_on"] for m in listed["items"]] == ["2026-06-18", "2026-05-10"]
    detail = (await api.get(f"{P}/customers/{org}", headers=admin)).json()
    assert (detail["last_meeting"]["met_on"], detail["next_meeting_on"]) == (
        "2026-06-18",
        "2026-07-15",
    )

    future = await api.post(url, json={"met_on": "2026-06-21", "note": "Gelecek"}, headers=admin)
    assert "met_on" in future.json()["error"]["fields"]
    before = await api.post(
        url,
        json={"met_on": "2026-06-10", "note": "Not", "next_meeting_on": "2026-06-09"},
        headers=admin,
    )
    assert "next_meeting_on" in before.json()["error"]["fields"]
    short = await api.post(url, json={"met_on": "2026-06-10", "note": " a "}, headers=admin)
    assert short.status_code == 422
    nf = await api.post(
        f"{P}/customers/0190b8f8-0000-7000-8000-000000000000/meetings",
        json={"met_on": "2026-06-10", "note": "Not"},
        headers=admin,
    )
    assert nf.status_code == 404


async def test_musteri_uclarinda_rol_alani(
    api: httpx2.AsyncClient, session_factory: Factory, setup: dict[str, Any]
) -> None:
    org, (camlica, _) = setup["org"], setup["sites"]
    accounting = await _member(api, session_factory, "muhasebe@platform.local", "accounting")
    sales = await _member(api, session_factory, "satis@platform.local", "sales")
    support = await _member(api, session_factory, "destek@platform.local", "support")
    meeting = {"met_on": "2026-06-10", "note": "Tanışma toplantısı"}
    # Muhasebe okur, yazamaz; satış yazar; destek müşteri alanını hiç görmez
    assert (await api.get(f"{P}/customers/{org}", headers=accounting)).status_code == 200
    assert (await api.get(f"{P}/contracts/expiring", headers=accounting)).status_code == 200
    denied = await api.post(f"{P}/customers/{org}/meetings", json=meeting, headers=accounting)
    assert denied.status_code == 403
    contract = {"contract_end_date": "2026-12-31"}
    assert (
        await api.put(f"{P}/sites/{camlica}/contract", json=contract, headers=accounting)
    ).status_code == 403
    assert (
        await api.post(f"{P}/customers/{org}/meetings", json=meeting, headers=sales)
    ).status_code == 201
    assert (
        await api.put(f"{P}/sites/{camlica}/contract", json=contract, headers=sales)
    ).status_code == 200
    for path in (f"/customers/{org}", "/contracts/expiring", "/meetings/calendar"):
        assert (await api.get(f"{P}{path}", headers=support)).status_code == 403, path
    # Platform dışı kullanıcı (müşterinin kendi yöneticisi) 404
    await create_user(session_factory, "yonetici@test.local")
    outsider = await login_headers(api, "yonetici@test.local")
    for path in (f"/customers/{org}", "/contracts/expiring", "/meetings/calendar"):
        assert (await api.get(f"{P}{path}", headers=outsider)).status_code == 404, path
