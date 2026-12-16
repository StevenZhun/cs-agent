"""管理员账号治理与审计服务；不提供绕过发布流程的内容修改入口。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.bff.errors import AppError
from services.bff.infrastructure.idempotency import PostgresIdempotencyExecutor
from services.bff.infrastructure.models import (
    AdminAuditEventModel,
    SubjectCustomerBindingModel,
    SubjectModel,
    SubjectRoleModel,
)
from services.bff.security import AuthPrincipal, Role, authorize_roles
from shared.contracts.account import (
    AccountStatus,
    AdminAccountAction,
    AdminAuditEventItem,
    AdminAuditEventListResponse,
    AdminPlatformOverviewResponse,
    AdminSubjectListResponse,
    AdminSubjectSummary,
    AdminUpdateSubjectStatusRequest,
)

_SENSITIVE_METADATA_KEYS = frozenset(
    {"password", "password_hash", "token", "secret", "verification_code", "code_hash", "api_key"}
)
_ACTIVE_POINTER_KEYS = (
    ("faq", "content:faq:active"),
    ("sop", "content:sop:active"),
    ("rag", "content:rag:active"),
    ("routing", "content:routing:active"),
    ("policy_answer", "content:policy_answer:active"),
)


def _sanitize_metadata(raw: dict[str, object]) -> dict[str, object]:
    """移除审计元数据中的密码、令牌、验证码和密钥。"""

    return {
        key: value
        for key, value in raw.items()
        if key.lower() not in _SENSITIVE_METADATA_KEYS
        and not any(term in key.lower() for term in ("password", "secret", "token", "code_hash"))
    }


async def record_admin_audit(
    session: AsyncSession,
    *,
    actor: AuthPrincipal,
    action: str,
    target_type: str,
    target_id: str,
    outcome: str,
    reason: str,
    request_id: str | None = None,
    metadata: dict[str, object] | None = None,
) -> AdminAuditEventModel:
    """在当前业务事务内追加不可变管理员审计记录。"""

    event = AdminAuditEventModel(
        audit_id=f"audit_{uuid4().hex[:16]}",
        actor_subject_id=actor.subject_id,
        actor_roles=sorted(role.value for role in actor.roles),
        action=action,
        target_type=target_type,
        target_id=target_id,
        request_id=request_id,
        outcome=outcome,
        reason=reason,
        metadata_json=_sanitize_metadata(metadata or {}),
    )
    session.add(event)
    return event


class AdminGovernanceService:
    """提供账号状态治理、平台只读概览和审计日志查询。"""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        idempotency: PostgresIdempotencyExecutor,
        redis: Redis | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._idempotency = idempotency
        self._redis = redis

    async def list_subjects(
        self,
        principal: AuthPrincipal,
        *,
        status: AccountStatus | None = None,
        subject_type: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AdminSubjectListResponse:
        """读取账号列表，不返回密码摘要。"""

        authorize_roles(principal, (Role.ADMIN,))
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)
        async with self._session_factory() as session:
            statement = select(SubjectModel)
            count_statement = select(func.count()).select_from(SubjectModel)
            if status is not None:
                statement = statement.where(SubjectModel.status == status.value)
                count_statement = count_statement.where(SubjectModel.status == status.value)
            if subject_type:
                normalized_type = subject_type.upper()
                statement = statement.where(SubjectModel.subject_type == normalized_type)
                count_statement = count_statement.where(
                    SubjectModel.subject_type == normalized_type
                )
            if query:
                pattern = f"%{query.strip()}%"
                condition = SubjectModel.username.ilike(
                    pattern
                ) | SubjectModel.subject_id.ilike(pattern)
                statement = statement.where(condition)
                count_statement = count_statement.where(condition)

            total = int((await session.scalar(count_statement)) or 0)
            subjects = tuple(
                (
                    await session.scalars(
                        statement.order_by(SubjectModel.created_at.desc())
                        .limit(safe_limit)
                        .offset(safe_offset)
                    )
                ).all()
            )
            if not subjects:
                return AdminSubjectListResponse(total=total, subjects=())
            subject_ids = [subject.subject_id for subject in subjects]
            role_rows = (
                await session.execute(
                    select(SubjectRoleModel.subject_id, SubjectRoleModel.role_code)
                    .where(SubjectRoleModel.subject_id.in_(subject_ids))
                    .order_by(SubjectRoleModel.role_code)
                )
            ).all()
            roles_by_subject: dict[str, list[str]] = {}
            for subject_id, role_code in role_rows:
                roles_by_subject.setdefault(subject_id, []).append(role_code)
            binding_rows = (
                await session.execute(
                    select(
                        SubjectCustomerBindingModel.subject_id,
                        func.count(SubjectCustomerBindingModel.binding_id),
                    )
                    .where(
                        SubjectCustomerBindingModel.subject_id.in_(subject_ids),
                        SubjectCustomerBindingModel.active.is_(True),
                    )
                    .group_by(SubjectCustomerBindingModel.subject_id)
                )
            ).all()
            binding_counts = {subject_id: int(count) for subject_id, count in binding_rows}
            return AdminSubjectListResponse(
                total=total,
                subjects=tuple(
                    AdminSubjectSummary(
                        subject_id=subject.subject_id,
                        subject_type=subject.subject_type,
                        username=subject.username,
                        status=AccountStatus(subject.status),
                        roles=tuple(roles_by_subject.get(subject.subject_id, ())),
                        failed_login_count=subject.failed_login_count,
                        locked_until=subject.locked_until,
                        verified_at=subject.verified_at,
                        disabled_at=subject.disabled_at,
                        active_customer_binding_count=binding_counts.get(subject.subject_id, 0),
                        created_at=subject.created_at,
                        updated_at=subject.updated_at,
                    )
                    for subject in subjects
                ),
            )

    async def update_subject_status(
        self,
        principal: AuthPrincipal,
        subject_id: str,
        payload: AdminUpdateSubjectStatusRequest,
        *,
        idempotency_key: str,
        request_id: str | None = None,
    ) -> tuple[AdminSubjectSummary, bool]:
        """在幂等保护和审计记录下锁定、解锁、停用或启用账号。"""

        authorize_roles(principal, (Role.ADMIN,))
        if subject_id == principal.subject_id and payload.action in {
            AdminAccountAction.LOCK,
            AdminAccountAction.DISABLE,
        }:
            raise AppError(
                code="ADMIN_SELF_LOCKOUT_FORBIDDEN",
                message="管理员不能锁定或停用当前账号",
                status_code=400,
            )

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            subject = await session.scalar(
                select(SubjectModel)
                .where(SubjectModel.subject_id == subject_id)
                .with_for_update()
            )
            if subject is None:
                raise AppError(code="SUBJECT_NOT_FOUND", message="目标账号不存在", status_code=404)
            previous_status = subject.status
            if payload.action is AdminAccountAction.LOCK:
                subject.status = AccountStatus.LOCKED.value
                subject.locked_until = (
                    now + timedelta(minutes=payload.lock_minutes)
                    if payload.lock_minutes is not None
                    else None
                )
            elif payload.action is AdminAccountAction.UNLOCK:
                if previous_status != AccountStatus.LOCKED.value:
                    raise AppError(
                        code="SUBJECT_NOT_LOCKED",
                        message="目标账号当前不处于锁定状态",
                        status_code=409,
                    )
                subject.status = AccountStatus.ACTIVE.value
                subject.locked_until = None
                subject.failed_login_count = 0
            elif payload.action is AdminAccountAction.DISABLE:
                subject.status = AccountStatus.DISABLED.value
                subject.disabled_at = now
                subject.locked_until = None
            else:
                subject.status = AccountStatus.ACTIVE.value
                subject.disabled_at = None
                subject.locked_until = None
                subject.failed_login_count = 0
                subject.verified_at = subject.verified_at or now
            subject.updated_at = now
            await record_admin_audit(
                session,
                actor=principal,
                action=f"SUBJECT_{payload.action.value}",
                target_type="SUBJECT",
                target_id=subject.subject_id,
                outcome="SUCCESS",
                reason=payload.reason.strip(),
                request_id=request_id,
                metadata={
                    "previous_status": previous_status,
                    "new_status": subject.status,
                    "lock_minutes": payload.lock_minutes,
                },
            )
            roles = tuple(
                (
                    await session.scalars(
                        select(SubjectRoleModel.role_code)
                        .where(SubjectRoleModel.subject_id == subject.subject_id)
                        .order_by(SubjectRoleModel.role_code)
                    )
                ).all()
            )
            binding_count = int(
                (
                    await session.scalar(
                        select(func.count(SubjectCustomerBindingModel.binding_id)).where(
                            SubjectCustomerBindingModel.subject_id == subject.subject_id,
                            SubjectCustomerBindingModel.active.is_(True),
                        )
                    )
                )
                or 0
            )
            return AdminSubjectSummary(
                subject_id=subject.subject_id,
                subject_type=subject.subject_type,
                username=subject.username,
                status=AccountStatus(subject.status),
                roles=roles,
                failed_login_count=subject.failed_login_count,
                locked_until=subject.locked_until,
                verified_at=subject.verified_at,
                disabled_at=subject.disabled_at,
                active_customer_binding_count=binding_count,
                created_at=subject.created_at,
                updated_at=subject.updated_at,
            ).model_dump(mode="json")

        result = await self._idempotency.execute(
            subject_id=principal.subject_id,
            operation=f"ADMIN_SUBJECT_STATUS:{subject_id}",
            idempotency_key=idempotency_key,
            request_payload=payload.model_dump(mode="json"),
            response_status=200,
            mutation=mutation,
        )
        return AdminSubjectSummary.model_validate(result.response_body), result.replayed

    async def list_audit_events(
        self,
        principal: AuthPrincipal,
        *,
        actor_subject_id: str | None = None,
        action: str | None = None,
        target_type: str | None = None,
        target_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AdminAuditEventListResponse:
        """分页读取不可变管理员审计日志。"""

        authorize_roles(principal, (Role.ADMIN,))
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)
        async with self._session_factory() as session:
            statement = select(AdminAuditEventModel)
            count_statement = select(func.count()).select_from(AdminAuditEventModel)
            filters = (
                (AdminAuditEventModel.actor_subject_id, actor_subject_id),
                (AdminAuditEventModel.action, action),
                (AdminAuditEventModel.target_type, target_type),
                (AdminAuditEventModel.target_id, target_id),
            )
            for column, value in filters:
                if value:
                    statement = statement.where(column == value)
                    count_statement = count_statement.where(column == value)
            total = int((await session.scalar(count_statement)) or 0)
            rows = (
                await session.scalars(
                    statement.order_by(AdminAuditEventModel.created_at.desc())
                    .limit(safe_limit)
                    .offset(safe_offset)
                )
            ).all()
            return AdminAuditEventListResponse(
                total=total,
                events=tuple(
                    AdminAuditEventItem(
                        audit_id=row.audit_id,
                        actor_subject_id=row.actor_subject_id,
                        actor_roles=tuple(str(role) for role in (row.actor_roles or [])),
                        action=row.action,
                        target_type=row.target_type,
                        target_id=row.target_id,
                        request_id=row.request_id,
                        outcome=row.outcome,  # type: ignore[arg-type]
                        reason=row.reason,
                        metadata=dict(row.metadata_json or {}),
                        created_at=row.created_at,
                    )
                    for row in rows
                ),
            )

    async def get_overview(self, principal: AuthPrincipal) -> AdminPlatformOverviewResponse:
        """返回账号统计、审计计数和活动内容指针的只读概览。"""

        authorize_roles(principal, (Role.ADMIN,))
        async with self._session_factory() as session:
            status_rows = (
                await session.execute(
                    select(SubjectModel.status, func.count(SubjectModel.subject_id)).group_by(
                        SubjectModel.status
                    )
                )
            ).all()
            type_rows = (
                await session.execute(
                    select(SubjectModel.subject_type, func.count(SubjectModel.subject_id)).group_by(
                        SubjectModel.subject_type
                    )
                )
            ).all()
            audit_count = int(
                (await session.scalar(select(func.count(AdminAuditEventModel.audit_id)))) or 0
            )
        pointers: dict[str, str | None] = {}
        for name, redis_key in _ACTIVE_POINTER_KEYS:
            value: str | None = None
            if self._redis is not None:
                try:
                    raw = await self._redis.get(redis_key)
                    value = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                except Exception:
                    value = None
            pointers[name] = value
        return AdminPlatformOverviewResponse(
            subject_counts_by_status={str(key): int(value) for key, value in status_rows},
            subject_counts_by_type={str(key): int(value) for key, value in type_rows},
            active_release_pointers=pointers,
            recent_audit_event_count=audit_count,
            governance_boundary_notice=(
                "账号治理接口只能读取发布指针；FAQ、SOP、RAG 等活动版本必须经过各自的审核发布流程。"
            ),
        )
