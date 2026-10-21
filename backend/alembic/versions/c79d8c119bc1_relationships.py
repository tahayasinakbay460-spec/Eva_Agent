"""ilişki evresi: kullanıcı ↔ persona (§5.2)

Revision ID: c79d8c119bc1
Revises: b9d73211a0e6
Create Date: 2026-10-21 19:33:15.744559

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c79d8c119bc1"
down_revision: str | Sequence[str] | None = "b9d73211a0e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "relationships",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("persona_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(length=16), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["persona_id"], ["personas.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "persona_id"),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("relationships")
