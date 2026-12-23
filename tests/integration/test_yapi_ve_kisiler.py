"""Yapı ve kişiler — test notları (backend #96, #100 C-19).

Kurgu `finance_world`: Aksu Konakları, A-1 maliki Ayşe YILMAZ (2020'den beri; A1-M, A1-O),
bugün 20.06.2026. İkinci site Yıldız Sitesi (izolasyon).

- C-06: Excel aktarımında "var olanı güncelle" (varsayılan: atla), malik kaybolmaz, farklı
  arsa payı paydası uyarısı, geri alma.
- C-19: tablo modu önizleme + kaydet (aynı doğrulayıcı ve yazma servisi), satır sınırı.
- A-BB-01 hane sayısı, A-BB-04 kullanım süzgeci, A-KS-02 sona erdirmeyi geri alma,
  A-KS-05 kişi ayrıntısı, A-AR-01/02/03 araç sahibi ve plaka.
"""

import uuid
from collections.abc import Sequence
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx2
import openpyxl
import pytest
from sqlalchemy import select

from site_yonetim.api.v1.imports import get_import_store
from site_yonetim.domain.imports.unit_validator import Column
from site_yonetim.models import AuditLog, LedgerAccount
from site_yonetim.services.imports import ImportStore
from tests.integration.finance_world import World
from tests.integration.p02_helpers import OTHER, call, new_unit, scope, staff
from tests.integration.test_period_lock import set_period

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def xlsx(*rows: Sequence[object]) -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.worksheets[0]
    sheet.append([c.value for c in Column])
    for row in rows:
        sheet.append(list(row))
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def unit_row(block: str, number: str, owner: str = "ayşe yılmaz", **extra: object) -> list[object]:
    first, last = owner.split()
    values: dict[Column, object] = {
        Column.BLOCK: block,
        Column.NUMBER: number,
        Column.OWNER_FIRST: first,
        Column.OWNER_LAST: last,
    }
    values.update({Column[key.upper()]: value for key, value in extra.items()})
    return [values.get(c) for c in Column]


@pytest.fixture
def stored(world: World, tmp_path: Path) -> World:
    store = ImportStore(tmp_path / "imports")
    world.app.dependency_overrides[get_import_store] = lambda: store
    return world


async def _upload(w: World, data: bytes, *, update: bool) -> httpx2.Response:
    return await w.api.post(
        w.url("/imports/units"),
        files={"file": ("daireler.xlsx", data, XLSX)},
        data={"update_existing": "true"} if update else None,
        headers=w.headers,
    )


async def _unit_by_number(w: World, number: str) -> dict[str, Any]:
    units = (await w.get("/units", params={"q": number})).json()["items"]
    found: dict[str, Any] = next(u for u in units if u["number"] == number)
    return (await w.get(f"/units/{found['id']}")).json()  # type: ignore[no-any-return]


def _lale_file() -> bytes:
    return xlsx(
        # A-1: aynı malik (telefon eklenir), m² ve arsa payı değişir
        unit_row(
            "A",
            "1",
            "ayşe yılmaz",
            owner_phone="0532 111 22 33",
            gross_area="120",
            land_numerator=40,
            land_denominator=1000,
        ),
        # A-2: maliksiz kayıtlı bölüm — malik ve kiracı eklenir, kat ve kullanım değişir
        unit_row(
            "A", "2", "ali çelik", floor=2, usage="Ticari", tenant_first="elif", tenant_last="demir"
        ),
        # A-3: başka malik kayıtlı — değiştirilmez, uyarı
        unit_row("A", "3", "veli can"),
        # A-4: yeni bölüm, farklı payda
        unit_row("A", "4", "zeynep ak", land_numerator=50, land_denominator=765),
    )


# --- C-06: var olanı güncelle ------------------------------------------------------------


async def test_c06_varsayilan_kayitli_bolumu_atlar(stored: World) -> None:
    w = stored
    await new_unit(w, "2", owner=None)
    await new_unit(w, "3")

    body = (await _upload(w, _lale_file(), update=False)).json()

    assert [r["action"] for r in body["rows"]] == ["skip", "skip", "skip", "create"]
    assert (body["update_existing"], body["update_count"], body["new_count"]) == (False, 0, 1)
    assert body["import_id"]


