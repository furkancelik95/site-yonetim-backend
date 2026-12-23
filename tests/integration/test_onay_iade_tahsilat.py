"""#97 onay akışı ve iade (A-FN-01..04), #100 C-21 bölüm bazında tek tahsilat ve C-18 cari
ekstre PDF'i — gerçek PostgreSQL.

Kurgu `finance_world`: Aksu Konakları, A-1 bölümü; malik Ayşe YILMAZ aynı zamanda oturuyor
(malik `A1-M` + oturan `A1-O` hesabı). Yönetici Kerem YILDIRIM. Bugün 20.06.2026.
"""

import asyncio
import uuid
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from site_yonetim.db.tenancy import site_scope
from site_yonetim.models.approvals import ApprovalRequest
from tests.integration.finance_world import World, finalized_plan, item_body, post_run
from tests.integration.p02_helpers import OTHER, call, new_unit, resident, staff
from tests.integration.test_refunds import pay, refund
from tests.pdf_text import read

RULE: dict[str, Any] = {
    "remind_after_days": 2,
    "escalate_after_days": 5,
    "effective_from": "2026-06-20",
}


async def add_rule(w: World, action: str, steps: list[dict[str, Any]], **extra: Any) -> None:
    response = await w.post(
        "/approval-rules", {"action_type": action, "steps": steps, **RULE, **extra}
    )
    assert response.status_code == 201, response.text


def manager_step(**quorum: Any) -> list[dict[str, Any]]:
    return [{"roles": ["Yönetici"], "quorum": "any", **quorum}]


async def credit_250(w: World) -> None:
    await finalized_plan(w)
    await post_run(w)
    await pay(w, "1250.00")
    assert await w.balance() == Decimal("-250.00")


async def open_requests(w: World) -> int:
    with site_scope(w.site_id):
        async with w.factory() as session:
            count = await session.scalar(
                select(func.count())
                .select_from(ApprovalRequest)
                .where(ApprovalRequest.status == "pending")
            )
    return int(count or 0)


# --- A-FN-02/03: onaycısı olmayan talep açılmaz; karar verilemeyince neden döner -----------


async def test_talebi_acan_adimin_tek_onaycisiysa_talep_acilmaz(world: World) -> None:
    w = world
    await credit_250(w)
    await add_rule(w, "refund", manager_step())  # sitede tek Yönetici: talebi açan

    response = await refund(w, "100.00")

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "no_eligible_approver"
    assert error["message"] == (
        "1. onay adımını (Yönetici) onaylayacak başka kullanıcı yok; talebi açan kendi talebini "
        "onaylayamaz. Onay kuralını ya da rol atamalarını düzenleyin."
    )
    assert await open_requests(w) == 0  # sessizce kimsenin kutusuna düşmeyen talep yok
    assert await w.balance() == Decimal("-250.00")

    await staff(w, "onayci@test.local", "Yönetici")
    assert (await refund(w, "100.00")).status_code == 202


async def test_gereken_onay_sayisi_talep_acan_cikinca_karsilanmiyorsa(world: World) -> None:
    w = world
    await credit_250(w)
    await staff(w, "onayci@test.local", "Yönetici")
    await add_rule(w, "refund", manager_step(quorum="count", count=2))  # 2 Yönetici var

    response = await refund(w, "100.00")

    assert response.status_code == 409
    assert response.json()["error"]["message"] == (
        "1. onay adımı (Yönetici) 2 onay istiyor ama talebi açan dışında 1 onaycı var. Onay "
        "kuralını ya da rol atamalarını düzenleyin."
    )
    assert await open_requests(w) == 0


