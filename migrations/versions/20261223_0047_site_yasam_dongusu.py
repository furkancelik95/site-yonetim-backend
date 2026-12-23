"""Site yaşam döngüsü (backend #95): pasife alma ve kurulumdaki sitenin silinmesi.

- `sites.deactivated_at`, `sites.deactivation_reason`: pasif site (A-ST-04). Veri silinmez,
  yeniden aktife alınabilir; pasif sitede yazma kapalıdır, finans gece işleri çalışmaz.
  Pasife alma koşulları ürün kararı bekliyor (kararlar #4) — varsayılan engelleyici: açık
  süreç varsa 409 (`docs/12`).
- `sites.deleted_at`: kurulumdaki (hiç canlıya alınmamış) sitenin silinmesi (A-ST-01 / C-23).
  Finansal kayıt silinmez (`docs/04` §8, `docs/09` §5): **yumuşak silme** — site her listeden
  ve erişimden düşer, satırlar yerinde kalır. Kısıt: yalnız kurulumdaki site silinmiş olabilir.

Mevcut sitelerin hepsi aktif ve silinmemiş başlar (sütunlar boş). Veri silme yok.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-23 10:00:00.000000

Kiracı tablosu ekliyorsan: enable_tenant_rls(op, "tablo") — docs/02-mimari.md §3.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0047"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sites", sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("sites", sa.Column("deactivation_reason", sa.Text(), nullable=True))
    op.add_column("sites", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_sites_deactivation_reason"),
        "sites",
        "(deactivated_at IS NULL) = (deactivation_reason IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_sites_deleted_in_setup"),
        "sites",
        "deleted_at IS NULL OR (lifecycle_status = 'setup' AND went_live_at IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_sites_deleted_in_setup"), "sites", type_="check")
    op.drop_constraint(op.f("ck_sites_deactivation_reason"), "sites", type_="check")
    op.drop_column("sites", "deleted_at")
    op.drop_column("sites", "deactivation_reason")
    op.drop_column("sites", "deactivated_at")
