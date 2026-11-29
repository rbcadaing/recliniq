"""Authentication dependencies.

``CurrentUserDep`` resolves the signed-in user from a bearer token. The user is reloaded on
every request, so a soft-deleted account or a changed role takes effect immediately rather than
when the access token expires. It also binds the user as the actor for the audit trail.

``require_role`` / ``AdminUserDep`` restrict a route to some roles (403 ``permission_denied``).
RBAC (US-01.4) builds on both.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.domain.accounts.entities import User
from app.domain.accounts.values import Role
from app.domain.errors import NotAuthenticatedError, PermissionDeniedError
from app.presentation.dependencies import AuditContextDep, TokenIssuerDep, UserRepositoryDep

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description="Access token from POST /api/v1/auth/login",
)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    issuer: TokenIssuerDep,
    users: UserRepositoryDep,
    audit: AuditContextDep,
) -> User:
    if credentials is None:
        raise NotAuthenticatedError
    claims = issuer.decode_access(credentials.credentials)
    user = await users.find(claims.user_id)
    if user is None:
        raise NotAuthenticatedError
    await audit.bind_actor(user.id)
    return user


CurrentUserDep = Annotated[User, Depends(get_current_user)]


def require_role(*roles: Role) -> Callable[[User], Awaitable[User]]:
    """Dependency allowing only users whose (reloaded) role is one of ``roles``."""

    async def check(user: CurrentUserDep) -> User:
        if user.role not in roles:
            raise PermissionDeniedError
        return user

    return check


AdminUserDep = Annotated[User, Depends(require_role(Role.ADMIN))]
