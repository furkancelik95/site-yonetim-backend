"""Test notları (Aralık 2026) — #98 tahakkuk ve işletme projesi, #99 gider (gerçek PostgreSQL).

- C-11: geçmişte kalan varsayılan son ödeme ileri alınır, kayıt hatayla dönmez.
- C-10: başlangıç ayı — yıllık tutar kalan aylara bölünür, öncesinde kesim yok.
- B-IP-03 / B-IP-04: revizyon yeni sürüm açar (kalemler taşınır), red gerekçesi zorunlu.
- C-05 / A-FN-05: kalem yalnız seçili (asansörlü) bloklara dağıtılır, kuruş kaybolmaz.
- A-FN-06: gider listesi/Excel ay ve tarih aralığı süzgeci.
- B-GD-03 / B-GD-05: gider ↔ tedarikçi kartı ↔ sözleşme; tedarikçi araması ve kategori süzgeci.
- A-BG-02: ayın gider toplamı kategori kırılımıyla; gelir-gider raporunda aylık kırılım.
"""

import io
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from openpyxl import load_workbook

from tests.integration.finance_world import World, finalized_plan, item_body, post_run
from tests.integration.helpers import add_site_membership, create_user, login_headers


async def _headers(w: World, email: str, role: str, site_id: uuid.UUID | None = None) -> Any:
    user = await create_user(w.factory, email)
    await add_site_membership(w.factory, site_id or w.site_id, user.id, role)
    return await login_headers(w.api, email)


async def _plan(w: World, **body: Any) -> dict[str, Any]:
    response = await w.post("/budget-plans", {"fiscal_year": 2026, "name": "2026 Projesi", **body})
    assert response.status_code == 201, response.text
    return dict(response.json()["data"])


async def _patch(w: World, path: str, body: object, **kw: Any) -> httpx2.Response:
    headers = kw.get("headers", w.headers)
    return await w.api.patch(w.url(path), json=body, headers=headers)


def _error(response: httpx2.Response, status: int) -> dict[str, Any]:
    assert response.status_code == status, response.text
    return dict(response.json()["error"])


# --- C-11: varsayılan son ödeme ---------------------------------------------------------


async def test_c11_gecmiste_kalan_varsayilan_vade_ileri_alinir(world: World) -> None:
    world.set_today(date(2026, 11, 17))
    await finalized_plan(world)
    preview = (await world.get("/charge-runs/preview", params={"charge_date": "2026-11-01"})).json()
    assert (preview["due_date"], preview["due_date_shifted"], preview["default_due_date"]) == (
        "2026-12-10",
        True,
        "2026-11-10",
    )
    assert preview["due_date_note"] == (
        "Varsayılan son ödeme tarihi 10.11.2026 bugünden önce kaldığı için vade günü kuralıyla "
        "10.12.2026 tarihine alındı."
    )

    # Ekran önizlemenin tarihini gönderir: kayıt hatasız, vade ileri alınmış tarih.
    posted = await world.post(
        "/charge-runs", {"charge_date": "2026-11-01", "due_date": preview["due_date"]}
    )
    assert posted.status_code == 201, posted.text
    assert posted.json()["data"]["due_date"] == "2026-12-10"

    # Elle verilen tarihe dokunulmaz; gelecek dönemde ileri alma yok.
    explicit = await world.get(
        "/charge-runs/preview", params={"charge_date": "2026-11-01", "due_date": "2026-11-12"}
    )
    assert (explicit.json()["due_date"], explicit.json()["due_date_shifted"]) == (
        "2026-11-12",
        False,
    )
    december = (await world.get("/charge-runs/preview")).json()
    assert (december["period"], december["due_date"], december["due_date_shifted"]) == (
        "12/2026",
        "2026-12-10",
        False,
    )
    assert december["default_due_date"] is None


# --- C-10: başlangıç ayı -----------------------------------------------------------------


