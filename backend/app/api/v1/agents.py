import hashlib
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import get_db, require_role
from app.core.config import settings
from app.repositories.agent_config_repository import AgentConfigRepository
from app.repositories.agent_operation_repository import AgentOperationRepository
from app.repositories.agent_repository import AgentRepository
from app.repositories.audit_repository import AuditRepository
from app.repositories.session_repository import SessionRepository
from app.schemas.agent import (
    AgentConfigApplyReport,
    AgentConfigApplyStateResponse,
    AgentConfigPullRequest,
    AgentConfigPullResponse,
    AgentConfigStateResponse,
    AgentConfigUpdate,
    AgentConfigVersionResponse,
    AgentCreate,
    AgentEnrollmentCreate,
    AgentEnrollmentResponse,
    AgentEnrollRequest,
    AgentEnrollResponse,
    AgentHeartbeat,
    AgentOperationCompleteRequest,
    AgentOperationCompleteResponse,
    AgentOperationPayload,
    AgentOperationPollRequest,
    AgentOperationPollResponse,
    AgentResponse,
    AgentSigningKeyResponse,
)
from app.services.agent_config_service import AgentConfigService
from app.services.agent_operation_service import AgentOperationService
from app.services.agent_service import AgentService
from app.services.audit_service import AuditService

AGENT_WEB_DIR = Path(__file__).resolve().parents[2] / "web" / "agent"

router = APIRouter(prefix="/agents", tags=["Agents"])
bearer = HTTPBearer(auto_error=False)


def get_service(db: Annotated[Session, Depends(get_db)]) -> AgentService:
    return AgentService(AgentRepository(db))


Service = Annotated[AgentService, Depends(get_service)]
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def get_config_service(db: Annotated[Session, Depends(get_db)]) -> AgentConfigService:
    return AgentConfigService(
        AgentConfigRepository(db),
        AuditService(AuditRepository(db)),
    )


ConfigService = Annotated[AgentConfigService, Depends(get_config_service)]


def get_operation_service(db: Annotated[Session, Depends(get_db)]) -> AgentOperationService:
    return AgentOperationService(
        AgentOperationRepository(db),
        SessionRepository(db),
        AgentRepository(db),
    )


OperationService = Annotated[AgentOperationService, Depends(get_operation_service)]


def _authenticate_agent(agent_id: str, credentials: Credentials, service: Service):
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Agent credential required")
    agent = service.authenticate_credential(credentials.credentials)
    if agent.id != agent_id:
        raise HTTPException(status_code=403, detail="Credential does not belong to this Agent")
    return agent


def _sha256_of(name: str) -> str:
    return hashlib.sha256((AGENT_WEB_DIR / name).read_bytes()).hexdigest()


def build_install_command(base_url: str, token: str) -> str:
    """Download the installer, verify its checksum, then run it with the agent checksum."""
    insecure = " --allow-insecure-http" if base_url.startswith("http://") else ""
    return (
        f"curl -fsSL {base_url}/web/agent/install.sh -o targethub-install.sh && "
        f"echo '{_sha256_of('install.sh')}  targethub-install.sh' | sha256sum -c - && "
        f"sudo bash targethub-install.sh --targethub-url '{base_url}' "
        f"--enrollment-token '{token}' --agent-sha256 {_sha256_of('targethub_agent.py')}{insecure}"
    )


