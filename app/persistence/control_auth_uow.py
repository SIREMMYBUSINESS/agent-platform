"""Small transaction boundary for control-plane API-key authentication."""

from collections.abc import Callable
from sqlmodel import Session

from app.persistence.control_auth_repositories import (
    SQLControlPlaneApiKeyRepository,
    SQLControlPlaneApiKeyGrantRepository,
)
from app.persistence.directory_repositories import SQLTenantDatabaseAssignmentRepository


class ControlPlaneAuthUnitOfWork:
    """Owns only control-directory and API-key authentication records."""

    def __init__(self, session_factory: Callable[[], Session]) -> None:
        self._session_factory = session_factory
        self.session: Session | None = None
        self.api_keys: SQLControlPlaneApiKeyRepository | None = None
        self.api_key_grants: SQLControlPlaneApiKeyGrantRepository | None = None
        self.tenant_database_assignments: SQLTenantDatabaseAssignmentRepository | None = None

    def __enter__(self):
        self.session = self._session_factory()
        try:
            self.session.begin()
            self.api_keys = SQLControlPlaneApiKeyRepository(self.session)
            self.api_key_grants = SQLControlPlaneApiKeyGrantRepository(self.session)
            self.tenant_database_assignments = SQLTenantDatabaseAssignmentRepository(self.session)
            return self
        except BaseException:
            self.session.close()
            self.session = None
            raise

    def __exit__(self, exc_type, exc, traceback):
        if self.session is None:
            return False
        try:
            if exc_type is None:
                try:
                    self.session.commit()
                except BaseException:
                    self.session.rollback()
                    raise
            else:
                self.session.rollback()
        finally:
            self.session.close()
            self.session = None
        return False
