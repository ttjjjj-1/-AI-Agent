from fastapi import APIRouter

from app.api.routes import agent, devices, runs

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(devices.router)
api_router.include_router(agent.router)
api_router.include_router(runs.router)

__all__ = ["api_router"]
