"""Alembic environment. MAD runs migrations from `Store.migrate()` with its own connection,
so no URL (and no password) is ever written to a config file."""

from __future__ import annotations

from alembic import context

from mad_api.store import Base

connection = context.config.attributes.get("connection")
if connection is None:
    raise RuntimeError("run migrations through mad_api.store.Store.migrate()")

context.configure(
    connection=connection,
    target_metadata=Base.metadata,
    render_as_batch=connection.dialect.name == "sqlite",
)
with context.begin_transaction():
    context.run_migrations()
