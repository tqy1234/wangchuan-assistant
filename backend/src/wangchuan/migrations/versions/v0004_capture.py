"""Durable local capture sessions and provisional groups."""
from alembic import op
from wangchuan.capture_schema import CAPTURE_DDL, CAPTURE_TABLES

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade():
    for sql in CAPTURE_DDL:
        op.get_bind().exec_driver_sql(sql)


def downgrade():
    for table in CAPTURE_TABLES:
        op.drop_table(table)
