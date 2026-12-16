"""派单、排队、坐席在线状态与接待容量契约。"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import Field

from shared.contracts.common import ContractModel


class AgentPresenceStatus(StrEnum):
    """坐席接待状态，区别于登录账号的启用状态。"""

    OFFLINE = "OFFLINE"
    AVAILABLE = "AVAILABLE"
    BUSY = "BUSY"
    PAUSED = "PAUSED"


class DispatchQueueStatus(StrEnum):
    """会话人工排队状态，与业务会话状态（ACTIVE/WRAP_UP/FINISHED）正交。"""

    WAITING = "WAITING"
    OFFERED = "OFFERED"
    ACCEPTED = "ACCEPTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


class DispatchAssignmentStatus(StrEnum):
    """单次坐席分配记录状态。"""

    OFFERED = "OFFERED"
    ACTIVE = "ACTIVE"
    RELEASED = "RELEASED"
    TRANSFERRED = "TRANSFERRED"


class DispatchPriority(StrEnum):
    """人工排队优先级。"""

    NORMAL = "NORMAL"
    HIGH = "HIGH"
    URGENT = "URGENT"


class DispatchHistoryEventType(StrEnum):
    """派单历史审计事件类型（只追加不覆盖）。"""

    ENQUEUED = "ENQUEUED"
    OFFERED = "OFFERED"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    RELEASED = "RELEASED"
    TRANSFERRED = "TRANSFERRED"
    RECLAIMED_TIMEOUT = "RECLAIMED_TIMEOUT"
    CANCELLED = "CANCELLED"


class AgentPresenceProfile(ContractModel):
    """坐席对外工号、在线状态、最大接待容量与实时占用数。"""

    subject_id: str = Field(min_length=1)
    agent_code: str = Field(min_length=1, max_length=32)
    status: AgentPresenceStatus
    max_active_conversations: int = Field(ge=1, le=50)
    active_conversation_count: int = Field(ge=0)
    offered_conversation_count: int = Field(ge=0)
    available_slots: int = Field(ge=0)
    skill_tags: tuple[str, ...] = ()
    last_assigned_at: datetime | None = None
    updated_at: datetime


class UpdateAgentPresenceRequest(ContractModel):
    """坐席更新自身在线状态；容量与技能字段预留给部署方管理面。"""

    status: AgentPresenceStatus
    max_active_conversations: int | None = Field(default=None, ge=1, le=50)
    skill_tags: tuple[str, ...] | None = None
    reason: str | None = Field(default=None, max_length=200)


class EnqueueDispatchRequest(ContractModel):
    """会话进入人工派单队列的请求。"""

    priority: DispatchPriority = DispatchPriority.NORMAL
    reason: str = Field(min_length=1, max_length=200, default="客户请求人工客服")
    required_skill: str | None = Field(default=None, max_length=64)
    offer_ttl_seconds: int = Field(
        default=120,
        ge=10,
        le=3600,
        description="坐席接单超时时限（秒），超时未接受可自动回收重派。",
    )


class DispatchAssignmentView(ContractModel):
    """单次坐席分配视图。"""

    assignment_id: str = Field(min_length=1)
    queue_item_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    customer_id: str | None = None
    customer_display_name: str | None = None
    conversation_title: str | None = None
    agent_subject_id: str = Field(min_length=1)
    agent_code: str | None = None
    status: DispatchAssignmentStatus
    offer_expires_at: datetime | None = None
    offered_at: datetime
    accepted_at: datetime | None = None
    ended_at: datetime | None = None
    end_reason: str | None = None
    transferred_to_subject_id: str | None = None


class DispatchQueueItemView(ContractModel):
    """派单队列项视图。"""

    queue_item_id: str = Field(min_length=1)
    conversation_id: str = Field(min_length=1)
    customer_id: str = Field(min_length=1)
    customer_display_name: str | None = None
    conversation_title: str | None = None
    status: DispatchQueueStatus
    priority: DispatchPriority
    priority_rank: int = Field(ge=0)
    required_skill: str | None = None
    reason: str = Field(min_length=1)
    requested_by_subject_id: str = Field(min_length=1)
    current_assignment_id: str | None = None
    offer_expires_at: datetime | None = None
    enqueued_at: datetime
    updated_at: datetime
    queue_position: int | None = Field(
        default=None,
        ge=1,
        description="当状态为 WAITING 时在等待队列中的 1-based 位次。",
    )


class DispatchHistoryEventView(ContractModel):
    """派单全过程不可变历史审计事件。"""

    event_id: str = Field(min_length=1)
    queue_item_id: str = Field(min_length=1)
    assignment_id: str | None = None
    conversation_id: str = Field(min_length=1)
    actor_subject_id: str = Field(min_length=1)
    event_type: DispatchHistoryEventType
    from_status: str | None = None
    to_status: str | None = None
    target_agent_subject_id: str | None = None
    reason: str = Field(min_length=1)
    created_at: datetime


class ConversationDispatchStateResponse(ContractModel):
    """单个会话的当前排队、当前分配与历史审计视图。"""

    conversation_id: str = Field(min_length=1)
    queue_item: DispatchQueueItemView | None = None
    current_assignment: DispatchAssignmentView | None = None
    history: tuple[DispatchHistoryEventView, ...] = ()


class AgentDispatchBoardResponse(ContractModel):
    """坐席个人接单工作板：自身状态容量、待确认邀请、当前服务中分配、等待队列与可转交同事。"""

    agent: AgentPresenceProfile
    offered_assignments: tuple[DispatchAssignmentView, ...] = ()
    active_assignments: tuple[DispatchAssignmentView, ...] = ()
    waiting_queue: tuple[DispatchQueueItemView, ...] = ()
    peer_agents: tuple[AgentPresenceProfile, ...] = ()


class DispatchRejectOrReleaseRequest(ContractModel):
    """坐席拒绝邀请、释放会话或客户取消排队的原因。"""

    reason: str = Field(min_length=1, max_length=200)


class DispatchTransferRequest(ContractModel):
    """坐席将当前 ACTIVE 会话转交给另一位可用坐席的请求。"""

    target_agent_subject_id: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=200)
    offer_ttl_seconds: int = Field(default=120, ge=10, le=3600)


class DispatchReclaimResult(ContractModel):
    """超时未接受邀请的自动回收与重派结果。"""

    reclaimed_count: int = Field(ge=0)
    reassigned_count: int = Field(ge=0)
    reclaimed_assignment_ids: tuple[str, ...] = ()
