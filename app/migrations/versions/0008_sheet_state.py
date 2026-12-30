"""whether the community sheet can still be read"""

from alembic import op

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE sheet_state (
        id integer PRIMARY KEY CONSTRAINT sheet_state_single CHECK (id = 1),
        problem text NOT NULL,
        lasting boolean NOT NULL,
        at timestamptz NOT NULL DEFAULT now(),
        retired boolean NOT NULL DEFAULT false)""")


def downgrade() -> None:
    op.execute("DROP TABLE sheet_state")