async def test_c10_yil_ortasi_baslangic_kalan_aylara_boler(world: World) -> None:
    plan = await _plan(world, start_month=7)
    assert plan["start_month"] == 7
    added = await world.post(
        f"/budget-plans/{plan['id']}/items",
        item_body(world, name="Personel", annual_amount="60000"),
    )
    item = added.json()["data"]["items"][0]
    assert (item["annual_amount"], item["period_amount"]) == ("60000.00", "10000.00")

    # Taslakta başlangıç ayı değiştirilebilir; tutar yeniden bölünür.
    patched = await _patch(world, f"/budget-plans/{plan['id']}", {"start_month": 9})
    assert patched.status_code == 200, patched.text
    assert patched.json()["data"]["items"][0]["period_amount"] == "15000.00"
    assert "kalan 4 aya" in patched.json()["message"]
    bad = await _patch(world, f"/budget-plans/{plan['id']}", {"start_month": 13})
    assert bad.status_code == 422
    await _patch(world, f"/budget-plans/{plan['id']}", {"start_month": 7})

    await world.post(f"/budget-plans/{plan['id']}/notify", {"notified_on": "2026-06-01"})
    assert (await world.post(f"/budget-plans/{plan['id']}/finalize")).status_code == 200
    locked = await _patch(world, f"/budget-plans/{plan['id']}", {"start_month": 8})
    assert _error(locked, 409)["code"] == "budget_not_editable"

    june = (await world.get("/charge-runs/preview", params={"charge_date": "2026-06-01"})).json()
    assert (june["total_amount"], june["charge_count"], june["not_due_items"]) == (
        "0.00",
        0,
        ["Personel"],
    )
    assert _error(await post_run(world, "2026-06-01"), 409)["code"] == "nothing_to_charge"
    july = (await world.get("/charge-runs/preview", params={"charge_date": "2026-07-01"})).json()
    assert july["total_amount"] == "10000.00"
    assert july["item_totals"][0]["distributed"] == "10000.00"


# --- B-IP-04: red --------------------------------------------------------------------------


async def test_b_ip_04_red_gerekcesi_zorunlu(world: World) -> None:
    plan = await _plan(world)
    pid = plan["id"]
    await world.post(f"/budget-plans/{pid}/items", item_body(world))
    missing = await world.post(f"/budget-plans/{pid}/reject", {"reason": "mistake"})
    assert missing.status_code == 422
    short = await world.post(f"/budget-plans/{pid}/reject", {"reason": "mistake", "note": "  a  "})
    assert _error(short, 422)["fields"] == {"note": "Red gerekçesini 3–500 karakterle açıklayın."}

    await world.post(f"/budget-plans/{pid}/notify", {"notified_on": "2026-06-18"})
    rejected = await world.post(
        f"/budget-plans/{pid}/reject",
        {"reason": "resident_objection", "note": "Malik itirazı: asansör payı fazla"},
    )
    assert rejected.status_code == 200, rejected.text
    data = rejected.json()["data"]
    assert (data["status"], data["rejected_on"], data["rejection_reason"]) == (
        "rejected",
        "2026-06-20",
        "resident_objection",
    )
    assert data["rejection_note"] == "Malik itirazı: asansör payı fazla"
    assert data["item_count"] == 1  # kalemler yerinde
    assert "sakin itirazı" in rejected.json()["message"]

    again = await world.post(f"/budget-plans/{pid}/reject", {"reason": "other", "note": "Tekrar"})
    assert _error(again, 409)["code"] == "budget_not_rejectable"
    assert (await world.post(f"/budget-plans/{pid}/finalize")).status_code == 409
    edit = await world.post(f"/budget-plans/{pid}/items", item_body(world))
    assert _error(edit, 409)["code"] == "budget_not_editable"

    finalized = await finalized_plan(world)
    refused = await world.post(
        f"/budget-plans/{finalized}/reject", {"reason": "wrong_entry", "note": "Yanlış tutar"}
    )
    assert "revize edin" in _error(refused, 409)["message"]


# --- B-IP-03: revizyon -----------------------------------------------------------------