async def test_c06_var_olani_guncelle_malik_kaybolmaz_ve_geri_alinir(stored: World) -> None:
    w = stored
    await new_unit(w, "2", owner=None)
    await new_unit(w, "3")  # maliki Mehmet KAYA

    preview = await _upload(w, _lale_file(), update=True)

    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert [(r["display_name"], r["action"]) for r in body["rows"]] == [
        ("A-1", "update"),
        ("A-2", "update"),
        ("A-3", "unchanged"),
        ("A-4", "create"),
    ]
    assert body["rows"][0]["changes"] == [
        "gross_area",
        "land_share_numerator",
        "land_share_denominator",
        "owner_contact",
    ]
    assert body["rows"][1]["changes"] == ["floor", "usage", "owner", "tenant"]
    assert (body["update_count"], body["unchanged_count"], body["new_count"]) == (2, 1, 1)
    messages = [i["message"] for i in body["issues"]]
    assert any("farklı arsa payı paydaları var (765, 1.000)" in m for m in messages)
    conflict = next(i for i in body["issues"] if i["row_number"] == 4)
    assert conflict["column"] == "Malik Ad"
    assert "kayıtlı malik Mehmet KAYA" in conflict["message"]
    assert "Malik değişimi" in conflict["message"]
    assert body["land_share"] == {
        "file_sum": 90,
        "file_denominators": [765, 1000],
        "site_sum_after": 90,
        "site_denominator_after": 765,
        "mismatch": True,
    }

    confirmed = await w.post(f"/imports/units/{body['import_id']}/confirm")

    assert confirmed.status_code == 200, confirmed.text
    data = confirmed.json()["data"]
    assert (data["created_units"], data["updated_units"]) == (1, 2)
    assert (data["updated"], data["unchanged"], data["conflicts"]) == (
        ["A-1", "A-2"],
        ["A-3"],
        ["A-3"],
    )
    assert "2 kayıtlı bölüm güncellendi" in confirmed.json()["message"]
    a1, a2, a3 = [await _unit_by_number(w, n) for n in ("1", "2", "3")]
    assert (a1["gross_area"], a1["land_share_numerator"], a1["land_share_denominator"]) == (
        "120.00",
        40,
        1000,
    )
    assert a1["parties"][0]["person"]["phone"] == "+90 532 *** ** 33"
    assert (a2["floor"], a2["usage"]) == (2, "commercial")
    assert sorted((p["role"], p["person"]["full_name"]) for p in a2["parties"]) == [
        ("owner", "Ali ÇELİK"),
        ("tenant", "Elif DEMİR"),
    ]
    # Kiracılı bölüme malik eklendi: yalnız -M; kiracıya -K (elle eklemedeki kural)
    assert sorted((a["reference_code"], a["is_closed"]) for a in a2["accounts"]) == [
        ("A2-K", False),
        ("A2-M", False),
    ]
    assert [p["person"]["full_name"] for p in a3["parties"]] == ["Mehmet KAYA"]
    history = (await w.get(f"/units/{a1['id']}/attribute-history")).json()
    assert history[0]["effective_from"] == "2026-06-20"

    # 7 gün içinde geri alma: eski değerler, eklenen ilişki/hesap/kişi kaldırılır
    [batch] = (await w.get("/imports")).json()["items"]
    assert (batch["type"], batch["can_rollback"]) == ("units", True)
    rolled = await w.post(f"/imports/{batch['id']}/rollback")

    assert rolled.status_code == 200, rolled.text
    a1, a2 = await _unit_by_number(w, "1"), await _unit_by_number(w, "2")
    assert (a1["gross_area"], a1["land_share_numerator"]) == (None, None)
    assert a1["parties"][0]["person"]["phone"] is None
    assert (a2["floor"], a2["usage"], a2["parties"], a2["accounts"]) == (
        None,
        "residential",
        [],
        [],
    )
    history = (await w.get(f"/units/{a1['id']}/attribute-history")).json()
    assert len(history) == 2  # üzerine yazılmadı: ters satır eklendi
    assert (await w.get("/units", params={"q": "4"})).json()["total"] == 0