async def test_karar_veremeyen_kisi_nedenini_gorur(world: World) -> None:
    w = world
    await credit_250(w)
    board = await staff(w, "yk@test.local", "Yönetim Kurulu Üyesi")
    second = await staff(w, "yonetici2@test.local", "Yönetici")
    await add_rule(
        w,
        "refund",
        [
            {"roles": ["Yönetim Kurulu Üyesi"], "quorum": "any"},
            {"roles": ["Yönetici"], "quorum": "any"},
        ],
    )
    request_id = (await refund(w, "100.00")).json()["data"]["approval_request_id"]

    async def reason(headers: dict[str, str]) -> tuple[bool, str | None, str | None]:
        response = await call(w, "GET", f"/approvals/{request_id}", headers=headers)
        assert response.status_code == 200, response.text
        data = response.json()
        return data["can_decide"], data["cannot_decide_reason"], data["cannot_decide_message"]

    assert await reason(w.headers) == (
        False, "own_request", "Kendi açtığınız talebi onaylayamazsınız."
    )  # fmt: skip
    assert await reason(board) == (True, None, None)
    assert (await reason(second))[:2] == (False, "step_not_open")

    approved = await call(w, "POST", f"/approvals/{request_id}/approve", {}, headers=board)
    assert approved.status_code == 200, approved.text
    assert (await reason(board))[:2] == (False, "already_decided")
    assert (await reason(second))[:2] == (True, None)
    late = await staff(w, "yonetici3@test.local", "Yönetici")  # rol adım açıldıktan sonra
    assert (await reason(late))[:2] == (False, "not_assigned")

    done = await call(w, "POST", f"/approvals/{request_id}/approve", {}, headers=second)
    assert done.json()["data"]["status"] == "executed"
    assert (await reason(second))[:2] == (False, "not_pending")
    assert await w.balance() == Decimal("-150.00")


# --- A-FN-04: aynı iade iki kez talep edilemez; bekleyen iade kullanılabilir alacaktan düşer --


async def test_mukerrer_iade_talebi_ve_bekleyen_tutar(world: World) -> None:
    w = world
    await credit_250(w)
    approver = await staff(w, "onayci@test.local", "Yönetici")
    await add_rule(w, "refund", manager_step(), amount_min="50.00")  # 50 TL üstü onaya

    first = await refund(w, "220.00")
    assert first.status_code == 202, first.text
    request_id = first.json()["data"]["approval_request_id"]
    number = (await w.get(f"/approvals/{request_id}")).json()["number"]

    again = await refund(w, "220.00")
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "refund_already_requested"
    assert again.json()["error"]["message"] == (
        f"Bu hesap için onay bekleyen bir iade talebi var (#{number}). Aynı iadeyi yeniden "
        "talep etmek yerine o talebin sonuçlanmasını bekleyin ya da talebi geri çekin."
    )

    # Onaysız (50 TL'ye kadar) iade de bekleyen tutarı kullanamaz: 250 − 220 = 30
    over = await refund(w, "50.00")
    assert over.status_code == 422
    assert over.json()["error"]["fields"] == {
        "amount": "En fazla 30,00 TL iade edilebilir (220,00 TL onay bekleyen iade talebinde)."
    }
    assert (await refund(w, "30.00")).status_code == 201
    none_left = await refund(w, "10.00")
    assert (none_left.status_code, none_left.json()["error"]["code"]) == (409, "refund_pending")

    decided = await call(w, "POST", f"/approvals/{request_id}/approve", {}, headers=approver)
    assert decided.json()["data"]["status"] == "executed"
    assert await w.balance() == Decimal("0.00")


async def test_geri_cekilen_talepten_sonra_yeni_talep(world: World) -> None:
    w = world
    await credit_250(w)
    await staff(w, "onayci@test.local", "Yönetici")
    await add_rule(w, "refund", manager_step())
    request_id = (await refund(w, "250.00")).json()["data"]["approval_request_id"]

    assert (await w.post(f"/approvals/{request_id}/withdraw", {})).status_code == 200

    assert (await refund(w, "250.00")).status_code == 202


async def test_eszamanli_iki_iade_talebinden_biri_acilir(world: World) -> None:
    w = world
    await credit_250(w)
    await staff(w, "onayci@test.local", "Yönetici")
    await add_rule(w, "refund", manager_step())

    results = await asyncio.gather(refund(w, "100.00"), refund(w, "100.00"))

    assert sorted(r.status_code for r in results) == [202, 409]
    assert await open_requests(w) == 1


