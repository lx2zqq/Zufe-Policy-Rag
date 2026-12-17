"""聚合 v1 全部路由。"""

from fastapi import APIRouter

from app.api.v1 import (
    admin,
    admin_assistance,
    assistance,
    auth,
    feedback,
    health,
    notices,
    policies,
    qa,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(qa.router)
api_router.include_router(feedback.router)
api_router.include_router(policies.router)
api_router.include_router(notices.router)
api_router.include_router(assistance.router)
api_router.include_router(admin.router)
api_router.include_router(admin_assistance.router)