async def test_c06_sonradan_duzenlenen_bolumde_geri_alma_engellenir(stored: World) -> None:
    w = stored
    unit_id = await new_unit(w, "2", owner=None)
    body = (await _upload(w, xlsx(unit_row("A", "2", "ali çelik", floor=2)), update=True)).json()
    assert (await w.post(f"/imports/units/{body['import_id']}/confirm")).status_code == 200
    patched = await call(w, "PATCH", f"/units/{unit_id}", {"floor": 5})
    assert patched.status_code == 200

    [batch] = (await w.get("/imports")).json()["items"]
    rolled = await w.post(f"/imports/{batch['id']}/rollback")

    assert batch["can_rollback"] is False
    assert "sonradan yeniden düzenlendi" in batch["rollback_blocked_by"]
    assert rolled.status_code == 409
    assert rolled.json()["error"]["code"] == "rollback_blocked"


async def test_c06_onay_onizlemedeki_secimi_kullanir(stored: World) -> None:
    """Önizleme "atla" ile yapıldıysa onay kayıtlı bölümü güncellemez (seçim dosyayla saklanır)."""
    w = stored
    await new_unit(w, "2", owner=None)
    body = (
        await _upload(w, xlsx(unit_row("A", "2", "ali çelik"), unit_row("A", "5")), update=False)
    ).json()

    confirmed = (await w.post(f"/imports/units/{body['import_id']}/confirm")).json()["data"]

    assert (confirmed["skipped"], confirmed["updated_units"]) == (["A-2"], 0)
    assert (await _unit_by_number(w, "2"))["parties"] == []


# --- C-19: tablo modu --------------------------------------------------------------------


def _row(block: str, number: str, first: str, last: str, **extra: object) -> dict[str, object]:
    return {
        "block": block,
        "number": number,
        "owner_first_name": first,
        "owner_last_name": last,
        **extra,
    }


async def test_c19_tablo_onizleme_ve_kaydet(world: World) -> None:
    w = world
    rows = [
        _row("A", "1", "Ayşe", "Yılmaz", gross_area="95,5"),
        _row(
            "B", "7", "Can", "Demir", floor=3, land_share_numerator=10, land_share_denominator=1000
        ),
        _row("B", "", "Deniz", "Ak"),
        {},  # boş satır sessizce atlanır
    ]

    preview = await w.post("/units/table/preview", {"rows": rows})

    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert [(r["row_number"], r["display_name"], r["action"]) for r in body["rows"]] == [
        (1, "A-1", "update"),
        (2, "B-7", "create"),
    ]
    assert body["issues"] == [
        {
            "row_number": 3,
            "column": "Daire No",
            "message": "Daire No boş olamaz.",
            "severity": "error",
        }
    ]
    assert body["land_share"]["site_sum_after"] == 10
    assert (await w.get("/units")).json()["total"] == 1  # önizleme yazmaz

    saved = await w.post("/units/table", {"rows": rows})

    assert saved.status_code == 200, saved.text
    data = saved.json()["data"]
    assert (data["created_units"], data["updated_units"], data["error_count"]) == (1, 1, 1)
    assert [(r["row_number"], r["action"]) for r in data["rows"]] == [
        (1, "update"),
        (2, "create"),
        (3, "error"),
    ]
    assert "1 hatalı satır kaydedilmedi" in saved.json()["message"]
    assert (await _unit_by_number(w, "1"))["gross_area"] == "95.50"
    [batch] = (await w.get("/imports")).json()["items"]
    assert (batch["id"], batch["file_name"], batch["can_rollback"]) == (
        data["import_id"],
        "Tablo modu",
        True,
    )
    again = (await w.post("/units/table", {"rows": rows[:2]})).json()["data"]
    assert [r["action"] for r in again["rows"]] == ["unchanged", "unchanged"]
    assert again["import_id"] is None  # yazılan yok: geçmişe düşmez


