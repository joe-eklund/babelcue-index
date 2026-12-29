"""IMDb and TMDB numbers"""

from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE title ADD COLUMN imdb text, ADD COLUMN tmdb integer, ADD COLUMN numbers_from text,
        ADD COLUMN numbers_checked_at timestamptz, ADD COLUMN numbers_found jsonb,
        ADD CONSTRAINT title_numbers_from CHECK (numbers_from IN ('wikidata', 'admin'))""")


def downgrade() -> None:
    op.execute("""ALTER TABLE title DROP COLUMN imdb, DROP COLUMN tmdb, DROP COLUMN numbers_from,
        DROP COLUMN numbers_checked_at, DROP COLUMN numbers_found""")
