"""an announcement at the top of every page"""

from alembic import op

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE banner (
        id integer PRIMARY KEY CONSTRAINT banner_single CHECK (id = 1),
        text text NOT NULL,
        link text,
        until timestamptz,
        at timestamptz NOT NULL DEFAULT now())""")


def downgrade() -> None:
    op.execute("DROP TABLE banner")
