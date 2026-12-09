"""Allow at most one queued or running job per poll

Two Analyse clicks at once can't start two runs (app spec §6).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-09

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0003'
down_revision: Union[str, Sequence[str], None] = '0002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index('uq_jobs_active_poll', 'jobs', ['poll_id'], unique=True,
                    postgresql_where=sa.text("status IN ('queued', 'running')"))


def downgrade() -> None:
    op.drop_index('uq_jobs_active_poll', table_name='jobs')
