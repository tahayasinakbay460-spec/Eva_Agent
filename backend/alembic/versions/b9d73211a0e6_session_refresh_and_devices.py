"""oturum: kısa ömürlü erişim token'ı, dönen yenileme token'ı, cihaz bilgisi (ADR 0012)

Revision ID: b9d73211a0e6
Revises: ae9e93c452a2
Create Date: 2026-10-21 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b9d73211a0e6"
down_revision: str | Sequence[str] | None = "ae9e93c452a2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table("sessions", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("access_expires_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("refresh_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("prev_refresh_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("device_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("device_label", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
    # Eski oturumlar kendi bitiş anlarına kadar geçerli kalsın; yenileme token'ları yok,
    # süre dolunca yeniden giriş istenir.
    op.execute("UPDATE sessions SET access_expires_at = expires_at")
    with op.batch_alter_table("sessions", schema=None) as batch_op:
        batch_op.alter_column(
            "access_expires_at", existing_type=sa.DateTime(timezone=True), nullable=False
        )
        batch_op.create_index("ix_sessions_device_hash", ["device_hash"], unique=False)
        batch_op.create_index("ix_sessions_prev_refresh_hash", ["prev_refresh_hash"], unique=False)
        batch_op.create_unique_constraint("uq_sessions_refresh_hash", ["refresh_hash"])


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table("sessions", schema=None) as batch_op:
        batch_op.drop_constraint("uq_sessions_refresh_hash", type_="unique")
        batch_op.drop_index("ix_sessions_prev_refresh_hash")
        batch_op.drop_index("ix_sessions_device_hash")
        batch_op.drop_column("last_used_at")
        batch_op.drop_column("device_label")
        batch_op.drop_column("device_hash")
        batch_op.drop_column("refreshed_at")
        batch_op.drop_column("prev_refresh_hash")
        batch_op.drop_column("refresh_hash")
        batch_op.drop_column("access_expires_at")
