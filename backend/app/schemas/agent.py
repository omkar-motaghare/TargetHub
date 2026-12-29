import base64
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AgentResourceCreate(BaseModel):
    resource_key: str = Field(min_length=1, max_length=255)
    resource_type: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=255)
    metadata: dict = Field(default_factory=dict)
    available: bool = True

    @field_validator("resource_key", "resource_type", "display_name")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("must not be blank")
        return normalized


class AgentResourceResponse(BaseModel):
    id: str
    agent_id: str
    resource_key: str
    resource_type: str
    display_name: str
    metadata: dict = Field(default_factory=dict, validation_alias="resource_metadata")
    available: bool
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentCreate(BaseModel):
    name: str
    hostname: str | None = None


class AgentEnrollmentCreate(BaseModel):
    agent_name: str = Field(min_length=1, max_length=100)


class AgentEnrollmentResponse(BaseModel):
    id: str
    agent_name: str
    expires_at: datetime
    used_at: datetime | None
    agent_id: str | None
    created_at: datetime
    token: str | None = None
    targethub_url: str | None = None
    install_command: str | None = None
    install_command_windows: str | None = None

    model_config = ConfigDict(from_attributes=True)


class AgentEnrollRequest(BaseModel):
    token: str = Field(min_length=16)
    hostname: str | None = None


class AgentEnrollResponse(BaseModel):
    agent: "AgentResponse"
    credential: str
    heartbeat_url: str
    config_signing_key: str


class AgentProfileSummary(BaseModel):
    profile_id: str = Field(min_length=1, max_length=128)
    resource_type: Literal["tunnel", "deploy", "ftp", "sftp"]

    model_config = ConfigDict(extra="forbid")

    @field_validator("profile_id")
    @classmethod
    def validate_profile_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("must not be blank")
        return normalized


