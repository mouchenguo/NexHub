"""API 请求模型。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class RegisterIn(BaseModel):
    username: str = Field(
        min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$"
    )
    password: str = Field(min_length=10, max_length=128)
    display_name: str = Field(default="", max_length=32)

    @field_validator("display_name")
    @classmethod
    def strip_display_name(cls, value: str) -> str:
        return value.strip()


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ChangePasswordIn(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=10, max_length=128)


class UpdateProfileIn(BaseModel):
    display_name: str = Field(max_length=32)

    @field_validator("display_name", mode="before")
    @classmethod
    def strip_display_name(cls, value: str) -> str:
        return value.strip() if isinstance(value, str) else value


class ShareFileIn(BaseModel):
    path: str = Field(min_length=1, max_length=1024)
    size: int = Field(ge=0)


class ShareCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=500)
    storage_type: Literal["oss", "temp"] = "temp"
    files: list[ShareFileIn] = Field(min_length=1)
    total_size: int = Field(default=0, ge=0)
    file_count: int = Field(default=0, ge=0)
    local_url: str = Field(default="", max_length=512)
    # True：OSS 共享的文件只上传一次，同时登记到我的网盘（复用同一对象）
    mirror_to_drive: bool = False


class DriveShareIn(BaseModel):
    name: str = Field(default="", max_length=160)
    description: str = Field(default="", max_length=500)


class DriveBulkShareIn(DriveShareIn):
    file_ids: list[int] = Field(default_factory=list, max_length=500)
    folder_paths: list[str] = Field(default_factory=list, max_length=100)


class DeviceHeartbeatIn(BaseModel):
    device_id: str = Field(min_length=8, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    tunnel_address: str = Field(default="", max_length=512)


class MeshNetworkCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    device_id: str = Field(min_length=8, max_length=64)
    device_name: str = Field(min_length=1, max_length=80)


class MeshInviteCreateIn(BaseModel):
    expires_hours: int = Field(default=24, ge=1, le=168)
    max_uses: int = Field(default=1, ge=1, le=20)


class MeshInviteAcceptIn(BaseModel):
    code: str = Field(min_length=8, max_length=64)
    device_id: str = Field(min_length=8, max_length=64)
    device_name: str = Field(min_length=1, max_length=80)


class MeshMemberUpdateIn(BaseModel):
    device_name: str | None = Field(default=None, min_length=1, max_length=80)
    enabled: bool | None = None


class MeshDeviceIn(BaseModel):
    device_id: str = Field(min_length=8, max_length=64)


class NpsHostCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    machine_id: str = Field(default="", max_length=128)
    hostname: str = Field(default="", max_length=128)

    @field_validator("name", "machine_id", "hostname")
    @classmethod
    def strip_values(cls, value: str) -> str:
        return value.strip()


class NpsHostEnsureMachineIn(BaseModel):
    machine_id: str = Field(min_length=4, max_length=128)
    hostname: str = Field(default="", max_length=128)
    local_vkey: str = Field(default="", max_length=128)

    @field_validator("machine_id", "hostname", "local_vkey")
    @classmethod
    def strip_values(cls, value: str) -> str:
        return value.strip()


class NpsTunnelCreateIn(BaseModel):
    name: str = Field(default="", max_length=64)
    local_host: str = Field(default="127.0.0.1", max_length=128)
    local_port: int = Field(ge=1, le=65535)
    public_port: int | None = Field(default=None, ge=1, le=65535)
    rdp_task: bool = False
    host_id: int | None = Field(default=None, ge=1)
    host_name: str = Field(default="", max_length=80)
    machine_id: str = Field(default="", max_length=128)
    hostname: str = Field(default="", max_length=128)
    local_vkey: str = Field(default="", max_length=128)
    client_managed: bool = False

    @field_validator("name", "local_host", "machine_id", "hostname", "local_vkey")
    @classmethod
    def strip_values(cls, value: str) -> str:
        return value.strip()


class AdminNpsClientCreateIn(BaseModel):
    remark: str = Field(min_length=1, max_length=160)
    vkey: str = Field(default="", max_length=128)
    rate_limit: int = Field(default=0, ge=0, le=1000000)
    flow_limit: int = Field(default=0, ge=0, le=10000000)
    max_conn: int = Field(default=0, ge=0, le=1000000)
    max_tunnel: int = Field(default=0, ge=0, le=100000)

    @field_validator("remark", "vkey")
    @classmethod
    def strip_values(cls, value: str) -> str:
        return value.strip()


class AdminNpsClientUpdateIn(BaseModel):
    remark: str | None = Field(default=None, max_length=160)
    enabled: bool | None = None
    rate_limit: int | None = Field(default=None, ge=0, le=1000000)
    flow_limit: int | None = Field(default=None, ge=0, le=10000000)
    max_conn: int | None = Field(default=None, ge=0, le=1000000)
    max_tunnel: int | None = Field(default=None, ge=0, le=100000)


class AdminNpsTunnelCreateIn(BaseModel):
    client_id: int = Field(ge=1)
    public_port: int = Field(ge=1, le=65535)
    target: str = Field(min_length=3, max_length=160)
    remark: str = Field(default="", max_length=160)

    @field_validator("target", "remark")
    @classmethod
    def strip_values(cls, value: str) -> str:
        return value.strip()


class AdminUserReviewIn(BaseModel):
    action: Literal["approve", "reject"]


class AdminUserQuotaIn(BaseModel):
    quota_gb: float | None = Field(default=None, ge=0.0, le=102400.0)


class AdminResetPasswordIn(BaseModel):
    new_password: str = Field(min_length=10, max_length=128)


class AdminSettingsIn(BaseModel):
    oss_quota_gb: float | None = Field(default=None, gt=0.0, le=102400.0)
    registration_auto_approve: bool | None = None
    web_base: str | None = Field(default=None, max_length=512)
    oss_network: Literal["public", "internal"] | None = None


class NpsTunnelUpdateIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    local_host: str = Field(default="127.0.0.1", max_length=128)
    local_port: int = Field(ge=1, le=65535)
    public_port: int | None = Field(default=None, ge=1, le=65535)

    @field_validator("name", "local_host")
    @classmethod
    def strip_values(cls, value: str) -> str:
        return value.strip()
