"""Paired collectors and idempotent remote capture mappings."""
from alembic import op
from wangchuan.collector_schema import COLLECTOR_DDL, COLLECTOR_TABLES

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    for sql in COLLECTOR_DDL:
        op.get_bind().exec_driver_sql(sql)


def downgrade():
    for table in COLLECTOR_TABLES:
        op.drop_table(table)
