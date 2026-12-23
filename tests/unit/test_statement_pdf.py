"""Cari ekstre PDF düzeni (#100 C-18) — veritabanısız. Türkçe harfler Unicode yazı tipiyle basılır,
uzun ekstre sayfalara bölünür, yetkisiz görünümde kişi adı basılmaz."""

import re
from datetime import date
from decimal import Decimal

from site_yonetim.services import statement_pdf as pdf
from tests.pdf_text import read

LINE = pdf.Line(
    date=date(2026, 6, 1),
    due_date=date(2026, 6, 15),
    description="06/2026 tahakkuku — Aidat (Işıklandırma, çöp, güvenlik)",
    debit=Decimal("1234.56"),
    credit=Decimal("0.00"),
    running_balance=Decimal("1234.56"),
)


def _statement(**overrides: object) -> pdf.Statement:
    values: dict[str, object] = {
        "site_name": "Lale Evleri Sitesi",
        "reference_code": "A12-M",
        "kind_label": "Malik hesabı",
        "unit_name": "A-12",
        "person_name": "Şükrü ÖZTÜRK",
        "balance": Decimal("-250.00"),
        "pending_refund": Decimal("100.00"),
        "issued_on": date(2026, 12, 23),
        "lines": [LINE],
    }
    values.update(overrides)
    return pdf.Statement(**values)  # type: ignore[arg-type]


def _flat(text: str) -> str:
    """Satır kaydırmasıyla bölünen hücreler tek boşlukla birleşir."""
    return " ".join(text.split())


def test_turkce_metin_ve_ozet() -> None:
    pages, raw = read(pdf.render(_statement()))
    text = _flat(raw)

    assert pages == 1
    for expected in (
        "Cari Hesap Ekstresi",
        "Lale Evleri Sitesi",
        "A12-M · Malik hesabı",
        "Şükrü ÖZTÜRK",
        "23.12.2026",
        "250,00 TL alacak",
        "100,00 TL (bakiyeye henüz yansımadı)",
        "06/2026 tahakkuku — Aidat (Işıklandırma, çöp, güvenlik)",
        "1.234,56",
        "Sayfa 1/ 1",  # toplam sayfa sayısı ayrı metin parçası olarak yazılır
    ):
        assert expected in text, expected


def test_kisi_adi_yetkisizse_basilmaz_ve_bos_ekstre() -> None:
    _, text = read(
        pdf.render(_statement(person_name=None, lines=[], pending_refund=Decimal("0.00")))
    )

    assert "Şükrü" not in text
    assert "Hesap sahibi" not in text
    assert "Onay bekleyen iade" not in text
    assert "Bu hesapta hareket yok." in text


def test_uzun_ekstre_sayfalara_bolunur_baslik_tekrarlanir() -> None:
    pages, text = read(pdf.render(_statement(lines=[LINE] * 150)))

    assert pages > 2
    assert re.search(rf"Sayfa {pages}/\s*{pages}", text)
    assert text.count("Açıklama") == pages  # tablo başlığı her sayfada
