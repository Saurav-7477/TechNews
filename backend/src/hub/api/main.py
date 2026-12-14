from fastapi import FastAPI

from hub import __version__
from hub.api.routers import health
from hub.core.logging import configure_logging
from hub.core.settings import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    app = FastAPI(title="ArXiv Intelligence Hub", version=__version__)
    app.include_router(health.router, prefix="/api")
    return app


app = create_app()