class ManagedRawTunnelMetadata(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    protocol: Literal["tcp"]

    model_config = ConfigDict(extra="forbid")

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("must not be blank")
        return normalized


class ManagedSshTunnelMetadata(ManagedRawTunnelMetadata):
    protocol: Literal["ssh"]
    host_key_sha256: str = Field(min_length=8, max_length=128)

    @field_validator("host_key_sha256")
    @classmethod
    def validate_host_key(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized.startswith("SHA256:"):
            raise ValueError("must use SHA256:<base64> format")
        try:
            raw = base64.urlsafe_b64decode(normalized[7:] + "=" * (-len(normalized[7:]) % 4))
        except (ValueError, base64.binascii.Error) as exc:
            raise ValueError("must use SHA256:<base64> format") from exc
        if len(raw) != 32:
            raise ValueError("must contain a SHA-256 fingerprint")
        return "SHA256:" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class ManagedTelnetTunnelMetadata(ManagedRawTunnelMetadata):
    protocol: Literal["telnet"]


class ManagedGdbTunnelMetadata(ManagedRawTunnelMetadata):
    protocol: Literal["gdb"]


ManagedDirectTunnelMetadata = (
    ManagedRawTunnelMetadata
    | ManagedSshTunnelMetadata
    | ManagedTelnetTunnelMetadata
    | ManagedGdbTunnelMetadata
)


class ManagedProfileMetadata(BaseModel):
    profile_id: str = Field(min_length=1, max_length=128)

    model_config = ConfigDict(extra="forbid")

    @field_validator("profile_id")
    @classmethod
    def validate_profile_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("must not be blank")
        return normalized


class ManagedTunnelResource(BaseModel):
    resource_key: str = Field(min_length=1, max_length=255)
    resource_type: Literal["tunnel"]
    display_name: str = Field(min_length=1, max_length=255)
    metadata: ManagedDirectTunnelMetadata | ManagedProfileMetadata

    model_config = ConfigDict(extra="forbid")

    @field_validator("resource_key", "display_name")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("must not be blank")
        return normalized


class ManagedDeployResource(BaseModel):
    resource_key: str = Field(min_length=1, max_length=255)
    resource_type: Literal["deploy"]
    display_name: str = Field(min_length=1, max_length=255)
    metadata: ManagedProfileMetadata

    model_config = ConfigDict(extra="forbid")

    @field_validator("resource_key", "display_name")
    @classmethod
    def validate_non_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("must not be blank")
        return normalized


def validate_transfer_root(value: str) -> str:
    if "\0" in value or "\\" in value or not value.startswith("/"):
        raise ValueError("must be an absolute POSIX root")
    if value != "/" and (value.endswith("/") or "//" in value):
        raise ValueError("must not contain empty components")
    if any(part in {".", ".."} for part in value.split("/")[1:] if part):
        raise ValueError("must not contain traversal components")
    return value


class ManagedFtpMetadata(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    passive_port_min: int = Field(ge=1, le=65535)
    passive_port_max: int = Field(ge=1, le=65535)
    root: str = Field(min_length=1, max_length=4096)

    model_config = ConfigDict(extra="forbid")

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        return value.strip()

    @field_validator("root")
    @classmethod
    def validate_root(cls, value: str) -> str:
        return validate_transfer_root(value)

    @model_validator(mode="after")
    def validate_passive_range(self) -> "ManagedFtpMetadata":
        if self.passive_port_min > self.passive_port_max:
            raise ValueError("passive_port_min must not exceed passive_port_max")
        return self


class ManagedSftpMetadata(BaseModel):
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    root: str = Field(min_length=1, max_length=4096)
    host_key_sha256: str = Field(min_length=8, max_length=128)

    model_config = ConfigDict(extra="forbid")

    @field_validator("host")
    @classmethod
    def validate_host(cls, value: str) -> str:
        return value.strip()

    @field_validator("root")
    @classmethod
    def validate_root(cls, value: str) -> str:
        return validate_transfer_root(value)

    @field_validator("host_key_sha256")
    @classmethod
    def validate_host_key(cls, value: str) -> str:
        return ManagedSshTunnelMetadata.validate_host_key(value)


class ManagedFtpResource(BaseModel):
    resource_key: str = Field(min_length=1, max_length=255)
    resource_type: Literal["ftp"]
    display_name: str = Field(min_length=1, max_length=255)
    metadata: ManagedFtpMetadata | ManagedProfileMetadata

    model_config = ConfigDict(extra="forbid")


class ManagedSftpResource(BaseModel):
    resource_key: str = Field(min_length=1, max_length=255)
    resource_type: Literal["sftp"]
    display_name: str = Field(min_length=1, max_length=255)
    metadata: ManagedSftpMetadata | ManagedProfileMetadata

    model_config = ConfigDict(extra="forbid")


ManagedAgentResource = Annotated[
    ManagedTunnelResource | ManagedDeployResource | ManagedFtpResource | ManagedSftpResource,
    Field(discriminator="resource_type"),
]


class AgentManagedConfig(BaseModel):
    schema_version: Literal[1] = 1
    resources: list[ManagedAgentResource] = Field(default_factory=list, max_length=256)

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def validate_unique_resource_keys(self) -> "AgentManagedConfig":
        keys = [item.resource_key for item in self.resources]
        if len(keys) != len(set(keys)):
            raise ValueError("resource_key values must be unique")
        return self


class AgentConfigUpdate(BaseModel):
    expected_version: int = Field(ge=0)
    config: AgentManagedConfig

    model_config = ConfigDict(extra="forbid")


class AgentConfigApplyReport(BaseModel):
    version: int = Field(ge=1)
    status: Literal["applied", "failed", "rolled_back"]
    message: str = Field(default="", max_length=512)
    digest: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")

    model_config = ConfigDict(extra="forbid")


class AgentConfigApplyStateResponse(BaseModel):
    version: int
    status: Literal["pending", "applied", "failed", "rolled_back"]
    message: str
    digest: str
    attempts: int
    reported_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class AgentConfigVersionResponse(BaseModel):
    id: str
    agent_id: str
    version: int
    schema_version: int
    config: AgentManagedConfig = Field(validation_alias="desired_config")
    config_sha256: str
    created_by: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class AgentConfigStateResponse(BaseModel):
    agent_id: str
    desired_version: int
    config: AgentManagedConfig | None
    config_sha256: str | None
    apply: AgentConfigApplyStateResponse | None
    profiles: list[AgentProfileSummary]


class AgentConfigEnvelope(BaseModel):
    agent_id: str
    version: int
    schema_version: Literal[1] = 1
    config: AgentManagedConfig
    config_sha256: str
    issued_at: datetime

    model_config = ConfigDict(extra="forbid")


class SignedAgentConfigEnvelope(BaseModel):
    envelope: AgentConfigEnvelope
    signature: str = Field(pattern=r"^hmac-sha256:[0-9a-f]{64}$")

    model_config = ConfigDict(extra="forbid")


class AgentConfigPullRequest(BaseModel):
    applied_version: int = Field(default=0, ge=0)

    model_config = ConfigDict(extra="forbid")


class AgentConfigPullResponse(BaseModel):
    config: SignedAgentConfigEnvelope | None


class AgentSigningKeyResponse(BaseModel):
    config_signing_key: str


class AgentHeartbeat(BaseModel):
    hostname: str | None = Field(default=None, max_length=255)
    agent_version: str | None = Field(default=None, max_length=64)
    agent_build_id: str | None = Field(default=None, max_length=64)
    agent_sha256: str | None = Field(default=None, max_length=64)
    platform: str | None = Field(default=None, max_length=32)
    resources: list[AgentResourceCreate] = Field(default_factory=list, max_length=512)
    profiles: list[AgentProfileSummary] = Field(default_factory=list, max_length=256)


class AgentOperationPollRequest(BaseModel):
    wait_seconds: int = Field(default=10, ge=0, le=30)
    lease_seconds: int = Field(default=30, ge=5, le=120)


class AgentOperationPayload(BaseModel):
    id: str
    session_id: str
    resource_id: str
    resource_key: str
    resource_type: str
    resource_metadata: dict = Field(default_factory=dict)
    operation: str
    params: dict = Field(default_factory=dict)
    requested_at: datetime


class AgentOperationPollResponse(BaseModel):
    operation: AgentOperationPayload | None = None


class AgentOperationCompleteRequest(BaseModel):
    success: bool
    message: str = ""
    data: dict = Field(default_factory=dict)


class AgentOperationCompleteResponse(BaseModel):
    status: str
    operation_id: str


class AgentResponse(BaseModel):
    id: str
    name: str
    hostname: str | None
    status: str
    enabled: bool
    last_seen_at: datetime | None
    agent_version: str | None = None
    agent_build_id: str | None = None
    agent_sha256: str | None = None
    platform: str | None = None
    credential_prefix: str | None = None
    credential_created_at: datetime | None = None
    credential_revoked_at: datetime | None = None
    profiles: list[AgentProfileSummary] = Field(
        default_factory=list, validation_alias="profile_catalog"
    )
    resources: list[AgentResourceResponse]

    model_config = ConfigDict(from_attributes=True)


AgentEnrollResponse.model_rebuild()