async def test_b_ip_03_revizyon_yeni_surum_kalemler_tasinir(world: World) -> None:
    old = await finalized_plan(
        world,
        item_body(world),
        item_body(
            world,
            name="Asansör",
            annual_amount="2400",
            scope_kind="blocks",
            scope_block_ids=[world.lookups["block"]],
            sort_order=2,
        ),
    )
    run = (await post_run(world, "2026-06-01")).json()["data"]

    revised = await world.post(f"/budget-plans/{old}/revise", {"name": "2026 Projesi (revize)"})
    assert revised.status_code == 201, revised.text
    new = revised.json()["data"]
    assert (new["status"], new["version"], new["previous_plan_id"], new["name"]) == (
        "draft",
        2,
        old,
        "2026 Projesi (revize)",
    )
    assert revised.json()["message"] == (
        "'2026 Projesi' revize edildi: sürüm 2 taslak olarak açıldı, 2 kalem taşındı. Tebliğ ve "
        "itiraz süreci baştan başlar. Eski sürüm kesinleşmiş kalır; yenisi kesinleşene kadar "
        "tahakkuklar ondan kesilir."
    )
    old_detail = (await world.get(f"/budget-plans/{old}")).json()

    def shape(items: list[dict[str, Any]]) -> list[tuple[Any, ...]]:
        return [
            (i["name"], i["annual_amount"], i["frequency"], i["scope_kind"], i["scope_block_ids"],
             i["allocation_rule_id"], i["charge_type_id"], i["sort_order"])
            for i in items
        ]  # fmt: skip

    assert shape(new["items"]) == shape(old_detail["items"])
    assert {i["id"] for i in new["items"]}.isdisjoint({i["id"] for i in old_detail["items"]})
    assert (old_detail["status"], old_detail["next_plan_id"]) == ("finalized", new["id"])
    assert (await world.get("/budget-plans/current")).json()["id"] == old  # eski hâlâ geçerli

    twice = await world.post(f"/budget-plans/{old}/revise")
    assert _error(twice, 409)["code"] == "budget_already_revised"
    draft = await world.post(f"/budget-plans/{new['id']}/revise")
    assert "Taslak proje doğrudan düzenlenebilir" in _error(draft, 409)["message"]

    # Yeni sürüm baştan: tebliğ → itiraz → kesinleşme; tebliğ edilmişken revize edilemez.
    first = new["items"][0]["id"]
    await world.api.put(
        world.url(f"/budget-plans/{new['id']}/items/{first}"),
        json=item_body(world, annual_amount="24000"),
        headers=world.headers,
    )
    await world.post(f"/budget-plans/{new['id']}/notify", {"notified_on": "2026-06-20"})
    notified = await world.post(f"/budget-plans/{new['id']}/revise")
    assert "yalnız kesinleştikten" in _error(notified, 409)["message"]
    world.set_today(date(2026, 6, 28))
    assert (await world.post(f"/budget-plans/{new['id']}/finalize")).status_code == 200
    plans = {p["id"]: p for p in (await world.get("/budget-plans")).json()["items"]}
    assert (plans[old]["status"], plans[new["id"]]["status"]) == ("superseded", "finalized")
    assert plans[old]["next_plan_id"] == new["id"]
    superseded = await world.post(f"/budget-plans/{old}/revise")
    assert _error(superseded, 409)["code"] == "budget_already_revised"

    # Eski projeden kesilmiş tahakkuk dokunulmadan kalır; yeni dönem yeni sürümden.
    kept = (await world.get(f"/charge-runs/{run['id']}")).json()
    assert (kept["status"], kept["total_amount"]) == ("posted", run["total_amount"])
    july = (await world.get("/charge-runs/preview", params={"charge_date": "2026-07-01"})).json()
    assert july["budget_plan"]["id"] == new["id"]
    assert july["total_amount"] == "2200.00"  # 24.000/12 + 2.400/12


async def test_b_ip_03_reddedilen_proje_revize_edilir(world: World) -> None:
    plan = await _plan(world, start_month=4)
    await world.post(f"/budget-plans/{plan['id']}/items", item_body(world))
    await world.post(
        f"/budget-plans/{plan['id']}/reject", {"reason": "wrong_entry", "note": "Tutar hatalı"}
    )
    revised = await world.post(f"/budget-plans/{plan['id']}/revise", {"start_month": 6})
    data = revised.json()["data"]
    assert (data["status"], data["version"], data["start_month"], data["item_count"]) == (
        "draft",
        2,
        6,
        1,
    )
    assert data["rejection_reason"] is None
    assert "Eski sürüm" not in revised.json()["message"]


