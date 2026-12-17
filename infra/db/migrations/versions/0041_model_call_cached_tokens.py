"""为 app.model_call_record 增加 cached_input_tokens 列，用于观测云端前缀缓存命中率。"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0041_model_call_cached_tokens"
down_revision: str | None = "0040_account_lifecycle"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "model_call_record",
        sa.Column(
            "cached_input_tokens",
            sa.Integer(),
            nullable=True,
            comment="供应商统计的前缀缓存命中输入 Token 数。",
        ),
        schema="app",
    )


def downgrade() -> None:
    op.drop_column("model_call_record", "cached_input_tokens", schema="app")
