from alembic import context
from sqlalchemy import create_engine, URL

from wangchuan.config import Settings
from wangchuan.models import Base
import wangchuan.catalog_models  # Register catalog tables for autogeneration.
import wangchuan.annotation_models  # Register imported annotations and reviews.
import wangchuan.capture_models  # Register capture observations and provisional groups.
import wangchuan.collector_models  # Register remote collector identity and observation mappings.

config = context.config


def run(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    settings = Settings()
    context.configure(
        url=URL.create("sqlite", database=str(settings.database_path)),
        target_metadata=Base.metadata, literal_binds=True,
    )
    with context.begin_transaction():
        context.run_migrations()
elif config.attributes.get("connection") is not None:
    run(config.attributes["connection"])
else:
    settings = Settings()
    settings.prepare_directories()
    engine = create_engine(URL.create("sqlite", database=str(settings.database_path)))
    with engine.begin() as connection:
        run(connection)
    engine.dispose()
