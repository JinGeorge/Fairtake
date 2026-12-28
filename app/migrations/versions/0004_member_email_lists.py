"""Member email lists and group links

One encrypted row per address on a poll's email list, deleted when the poll
closes (app spec §2.1).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-28

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0004'
down_revision: Union[str, Sequence[str], None] = '0003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('polls', sa.Column('group_token_hash', sa.String(length=64), nullable=True))
    op.create_unique_constraint(op.f('uq_polls_group_token_hash'), 'polls', ['group_token_hash'])
    op.add_column('polls', sa.Column('emailed_all', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.alter_column('polls', 'emailed_all', server_default=None)
    op.create_table(
        'poll_members',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('poll_id', sa.Uuid(), nullable=False),
        sa.Column('address_hash', sa.String(length=64), nullable=False),
        sa.Column('ciphertext', sa.LargeBinary(), nullable=False),
        sa.Column('nonce', sa.LargeBinary(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('resend', sa.Boolean(), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('next_try_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('waiting', 'queued', 'sent', 'failed')", name=op.f('ck_poll_members_status')),
        sa.ForeignKeyConstraint(['poll_id'], ['polls.id'], name=op.f('fk_poll_members_poll_id_polls'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_poll_members')),
        sa.UniqueConstraint('poll_id', 'address_hash', name=op.f('uq_poll_members_poll_id')),
    )


def downgrade() -> None:
    op.drop_table('poll_members')
    op.drop_constraint(op.f('uq_polls_group_token_hash'), 'polls', type_='unique')
    op.drop_column('polls', 'emailed_all')
    op.drop_column('polls', 'group_token_hash')
