"""parser version and parse result checks

문서 파서 단계: attachments.parser_version 추가와 파싱 결과 일관성 CHECK 제약.
기존 행은 모두 pending(파싱 필드 NULL)이어야 적용된다(현재 개발 DB 상태와 일치).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-26
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CHECKS = {
    "parse_pending_clean": "parse_status <> 'pending' OR (extracted_text IS NULL AND parse_error IS NULL "
                           "AND parser_version IS NULL AND parsed_at IS NULL)",
    "parse_done_recorded": "parse_status = 'pending' OR (parser_version IS NOT NULL AND parsed_at IS NOT NULL)",
    "parse_text_when_extracted": "parse_status NOT IN ('ok', 'partial') OR extracted_text IS NOT NULL",
    "parse_no_text_when_failed": "parse_status NOT IN ('failed', 'unsupported') OR extracted_text IS NULL",
    "parse_reason_required": "parse_status NOT IN ('partial', 'failed', 'unsupported') OR parse_error IS NOT NULL",
    "parse_ok_no_reason": "parse_status <> 'ok' OR parse_error IS NULL",
}


def upgrade() -> None:
    op.add_column("attachments", sa.Column("parser_version", sa.Text(), nullable=True))
    for name, cond in CHECKS.items():
        op.create_check_constraint(op.f(f"ck_attachments_{name}"), "attachments", cond)


def downgrade() -> None:
    for name in reversed(list(CHECKS)):
        op.drop_constraint(op.f(f"ck_attachments_{name}"), "attachments", type_="check")
    op.drop_column("attachments", "parser_version")
