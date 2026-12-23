"""Onay akışı ve iade (#97), bölüm bazında tek tahsilat (#100 C-21).

- `approval_requests`: modül kaydına göre arama dizini (cari hesaba bağlı bekleyen onaylar,
  A-FN-01) ve hesap başına tek açık iade talebi kısmi benzersiz dizini (A-FN-04).
- `payments.receipt_group_id`: aynı işlemde yazılan, hesap başına ayrı tahsilatları bağlayan
  makbuz grubu (C-21). Var olan tahsilatlarda boş; veri değişmez.

Revision ID: 0049
Revises: 0050
Create Date: 2026-12-23 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0049"
down_revision: str | tuple[str, ...] | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_approval_requests_subject",
        "approval_requests",
        ["site_id", "subject_type", "subject_id"],
        unique=False,
    )
    # Var olan veride aynı hesapta iki açık iade talebi olabilir (eski davranış): dizin
    # kurulmadan önce fazlası bulunursa göç durur — veri sessizce değiştirilmez.
    op.create_index(
        "uq_approval_requests_open_refund",
        "approval_requests",
        ["site_id", "subject_id"],
        unique=True,
        postgresql_where=sa.text(
            "action_type = 'refund' AND status IN ('pending', 'revision_requested')"
        ),
    )
    op.add_column("payments", sa.Column("receipt_group_id", sa.Uuid(), nullable=True))
    op.create_index(
        "ix_payments_receipt_group", "payments", ["site_id", "receipt_group_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_payments_receipt_group", table_name="payments")
    op.drop_column("payments", "receipt_group_id")
    op.drop_index("uq_approval_requests_open_refund", table_name="approval_requests")
    op.drop_index("ix_approval_requests_subject", table_name="approval_requests")
