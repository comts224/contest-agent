"""change detection tables

중요 변경 감지 단계: 통합 갱신 실행 기록(refresh_runs), 공지별 중요 항목의 직전 값(notice_snapshots),
중요 변경 기록(notice_changes)을 추가한다. 기존 테이블·행은 바꾸지 않는다(새 테이블 3개만).
원문 전체의 변경 이력은 저장하지 않는다(중요 항목의 직전 값과 중요 변경만).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SHA = "'^[0-9a-f]{64}$'"


def upgrade() -> None:
    op.create_table(
        "refresh_runs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.Text(), server_default="running", nullable=False),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("live", sa.Boolean(), nullable=False),
        sa.Column("steps", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column("gemini_calls", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.CheckConstraint("status IN ('running', 'ok', 'partial', 'failed', 'stopped')",
                           name=op.f("ck_refresh_runs_status")),
        sa.CheckConstraint("trigger IN ('manual', 'scheduled', 'baseline')", name=op.f("ck_refresh_runs_trigger")),
        sa.CheckConstraint("status = 'running' OR finished_at IS NOT NULL",
                           name=op.f("ck_refresh_runs_finished_when_done")),
        sa.CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name=op.f("ck_refresh_runs_time_order")),
        sa.CheckConstraint("gemini_calls >= 0", name=op.f("ck_refresh_runs_gemini_calls_nonneg")),
        sa.CheckConstraint("jsonb_typeof(steps) = 'object'", name=op.f("ck_refresh_runs_steps_object")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_refresh_runs")),
    )
    op.create_index("ix_refresh_runs_started_at", "refresh_runs", [sa.literal_column("started_at DESC")],
                    unique=False)

    op.create_table(
        "notice_snapshots",
        sa.Column("notice_id", sa.BigInteger(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("snapshot_version", sa.Text(), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("revision", sa.Integer(), server_default="1", nullable=False),
        sa.Column("analysis_input_hash", sa.String(length=64), nullable=True),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("refresh_run_id", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(f"snapshot_hash ~ {SHA}", name=op.f("ck_notice_snapshots_snapshot_hash_format")),
        sa.CheckConstraint("revision >= 1", name=op.f("ck_notice_snapshots_revision_positive")),
        sa.CheckConstraint("jsonb_typeof(snapshot) = 'object'", name=op.f("ck_notice_snapshots_snapshot_object")),
        sa.ForeignKeyConstraint(["notice_id"], ["notices.id"], name=op.f("fk_notice_snapshots_notice_id_notices"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["refresh_run_id"], ["refresh_runs.id"],
                                name=op.f("fk_notice_snapshots_refresh_run_id_refresh_runs"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("notice_id", name=op.f("pk_notice_snapshots")),
    )

    op.create_table(
        "notice_changes",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("notice_id", sa.BigInteger(), nullable=False),
        sa.Column("refresh_run_id", sa.BigInteger(), nullable=True),
        sa.Column("detected_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("change_type", sa.Text(), nullable=False),
        sa.Column("changes", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("revision_before", sa.Integer(), nullable=True),
        sa.CheckConstraint("change_type IN ('new', 'updated')", name=op.f("ck_notice_changes_change_type")),
        sa.CheckConstraint("jsonb_typeof(changes) = 'array'", name=op.f("ck_notice_changes_changes_array")),
        sa.CheckConstraint("change_type = 'new' OR jsonb_array_length(changes) > 0",
                           name=op.f("ck_notice_changes_updated_has_changes")),
        sa.CheckConstraint(f"fingerprint ~ {SHA}", name=op.f("ck_notice_changes_fingerprint_format")),
        sa.ForeignKeyConstraint(["notice_id"], ["notices.id"], name=op.f("fk_notice_changes_notice_id_notices"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["refresh_run_id"], ["refresh_runs.id"],
                                name=op.f("fk_notice_changes_refresh_run_id_refresh_runs"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notice_changes")),
        sa.UniqueConstraint("notice_id", "fingerprint", name=op.f("uq_notice_changes_notice_id_fingerprint")),
    )
    op.create_index("ix_notice_changes_detected_at", "notice_changes", ["detected_at"], unique=False)
    op.create_index("ix_notice_changes_notice_id_id", "notice_changes", ["notice_id", "id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_notice_changes_notice_id_id", table_name="notice_changes")
    op.drop_index("ix_notice_changes_detected_at", table_name="notice_changes")
    op.drop_table("notice_changes")
    op.drop_table("notice_snapshots")
    op.drop_index("ix_refresh_runs_started_at", table_name="refresh_runs")
    op.drop_table("refresh_runs")
