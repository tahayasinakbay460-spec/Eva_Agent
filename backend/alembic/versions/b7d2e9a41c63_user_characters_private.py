"""kullanıcı karakterleri gizli: "Herkes" sekmesine yalnızca hazır ve admin karakterleri

Sahibin kararı (2026-11-28): kullanıcının oluşturduğu karakter yalnızca kendi sekmesinde
görünür. Daha önce herkese açık kaydedilmiş, sahibi admin olmayan karakterler gizli yapılır.
Geri alınamaz (hangisinin önceden açık olduğu bilinmez); downgrade bir şey yapmaz.

Revision ID: b7d2e9a41c63
Revises: 285baecede43
Create Date: 2026-11-28 15:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "b7d2e9a41c63"
down_revision: str | Sequence[str] | None = "285baecede43"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        UPDATE personas SET visibility = 'private'
        WHERE type = 'character'
          AND visibility = 'public'
          AND owner_id IS NOT NULL
          AND owner_id NOT IN (SELECT id FROM users WHERE role = 'admin')
        """
    )


def downgrade() -> None:
    pass
