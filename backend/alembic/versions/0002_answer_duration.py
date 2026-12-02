"""answer duration

给逐个作答加一列「单题停留时长」（毫秒）。

原因是原来只能靠 `answered_at` 相邻差值推算节奏：老人回头改一题，
这一行的时间戳就被刷成最后一次改动的时间，前面那段停留时长彻底丢失；
断点续填（隔天再答）时相邻差值动辄几万秒，平均值被拉平，
「答得比较快」这条提示实际上永远不触发。

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-02 10:52:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('assessment_answers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('duration_ms', sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('assessment_answers', schema=None) as batch_op:
        batch_op.drop_column('duration_ms')