def build_windows_install_command(base_url: str, token: str) -> str:
    """PowerShell (elevated) equivalent: download, verify installer hash, run with agent hash."""
    insecure = " -AllowInsecureHttp" if base_url.startswith("http://") else ""
    installer_url = f"{base_url}/web/agent/install.ps1"
    return (
        f"$ErrorActionPreference='Stop'; $u='{base_url}'; "
        "$f=\"$env:TEMP\\targethub-install.ps1\"; "
        f"$q='{installer_url}'; $off=0; $total=-1; $o=[IO.File]::Create($f); "
        "try {while ($total -lt 0 -or $off -lt $total) {"
        "$r=[Net.HttpWebRequest]::Create($q); $r.Proxy=$null; "
        "$r.Timeout=15000; $r.ReadWriteTimeout=15000; "
        "$r.AddRange([long]$off,[long]($off+4095)); $p=$r.GetResponse(); "
        "$cr=$p.Headers['Content-Range']; $i=$p.GetResponseStream(); "
        "$m=[IO.MemoryStream]::new(); try {$i.CopyTo($m); $b=$m.ToArray()} "
        "finally {$m.Dispose(); $i.Dispose(); $p.Dispose()}; "
        "if (!$b.Length) {throw 'TargetHub installer download returned no data'}; "
        "$o.Write($b,0,$b.Length); $off += $b.Length; "
        "$total=if($cr){[long](($cr -split '/')[1])}else{$off}"
        "}} finally {$o.Dispose()}; "
        f"if ((Get-FileHash $f -Algorithm SHA256).Hash -ne '{_sha256_of('install.ps1')}') "
        "{ throw 'installer checksum mismatch' }; "
        "powershell -NoProfile -ExecutionPolicy Bypass -File $f -TargetHubUrl $u "
        f"-EnrollmentToken '{token}' -AgentSha256 {_sha256_of('targethub_agent.py')}{insecure}"
    )


@router.get("", response_model=list[AgentResponse])
def list_agents(service: Service, _admin=Depends(require_role("admin"))):
    return service.list_agents()


@router.get("/enrollments", response_model=list[AgentEnrollmentResponse])
def list_enrollments(service: Service, _admin=Depends(require_role("admin"))):
    return service.list_enrollments()


@router.post("/enrollments", response_model=AgentEnrollmentResponse, status_code=201)
def create_enrollment(request: AgentEnrollmentCreate, service: Service, _admin=Depends(require_role("admin"))):
    enrollment, token = service.create_enrollment(request.agent_name)
    base_url = settings.targethub_public_url.rstrip("/")
    return AgentEnrollmentResponse(
        id=enrollment.id,
        agent_name=enrollment.agent_name,
        expires_at=enrollment.expires_at,
        used_at=enrollment.used_at,
        agent_id=enrollment.agent_id,
        created_at=enrollment.created_at,
        token=token,
        targethub_url=base_url,
        install_command=build_install_command(base_url, token),
        install_command_windows=build_windows_install_command(base_url, token),
    )


@router.post("/enroll", response_model=AgentEnrollResponse)
def enroll_agent(request: AgentEnrollRequest, service: Service):
    # Public by design: an Agent has no user account and authenticates with a
    # short-lived, single-use enrollment token instead of a TargetHub user token.
    agent, credential = service.enroll(request.token, request.hostname)
    return AgentEnrollResponse(
        agent=agent,
        credential=credential,
        heartbeat_url=f"{settings.targethub_public_url.rstrip('/')}/api/v1/agents/{agent.id}/heartbeat",
        config_signing_key=service.config_signing_key(agent),
    )


@router.post("/register", response_model=AgentResponse, status_code=201, deprecated=True)
def register_agent(request: AgentCreate, service: Service, _admin=Depends(require_role("admin"))):
    return service.register(request.name, request.hostname)


@router.post("/{agent_id}/heartbeat", response_model=AgentResponse)
def heartbeat(
    agent_id: str,
    request: AgentHeartbeat,
    credentials: Credentials,
    service: Service,
):
    agent = _authenticate_agent(agent_id, credentials, service)
    return service.heartbeat(
        agent,
        request.hostname,
        request.resources,
        request.agent_version,
        request.agent_build_id,
        request.agent_sha256,
        request.platform,
        request.profiles,
    )


@router.get("/{agent_id}/config", response_model=AgentConfigStateResponse)
def get_agent_config(
    agent_id: str,
    config: ConfigService,
    _admin=Depends(require_role("admin")),
):
    return config.state(agent_id)


@router.get(
    "/{agent_id}/config/versions",
    response_model=list[AgentConfigVersionResponse],
)
def list_agent_config_versions(
    agent_id: str,
    config: ConfigService,
    limit: int = Query(default=20, ge=1, le=100),
    _admin=Depends(require_role("admin")),
):
    return config.history(agent_id, limit)


