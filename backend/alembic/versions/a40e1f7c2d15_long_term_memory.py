"""uzun ömürlü hafıza: yıl özetleri + Postgres'te anı araması için trigram indeksi (ADR 0015)

Revision ID: a40e1f7c2d15
Revises: 5c994c0cfbe7
Create Date: 2026-11-25 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a40e1f7c2d15"
down_revision: str | Sequence[str] | None = "5c994c0cfbe7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "memory_summaries",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("persona_id", sa.Uuid(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("memory_count", sa.Integer(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["persona_id"], ["personas.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "persona_id", "year", name="uq_memory_summaries_year"),
    )
    if op.get_bind().dialect.name == "postgresql":
        # Anı araması "metnin içinde geçiyor mu" (LIKE '%kök%') sorar; normal indeks buna
        # yardım edemez, tablo baştan sona taranır. Trigram indeksi metni 3'er harflik
        # parçalara böler ve bu aramayı indeksten yapar. 40 yılda ~44 bin anıda fark büyük.
        op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
        op.execute(
            "CREATE INDEX ix_memories_search_trgm ON memories USING gin (search_text gin_trgm_ops)"
        )
    else:
        # SQLite'ta trigram yok; model ile şema aynı kalsın diye düz indeks.
        op.create_index("ix_memories_search_trgm", "memories", ["search_text"])


def downgrade() -> None:
    op.drop_index("ix_memories_search_trgm", table_name="memories")
    op.drop_table("memory_summaries")
