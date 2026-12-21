"""rule driven scoring

B-13「权重表驱动打分 + 可解释增强」的落库部分。

三件事：
1. `match_runs` 补权重快照、权重指纹与判定规则编号。阈值一直有快照，权重没有——
   复盘一次历史匹配时，候选里的规则编号（W-01…W-12）查不到当次取值，
   「可解释」就只剩编号。判定规则同理：权重改了之后重算出来的规则与当时不是同一套。
2. `match_candidates` 补 `score_breakdown`：匹配度的加总项与是否被 100 封顶。
3. `matching_rules` 补齐新增的 7 个权重 key。

第 3 条是数据迁移，不是建表：`seed_matching_rules` 原来写「表非空就整批跳过」，
已存在的库不会重建，新 key 永远补不进去。这里按 key 逐条补，
种子函数同步改成按 key 补齐，两条路径覆盖「新库」与「已存在的库」。

`distinctive_weighting` 存成 1.0 / 0.0：列类型是 Float，读出来按 `!= 0` 判真。

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21 10:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# 新增权重：key → (取值, 说明)。取值与引擎默认值一致，迁移不改行为。
NEW_RULES = [
    ("protective_penalty", 2.0, "保护性征象扣分（W-04，合法区间 0.0~100.0）"),
    ("top_n", 5.0, "候选返回条数（W-07，合法区间 3.0~20.0）"),
    ("distinctive_weighting", 1.0, "区分度加权开关（W-08，合法区间 0.0~1.0）"),
    ("idf_floor", 0.5, "区分度系数下限（W-09，合法区间 0.0~10.0）"),
    ("idf_cap", 2.0, "区分度系数上限（W-10，合法区间 0.0~10.0）"),
    ("pattern_bonus", 3.0, "症状组合默认加分（W-11，合法区间 0.0~100.0）"),
    ("min_core_hits_for_alert", 2.0, "触发提醒所需核心症状命中数（W-12，合法区间 0.0~20.0）"),
]


def upgrade() -> None:
    """Upgrade schema."""
    with op.batch_alter_table('match_runs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('weights_snapshot', sa.JSON(), nullable=False, server_default='{}'))
        batch_op.add_column(sa.Column('weights_fingerprint', sa.String(length=16), nullable=False, server_default=''))
        batch_op.add_column(sa.Column('decision_rules', sa.JSON(), nullable=False, server_default='[]'))

    with op.batch_alter_table('match_candidates', schema=None) as batch_op:
        batch_op.add_column(sa.Column('score_breakdown', sa.JSON(), nullable=False, server_default='{}'))

    # 按 key 逐条补，不整批插：历史库里可能已经有人手工加过其中某一条
    connection = op.get_bind()
    existing = {
        row[0]
        for row in connection.execute(sa.text("SELECT key FROM matching_rules")).fetchall()
    }
    for key, value, description in NEW_RULES:
        if key in existing:
            continue
        # updated_at 用 SQL 里的 CURRENT_TIMESTAMP，不能当绑定参数传——
        # 绑定参数是值，传函数进去会被当字符串存。
        connection.execute(
            sa.text(
                "INSERT INTO matching_rules (key, value, description, updated_by, updated_at) "
                "VALUES (:key, :value, :description, :updated_by, CURRENT_TIMESTAMP)"
            ),
            {
                "key": key,
                "value": value,
                "description": description,
                "updated_by": "系统初始化",
            },
        )


def downgrade() -> None:
    """Downgrade schema."""
    connection = op.get_bind()
    for key, _value, _description in NEW_RULES:
        connection.execute(sa.text("DELETE FROM matching_rules WHERE key = :key"), {"key": key})

    with op.batch_alter_table('match_candidates', schema=None) as batch_op:
        batch_op.drop_column('score_breakdown')

    with op.batch_alter_table('match_runs', schema=None) as batch_op:
        batch_op.drop_column('decision_rules')
        batch_op.drop_column('weights_fingerprint')
        batch_op.drop_column('weights_snapshot')
