"""Database access. Tenant data can only be reached through tenant_tx().

The runtime role has no BYPASSRLS and every tenant table has a forced policy on
app.tenant_id, so a forgotten WHERE clause returns another tenant's rows to nobody:
the database filters them. set_config(..., true) is transaction-local, so the
scope cannot leak to the next transaction on a reused connection.
"""

from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row


class Database:
    def __init__(self, dsn: str):
        self._dsn = dsn
        self._conn = None

    def _connection(self):
        if self._conn is None or self._conn.closed:
            self._conn = psycopg.connect(self._dsn, row_factory=dict_row)
        return self._conn

    @contextmanager
    def tenant_tx(self, tenant_id: str):
        """One transaction, scoped to one tenant. Commits on success."""
        if not tenant_id:
            raise ValueError("tenant_id is required")
        conn = self._connection()
        try:
            with conn.transaction():
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_id,))
                yield conn
        except psycopg.OperationalError:
            self.close()
            raise

    @contextmanager
    def system_tx(self):
        """No tenant scope: only the SECURITY DEFINER functions are usable here."""
        conn = self._connection()
        try:
            with conn.transaction():
                yield conn
        except psycopg.OperationalError:
            self.close()
            raise

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None
