"""Testler için küçük PDF okuyucu: sayfa sayısı ve metin (yeni bağımlılık eklememek için).

Yalnız fpdf2'nin ürettiği biçimi okur: Type0/Identity-H yazı tipi + ToUnicode CMap, `Tf` ve
`(…) Tj` işleçleri, FlateDecode akışları. Genel amaçlı bir PDF ayrıştırıcısı değildir.
"""

import re
import zlib

_OBJ = re.compile(rb"(\d+) 0 obj(.*?)endobj", re.S)
_STREAM = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.S)
_OPS = re.compile(rb"/(F\d+) [\d.]+ Tf|\(((?:\\.|[^\\)])*)\) Tj", re.S)
_ESCAPES = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f"}


def _stream(body: bytes) -> bytes:
    match = _STREAM.search(body)
    assert match is not None, "akış yok"
    raw = match.group(1)
    return zlib.decompress(raw) if b"/FlateDecode" in body else raw


def _unescape(raw: bytes) -> bytes:
    out = bytearray()
    i = 0
    while i < len(raw):
        char = raw[i : i + 1]
        if char != b"\\":
            out += char
            i += 1
            continue
        nxt = raw[i + 1 : i + 2]
        octal = re.match(rb"[0-7]{1,3}", raw[i + 1 : i + 4])
        if octal:
            out.append(int(octal.group(0), 8))
            i += 1 + len(octal.group(0))
        else:
            out += _ESCAPES.get(nxt, nxt)
            i += 2
    return bytes(out)


def _cmap(data: bytes) -> dict[int, str]:
    mapping: dict[int, str] = {}
    for block in re.findall(rb"beginbfchar(.*?)endbfchar", data, re.S):
        for src, dst in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block):
            mapping[int(src, 16)] = bytes.fromhex(dst.decode()).decode("utf-16-be")
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", data, re.S):
        for lo, hi, dst in re.findall(
            rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", block
        ):
            start = int(dst, 16)
            for offset, code in enumerate(range(int(lo, 16), int(hi, 16) + 1)):
                mapping[code] = chr(start + offset)
    return mapping


def read(pdf: bytes) -> tuple[int, str]:
    """(sayfa sayısı, sayfaların metni — Tj başına bir satır)."""
    assert pdf.startswith(b"%PDF-"), "PDF imzası yok"
    assert pdf.rstrip().endswith(b"%%EOF"), "PDF sonu yok"
    objects = {int(n): body for n, body in _OBJ.findall(pdf)}
    fonts: dict[bytes, dict[int, str]] = {}
    for body in objects.values():
        for name, ref in re.findall(rb"/(F\d+) (\d+) 0 R", body):
            font = objects[int(ref)]
            to_unicode = re.search(rb"/ToUnicode (\d+) 0 R", font)
            assert to_unicode is not None, "ToUnicode yok"
            fonts[name] = _cmap(_stream(objects[int(to_unicode.group(1))]))
    pages = [body for body in objects.values() if re.search(rb"/Type /Page\b(?!s)", body)]
    lines: list[str] = []
    for page in pages:
        contents = re.search(rb"/Contents (\d+) 0 R", page)
        assert contents is not None
        current: dict[int, str] = {}
        for font, text in _OPS.findall(_stream(objects[int(contents.group(1))])):
            if font:
                current = fonts[font]
                continue
            raw = _unescape(text)
            codes = [int.from_bytes(raw[i : i + 2], "big") for i in range(0, len(raw), 2)]
            lines.append("".join(current.get(c, "?") for c in codes))
    return len(pages), "\n".join(lines)