async def test_veritabani_kisiti_ikinci_acik_iade_talebini_reddeder(world: World) -> None:
    w = world
    await credit_250(w)
    await staff(w, "onayci@test.local", "Yönetici")
    await add_rule(w, "refund", manager_step())
    request_id = (await refund(w, "100.00")).json()["data"]["approval_request_id"]

    with site_scope(w.site_id):
        async with w.factory() as session:
            original = await session.get(ApprovalRequest, uuid.UUID(request_id))
            assert original is not None
            copy = ApprovalRequest(
                id=uuid.uuid7(),
                number=original.number + 1,
                action_type="refund",
                subject_type="ledger_accounts",
                subject_id=original.subject_id,
                title="kopya",
                summary={},
                requested_by=original.requested_by,
                requested_by_name="kopya",
                snapshot=original.snapshot,
                status="revision_requested",
            )
            session.add(copy)
            with pytest.raises(IntegrityError, match="uq_approval_requests_open_refund"):
                await session.flush()


# --- A-FN-01: hesaba bağlı bekleyen onaylar, ekstrede bekleyen iade --------------------------


async def test_cari_hesabin_bekleyen_onaylari_ve_ekstre_ozeti(world: World) -> None:
    w = world
    await credit_250(w)
    approver = await staff(w, "onayci@test.local", "Yönetici")
    await add_rule(w, "refund", manager_step())
    request_id = (await refund(w, "100.00")).json()["data"]["approval_request_id"]

    listed = await w.get(f"/accounts/{w.account_id}/pending-approvals")
    assert listed.status_code == 200, listed.text
    page = listed.json()
    assert page["total"] == 1
    [item] = page["items"]
    assert (item["id"], item["action_type"], item["amount"], item["status"]) == (
        request_id, "refund", "100.00", "pending",
    )  # fmt: skip
    assert item["progress"] == "0/1 onay"

    statement = (await w.get(f"/accounts/{w.account_id}/statement")).json()
    assert statement["account"]["balance"] == "-250.00"  # onaylanana kadar değişmez
    assert (statement["pending_refund"], statement["refundable"]) == ("100.00", "150.00")
    assert statement["pending_approval_count"] == 1

    # sakin kendi ekstresinde bekleyen iadesini görür, iç süreç sayısını görmez
    own = await resident(w, "ayse@test.local", w.person_id)
    mine = (await call(w, "GET", f"/accounts/{w.account_id}/statement", headers=own)).json()
    assert (mine["pending_refund"], mine["pending_approval_count"]) == ("100.00", 0)
    assert (
        await call(w, "GET", f"/accounts/{w.account_id}/pending-approvals", headers=own)
    ).status_code == 403

    await call(w, "POST", f"/approvals/{request_id}/approve", {}, headers=approver)
    assert (await w.get(f"/accounts/{w.account_id}/pending-approvals")).json()["total"] == 0
    after = (await w.get(f"/accounts/{w.account_id}/statement")).json()
    assert (after["pending_refund"], after["refundable"]) == ("0.00", "150.00")


async def test_bekleyen_onaylar_yetki_ve_site_izolasyonu(world: World) -> None:
    w = world
    guard = await staff(w, "guvenlik@test.local", "Güvenlik")
    path = f"/accounts/{w.account_id}/pending-approvals"
    assert (await call(w, "GET", path, headers=guard)).status_code == 403
    assert (await call(w, "GET", path, slug=OTHER)).status_code == 404
    missing = await w.get(f"/accounts/{uuid.uuid4()}/pending-approvals")
    assert missing.status_code == 404


# --- C-21: bölüm bazında tek tahsilat -----------------------------------------------------


async def unit_world(w: World) -> dict[str, str]:
    """A-1'e Haziran tahakkuku: oturana 1.000 TL aidat, malike 600 TL demirbaş."""
    await finalized_plan(
        w,
        item_body(w),
        item_body(
            w, name="Çatı yalıtımı", charge_type_id=w.lookups["demirbas"], annual_amount="7200.00"
        ),
    )
    assert (await post_run(w)).status_code == 201
    accounts = (await w.get("/accounts", params={"unit_id": w.unit_id})).json()["items"]
    return {a["kind"]: a["id"] for a in accounts}


