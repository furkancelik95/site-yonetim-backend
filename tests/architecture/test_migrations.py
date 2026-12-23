"""Göç kuralları — veritabanı gerektirmez.

Kiracı tabloları `FORCE ROW LEVEL SECURITY` altındadır (`db/rls.py`): göçü çalıştıran tablo
sahibi de politikaya tabidir. `app.all_sites` açılmadan yazılan `UPDATE`/`DELETE`/`INSERT … SELECT`
hiçbir satırı görmez; boş test veritabanında fark edilmez, dolu veritabanında sessizce eksik
kalır ya da sonraki `NOT NULL` adımında kırılır (0040_sec, demo sunucusu 23.12.2026).
"""

import re
from pathlib import Path

import pytest

import site_yonetim.models  # noqa: F401 — tüm modeller kaydolsun
from site_yonetim.db.base import Base

VERSIONS = Path(__file__).resolve().parents[2] / "migrations" / "versions"
TENANT_TABLES = {t.name for t in Base.metadata.sorted_tables if "site_id" in t.columns}
DATA_WRITE = re.compile(r'\b(?:UPDATE|DELETE\s+FROM|INSERT\s+INTO)\s+"?([a-z_][a-z0-9_]*)"?')
ALL_SITES = "set_config('app.all_sites', 'on', true)"

MIGRATIONS = sorted(VERSIONS.glob("*.py"))

# Kural konmadan önce yazılmış, demo sunucusunda uygulanmış göçler. 23.12.2026'da demo
# veritabanında kaçırılmış satır olmadığı doğrulandı (audit_log: user_id NULL ve actor_type
# 'system' dışı 0 kayıt; periods: 'closed' durumda dönem yok). Uygulanmış göçe dokunulmaz.
KNOWN_BEFORE_RULE = {"20261019_0022_kimlik_ve_denetim_uyumu", "20261025_0027_finans_mod_p"}


def test_goc_dosyalari_bulundu() -> None:
    assert len(MIGRATIONS) > 40


@pytest.mark.parametrize("path", MIGRATIONS, ids=lambda p: p.stem)
def test_kiraci_tablosuna_veri_yazan_goc_tum_siteleri_acar(path: Path) -> None:
    if path.stem in KNOWN_BEFORE_RULE:
        pytest.skip("kural öncesi, demo verisinde doğrulandı")
    source = path.read_text(encoding="utf-8")
    written = {name for name in DATA_WRITE.findall(source) if name in TENANT_TABLES}
    if written:
        assert ALL_SITES in source, (
            f"{path.name}: kiracı tablosuna veri yazıyor ({', '.join(sorted(written))}) ama "
            f'önce `op.execute("SELECT {ALL_SITES}")` çağırmıyor — RLS altında satır görmez'
        )
