"""İşletme projesi revizyon/red/başlangıç ayı; gider–tedarikçi–sözleşme bağları (#98, #99).

- budget_plans: `start_month` (C-10, varsayılan 1), `version` (varsayılan 1),
  `previous_plan_id` (revizyon zinciri, B-IP-03; bir sürümün tek revizyonu → benzersiz),
  `rejected_on`, `rejection_reason`, `rejection_note` (B-IP-04). Durum listesine `rejected`
  eklendi (`ck_budget_plans_status` yeniden yazıldı); `rejected` ⇔ gerekçe dolu.
- expenses: `vendor_id` → vendors, `contract_id` → contracts (B-GD-03, B-GD-05; isteğe bağlı,
  eski `vendor` metni yerinde kalır).
- contracts: `vendor_id` için bileşik FK → vendors (sütun 0035'ten beri vardı, FK yoktu).
  Eski satırlarda bağlanamayan değer olabilir diye **NOT VALID**: yeni yazımlar denetlenir,
  mevcut satırlar silinmez/değişmez.

Mevcut projeler sürüm 1, başlangıç ayı Ocak olur — davranış değişmez.

Downgrade: eklenen sütun ve kısıtlar düşer. `rejected` projeler kalabileceği için eski durum
kısıtı NOT VALID kurulur (veri silinmez).

Revision ID: 0050
Revises: 0046
Create Date: 2026-12-23 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0050"
down_revision: str | None = "0046"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_STATUS = "status IN ('draft', 'notified', 'finalized', 'superseded')"
NEW_STATUS = "status IN ('draft', 'notified', 'finalized', 'superseded', 'rejected')"
REASONS = "rejection_reason IN ('mistake', 'wrong_entry', 'resident_objection', 'other')"


def upgrade() -> None:
    op.add_column(
        "budget_plans",
        sa.Column("start_month", sa.Integer(), server_default=sa.text("1"), nullable=False),
    )
    op.add_column(
        "budget_plans",
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
    )
    op.add_column("budget_plans", sa.Column("previous_plan_id", sa.Uuid(), nullable=True))
    op.add_column("budget_plans", sa.Column("rejected_on", sa.Date(), nullable=True))
    op.add_column("budget_plans", sa.Column("rejection_reason", sa.Text(), nullable=True))
    op.add_column("budget_plans", sa.Column("rejection_note", sa.Text(), nullable=True))
    op.drop_constraint(op.f("ck_budget_plans_status"), "budget_plans", type_="check")
    op.create_check_constraint(op.f("ck_budget_plans_status"), "budget_plans", NEW_STATUS)
    op.create_check_constraint(
        op.f("ck_budget_plans_start_month"), "budget_plans", "start_month BETWEEN 1 AND 12"
    )
    op.create_check_constraint(op.f("ck_budget_plans_version"), "budget_plans", "version >= 1")
    op.create_check_constraint(
        op.f("ck_budget_plans_rejection_reason"),
        "budget_plans",
        f"rejection_reason IS NULL OR {REASONS}",
    )
    op.create_check_constraint(
        op.f("ck_budget_plans_rejection"),
        "budget_plans",
        "(status = 'rejected') = (rejection_reason IS NOT NULL)",
    )
    op.create_foreign_key(
        op.f("fk_budget_plans_site_id_previous_plan_id_budget_plans"),
        "budget_plans",
        "budget_plans",
        ["site_id", "previous_plan_id"],
        ["site_id", "id"],
    )
    op.create_unique_constraint(
        op.f("uq_budget_plans_previous_plan_id"), "budget_plans", ["previous_plan_id"]
    )

    op.add_column("expenses", sa.Column("vendor_id", sa.Uuid(), nullable=True))
    op.add_column("expenses", sa.Column("contract_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_expenses_site_id_vendor_id_vendors"),
        "expenses",
        "vendors",
        ["site_id", "vendor_id"],
        ["site_id", "id"],
    )
    op.create_foreign_key(
        op.f("fk_expenses_site_id_contract_id_contracts"),
        "expenses",
        "contracts",
        ["site_id", "contract_id"],
        ["site_id", "id"],
    )
    op.execute(
        "ALTER TABLE contracts ADD CONSTRAINT fk_contracts_site_id_vendor_id_vendors "
        "FOREIGN KEY (site_id, vendor_id) REFERENCES vendors (site_id, id) NOT VALID"
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_contracts_site_id_vendor_id_vendors"), "contracts", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_expenses_site_id_contract_id_contracts"), "expenses", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_expenses_site_id_vendor_id_vendors"), "expenses", type_="foreignkey"
    )
    op.drop_column("expenses", "contract_id")
    op.drop_column("expenses", "vendor_id")

    op.drop_constraint(op.f("uq_budget_plans_previous_plan_id"), "budget_plans", type_="unique")
    op.drop_constraint(
        op.f("fk_budget_plans_site_id_previous_plan_id_budget_plans"),
        "budget_plans",
        type_="foreignkey",
    )
    op.drop_constraint(op.f("ck_budget_plans_rejection"), "budget_plans", type_="check")
    op.drop_constraint(op.f("ck_budget_plans_rejection_reason"), "budget_plans", type_="check")
    op.drop_constraint(op.f("ck_budget_plans_version"), "budget_plans", type_="check")
    op.drop_constraint(op.f("ck_budget_plans_start_month"), "budget_plans", type_="check")
    op.drop_constraint(op.f("ck_budget_plans_status"), "budget_plans", type_="check")
    op.execute(
        f"ALTER TABLE budget_plans ADD CONSTRAINT ck_budget_plans_status CHECK ({OLD_STATUS}) "
        "NOT VALID"
    )
    for column in (
        "rejection_note",
        "rejection_reason",
        "rejected_on",
        "previous_plan_id",
        "version",
        "start_month",
    ):
        op.drop_column("budget_plans", column)
