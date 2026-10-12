from fastapi import FastAPI

from app.api import health
from app.api.error_handlers import register_exception_handlers
from app.api.routes import api_router
from app.core.config import get_settings


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        debug=settings.debug,
    )
    app.include_router(health.router)
    app.include_router(api_router)
    register_exception_handlers(app)
    return app


app = create_app()
