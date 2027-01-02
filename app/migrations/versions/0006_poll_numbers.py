"""Number each organiser's polls, so their colours take turns

Existing polls are numbered in the order they were created (UIDesign.md,
"Colours and shapes").

Revision ID: 0006
Revises: 0005
Create Date: 2027-01-02

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0006'
down_revision: Union[str, Sequence[str], None] = '0005'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('polls', sa.Column('number', sa.Integer(), nullable=False, server_default='0'))
    op.execute("""
        UPDATE polls SET number = ranked.n FROM (
            SELECT p.id, row_number() OVER (
                PARTITION BY p.owner_id
                ORDER BY p.created_on, (SELECT min(e.created_at) FROM poll_events e WHERE e.poll_id = p.id), p.id) - 1 AS n
            FROM polls p) ranked
        WHERE polls.id = ranked.id""")
    op.alter_column('polls', 'number', server_default=None)


def downgrade() -> None:
    op.drop_column('polls', 'number')
