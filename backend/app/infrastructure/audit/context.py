"""Attribute database changes to the current request and actor for the audit triggers.

The ``audit_row_change()`` trigger reads two transaction-local settings,
``recliniq.request_id`` and ``recliniq.actor_id``. Importing this module registers a
session-wide ``after_begin`` listener that sets them from the request context variables when
a transaction begins. ``SqlAuditContext.bind_actor`` updates them for a transaction that is
already open, which is the usual case: authentication loads the user before it knows the actor.
"""

import uuid
from typing import Any

from sqlalchemy import Connection, event, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from app.core.middleware import actor_id_ctx, request_id_ctx

ACTOR_SETTING = "recliniq.actor_id"
REQUEST_SETTING = "recliniq.request_id"


def _bind_statement(request_id: str | None, actor_id: uuid.UUID | None) -> Any:
    # set_config(..., true) is transaction-local, so nothing leaks to the next transaction on
    # a pooled connection.
    return select(
        func.set_config(REQUEST_SETTING, request_id or "", True),
        func.set_config(ACTOR_SETTING, "" if actor_id is None else str(actor_id), True),
    )


@event.listens_for(Session, "after_begin")
def _bind_request_context(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    request_id, actor_id = request_id_ctx.get(), actor_id_ctx.get()
    if request_id is None and actor_id is None:
        return  # Nothing to bind (scripts, migrations): the trigger records nulls.
    connection.execute(_bind_statement(request_id, actor_id))


class SqlAuditContext:
    """Implements the application ``AuditContext`` port."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def bind_actor(self, user_id: uuid.UUID) -> None:
        actor_id_ctx.set(user_id)
        await self._session.execute(_bind_statement(request_id_ctx.get(), user_id))
