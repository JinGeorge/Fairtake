"""Open polls, and links the organiser can see again

``max_responses`` is set only for a poll anyone with the link can answer.
``links_*`` holds the encrypted links of a poll whose links are handed out,
until it closes (app spec §2.1).

Revision ID: 0005
Revises: 0004
Create Date: 2027-01-02

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0005'
down_revision: Union[str, Sequence[str], None] = '0004'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('polls', sa.Column('max_responses', sa.Integer(), nullable=True))
    op.add_column('polls', sa.Column('links_ciphertext', sa.LargeBinary(), nullable=True))
    op.add_column('polls', sa.Column('links_nonce', sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column('polls', 'links_nonce')
    op.drop_column('polls', 'links_ciphertext')
    op.drop_column('polls', 'max_responses')
