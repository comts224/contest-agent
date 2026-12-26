"""notice_meta extraction fields

Gemini 구조화 추출 단계: notice_meta에 요약·신청 방법·충돌·필드별 상태·모델·프롬프트 버전·토큰 사용량 추가.
현재 notice_meta는 비어 있다(개발 DB 기준). 기존 행이 있어도 새 컬럼은 NULL 또는 기본값으로 채워진다.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-26
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: Union[str, None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CHECKS = {
    "llm_version_recorded": "extractor <> 'gemini' OR (model IS NOT NULL AND prompt_version IS NOT NULL)",
    "failed_has_no_values": "extraction_status <> 'failed' OR (apply_type = 'unknown' AND apply_end_date IS NULL "
                            "AND required_documents = '[]'::jsonb)",
}


def upgrade() -> None:
    op.add_column("notice_meta", sa.Column("summary", sa.Text(), nullable=True))
    op.add_column("notice_meta", sa.Column("apply_method", sa.Text(), nullable=True))
    op.add_column("notice_meta", sa.Column("conflicts", postgresql.JSONB(), nullable=False,
                                           server_default=sa.text("'[]'::jsonb")))
    op.add_column("notice_meta", sa.Column("field_status", postgresql.JSONB(), nullable=False,
                                           server_default=sa.text("'{}'::jsonb")))
    op.add_column("notice_meta", sa.Column("model", sa.Text(), nullable=True))
    op.add_column("notice_meta", sa.Column("prompt_version", sa.Text(), nullable=True))
    op.add_column("notice_meta", sa.Column("usage", postgresql.JSONB(), nullable=False,
                                           server_default=sa.text("'{}'::jsonb")))
    for name, cond in CHECKS.items():
        op.create_check_constraint(op.f(f"ck_notice_meta_{name}"), "notice_meta", cond)


def downgrade() -> None:
    for name in reversed(list(CHECKS)):
        op.drop_constraint(op.f(f"ck_notice_meta_{name}"), "notice_meta", type_="check")
    for col in ("usage", "prompt_version", "model", "field_status", "conflicts", "apply_method", "summary"):
        op.drop_column("notice_meta", col)
