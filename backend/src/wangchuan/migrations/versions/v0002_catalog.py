"""Versioned character details, source mappings and visual assets."""
from alembic import op

from wangchuan.catalog_schema import CATALOG_DDL, CATALOG_TABLES

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    for sql in CATALOG_DDL:
        connection.exec_driver_sql(sql)


def downgrade():
    for table in CATALOG_TABLES:
        op.drop_table(table)
