"""answer pause breakdown and user preferences

A-17：assessment_answers 增 speaking_ms / hidden_ms，记录单题净停留里
被朗读与切后台扣掉的时长；复核页显示明细并可标「秒答」。
A-18：users 增 preferences（JSON，可空），老人端显示偏好随账号跨设备同步。

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-16 23:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('assessment_answers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('speaking_ms', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('hidden_ms', sa.Integer(), nullable=True))
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('preferences', sa.JSON(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('preferences')
    with op.batch_alter_table('assessment_answers', schema=None) as batch_op:
        batch_op.drop_column('hidden_ms')
        batch_op.drop_column('speaking_ms')
