from fastapi import APIRouter

from app.presentation.api.v1 import admin_audit, auth, health, me, specializations

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(specializations.router)
api_router.include_router(me.router)
api_router.include_router(admin_audit.router)
