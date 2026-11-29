"""Allow private website reviews with text alone.

Revision ID: 0026
Revises: 0025
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("website_reviews", "rating", existing_type=sa.SmallInteger(), nullable=True)


def downgrade() -> None:
    op.alter_column("website_reviews", "rating", existing_type=sa.SmallInteger(), nullable=False)
