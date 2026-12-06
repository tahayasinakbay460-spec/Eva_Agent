"""Miras: bütün anılar dahil (hassaslar da)

Sahibin kararı (2026-12-06): Miras'a hassas olanlar dahil bütün anılar girer; anı seçimi ekranı
kaldırıldı. Daha önce hariç kalan anılar dahil edilir. Geri alınamaz (hangisinin elle hariç
tutulduğu bilinmez); downgrade bir şey yapmaz.

Revision ID: c4e8f1a2d6b9
Revises: b7d2e9a41c63
Create Date: 2026-12-06 12:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "c4e8f1a2d6b9"
down_revision: str | Sequence[str] | None = "b7d2e9a41c63"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("UPDATE memories SET legacy_scope = 'included' WHERE legacy_scope <> 'included'")


def downgrade() -> None:
    pass
