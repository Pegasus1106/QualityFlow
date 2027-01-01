from __future__ import annotations

import os

from alembic import context
from sqlalchemy import create_engine

url = os.environ.get("QF_MIGRATION_DATABASE_URL")
if not url:
    raise SystemExit("QF_MIGRATION_DATABASE_URL (owner role) is required to run migrations")

engine = create_engine(url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
    with context.begin_transaction():
        context.run_migrations()
