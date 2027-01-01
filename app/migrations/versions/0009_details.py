"""the name and texts of somebody's own index"""

from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE details (
        id integer PRIMARY KEY CONSTRAINT details_single CHECK (id = 1),
        name text NOT NULL,
        about text NOT NULL,
        privacy text NOT NULL,
        privacy_at timestamptz,
        checked boolean NOT NULL DEFAULT false)""")


def downgrade() -> None:
    op.execute("DROP TABLE details")
