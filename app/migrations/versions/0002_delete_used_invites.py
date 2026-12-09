"""Delete used invites instead of marking them

A used invite's row is now deleted in the transaction that inserts its
response, so the two rows never share a Postgres xmin (app spec §3).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Rows already marked used stand for links that were used: drop them.
    op.execute("DELETE FROM invites WHERE used")
    op.drop_column('invites', 'used')


def downgrade() -> None:
    op.add_column('invites', sa.Column('used', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.alter_column('invites', 'used', server_default=None)
