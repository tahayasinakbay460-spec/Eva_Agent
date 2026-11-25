"""google ile giriş ve misafir hesabı (ADR 0016)

Revision ID: 285baecede43
Revises: a40e1f7c2d15
Create Date: 2026-11-25 14:53:30.408162

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "285baecede43"
down_revision: str | Sequence[str] | None = "a40e1f7c2d15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.add_column(sa.Column("google_sub", sa.String(length=255), nullable=True))
        batch_op.add_column(
            sa.Column("is_guest", sa.Boolean(), server_default=sa.false(), nullable=False)
        )
        batch_op.create_unique_constraint("uq_users_google_sub", ["google_sub"])


def downgrade() -> None:
    with op.batch_alter_table("users", schema=None) as batch_op:
        batch_op.drop_constraint("uq_users_google_sub", type_="unique")
        batch_op.drop_column("is_guest")
        batch_op.drop_column("google_sub")
