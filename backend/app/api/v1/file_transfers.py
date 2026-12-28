from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user, get_db
from app.repositories.agent_repository import AgentRepository
from app.schemas.file_transfer import (
    AgentTransferReserveRequest,
    FileCloseResponse,
    FileListResponse,
    FileOpenRequest,
    FileOpenResponse,
    FilePathRequest,
    FileTransferResponse,
    UploadReserveRequest,
)
from app.services.agent_service import AgentService
from app.services.file_transfer_service import FileTransferError, FileTransferService

router = APIRouter(tags=["File transfers"])
DB = Annotated[Session, Depends(get_db)]
bearer = HTTPBearer(auto_error=False)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


def _service(db: DB) -> FileTransferService:
    return FileTransferService(db)


Service = Annotated[FileTransferService, Depends(_service)]


def _raise_transfer(exc: Exception) -> None:
    if isinstance(exc, FileTransferError):
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    raise exc


def _content_length(request: Request) -> int:
    raw = request.headers.get("content-length")
    if raw is None or not raw.isdigit():
        raise HTTPException(status_code=411, detail="An exact Content-Length is required")
    return int(raw)


def _authenticate_callback_agent(
    agent_id: str, credentials: Credentials, db: DB
) -> None:
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Agent credential required")
    try:
        agent = AgentService(AgentRepository(db)).authenticate_credential(credentials.credentials)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Agent credential required") from exc
    if agent.id != agent_id:
        raise HTTPException(status_code=403, detail="Credential does not belong to this Agent")


def _require_https_callback(request: Request) -> None:
    if request.url.scheme != "https":
        raise HTTPException(
            status_code=400,
            detail="Authenticated file transfer callbacks require HTTPS",
        )


@router.post(
    "/sessions/{session_id}/files/open",
    response_model=FileOpenResponse,
)
async def open_files(
    session_id: str,
    request: FileOpenRequest,
    service: Service,
    user=Depends(get_current_user),
):
    credentials = {
        "username": request.username,
        **(
            {"password": request.password.get_secret_value()}
            if request.password is not None
            else {}
        ),
        **(
            {"private_key": request.private_key.get_secret_value()}
            if request.private_key is not None
            else {}
        ),
        **(
            {"passphrase": request.passphrase.get_secret_value()}
            if request.passphrase is not None
            else {}
        ),
    }
    try:
        return await service.open(session_id, user.username, credentials)
    finally:
        credentials.clear()


@router.get(
    "/sessions/{session_id}/files",
    response_model=FileListResponse,
)
async def list_files(
    session_id: str,
    service: Service,
    path: str = Query(default="/", max_length=4096),
    user=Depends(get_current_user),
):
    parsed = FilePathRequest.model_validate({"path": path})
    return await service.list(session_id, user.username, parsed.path)


@router.post(
    "/sessions/{session_id}/files/upload",
    response_model=FileTransferResponse,
    status_code=202,
)
def reserve_upload(
    session_id: str,
    request: UploadReserveRequest,
    service: Service,
    user=Depends(get_current_user),
):
    try:
        transfer = service.reserve_upload(
            session_id,
            user.username,
            request.path,
            request.size_bytes,
            request.sha256,
        )
    except Exception as exc:
        _raise_transfer(exc)
    return service.response(transfer)


@router.put(
    "/sessions/{session_id}/files/transfers/{transfer_id}/upload-content",
    response_model=FileTransferResponse,
    status_code=202,
)
async def upload_content(
    session_id: str,
    transfer_id: str,
    request: Request,
    service: Service,
    user=Depends(get_current_user),
):
    try:
        transfer = await service.store_upload(
            session_id,
            user.username,
            transfer_id,
            request.stream(),
            _content_length(request),
        )
    except Exception as exc:
        _raise_transfer(exc)
    return service.response(transfer)


