"""The procrastinate app. Its job tables are created by the Alembic baseline migration,
not by `procrastinate schema --apply` (see architecture_docs/adr/0001)."""

import procrastinate

from hub.core.settings import get_settings

app = procrastinate.App(
    connector=procrastinate.PsycopgConnector(conninfo=get_settings().libpq_url),
    import_paths=["hub.worker.tasks"],
)
