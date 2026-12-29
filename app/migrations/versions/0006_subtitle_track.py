"""a subtitle track, without saying which kind"""

from alembic import op

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("copy_delivery", "copy")
    op.create_check_constraint(
        "copy_delivery", "copy", "delivery IN ('track', 'separate', 'forced', 'burned_in', 'missing')")


def downgrade() -> None:
    op.execute("UPDATE copy SET delivery = 'separate' WHERE delivery = 'track'")
    op.drop_constraint("copy_delivery", "copy")
    op.create_check_constraint(
        "copy_delivery", "copy", "delivery IN ('separate', 'forced', 'burned_in', 'missing')")