async def test_c19_satir_siniri_yetki_ve_izolasyon(world: World) -> None:
    w = world
    too_many = await w.post("/units/table/preview", {"rows": [_row("A", "9", "A", "B")] * 501})
    accounting = await staff(w, "muhasebe@test.local", "Muhasebe")
    forbidden = await call(
        w, "POST", "/units/table", {"rows": [_row("A", "9", "Can", "Ak")]}, headers=accounting
    )
    manager = await staff(w, "yonetici2@test.local", "Yönetici")
    other = await call(
        w, "POST", "/units/table/preview", {"rows": [_row("A", "9", "Can", "Ak")]},
        headers=manager, slug=OTHER,
    )  # fmt: skip

    assert too_many.status_code == 422
    assert too_many.json()["error"]["code"] == "validation_error"
    assert forbidden.status_code == 403
    assert other.status_code == 404


# --- A-BB-01, A-BB-04 ------------------------------------------------------------------------


async def test_hane_sayisi_kiraci_ve_oturani_sayar(world: World) -> None:
    w = world
    for role, first in (("tenant", "Mehmet"), ("resident", "Zeynep")):
        added = await w.post(
            f"/units/{w.unit_id}/parties",
            {"role": role, "start_date": "2026-01-01", "person": {"first_name": first,
                                                                   "last_name": "Kaya"}},
        )  # fmt: skip
        assert added.status_code == 201, added.text
    member = await w.post(
        f"/units/{w.unit_id}/household",
        {"full_name": "Can Kaya", "phone": "+905320000001", "permissions": {}},
    )
    token = member.json()["data"]["invite_link"].removeprefix("/davet/")

    before = (await w.get(f"/units/{w.unit_id}/overview")).json()["household"]
    accepted = await w.api.post(
        f"/api/v1/public/invitations/{token}/accept",
        json={"phone": "0532 000 00 01", "kvkk_ack": True, "email": "can@test.local"},
    )
    after = (await w.get(f"/units/{w.unit_id}/overview")).json()["household"]

    assert before == 3  # kiracı + oturan + davetli hane üyesi (malik sayılmaz)
    assert accepted.status_code == 201, accepted.text
    assert after == 3  # kabulde oturan ilişkisi de açılır: aynı kişi bir kez sayılır


async def test_bolum_listesi_kullanim_suzgeci(world: World) -> None:
    w = world
    shop = await new_unit(w, "Z1")
    await call(w, "PATCH", f"/units/{shop}", {"usage": "commercial"})

    commercial = (await w.get("/units", params={"usage": "commercial"})).json()
    residential = (await w.get("/units", params={"usage": "residential"})).json()
    wrong = await w.get("/units", params={"usage": "villa"})

    assert [u["display_name"] for u in commercial["items"]] == ["A-Z1"]
    assert [u["display_name"] for u in residential["items"]] == ["A-1"]
    assert wrong.status_code == 422


# --- A-KS-02: sona erdirmeyi geri alma -------------------------------------------------------


async def _party(w: World, role: str, start: str, **person: object) -> dict[str, Any]:
    body: dict[str, Any] = {"role": role, "start_date": start}
    body.update(person or {"person": {"first_name": "Mehmet", "last_name": "Kaya"}})
    response = await w.post(f"/units/{w.unit_id}/parties", body)
    assert response.status_code == 201, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def _occupant_closed(w: World) -> bool:
    with scope(w):
        async with w.factory() as session:
            account = await session.get(LedgerAccount, uuid.UUID(w.account_id))
    assert account is not None
    return account.is_closed


