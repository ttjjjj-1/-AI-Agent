from fastapi import APIRouter

from app.api.routes import devices

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(devices.router)

__all__ = ["api_router"]
