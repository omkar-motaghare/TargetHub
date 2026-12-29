from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class FileOpenRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: SecretStr | None = Field(default=None, max_length=4096)
    private_key: SecretStr | None = Field(default=None, max_length=65536)
    passphrase: SecretStr | None = Field(default=None, max_length=4096)

    model_config = ConfigDict(extra="forbid")


class FilePathRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)

    model_config = ConfigDict(extra="forbid")

    @field_validator("path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return validate_file_path(value)


class UploadReserveRequest(FilePathRequest):
    size_bytes: int = Field(ge=0)
    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")


class FileOpenResponse(BaseModel):
    session_id: str
    protocol: Literal["ftp", "sftp"]
    connected: bool
    root: Literal["/"]


class FileEntry(BaseModel):
    name: str = Field(max_length=255)
    path: str = Field(max_length=4096)
    kind: Literal["file", "directory"]
    size_bytes: int | None = Field(default=None, ge=0)
    modified_at: datetime | None = None


class FileListResponse(BaseModel):
    session_id: str
    path: str
    entries: list[FileEntry] = Field(max_length=1000)
    truncated: bool = False


class FileTransferResponse(BaseModel):
    transfer_id: str
    direction: Literal["upload", "download"]
    path: str
    name: str
    size_bytes: int | None = None
    sha256: str | None = None
    status: str
    created_at: datetime
    completed_at: datetime | None = None


class FileCloseResponse(BaseModel):
    connected: Literal[False] = False


class AgentTransferReserveRequest(BaseModel):
    size_bytes: int = Field(ge=0)

    model_config = ConfigDict(extra="forbid")


def validate_file_path(value: str) -> str:
    if "\0" in value or "\\" in value:
        raise ValueError("file path must be a safe POSIX path")
    if not value.startswith("/"):
        raise ValueError("file path must be absolute from the configured root")
    if value != "/" and (value.endswith("/") or "//" in value):
        raise ValueError("file path contains empty path components")
    if any(segment in {".", ".."} for segment in value.split("/")[1:] if segment):
        raise ValueError("file path traversal is not allowed")
    return value