async def test_kiraci_sona_erdirme_geri_alinir_malik_oturan_hesabi_yeniden_kapanir(
    world: World,
) -> None:
    w = world
    tenant = await _party(w, "tenant", "2026-03-01")
    assert [a["reference_code"] for a in tenant["closed_accounts"]] == ["A1-O"]
    party_id = tenant["party"]["id"]
    ended = await w.post(f"/units/{w.unit_id}/parties/{party_id}/end", {"end_date": "2026-06-10"})
    assert "A1-O" in ended.json()["message"]
    assert await _occupant_closed(w) is False  # çıkışta malik yeniden oturan

    undone = await w.post(
        f"/units/{w.unit_id}/parties/{party_id}/reinstate", {"reason": "yanlış daire"}
    )
    twice = await w.post(f"/units/{w.unit_id}/parties/{party_id}/reinstate")

    assert undone.status_code == 200, undone.text
    data = undone.json()["data"]
    assert (data["party"]["end_date"], data["previous_end_date"]) == (None, "2026-06-10")
    assert [a["reference_code"] for a in data["closed_accounts"]] == ["A1-O"]
    assert data["charges_after_end"] == 0
    assert "geri alındı" in undone.json()["message"]
    assert await _occupant_closed(w) is True
    assert twice.status_code == 422
    assert twice.json()["error"]["code"] == "party_not_ended"
    with scope(w):
        async with w.factory() as session:
            logged = (
                await session.scalars(
                    select(AuditLog).where(
                        AuditLog.entity == "unit_parties",
                        AuditLog.entity_id == uuid.UUID(party_id),
                        AuditLog.action == "update",
                    )
                )
            ).all()
    assert any(r.reason == "Sona erdirme geri alındı: yanlış daire" for r in logged)


async def test_malik_geri_alma_hisse_ve_sonraki_kayit_kurallari(world: World) -> None:
    w = world
    detail = (await w.get(f"/units/{w.unit_id}")).json()
    owner_party = detail["parties"][0]["id"]
    await w.post(f"/units/{w.unit_id}/parties/{owner_party}/end", {"end_date": "2026-06-01"})
    await _party(w, "owner", "2026-06-02", person={"first_name": "Veli", "last_name": "Can"})

    blocked = await w.post(f"/units/{w.unit_id}/parties/{owner_party}/reinstate")

    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "owner_shares_exceed"

    tenant = await _party(w, "tenant", "2026-01-01")
    tid = tenant["party"]["id"]
    person_id = tenant["party"]["person"]["id"]
    await w.post(f"/units/{w.unit_id}/parties/{tid}/end", {"end_date": "2026-06-05"})
    await _party(w, "tenant", "2026-06-15", person_id=person_id)
    again = await w.post(f"/units/{w.unit_id}/parties/{tid}/reinstate")

    assert again.status_code == 409
    assert again.json()["error"]["code"] == "party_already_active"


async def test_geri_alma_kapanmis_doneme_dusemez_yetki_ve_izolasyon(world: World) -> None:
    w = world
    tenant = await _party(w, "tenant", "2026-01-01")
    tid = tenant["party"]["id"]
    await w.post(f"/units/{w.unit_id}/parties/{tid}/end", {"end_date": "2026-04-30"})
    await set_period(w, 2026, 5, "locked")
    await set_period(w, 2026, 6, "locked")

    locked = await w.post(f"/units/{w.unit_id}/parties/{tid}/reinstate")
    accounting = await staff(w, "muhasebe@test.local", "Muhasebe")
    forbidden = await call(
        w, "POST", f"/units/{w.unit_id}/parties/{tid}/reinstate", {}, headers=accounting
    )
    other = await call(w, "POST", f"/units/{w.unit_id}/parties/{tid}/reinstate", {}, slug=OTHER)

    assert locked.status_code == 422
    assert locked.json()["error"]["code"] == "period_locked"
    assert forbidden.status_code == 403
    assert other.status_code == 404


# --- A-KS-05: kişi ayrıntısı ---------------------------------------------------------------