# --- C-05 / A-FN-05: kalem yalnız seçili bloklara ------------------------------------------


async def test_kalem_yalniz_asansorlu_bloklara_asansorsuz_blok_pay_almaz(world: World) -> None:
    lift = (await world.post("/blocks", {"name": "B", "has_elevator": True})).json()["data"]
    assert lift["has_elevator"] is True
    for number, surname in (("1", "Bir"), ("2", "İki"), ("3", "Üç")):
        unit = (await world.post("/units", {"block_id": lift["id"], "number": number})).json()
        party = await world.post(
            f"/units/{unit['data']['id']}/parties",
            {
                "role": "owner",
                "start_date": "2020-01-01",
                "person": {"first_name": "Malik", "last_name": surname},
            },
        )
        assert party.status_code == 201, party.text
    blocks = (await world.get("/blocks", params={"page_size": 50})).json()["items"]
    elevator_ids = [b["id"] for b in blocks if b["has_elevator"]]
    assert elevator_ids == [lift["id"]]
    await finalized_plan(
        world,
        item_body(
            world,
            name="Asansör bakımı",
            annual_amount="12000",
            scope_kind="blocks",
            scope_block_ids=elevator_ids,
        ),
    )
    preview = (await world.get("/charge-runs/preview", params={"charge_date": "2026-06-01"})).json()
    charges = preview["charges"]["items"]
    assert sorted(c["unit_name"] for c in charges) == ["B-1", "B-2", "B-3"]  # A-1 pay almaz
    assert sorted(Decimal(c["amount"]) for c in charges) == [
        Decimal("333.33"),
        Decimal("333.33"),
        Decimal("333.34"),
    ]
    [total] = preview["item_totals"]
    assert (total["amount"], total["distributed"], preview["total_amount"]) == ("1000.00",) * 3


# --- Yetki ve izolasyon: proje uçları -----------------------------------------------------


async def test_proje_uclari_yetki_ve_site_izolasyonu(world: World) -> None:
    plan = await _plan(world)
    pid = plan["id"]
    board = await _headers(world, "kurul@test.local", "Yönetim Kurulu Üyesi")
    assert (
        await world.api.get(world.url(f"/budget-plans/{pid}"), headers=board)
    ).status_code == 200
    reject = {"reason": "mistake", "note": "Sehven açıldı"}
    for method, path, body in (
        ("POST", f"/budget-plans/{pid}/reject", reject),
        ("POST", f"/budget-plans/{pid}/revise", {}),
        ("PATCH", f"/budget-plans/{pid}", {"start_month": 3}),
    ):
        denied = await world.api.request(method, world.url(path), json=body, headers=board)
        assert denied.status_code == 403, (path, denied.text)
        stranger = await _headers(world, f"{uuid.uuid4().hex[:8]}@test.local", "Yönetici",
                                  world.other_site_id)  # fmt: skip
        hidden = await world.api.request(method, world.url(path), json=body, headers=stranger)
        assert hidden.status_code == 404, (path, hidden.text)
    # Başka sitenin projesi bu sitenin adresinden görünmez.
    other = await world.api.post(
        world.url("/budget-plans", "yildiz-sitesi"),
        json={"fiscal_year": 2026, "name": "Yıldız"},
        headers=world.headers,
    )
    foreign = other.json()["data"]["id"]
    assert (await world.post(f"/budget-plans/{foreign}/reject", reject)).status_code == 404
    assert (await world.post(f"/budget-plans/{foreign}/revise")).status_code == 404


# --- #99 Gider ---------------------------------------------------------------------------


async def _expense(w: World, amount: str, day: str, **extra: str) -> httpx2.Response:
    form = {
        "expense_category_id": extra.pop("category", w.lookups["category"]),
        "description": extra.pop("description", "Asansör bakımı"),
        "amount": amount,
        "date": day,
        **extra,
    }
    headers = {**w.headers, "Idempotency-Key": str(uuid.uuid4())}
    return await w.api.post(w.url("/expenses"), data=form, headers=headers)


