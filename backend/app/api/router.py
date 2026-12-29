from fastapi import APIRouter

from app.api.v1.agents import router as agents_router
from app.api.v1.artifacts import router as artifacts_router
from app.api.v1.audit import router as audit_router
from app.api.v1.auth import router as auth_router
from app.api.v1.file_transfers import router as file_transfers_router
from app.api.v1.health_checks import router as health_checks_router
from app.api.v1.lab import router as lab_router
from app.api.v1.labs import router as labs_router
from app.api.v1.providers import router as providers_router
from app.api.v1.reports import router as reports_router
from app.api.v1.reservations import router as reservations_router
from app.api.v1.serial_ws import router as serial_ws_router
from app.api.v1.sessions import router as sessions_router
from app.api.v1.system import router as system_router
from app.api.v1.target_capabilities import router as target_capabilities_router
from app.api.v1.targets import router as targets_router
from app.api.v1.teams import router as teams_router
from app.api.v1.terminal_ws import router as terminal_ws_router
from app.api.v1.transcripts import router as transcripts_router
from app.api.v1.tunnel_ws import router as tunnel_ws_router

api_router = APIRouter(prefix="/api/v1")

api_router.include_router(targets_router)
api_router.include_router(target_capabilities_router)
api_router.include_router(reservations_router)
api_router.include_router(sessions_router)
api_router.include_router(serial_ws_router)
api_router.include_router(tunnel_ws_router)
api_router.include_router(terminal_ws_router)
api_router.include_router(providers_router)
api_router.include_router(agents_router)
api_router.include_router(auth_router)
api_router.include_router(audit_router)
api_router.include_router(labs_router)
api_router.include_router(lab_router)
api_router.include_router(system_router)
api_router.include_router(artifacts_router)
api_router.include_router(health_checks_router)
api_router.include_router(reports_router)
api_router.include_router(teams_router)
api_router.include_router(transcripts_router)
api_router.include_router(file_transfers_router)
