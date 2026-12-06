"""A judge's partial credit per grade, from 0 to 1, when it scores on a scale."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    with op.batch_alter_table("grades") as grades:
        grades.add_column(sa.Column("score", sa.Float))


def downgrade() -> None:
    with op.batch_alter_table("grades") as grades:
        grades.drop_column("score")
