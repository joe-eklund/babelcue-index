"""what was added or updated recently"""

from alembic import op

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""CREATE TABLE news (
        id serial PRIMARY KEY,
        title_id integer NOT NULL REFERENCES title (id) ON DELETE CASCADE,
        at timestamptz NOT NULL DEFAULT now(),
        what text NOT NULL,
        before text,
        CONSTRAINT news_what CHECK (what IN ('added', 'answer', 'details', 'verified')))""")
    op.execute("CREATE INDEX ix_news_title_id ON news (title_id)")
    op.execute("CREATE INDEX ix_news_at ON news (at)")


def downgrade() -> None:
    op.execute("DROP TABLE news")