async def unit_pay(
    w: World, items: list[dict[str, str]], *, key: str | None = None, unit: str | None = None,
    headers: dict[str, str] | None = None, slug: str = "aksu-konaklari", **extra: Any,
) -> httpx2.Response:  # fmt: skip
    body = {"date": "2026-06-20", "method": "cash", "items": items, **extra}
    return await call(
        w, "POST", f"/units/{unit or w.unit_id}/payments", body, slug=slug,
        headers={**(headers or w.headers), "Idempotency-Key": key or str(uuid.uuid4())},
    )  # fmt: skip


async def test_bolum_onizleme_hesaplari_ve_acik_borclari(world: World) -> None:
    w = world
    ids = await unit_world(w)

    response = await w.get(f"/units/{w.unit_id}/payment-preview")

    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["unit_name"], data["total_balance"]) == ("A-1", "1600.00")
    by_kind = {a["account"]["kind"]: a for a in data["accounts"]}
    assert set(by_kind) == {"owner", "occupant"}
    occupant = by_kind["occupant"]
    assert occupant["account"]["id"] == ids["occupant"]
    assert (occupant["open_total"], occupant["open_debt_count"]) == ("1000.00", 1)
    [debt] = occupant["open_debts"]
    assert (debt["open_amount"], debt["due_date"], debt["is_late_fee"]) == (
        "1000.00", "2026-06-10", False,
    )  # fmt: skip
    assert by_kind["owner"]["open_total"] == "600.00"
    assert occupant["account"]["person_name"] == "Ayşe YILMAZ"


async def test_bolum_tahsilati_tek_islemde_hesap_basina_ayri_kayit(world: World) -> None:
    w = world
    ids = await unit_world(w)
    cash = next(
        a["id"] for a in (await w.get("/cash-accounts")).json()["items"] if a["kind"] == "cash"
    )
    key = str(uuid.uuid4())
    items = [
        {"ledger_account_id": ids["occupant"], "amount": "1000.00"},
        {"ledger_account_id": ids["owner"], "amount": "700.00"},
    ]

    response = await unit_pay(w, items, key=key, cash_account_id=cash)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["message"] == "A-1: 2 hesaba toplam 1.700,00 TL tahsilat kaydedildi."
    data = body["data"]
    group = data["receipt_group_id"]
    assert (data["unit_name"], data["total"]) == ("A-1", "1700.00")
    parts = {p["kind"]: p for p in data["parts"]}
    assert (parts["occupant"]["applied"], parts["occupant"]["balance"]) == ("1000.00", "0.00")
    assert (parts["owner"]["applied"], parts["owner"]["unapplied"]) == ("600.00", "100.00")
    assert parts["owner"]["balance"] == "-100.00"
    assert {p["payment"]["receipt_group_id"] for p in data["parts"]} == {group}

    listed = (await w.get("/payments", params={"receipt_group_id": group})).json()
    assert listed["total"] == 2
    movements = (await w.get(f"/cash-accounts/{cash}/statement")).json()["movements"]["items"]
    assert sorted(m["inflow"] for m in movements) == ["1000.00", "700.00"]

    # aynı anahtar: ilk yanıt döner, ikinci kayıt yok
    replay = await unit_pay(w, items, key=key, cash_account_id=cash)
    assert replay.headers.get("idempotent-replayed") == "true"
    assert replay.json()["data"]["receipt_group_id"] == group
    assert (await w.get("/payments")).json()["total"] == 2


