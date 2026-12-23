"""Sakin geçmişi — backend #101 (test notları A-SK-01, A-SK-02): geçişlerim (bölümün giriş-çıkış
kayıtları) ve kargolarım (bekleyen + geçmiş). Rezervasyon geçmişi (A-SK-04) `test_reservations`.

Kurgu `gatehouse_world`: A-1 maliki Ayşe (sakin), A-2 maliki Mehmet (komşu), iki görevli;
kargo ve ziyaretçi modülleri Aksu ve Yıldız'da açık.
"""

from tests.integration.gatehouse_world import GateWorld


async def _vehicle(gw: GateWorld, unit_id: str, plate: str) -> None:
    created = await gw.post(
        "/vehicles", gw.manager, {"unit_id": unit_id, "plate": plate, "kind": "permanent"}
    )
    assert created.status_code == 201, created.text


async def _pass(gw: GateWorld, plate: str, direction: str = "in") -> None:
    logged = await gw.post("/gate-logs", gw.guard, {"plate": plate, "direction": direction})
    assert logged.status_code == 201, logged.text


async def test_gecislerim_yalniz_kendi_bolumum_ve_maskeli(gw: GateWorld) -> None:
    await _vehicle(gw, gw.w.unit_id, "34 ABC 123")
    await _vehicle(gw, gw.unit2, "06 XY 4567")
    await _pass(gw, "34ABC123")
    await _pass(gw, "06XY4567")
    await _pass(gw, "35ZZ999")  # bilinmeyen plaka: hiçbir bölüme bağlı değil
    gw.later(hours=2)
    await _pass(gw, "34abc123", "out")

    mine = (await gw.get("/resident/gate-logs", gw.resident)).json()
    assert mine["total"] == 2
    assert [(i["direction"], i["plate"], i["result"], i["unit_name"]) for i in mine["items"]] == [
        ("out", "34 ABC 123", "registered", "A-1"),
        ("in", "34 ABC 123", "registered", "A-1"),
    ]
    # Kaydı yapan görevli ve serbest metin ayrıntı dönmez
    assert set(mine["items"][0]) == {
        "id", "unit_id", "unit_name", "at", "direction", "plate", "result", "gate_name",
    }  # fmt: skip
    neighbour = (await gw.get("/resident/gate-logs", gw.neighbour)).json()
    assert [(i["plate"], i["unit_name"]) for i in neighbour["items"]] == [("06 XY 4567", "A-2")]

    only_in = await gw.get("/resident/gate-logs", gw.resident, params={"direction": "in"})
    assert only_in.json()["total"] == 1
    paged = (await gw.get("/resident/gate-logs", gw.resident, params={"page_size": 1})).json()
    assert (paged["total"], len(paged["items"])) == (2, 1)
    before = await gw.get("/resident/gate-logs", gw.resident, params={"to": "2026-06-19"})
    assert before.json()["total"] == 0
    # Başka bölümü istemek 404; kişiye bağlı olmayan personel 403; başka site 404
    other_unit = await gw.get("/resident/gate-logs", gw.resident, params={"unit_id": gw.unit2})
    assert other_unit.status_code == 404
    assert (await gw.get("/resident/gate-logs", gw.guard)).status_code == 403
    cross = await gw.api.get(gw.url("/resident/gate-logs", "yildiz-sitesi"), headers=gw.resident)
    assert cross.status_code == 404


async def test_gecislerim_modul_kapaliysa_404(gw: GateWorld) -> None:
    toggled = await gw.post("/modules/visitors/toggle", gw.manager)
    assert toggled.status_code == 200, toggled.text
    assert (await gw.get("/resident/gate-logs", gw.resident)).status_code == 404


async def test_kargolarim_bekleyen_ve_gecmis(gw: GateWorld) -> None:
    ids = []
    for carrier in ("Aras", "MNG"):
        created = await gw.post(
            "/packages", gw.guard, {"unit_id": gw.w.unit_id, "carrier": carrier}
        )
        assert created.status_code == 201, created.text
        ids.append(created.json()["data"]["id"])
    neighbours = await gw.post("/packages", gw.guard, {"unit_id": gw.unit2, "carrier": "PTT"})
    assert neighbours.status_code == 201
    waiting = (await gw.get("/resident/packages", gw.resident)).json()
    code = next(p["pickup_code"] for p in waiting if p["id"] == ids[0])
    gw.later(hours=1)
    delivered = await gw.post(
        f"/packages/{ids[0]}/deliver",
        gw.guard,
        {"pickup_code": code, "delivered_to": "Ayşe Yılmaz"},
    )
    assert delivered.status_code == 200, delivered.text

    history = (await gw.get("/resident/packages/history", gw.resident)).json()
    assert history["total"] == 2
    by_id = {p["id"]: p for p in history["items"]}
    done, open_ = by_id[ids[0]], by_id[ids[1]]
    assert (done["status"], done["delivered_to"], done["pickup_code"]) == (
        "delivered",
        "Ayşe Yılmaz",
        None,  # teslim edilen kargonun kodu artık görünmez
    )
    assert done["delivered_at"] is not None
    assert open_["status"] == "waiting"
    assert len(open_["pickup_code"]) == 4
    assert "received_by" not in open_ and "note" not in open_  # noqa: PT018
    only = await gw.get("/resident/packages/history", gw.resident, params={"status": "delivered"})
    assert [p["id"] for p in only.json()["items"]] == [ids[0]]
    paged = (
        await gw.get("/resident/packages/history", gw.resident, params={"page_size": 1})
    ).json()
    assert (paged["total"], len(paged["items"])) == (2, 1)
    # Eski uç (geriye uyum): yalnız bekleyen, dizi
    assert [p["id"] for p in (await gw.get("/resident/packages", gw.resident)).json()] == [ids[1]]

    # Komşu kendi kargosunu görür, Ayşe'ninkini görmez
    theirs = (await gw.get("/resident/packages/history", gw.neighbour)).json()
    assert [p["carrier"] for p in theirs["items"]] == ["PTT"]
    assert (await gw.get("/resident/packages/history", gw.guard)).status_code == 403
    cross = await gw.api.get(
        gw.url("/resident/packages/history", "yildiz-sitesi"), headers=gw.resident
    )
    assert cross.status_code == 404
    assert (
        await gw.get("/resident/packages/history", gw.resident, params={"status": "x"})
    ).status_code == 422
