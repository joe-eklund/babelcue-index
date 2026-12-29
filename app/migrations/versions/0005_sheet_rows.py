"""what the sheet says, apart from what is shown, so changes can be reviewed and corrected"""

from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE sheet_row (
        id serial PRIMARY KEY,
        kind text NOT NULL,
        key text NOT NULL,
        year integer,
        said jsonb,
        found jsonb,
        title_id integer REFERENCES title (id) ON DELETE SET NULL,
        CONSTRAINT sheet_row_once UNIQUE NULLS NOT DISTINCT (kind, key, year))""")
    op.execute("CREATE INDEX ix_sheet_row_title_id ON sheet_row (title_id)")
    op.execute("ALTER TABLE report ADD COLUMN corrected_from jsonb")


def downgrade() -> None:
    op.execute("ALTER TABLE report DROP COLUMN corrected_from")
    op.execute("DROP TABLE sheet_row")
