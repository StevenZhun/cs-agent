"""Add customer account lifecycle, admin audit and refresh sessions."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0040_account_lifecycle"
down_revision: str | None = "0039_dispatch_queue"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Extend identities and create account verification, audit and refresh tables."""

    op.alter_column(
        "subject",
        "status",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        existing_nullable=False,
        schema="app",
    )
    op.drop_constraint(
        op.f("ck_subject_ck_subject_status"), "subject", schema="app", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_subject_status"),
        "subject",
        "status IN ('PENDING_VERIFICATION', 'ACTIVE', 'LOCKED', 'DISABLED')",
        schema="app",
    )
    op.add_column(
        "subject",
        sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default="0"),
        schema="app",
    )
    op.add_column(
        "subject", sa.Column("locked_until", sa.DateTime(timezone=True)), schema="app"
    )
    op.add_column(
        "subject", sa.Column("verified_at", sa.DateTime(timezone=True)), schema="app"
    )
    op.add_column(
        "subject", sa.Column("disabled_at", sa.DateTime(timezone=True)), schema="app"
    )
    op.create_check_constraint(
        op.f("ck_subject_failed_login_non_negative"),
        "subject",
        "failed_login_count >= 0",
        schema="app",
    )
    op.execute(
        "UPDATE app.subject SET verified_at = created_at "
        "WHERE status = 'ACTIVE' AND verified_at IS NULL"
    )

    op.create_table(
        "account_verification",
        sa.Column("verification_id", sa.String(length=64), primary_key=True),
        sa.Column(
            "subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("purpose", sa.String(length=32), nullable=False),
        sa.Column("code_salt", sa.String(length=64), nullable=False),
        sa.Column("code_hash", sa.String(length=128), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "purpose IN ('REGISTER_ACTIVATE')",
            name=op.f("ck_account_verification_purpose"),
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts > 0",
            name=op.f("ck_account_verification_attempts"),
        ),
        schema="app",
    )
    op.create_index(
        "ix_account_verification_subject_created",
        "account_verification",
        ["subject_id", "created_at"],
        schema="app",
    )

    op.create_table(
        "admin_audit_event",
        sa.Column("audit_id", sa.String(length=64), primary_key=True),
        sa.Column(
            "actor_subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("actor_roles", postgresql.JSONB(), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=False),
        sa.Column("request_id", sa.String(length=64)),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=240), nullable=False),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "outcome IN ('SUCCESS', 'REJECTED')",
            name=op.f("ck_admin_audit_event_outcome"),
        ),
        schema="app",
    )
    op.create_index(
        "ix_admin_audit_event_created",
        "admin_audit_event",
        ["created_at"],
        schema="app",
    )
    op.create_index(
        "ix_admin_audit_event_target",
        "admin_audit_event",
        ["target_type", "target_id", "created_at"],
        schema="app",
    )

    op.create_table(
        "auth_refresh_session",
        sa.Column("session_id", sa.String(length=64), primary_key=True),
        sa.Column("family_id", sa.String(length=64), nullable=False),
        sa.Column(
            "subject_id",
            sa.String(length=64),
            sa.ForeignKey("app.subject.subject_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("replaced_by_session_id", sa.String(length=64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "last_used_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_reason", sa.String(length=64)),
        schema="app",
    )
    op.create_index(
        "ix_auth_refresh_session_subject_active",
        "auth_refresh_session",
        ["subject_id", "revoked_at"],
        schema="app",
    )
    op.create_index(
        "ix_auth_refresh_session_family",
        "auth_refresh_session",
        ["family_id"],
        schema="app",
    )


def downgrade() -> None:
    """Remove account lifecycle storage and restore the original subject status shape."""

    op.drop_index(
        "ix_auth_refresh_session_family",
        table_name="auth_refresh_session",
        schema="app",
    )
    op.drop_index(
        "ix_auth_refresh_session_subject_active",
        table_name="auth_refresh_session",
        schema="app",
    )
    op.drop_table("auth_refresh_session", schema="app")
    op.drop_index(
        "ix_admin_audit_event_target", table_name="admin_audit_event", schema="app"
    )
    op.drop_index(
        "ix_admin_audit_event_created", table_name="admin_audit_event", schema="app"
    )
    op.drop_table("admin_audit_event", schema="app")
    op.drop_index(
        "ix_account_verification_subject_created",
        table_name="account_verification",
        schema="app",
    )
    op.drop_table("account_verification", schema="app")
    op.drop_constraint(
        op.f("ck_subject_failed_login_non_negative"),
        "subject",
        schema="app",
        type_="check",
    )
    op.drop_column("subject", "disabled_at", schema="app")
    op.drop_column("subject", "verified_at", schema="app")
    op.drop_column("subject", "locked_until", schema="app")
    op.drop_column("subject", "failed_login_count", schema="app")
    op.drop_constraint(op.f("ck_subject_status"), "subject", schema="app", type_="check")
    op.create_check_constraint(
        op.f("ck_subject_ck_subject_status"),
        "subject",
        "status IN ('ACTIVE', 'DISABLED')",
        schema="app",
    )
    op.alter_column(
        "subject",
        "status",
        existing_type=sa.String(length=32),
        type_=sa.String(length=16),
        existing_nullable=False,
        schema="app",
    )
