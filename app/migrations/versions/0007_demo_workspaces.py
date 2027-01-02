"""Temporary workspaces for the public demo

Revision ID: 0007
Revises: 0006
Create Date: 2027-01-02

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0007'
down_revision: Union[str, Sequence[str], None] = '0006'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('organisers', sa.Column('demo_expires_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('polls', sa.Column('demo_sample', sa.String(length=32), nullable=True))
    op.create_table('demo_usage',
                    sa.Column('day', sa.Date(), nullable=False),
                    sa.Column('analyses', sa.Integer(), nullable=False),
                    sa.PrimaryKeyConstraint('day', name=op.f('pk_demo_usage')))


def downgrade() -> None:
    op.drop_table('demo_usage')
    op.drop_column('polls', 'demo_sample')
    op.drop_column('organisers', 'demo_expires_at')
