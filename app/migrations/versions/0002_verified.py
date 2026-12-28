"""the admin can verify an entry"""

from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint('report_source', 'report', type_='check')
    op.create_check_constraint('report_source', 'report', "source IN ('sheet', 'admin', 'verified')")
    op.create_index('report_verified_once', 'report', ['title_id', 'season', 'episode'], unique=True,
                    postgresql_where="source = 'verified'", postgresql_nulls_not_distinct=True)


def downgrade() -> None:
    op.drop_index('report_verified_once', 'report')
    op.execute("DELETE FROM report WHERE source = 'verified'")
    op.drop_constraint('report_source', 'report', type_='check')
    op.create_check_constraint('report_source', 'report', "source IN ('sheet', 'admin')")