async def test_bolum_tahsilati_hep_ya_hic_ve_dogrulama(world: World) -> None:
    w = world
    ids = await unit_world(w)
    other_unit = await new_unit(w, "2")
    other_account = (await w.get("/accounts", params={"unit_id": other_unit})).json()["items"][0]

    for items, field, code in (
        (
            [{"ledger_account_id": ids["occupant"], "amount": "100.00"},
             {"ledger_account_id": ids["owner"], "amount": "0.00"}],
            "items.2.amount", "invalid_amount",
        ),
        (
            [{"ledger_account_id": other_account["id"], "amount": "100.00"}],
            "items.1.ledger_account_id", "account_not_in_unit",
        ),
        (
            [{"ledger_account_id": ids["owner"], "amount": "100.00"},
             {"ledger_account_id": ids["owner"], "amount": "100.00"}],
            "items.2.ledger_account_id", "duplicate_account",
        ),
    ):  # fmt: skip
        response = await unit_pay(w, items)
        assert response.status_code == 422, response.text
        error = response.json()["error"]
        assert (error["code"], list(error["fields"])) == (code, [field])
    future = await unit_pay(
        w, [{"ledger_account_id": ids["owner"], "amount": "1.00"}], date="2026-06-21"
    )
    assert future.json()["error"]["fields"] == {"date": "Tahsilat tarihi ileri bir tarih olamaz."}
    assert (await w.get("/payments")).json()["total"] == 0  # hiçbir parça yazılmadı

    no_key = await w.post(
        f"/units/{w.unit_id}/payments",
        {"date": "2026-06-20", "method": "cash",
         "items": [{"ledger_account_id": ids["owner"], "amount": "1.00"}]},
    )  # fmt: skip
    assert (no_key.status_code, no_key.json()["error"]["code"]) == (
        422, "idempotency_key_required",
    )  # fmt: skip
    assert (await w.get(f"/units/{uuid.uuid4()}/payment-preview")).status_code == 404


async def test_bolum_tahsilati_yetki_ve_site_izolasyonu(world: World) -> None:
    w = world
    ids = await unit_world(w)
    auditor = await staff(w, "denetci@test.local", "Denetçi")
    items = [{"ledger_account_id": ids["owner"], "amount": "100.00"}]

    assert (await unit_pay(w, items, headers=auditor)).status_code == 403
    preview = await call(w, "GET", f"/units/{w.unit_id}/payment-preview", headers=auditor)
    assert preview.status_code == 403
    assert (await unit_pay(w, items, slug=OTHER)).status_code == 404
    other = await call(w, "GET", f"/units/{w.unit_id}/payment-preview", slug=OTHER)
    assert other.status_code == 404
    assert (await w.get("/payments")).json()["total"] == 0


# --- C-18: cari ekstre PDF ----------------------------------------------------------------


async def test_ekstre_pdf_icerik_dosya_adi_ve_denetim(world: World) -> None:
    w = world
    await credit_250(w)
    path = f"/accounts/{w.account_id}/statement/export.pdf"

    response = await w.get(path)

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == (
        'attachment; filename="ekstre-a1-o-20260620.pdf"'
    )
    assert response.headers["cache-control"] == "private, no-store"
    pages, raw = read(response.content)
    text = " ".join(raw.split())
    assert pages == 1
    for expected in (
        "Cari Hesap Ekstresi",
        "Aksu Konakları",
        "A1-O · Oturan hesabı",
        "Ayşe YILMAZ",
        "250,00 TL alacak",
        "1.000,00",
        "1.250,00",
    ):
        assert expected in text, expected
    assert text.index("1.000,00") < text.index("1.250,00")  # eskiden yeniye
    audit = (await w.get("/audit", params={"entity": "ledger_accounts"})).json()
    assert [i["action"] for i in audit["items"]].count("export") == 1


async def test_ekstre_pdf_yetki_izolasyon_ve_kisisel_veri(world: World) -> None:
    w = world
    await credit_250(w)
    path = f"/accounts/{w.account_id}/statement/export.pdf"

    guard = await staff(w, "guvenlik@test.local", "Güvenlik")
    assert (await call(w, "GET", path, headers=guard)).status_code == 403
    assert (await call(w, "GET", path, slug=OTHER)).status_code == 404

    # Denetçi kişisel veri görmez (JSON ekstrede de ad null): PDF'te ad yok
    auditor = await staff(w, "denetci@test.local", "Denetçi")
    seen = await call(w, "GET", path, headers=auditor)
    assert seen.status_code == 200
    assert "YILMAZ" not in read(seen.content)[1]

    own = await resident(w, "ayse@test.local", w.person_id)
    mine = await call(w, "GET", path, headers=own)
    assert mine.status_code == 200
    assert "Ayşe YILMAZ" in read(mine.content)[1]
