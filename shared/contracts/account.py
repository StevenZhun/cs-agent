"""客户账号生命周期与管理员治理审计契约。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import Field, SecretStr

from shared.contracts.common import ContractModel


class AccountStatus(StrEnum):
    """应用登录主体的生命周期状态。"""

    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    ACTIVE = "ACTIVE"
    LOCKED = "LOCKED"
    DISABLED = "DISABLED"


class VerificationPurpose(StrEnum):
    """账号核验用途。"""

    REGISTER_ACTIVATE = "REGISTER_ACTIVATE"


class AdminAccountAction(StrEnum):
    """管理员对账号状态允许执行的受审计动作。"""

    LOCK = "LOCK"
    UNLOCK = "UNLOCK"
    DISABLE = "DISABLE"
    ACTIVATE = "ACTIVATE"


class CustomerRegistrationRequest(ContractModel):
    """客户自助注册请求；客户资料编号由服务端匹配，不能由浏览器指定。"""

    username: str = Field(
        min_length=4,
        max_length=64,
        pattern=r"^[A-Za-z0-9_.-]+$",
        description="登录用户名，可使用字母、数字、下划线、点或连字符。",
    )
    password: SecretStr = Field(
        description="明文登录密码，仅用于服务端校验与摘要，严禁回显或落日志。"
    )
    display_name: str = Field(
        min_length=1,
        max_length=128,
        description="既有客户资料中的姓名或显示名称。",
    )
    contact_last4: str = Field(
        pattern=r"^\d{4}$",
        description="既有客户资料中的联系方式后四位。",
    )


class CustomerRegistrationResponse(ContractModel):
    """注册受理结果；完成核验前账号不能登录。"""

    subject_id: str = Field(min_length=1)
    username: str = Field(min_length=1)
    status: AccountStatus
    verification_id: str = Field(min_length=1)
    verification_expires_at: datetime
    verification_mode: Literal["MOCK_CODE"] = "MOCK_CODE"
    mock_verification_code: str | None = Field(
        default=None,
        description="仅在非生产环境返回的模拟验证码；生产环境应接入独立验证通道。",
    )


class AccountVerificationRequest(ContractModel):
    """客户提交验证码完成账号激活。"""

    username: str = Field(min_length=4, max_length=64)
    verification_id: str = Field(min_length=1, max_length=64)
    verification_code: SecretStr = Field(description="核验验证码，严禁写入审计正文或日志。")


class AccountVerificationResponse(ContractModel):
    """核验激活后的账号状态确认。"""

    subject_id: str = Field(min_length=1)
    username: str = Field(min_length=1)
    status: AccountStatus
    verified_at: datetime
    bound_customer_id: str = Field(min_length=1)


class AccountProfileResponse(ContractModel):
    """当前登录主体的只读账号概况，不包含密码摘要或验证码。"""

    subject_id: str = Field(min_length=1)
    subject_type: str = Field(min_length=1)
    username: str = Field(min_length=1)
    status: AccountStatus
    roles: tuple[str, ...]
    verified_at: datetime | None = None
    locked_until: datetime | None = None
    failed_login_count: int = Field(ge=0)
    bound_customer_ids: tuple[str, ...] = ()


class ChangePasswordRequest(ContractModel):
    """已登录主体修改自身密码的请求。"""

    current_password: SecretStr
    new_password: SecretStr


class ChangePasswordResponse(ContractModel):
    """密码修改确认回执。"""

    subject_id: str = Field(min_length=1)
    updated_at: datetime


class AdminSubjectSummary(ContractModel):
    """管理员视图下的账号摘要，不回显敏感凭证。"""

    subject_id: str = Field(min_length=1)
    subject_type: str = Field(min_length=1)
    username: str = Field(min_length=1)
    status: AccountStatus
    roles: tuple[str, ...]
    failed_login_count: int = Field(ge=0)
    locked_until: datetime | None = None
    verified_at: datetime | None = None
    disabled_at: datetime | None = None
    active_customer_binding_count: int = Field(ge=0)
    created_at: datetime
    updated_at: datetime


class AdminSubjectListResponse(ContractModel):
    """管理员查询账号列表响应。"""

    total: int = Field(ge=0)
    subjects: tuple[AdminSubjectSummary, ...]


class AdminUpdateSubjectStatusRequest(ContractModel):
    """管理员变更账号状态的受审计请求。"""

    action: AdminAccountAction
    reason: str = Field(min_length=2, max_length=240)
    lock_minutes: int | None = Field(default=None, ge=1, le=10080)


class AdminAuditEventItem(ContractModel):
    """单条不可变管理员审计记录。"""

    audit_id: str = Field(min_length=1)
    actor_subject_id: str = Field(min_length=1)
    actor_roles: tuple[str, ...]
    action: str = Field(min_length=1)
    target_type: str = Field(min_length=1)
    target_id: str = Field(min_length=1)
    request_id: str | None = None
    outcome: Literal["SUCCESS", "REJECTED"]
    reason: str = Field(min_length=1)
    metadata: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class AdminAuditEventListResponse(ContractModel):
    """管理员审计日志分页查询响应。"""

    total: int = Field(ge=0)
    events: tuple[AdminAuditEventItem, ...]


class AdminPlatformOverviewResponse(ContractModel):
    """管理员只读概览；活动发布指针只能观察，不能绕过发布流程修改。"""

    subject_counts_by_status: dict[str, int]
    subject_counts_by_type: dict[str, int]
    active_release_pointers: dict[str, str | None]
    recent_audit_event_count: int = Field(ge=0)
    governance_boundary_notice: str
