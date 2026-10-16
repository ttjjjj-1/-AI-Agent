from fastapi import APIRouter

from app.api.routes import agent, devices

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(devices.router)
api_router.include_router(agent.router)

__all__ = ["api_router"]
