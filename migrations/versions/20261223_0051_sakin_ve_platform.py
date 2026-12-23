"""Sakin geçmişi ve platform ekibi/müşteri yönetimi (backend #101, #102).

- `gate_logs`: sakinin kendi bölümünün geçişleri için (site, bölüm, zaman) indeksi (A-SK-01).
- `support_tickets.kind` (A-DS-01: yazılım / süreç desteği / diğer; eski biletler "süreç
  desteği") ve atanan destek personeli `assigned_to_id/_name` (B-MF-03).
- `support_assignments` (kiracı tablosu, RLS): destek personelinin siteye ataması (B-MF-03).
- `users.platform_role` (B-MF-02): platform ekibindeki rol; mevcut platform yöneticileri
  `admin`.
- `sites.contract_start_date/contract_end_date` (B-PY-06): müşteri sözleşmesi, site başına.
- `customer_meetings` (global): müşteriyle görüşme ve sonraki görüşme tarihi (B-PY-03).

Veri silinmez; CHECK listeleri (onay, denetim, defter) değişmedi.

Revision ID: 0051
Revises: 0047
Create Date: 2026-12-23 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from site_yonetim.db.rls import disable_tenant_rls, enable_tenant_rls

revision: str = "0051"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PLATFORM_ROLES = "platform_role IN ('admin', 'support', 'developer', 'accounting', 'sales')"
TICKET_KINDS = "kind IN ('software', 'process', 'other')"


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    # --- A-SK-01: sakinin geçişleri ---------------------------------------------------------
    op.create_index(
        "ix_gate_logs_site_unit", "gate_logs", ["site_id", "unit_id", "at"], unique=False
    )

    # --- A-DS-01, B-MF-03: bilet türü ve atanan kişi -----------------------------------------
    op.add_column(
        "support_tickets",
        sa.Column("kind", sa.Text(), server_default="process", nullable=False),
    )
    op.create_check_constraint(op.f("ck_support_tickets_kind"), "support_tickets", TICKET_KINDS)
    op.add_column("support_tickets", sa.Column("assigned_to_id", sa.Uuid(), nullable=True))
    op.add_column("support_tickets", sa.Column("assigned_to_name", sa.Text(), nullable=True))
    op.create_foreign_key(
        op.f("fk_support_tickets_assigned_to_id_users"),
        "support_tickets",
        "users",
        ["assigned_to_id"],
        ["id"],
    )
    op.create_index(
        "ix_support_tickets_assigned", "support_tickets", ["assigned_to_id"], unique=False
    )

    op.create_table(
        "support_assignments",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("assigned_by_name", sa.Text(), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removed_by_name", sa.Text(), nullable=True),
        sa.Column("site_id", sa.Uuid(), nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["site_id"], ["sites.id"], name=op.f("fk_support_assignments_site_id_sites")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_support_assignments_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_support_assignments")),
        sa.UniqueConstraint("site_id", "id", name=op.f("uq_support_assignments_site_id_id")),
    )
    op.create_index(
        op.f("ix_support_assignments_site_id"), "support_assignments", ["site_id"], unique=False
    )
    op.create_index("ix_support_assignments_user", "support_assignments", ["user_id"], unique=False)
    op.create_index(
        "uq_support_assignments_active",
        "support_assignments",
        ["site_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("removed_at IS NULL"),
    )
    enable_tenant_rls(op, "support_assignments")

    # --- B-MF-02: platform ekibi rolü --------------------------------------------------------
    op.add_column("users", sa.Column("platform_role", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_users_platform_role"), "users", f"platform_role IS NULL OR {PLATFORM_ROLES}"
    )
    op.execute("UPDATE users SET platform_role = 'admin' WHERE is_platform_admin")

    # --- B-PY-06: sözleşme tarihleri ---------------------------------------------------------
    op.add_column("sites", sa.Column("contract_start_date", sa.Date(), nullable=True))
    op.add_column("sites", sa.Column("contract_end_date", sa.Date(), nullable=True))
    op.create_check_constraint(
        op.f("ck_sites_contract_dates"),
        "sites",
        "contract_end_date IS NULL OR contract_start_date IS NULL "
        "OR contract_end_date >= contract_start_date",
    )
    op.create_index(
        op.f("ix_sites_contract_end_date"), "sites", ["contract_end_date"], unique=False
    )

    # --- B-PY-03: müşteri görüşmeleri --------------------------------------------------------
    op.create_table(
        "customer_meetings",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("met_on", sa.Date(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("next_meeting_on", sa.Date(), nullable=True),
        sa.Column("created_by_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_name", sa.Text(), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "char_length(note) BETWEEN 3 AND 2000", name=op.f("ck_customer_meetings_note_length")
        ),
        sa.CheckConstraint(
            "next_meeting_on IS NULL OR next_meeting_on > met_on",
            name=op.f("ck_customer_meetings_next_after_met"),
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], name=op.f("fk_customer_meetings_created_by_id_users")
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_customer_meetings_organization_id_organizations"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_customer_meetings")),
    )
    op.create_index(
        "ix_customer_meetings_org_met",
        "customer_meetings",
        ["organization_id", "met_on"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_customer_meetings_org_met", table_name="customer_meetings")
    op.drop_table("customer_meetings")

    op.drop_index(op.f("ix_sites_contract_end_date"), table_name="sites")
    op.drop_constraint(op.f("ck_sites_contract_dates"), "sites", type_="check")
    op.drop_column("sites", "contract_end_date")
    op.drop_column("sites", "contract_start_date")

    op.drop_constraint(op.f("ck_users_platform_role"), "users", type_="check")
    op.drop_column("users", "platform_role")

    disable_tenant_rls(op, "support_assignments")
    op.drop_index("uq_support_assignments_active", table_name="support_assignments")
    op.drop_index("ix_support_assignments_user", table_name="support_assignments")
    op.drop_index(op.f("ix_support_assignments_site_id"), table_name="support_assignments")
    op.drop_table("support_assignments")

    op.drop_index("ix_support_tickets_assigned", table_name="support_tickets")
    op.drop_constraint(
        op.f("fk_support_tickets_assigned_to_id_users"), "support_tickets", type_="foreignkey"
    )
    op.drop_column("support_tickets", "assigned_to_name")
    op.drop_column("support_tickets", "assigned_to_id")
    op.drop_constraint(op.f("ck_support_tickets_kind"), "support_tickets", type_="check")
    op.drop_column("support_tickets", "kind")

    op.drop_index("ix_gate_logs_site_unit", table_name="gate_logs")
