"""Cari ekstre PDF'i (#100 C-18). Veri JSON ekstreyle aynı yerden gelir
(`api/v1/payments.statement_data`); burada yalnız sayfa düzeni var — veritabanı yok.

- Yazı tipi: DejaVu Sans 2.37 (Unicode TTF; Türkçe harfler için gerekli — PDF'in yerleşik
  yazı tipleri Latin-1 dışını basamaz). Kaynak: github.com/dejavu-fonts/dejavu-fonts sürüm
  arşivi `dejavu-fonts-ttf-2.37.tar.bz2`; lisans `assets/fonts/LICENSE`. Paket verisi olarak
  imaja girer (hatchling `src/site_yonetim` altındaki her dosyayı pakete koyar).
- Kişisel veri: kişi adı yalnız JSON ekstrede de görünüyorsa basılır (`people.read` ya da
  hesabın sahibi); telefon, e-posta gibi iletişim bilgisi ekstrede hiç yoktur.
- Metin olduğu gibi yazılır; PDF'te çalıştırılabilir içerik (form, JavaScript, bağlantı) yok.
"""

import datetime as dt
import logging
import warnings
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from site_yonetim.domain.money import ZERO
from site_yonetim.domain.text import format_date_tr, format_money_tr

with warnings.catch_warnings():
    # Pillow bilerek kurulmuyor (pyproject `override-dependencies`): PDF'e görsel konmaz.
    warnings.filterwarnings("ignore", message="Pillow could not be imported", category=UserWarning)
    from fpdf import FPDF
    from fpdf.fonts import FontFace

# Yazı tipi alt kümesi çıkarılırken fontTools her glif için INFO günlüğü yazar; uygulama günlüğünü
# boğmasın.
logging.getLogger("fontTools").setLevel(logging.WARNING)

FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
FONT = "DejaVu"
PDF_MEDIA_TYPE = "application/pdf"
MAX_LINES = 5000  # tek PDF'te en çok hareket (bir hesabın yıllarca hareketi bunun çok altında)


@dataclass(frozen=True, slots=True)
class Line:
    date: dt.date
    due_date: dt.date | None
    description: str
    debit: Decimal
    credit: Decimal
    running_balance: Decimal


@dataclass(frozen=True, slots=True)
class Statement:
    site_name: str
    reference_code: str
    kind_label: str  # "Malik hesabı" · "Oturan hesabı"
    unit_name: str
    person_name: str | None  # yetki yoksa None → basılmaz
    balance: Decimal
    pending_refund: Decimal
    issued_on: dt.date
    lines: list[Line]  # eskiden yeniye


def _amount(value: Decimal) -> str:
    return format_money_tr(value).removesuffix(" TL") if value else ""


def _balance_text(value: Decimal) -> str:
    if value > ZERO:
        return f"{format_money_tr(value)} borç"
    if value < ZERO:
        return f"{format_money_tr(-value)} alacak"
    return format_money_tr(ZERO)


class _Document(FPDF):
    def __init__(self, footer_text: str) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self._footer_text = footer_text
        self.add_font(FONT, "", str(FONT_DIR / "DejaVuSans.ttf"))
        self.add_font(FONT, "B", str(FONT_DIR / "DejaVuSans-Bold.ttf"))
        self.set_auto_page_break(auto=True, margin=15)
        self.set_margins(12, 12, 12)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font(FONT, "", 7)
        self.set_text_color(110, 110, 110)
        self.cell(0, 5, self._footer_text, align="L")
        self.set_x(self.l_margin)
        self.cell(0, 5, f"Sayfa {self.page_no()}/{{nb}}", align="R")


def render(statement: Statement) -> bytes:
    """A4 dikey ekstre: başlık, hesap bilgisi, özet, hareket tablosu (yürüyen bakiyeyle)."""
    pdf = _Document(
        f"{statement.site_name} · {statement.reference_code} · "
        f"{format_date_tr(statement.issued_on)} tarihinde oluşturuldu"
    )
    pdf.set_title(f"Cari hesap ekstresi — {statement.reference_code}")
    pdf.set_author(statement.site_name)
    pdf.set_creator("Site Yönetim")
    pdf.add_page()

    pdf.set_font(FONT, "B", 14)
    pdf.cell(0, 8, "Cari Hesap Ekstresi", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(FONT, "", 10)
    pdf.cell(0, 6, statement.site_name, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)

    facts = [
        ("Bölüm", statement.unit_name),
        ("Hesap", f"{statement.reference_code} · {statement.kind_label}"),
    ]
    if statement.person_name:
        facts.append(("Hesap sahibi", statement.person_name))
    facts += [
        ("Ekstre tarihi", format_date_tr(statement.issued_on)),
        ("Güncel bakiye", _balance_text(statement.balance)),
    ]
    if statement.pending_refund > ZERO:
        facts.append(
            (
                "Onay bekleyen iade",
                f"{format_money_tr(statement.pending_refund)} (bakiyeye henüz yansımadı)",
            )
        )
    for label, value in facts:
        pdf.set_font(FONT, "B", 9)
        pdf.cell(38, 5.5, label)
        pdf.set_font(FONT, "", 9)
        pdf.multi_cell(0, 5.5, value, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    pdf.set_font(FONT, "", 8)
    if not statement.lines:
        pdf.cell(0, 6, "Bu hesapta hareket yok.", new_x="LMARGIN", new_y="NEXT")
        return bytes(pdf.output())
    heading = FontFace(emphasis="BOLD", fill_color=(235, 235, 235))
    with pdf.table(
        col_widths=(18, 18, 78, 22, 22, 28),
        text_align=("LEFT", "LEFT", "LEFT", "RIGHT", "RIGHT", "RIGHT"),
        headings_style=heading,
        line_height=4.6,
        repeat_headings=1,
    ) as table:
        table.row(("Tarih", "Vade", "Açıklama", "Borç", "Alacak", "Bakiye"))
        for line in statement.lines:
            table.row(
                (
                    format_date_tr(line.date),
                    format_date_tr(line.due_date) if line.due_date else "",
                    line.description,
                    _amount(line.debit),
                    _amount(line.credit),
                    _amount(line.running_balance) or "0,00",
                )
            )
    return bytes(pdf.output())