async def _vendor(w: World, name: str, tax: str, category: str | None = None) -> str:
    response = await w.post("/vendors", {"name": name, "tax_no": tax, "category": category})
    assert response.status_code == 201, response.text
    return str(response.json()["data"]["id"])


async def test_a_fn_06_gider_ay_ve_tarih_araligi_suzgeci(world: World) -> None:
    for amount, day in (("100.00", "2026-05-10"), ("200.00", "2026-06-05"),
                        ("300.00", "2026-06-15")):  # fmt: skip
        assert (await _expense(world, amount, day)).status_code == 201

    june = (await world.get("/expenses", params={"year": 2026, "month": 6})).json()
    assert [e["amount"] for e in june["items"]] == ["300.00", "200.00"]
    assert june["summary"]["total"] == "500.00"
    window = await world.get(
        "/expenses", params={"date_from": "2026-06-10", "date_to": "2026-06-20"}
    )
    assert [e["amount"] for e in window.json()["items"]] == ["300.00"]
    assert window.json()["summary"]["total"] == "300.00"
    year = (await world.get("/expenses", params={"year": 2026})).json()
    assert year["summary"]["total"] == "600.00"

    no_year = await world.get("/expenses", params={"month": 6})
    assert _error(no_year, 422)["fields"] == {"month": "Ay süzgeci için yıl da seçin."}
    reversed_range = await world.get(
        "/expenses", params={"date_from": "2026-06-20", "date_to": "2026-06-01"}
    )
    assert "date_to" in _error(reversed_range, 422)["fields"]

    export = await world.get("/expenses/export.xlsx", params={"year": 2026, "month": 6})
    assert export.status_code == 200
    assert 'filename="giderler-2026-06.xlsx"' in export.headers["content-disposition"]
    sheet = load_workbook(io.BytesIO(export.content)).active
    assert sheet is not None
    assert sheet.max_row == 3  # başlık + iki gider
    ranged = await world.get(
        "/expenses/export.xlsx", params={"date_from": "2026-06-10", "date_to": "2026-06-20"}
    )
    assert 'giderler-2026-06-10_2026-06-20.xlsx"' in ranged.headers["content-disposition"]


async def test_b_gd_03_tedarikci_arama_kategori_ve_gider_baglantisi(world: World) -> None:
    yunus = await _vendor(world, "Yunus Emre Asansör", "1000000001", "Asansör Bakım")
    await _vendor(world, "Yuvam Mobilya", "1000000002", "Mobilya")
    await _vendor(world, "Kuyumcu Ali", "1000000003", "asansör bakım")
    await _vendor(world, "Ilık Su Tesisat", "1000000004", "Tesisat")

    found = (await world.get("/vendors", params={"q": "YU"})).json()["items"]
    assert [v["name"] for v in found] == ["Yunus Emre Asansör", "Yuvam Mobilya", "Kuyumcu Ali"]
    folded = (await world.get("/vendors", params={"q": "ılık"})).json()["items"]
    assert [v["name"] for v in folded] == ["Ilık Su Tesisat"]
    by_category = (await world.get("/vendors", params={"category": "ASANSÖR  bakım"})).json()
    assert sorted(v["name"] for v in by_category["items"]) == ["Kuyumcu Ali", "Yunus Emre Asansör"]
    assert by_category["total"] == 2
    categories = (await world.get("/vendors/categories")).json()
    assert [(c["name"], c["count"]) for c in categories] == [
        ("Asansör Bakım", 2),
        ("Mobilya", 1),
        ("Tesisat", 1),
    ]

    linked = await _expense(world, "450.00", "2026-06-10", vendor_id=yunus, vendor="yanlış ad")
    assert linked.status_code == 201, linked.text
    data = linked.json()["data"]
    assert (data["vendor_id"], data["vendor"], data["contract_id"]) == (
        yunus,
        "Yunus Emre Asansör",
        None,
    )
    legacy = (await _expense(world, "50.00", "2026-06-10", vendor="Serbest Firma")).json()["data"]
    assert (legacy["vendor"], legacy["vendor_id"]) == ("Serbest Firma", None)
    filtered = (await world.get("/expenses", params={"vendor_id": yunus})).json()
    assert [e["id"] for e in filtered["items"]] == [data["id"]]

    unknown = await _expense(world, "10.00", "2026-06-10", vendor_id=str(uuid.uuid4()))
    assert _error(unknown, 422)["fields"] == {"vendor_id": "Tedarikçi bulunamadı."}
    foreign = await world.api.post(
        world.url("/vendors", "yildiz-sitesi"),
        json={"name": "Yabancı Firma", "tax_no": "2000000001"},
        headers=world.headers,
    )
    other_card = foreign.json()["data"]["id"]
    crossed = await _expense(world, "10.00", "2026-06-10", vendor_id=other_card)
    assert _error(crossed, 422)["fields"] == {"vendor_id": "Tedarikçi bulunamadı."}