@router.put("/{agent_id}/config", response_model=AgentConfigStateResponse)
def publish_agent_config(
    agent_id: str,
    request: AgentConfigUpdate,
    config: ConfigService,
    admin=Depends(require_role("admin")),
):
    return config.publish(agent_id, request, admin.username)


@router.post(
    "/{agent_id}/config/signing-key",
    response_model=AgentSigningKeyResponse,
)
def issue_agent_signing_key(
    agent_id: str,
    credentials: Credentials,
    service: Service,
    config: ConfigService,
):
    agent = _authenticate_agent(agent_id, credentials, service)
    return AgentSigningKeyResponse(config_signing_key=config.signing_key(agent, "legacy"))


@router.post("/{agent_id}/config/pull", response_model=AgentConfigPullResponse)
def pull_agent_config(
    agent_id: str,
    request: AgentConfigPullRequest,
    credentials: Credentials,
    service: Service,
    config: ConfigService,
):
    agent = _authenticate_agent(agent_id, credentials, service)
    return AgentConfigPullResponse(config=config.pull(agent, request.applied_version))


@router.post("/{agent_id}/config/apply", response_model=AgentConfigApplyStateResponse)
def apply_agent_config(
    agent_id: str,
    request: AgentConfigApplyReport,
    credentials: Credentials,
    service: Service,
    config: ConfigService,
):
    agent = _authenticate_agent(agent_id, credentials, service)
    return config.report_apply(agent, request)


@router.post("/{agent_id}/operations/poll", response_model=AgentOperationPollResponse)
async def poll_agent_operation(
    agent_id: str,
    request: AgentOperationPollRequest,
    credentials: Credentials,
    service: Service,
    operations: OperationService,
):
    await run_in_threadpool(_authenticate_agent, agent_id, credentials, service)
    operation = await operations.poll_for_agent_async(
        agent_id=agent_id,
        wait_seconds=request.wait_seconds,
        lease_seconds=request.lease_seconds,
    )
    if operation is None:
        return AgentOperationPollResponse(operation=None)
    return AgentOperationPollResponse(
        operation=AgentOperationPayload(
            id=operation.id,
            session_id=operation.session_id,
            resource_id=operation.resource_id,
            resource_key=operation.resource_key,
            resource_type=operation.resource_type,
            resource_metadata=operation.resource_metadata,
            operation=operation.operation,
            params=operation.params,
            requested_at=operation.requested_at,
        )
    )


@router.post(
    "/{agent_id}/operations/{operation_id}/complete",
    response_model=AgentOperationCompleteResponse,
)
def complete_agent_operation(
    agent_id: str,
    operation_id: str,
    request: AgentOperationCompleteRequest,
    credentials: Credentials,
    service: Service,
    operations: OperationService,
):
    _authenticate_agent(agent_id, credentials, service)
    updated = operations.complete_for_agent(
        agent_id=agent_id,
        operation_id=operation_id,
        success=request.success,
        message=request.message,
        data=request.data,
    )
    return AgentOperationCompleteResponse(status=updated.status, operation_id=updated.id)


@router.post("/{agent_id}/disable", response_model=AgentResponse)
def disable_agent(agent_id: str, service: Service, _admin=Depends(require_role("admin"))):
    return service.disable(agent_id)


@router.post("/{agent_id}/enable", response_model=AgentResponse)
def enable_agent(agent_id: str, service: Service, _admin=Depends(require_role("admin"))):
    return service.enable(agent_id)


@router.post("/{agent_id}/revoke-credential", response_model=AgentResponse)
def revoke_credential(agent_id: str, service: Service, _admin=Depends(require_role("admin"))):
    return service.revoke_credential(agent_id)


@router.get("/{agent_id}", response_model=AgentResponse)
def get_agent(agent_id: str, service: Service, _admin=Depends(require_role("admin"))):
    return service.get_agent(agent_id)
