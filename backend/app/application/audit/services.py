"""Audit log use cases."""

from app.application.audit.ports import AuditLogPage, AuditLogReader
from app.domain.audit.entities import AuditLogFilter


class ListAuditLogs:
    """Search the audit log, newest first. Authorization is enforced by the caller's route."""

    def __init__(self, reader: AuditLogReader) -> None:
        self._reader = reader

    async def execute(self, criteria: AuditLogFilter, *, limit: int, offset: int) -> AuditLogPage:
        return await self._reader.search(criteria, limit=limit, offset=offset)