@router.post(
    "/sessions/{session_id}/files/download",
    response_model=FileTransferResponse,
    status_code=202,
)
def download_file(
    session_id: str,
    request: FilePathRequest,
    service: Service,
    user=Depends(get_current_user),
):
    try:
        transfer = service.reserve_download(session_id, user.username, request.path)
    except Exception as exc:
        _raise_transfer(exc)
    return service.response(transfer)


@router.get(
    "/sessions/{session_id}/files/transfers/{transfer_id}",
    response_model=FileTransferResponse,
)
def file_transfer_status(
    session_id: str,
    transfer_id: str,
    service: Service,
    response: Response,
    user=Depends(get_current_user),
):
    transfer = service.status(session_id, user.username, transfer_id)
    response.headers["Cache-Control"] = "no-store"
    return service.response(transfer)


@router.get("/sessions/{session_id}/files/transfers/{transfer_id}/content")
def file_transfer_content(
    session_id: str,
    transfer_id: str,
    service: Service,
    user=Depends(get_current_user),
):
    try:
        transfer, path = service.claim_content(session_id, user.username, transfer_id)
    except Exception as exc:
        _raise_transfer(exc)
    filename = transfer.name.replace('"', "_").replace("\r", "").replace("\n", "")
    return StreamingResponse(
        service.content_stream(transfer, path),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(transfer.actual_bytes),
            "Cache-Control": "no-store",
        },
    )


@router.post("/sessions/{session_id}/files/close", response_model=FileCloseResponse)
async def close_files(
    session_id: str,
    service: Service,
    user=Depends(get_current_user),
):
    return await service.close(session_id, user.username)


@router.get(
    "/agent-file-transfers/{transfer_id}/source",
    include_in_schema=False,
)
def agent_transfer_source(
    transfer_id: str,
    operation_id: str = Query(),
    agent_id: str = Query(),
    expires: int = Query(),
    signature: str = Query(),
    *,
    request: Request,
    service: Service,
    credentials: Credentials,
    db: DB,
):
    _require_https_callback(request)
    _authenticate_callback_agent(agent_id, credentials, db)
    try:
        transfer = service.verify_agent_callback(
            transfer_id, operation_id, agent_id, "source", expires, signature
        )
        path = service.get_agent_source(transfer)
    except Exception as exc:
        _raise_transfer(exc)
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=transfer.name,
        headers={"Cache-Control": "no-store"},
    )


@router.post(
    "/agent-file-transfers/{transfer_id}/sink",
    include_in_schema=False,
)
def reserve_agent_transfer_sink(
    transfer_id: str,
    request: AgentTransferReserveRequest,
    operation_id: str = Query(),
    agent_id: str = Query(),
    expires: int = Query(),
    signature: str = Query(),
    *,
    http_request: Request,
    service: Service,
    credentials: Credentials,
    db: DB,
):
    _require_https_callback(http_request)
    _authenticate_callback_agent(agent_id, credentials, db)
    try:
        transfer = service.verify_agent_callback(
            transfer_id, operation_id, agent_id, "sink", expires, signature
        )
        service.reserve_agent_download(transfer, request.size_bytes)
    except Exception as exc:
        _raise_transfer(exc)
    return {"accepted": True, "size_bytes": request.size_bytes}


@router.put(
    "/agent-file-transfers/{transfer_id}/sink",
    include_in_schema=False,
)
async def write_agent_transfer_sink(
    transfer_id: str,
    http_request: Request,
    operation_id: str = Query(),
    agent_id: str = Query(),
    expires: int = Query(),
    signature: str = Query(),
    *,
    service: Service,
    credentials: Credentials,
    db: DB,
):
    _require_https_callback(http_request)
    _authenticate_callback_agent(agent_id, credentials, db)
    try:
        transfer = service.verify_agent_callback(
            transfer_id, operation_id, agent_id, "sink", expires, signature
        )
        await service.store_agent_download(
            transfer,
            http_request.stream(),
            _content_length(http_request),
        )
    except Exception as exc:
        _raise_transfer(exc)
    return {"stored": True, "sha256": transfer.sha256, "size_bytes": transfer.actual_bytes}