async def test_kisi_ayrintisi_bolumler_roller_araclar(world: World) -> None:
    w = world
    await call(w, "PATCH", f"/people/{w.person_id}", {"phone": "0532 111 22 33"})
    vehicle = await w.post(
        "/vehicles", {"unit_id": w.unit_id, "plate": "34 abc 123", "owner_person_id": w.person_id}
    )
    assert vehicle.status_code == 201, vehicle.text

    detail = await w.get(f"/people/{w.person_id}")
    hr = await staff(w, "ik@test.local", "İK Sorumlusu")
    hr_view = (await call(w, "GET", f"/people/{w.person_id}", headers=hr)).json()
    security = await staff(w, "guvenlik@test.local", "Güvenlik")
    forbidden = await call(w, "GET", f"/people/{w.person_id}", headers=security)
    other = await call(w, "GET", f"/people/{w.person_id}", slug=OTHER)
    missing = await w.get(f"/people/{uuid.uuid4()}")

    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert (body["full_name"], body["phone"], body["current_roles"]) == (
        "Ayşe YILMAZ",
        "+90 532 *** ** 33",
        ["owner"],
    )
    assert [(u["unit_name"], u["role"], u["is_current"]) for u in body["units"]] == [
        ("A-1", "owner", True)
    ]
    assert [v["plate_display"] for v in body["vehicles"]] == ["34 ABC 123"]
    assert [a["reference_code"] for a in body["accounts"]] == ["A1-M", "A1-O"]
    assert body["has_login"] is False
    assert (hr_view["units"], hr_view["vehicles"], hr_view["phone"]) == (None, None, None)
    assert forbidden.status_code == 403
    assert other.status_code == 404
    assert missing.status_code == 404


# --- A-AR-01/02/03: araç sahibi ve plaka -----------------------------------------------------


async def test_arac_sahibi_bolumun_tarafi_olmali_plaka_ve_sahip_degisir(world: World) -> None:
    w = world
    tenant = await _party(w, "tenant", "2026-01-01")
    tenant_id = tenant["party"]["person"]["id"]
    stranger = (await w.post("/people", {"first_name": "Yabancı", "last_name": "Kişi"})).json()
    stranger_id = stranger["data"]["id"]

    # A-AR-03: kiracılı dairenin maliki de sahip olabilir
    created = await w.post(
        "/vehicles", {"unit_id": w.unit_id, "plate": "34ABC123", "owner_person_id": w.person_id}
    )
    refused = await w.post(
        "/vehicles", {"unit_id": w.unit_id, "plate": "34ABC124", "owner_person_id": stranger_id}
    )
    assert created.status_code == 201, created.text
    assert refused.status_code == 422
    assert refused.json()["error"]["fields"] == {
        "owner_person_id": refused.json()["error"]["fields"]["owner_person_id"]
    }
    assert refused.json()["error"]["code"] == "owner_not_party"
    vehicle_id = created.json()["data"]["id"]

    changed = await call(
        w, "PATCH", f"/vehicles/{vehicle_id}", {"plate": "34 xyz 99", "owner_person_id": tenant_id}
    )
    bad_owner = await call(w, "PATCH", f"/vehicles/{vehicle_id}", {"owner_person_id": stranger_id})
    bad_plate = await call(w, "PATCH", f"/vehicles/{vehicle_id}", {"plate": "XYZ"})
    reset = await call(w, "PATCH", f"/vehicles/{vehicle_id}", {"owner_person_id": None})

    assert changed.status_code == 200, changed.text
    data = changed.json()["data"]
    assert (data["plate"], data["owner_name"]) == ("34XYZ99", "Mehmet KAYA")
    assert bad_owner.json()["error"]["code"] == "owner_not_party"
    assert bad_plate.status_code == 422
    assert reset.json()["data"]["owner_person_id"] == tenant_id  # sistem: önce kiracı

    other_unit = await new_unit(w, "2")
    elsewhere = await w.post("/vehicles", {"unit_id": other_unit, "plate": "06 AB 1234"})
    assert elsewhere.status_code == 201
    clash = await call(w, "PATCH", f"/vehicles/{vehicle_id}", {"plate": "06AB1234"})
    forced = await call(w, "PATCH", f"/vehicles/{vehicle_id}", {"plate": "06AB1234", "force": True})

    assert clash.status_code == 409
    assert clash.json()["error"]["code"] == "plate_active_elsewhere"
    assert forced.status_code == 200
