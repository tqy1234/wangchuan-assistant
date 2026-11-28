"""Imported annotations, experimental retrieval and append-only reviews."""
from alembic import op
from wangchuan.annotation_schema import ANNOTATION_DDL, ANNOTATION_TABLES

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    for sql in ANNOTATION_DDL:
        op.get_bind().exec_driver_sql(sql)


def downgrade():
    for table in ANNOTATION_TABLES:
        op.drop_table(table)