async def test_b_gd_05_sozlesmeli_gider_tedarikci_tutarliligi(world: World) -> None:
    yunus = await _vendor(world, "Yunus Emre Asansör", "1000000001")
    yuvam = await _vendor(world, "Yuvam Mobilya", "1000000002")
    contract_body = {
        "subject": "Asansör bakım sözleşmesi",
        "category": "maintenance",
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "amount": "1500.00",
        "period": "monthly",
        "notice_days": 30,
    }
    created = await world.post("/contracts", {**contract_body, "vendor_id": yunus})
    assert created.status_code == 201, created.text
    contract = created.json()["data"]
    assert (contract["vendor"], contract["vendor_id"]) == ("Yunus Emre Asansör", yunus)
    bad_card = await world.post("/contracts", {**contract_body, "vendor_id": str(uuid.uuid4())})
    assert _error(bad_card, 422)["fields"] == {"vendor_id": "Tedarikçi kartı bulunamadı."}
    plain = (await world.post("/contracts", {**contract_body, "vendor": "Eski Firma"})).json()
    listed = (await world.get("/contracts", params={"vendor_id": yunus})).json()
    assert [c["id"] for c in listed] == [contract["id"]]

    auto = await _expense(world, "1500.00", "2026-06-10", contract_id=contract["id"])
    assert auto.status_code == 201, auto.text
    data = auto.json()["data"]
    assert (data["contract_id"], data["vendor_id"], data["vendor"]) == (
        contract["id"],
        yunus,
        "Yunus Emre Asansör",
    )
    same = await _expense(
        world, "1500.00", "2026-06-11", contract_id=contract["id"], vendor_id=yunus
    )
    assert same.status_code == 201
    mismatch = await _expense(
        world, "1500.00", "2026-06-12", contract_id=contract["id"], vendor_id=yuvam
    )
    assert _error(mismatch, 422)["fields"] == {
        "vendor_id": "Seçilen sözleşme Yunus Emre Asansör tedarikçisine bağlı; tedarikçi olarak "
        "sözleşmenin firmasını seçin ya da tedarikçiyi boş bırakın."
    }
    no_card = (
        await _expense(world, "80.00", "2026-06-12", contract_id=plain["data"]["id"])
    ).json()["data"]
    assert (no_card["vendor"], no_card["vendor_id"]) == ("Eski Firma", None)
    missing = await _expense(world, "80.00", "2026-06-12", contract_id=str(uuid.uuid4()))
    assert _error(missing, 422)["fields"] == {"contract_id": "Sözleşme bulunamadı."}

    correction = await world.post(
        f"/expenses/{data['id']}/reverse",
        {"reason": "Mükerrer giriş"},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    fixed = correction.json()["data"]
    assert (fixed["vendor_id"], fixed["contract_id"], fixed["amount"]) == (
        yunus,
        contract["id"],
        "-1500.00",
    )
    by_contract = (await world.get("/expenses", params={"contract_id": contract["id"]})).json()
    assert by_contract["summary"]["total"] == "1500.00"  # geri alınan ve düzeltme toplama girmez


async def test_a_bg_02_ayin_gider_toplami_kategori_kirilimiyla(world: World) -> None:
    categories = (await world.get("/expense-categories")).json()
    first, second = categories[0], categories[1]
    await _expense(world, "100.00", "2026-05-20")
    await _expense(world, "300.00", "2026-06-02", category=second["id"])
    await _expense(world, "100.00", "2026-06-03")
    reverted = (await _expense(world, "999.00", "2026-06-04")).json()["data"]
    await world.post(
        f"/expenses/{reverted['id']}/reverse",
        {"reason": "Yanlış kayıt"},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )

    month = (await world.get("/expenses/month-summary")).json()  # bugün: 20.06.2026
    assert (month["year"], month["month"], month["period"], month["total"]) == (
        2026,
        6,
        "06/2026",
        "400.00",
    )
    assert [(c["name"], c["total"], c["count"]) for c in month["by_category"]] == [
        (second["name"], "300.00", 1),
        (first["name"], "100.00", 1),
    ]
    may = (await world.get("/expenses/month-summary", params={"year": 2026, "month": 5})).json()
    assert (may["total"], len(may["by_category"])) == ("100.00", 1)

    report = (await world.get("/reports/income-expense", params={"year": 2026})).json()
    june = report["months"][5]
    assert (june["month"], june["expense"]) == (6, "400.00")
    assert [(c["name"], c["amount"], c["share"]) for c in june["categories"]] == [
        (second["name"], "300.00", "75.00"),
        (first["name"], "100.00", "25.00"),
    ]
    assert report["months"][0]["categories"] == []
    export = await world.get("/reports/income-expense/export.xlsx", params={"year": 2026})
    book = load_workbook(io.BytesIO(export.content))
    rows = list(book["Aylık Kategori"].iter_rows(min_row=2, values_only=True))
    assert [(r[0], r[1]) for r in rows] == [
        ("05/2026", first["name"]),
        ("06/2026", second["name"]),
        ("06/2026", first["name"]),
    ]


async def test_gider_uclari_yetki_ve_site_izolasyonu(world: World) -> None:
    guard = await _headers(world, "guvenlik@test.local", "Güvenlik")
    for path in ("/expenses/month-summary", "/vendors/categories"):
        assert (await world.api.get(world.url(path), headers=guard)).status_code == 403, path
    stranger = await _headers(world, "yabanci@test.local", "Yönetici", world.other_site_id)
    for path in ("/expenses/month-summary", "/vendors/categories", "/expenses?month=6&year=2026"):
        assert (await world.api.get(world.url(path), headers=stranger)).status_code == 404, path
    board = await _headers(world, "kurul@test.local", "Yönetim Kurulu Üyesi")
    card = await _vendor(world, "Yunus Emre Asansör", "1000000001")
    form = {
        "expense_category_id": world.lookups["category"],
        "description": "Bakım",
        "amount": "10.00",
        "date": "2026-06-10",
        "vendor_id": card,
    }
    denied = await world.api.post(world.url("/expenses"), data=form, headers=board)
    assert denied.status_code == 403
    # Başka sitenin gideri bu sitenin ay özetine karışmaz; bu sitenin kartı orada kullanılamaz.
    other_url = world.url("/expense-categories", "yildiz-sitesi")
    other_category = (await world.api.get(other_url, headers=world.headers)).json()[0]["id"]
    idem = {**world.headers, "Idempotency-Key": str(uuid.uuid4())}
    other_form = {**form, "expense_category_id": other_category}
    crossed = await world.api.post(
        world.url("/expenses", "yildiz-sitesi"), data=other_form, headers=idem
    )
    assert _error(crossed, 422)["fields"] == {"vendor_id": "Tedarikçi bulunamadı."}
    del other_form["vendor_id"]
    idem = {**world.headers, "Idempotency-Key": str(uuid.uuid4())}
    plain = await world.api.post(
        world.url("/expenses", "yildiz-sitesi"), data=other_form, headers=idem
    )
    assert plain.status_code == 201, plain.text
    summary = (await world.get("/expenses/month-summary")).json()
    assert (summary["total"], summary["by_category"]) == ("0.00", [])


@pytest.mark.parametrize("month", ["0", "13"])
async def test_gecersiz_ay_reddedilir(world: World, month: str) -> None:
    response = await world.get("/expenses", params={"year": 2026, "month": month})
    assert response.status_code == 422
