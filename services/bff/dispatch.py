"""派单、排队、坐席在线状态与接待容量服务，由 BFF/Application 层拥有。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.bff.errors import AppError
from services.bff.infrastructure.events import append_event
from services.bff.infrastructure.idempotency import PostgresIdempotencyExecutor
from services.bff.infrastructure.models import (
    AgentProfileModel,
    ConversationModel,
    DispatchAssignmentModel,
    DispatchHistoryEventModel,
    DispatchQueueItemModel,
    SubjectCustomerBindingModel,
    SubjectModel,
    SubjectRoleModel,
)
from services.bff.security import (
    AuthPrincipal,
    ObjectAuthorizationPort,
    Role,
    authorize_roles,
)
from services.customer_data.infrastructure.models import CustomerModel
from shared.contracts.conversation import RealtimeEventType
from shared.contracts.dispatch import (
    AgentDispatchBoardResponse,
    AgentPresenceProfile,
    AgentPresenceStatus,
    ConversationDispatchStateResponse,
    DispatchAssignmentStatus,
    DispatchAssignmentView,
    DispatchHistoryEventType,
    DispatchHistoryEventView,
    DispatchPriority,
    DispatchQueueItemView,
    DispatchQueueStatus,
    DispatchReclaimResult,
    DispatchRejectOrReleaseRequest,
    DispatchTransferRequest,
    EnqueueDispatchRequest,
    UpdateAgentPresenceRequest,
)
from shared.contracts.enums import ConversationStatus

_PRIORITY_RANK: dict[DispatchPriority, int] = {
    DispatchPriority.NORMAL: 10,
    DispatchPriority.HIGH: 20,
    DispatchPriority.URGENT: 30,
}

_OPEN_QUEUE_STATUSES = (
    DispatchQueueStatus.WAITING.value,
    DispatchQueueStatus.OFFERED.value,
    DispatchQueueStatus.ACCEPTED.value,
)


def _agent_code_for_subject(subject_id: str) -> str:
    return f"AG-{subject_id[-6:].upper()}"


class DispatchService:
    """负责人工排队、坐席容量锁控制、邀请/接受/拒绝/释放/转交与超时回收。"""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        authorizer: ObjectAuthorizationPort,
        idempotency: PostgresIdempotencyExecutor,
    ) -> None:
        self._session_factory = session_factory
        self._authorizer = authorizer
        self._idempotency = idempotency

    # ── 内部工具方法 ────────────────────────────────────────────────────────────

    async def _ensure_agent_profile(
        self, session: AsyncSession, subject_id: str, *, lock: bool = False
    ) -> AgentProfileModel:
        stmt = select(AgentProfileModel).where(AgentProfileModel.subject_id == subject_id)
        if lock:
            stmt = stmt.with_for_update()
        profile = await session.scalar(stmt)
        if profile is not None:
            return profile

        # 确认主体具备 AGENT 角色后再自动初始化默认档案（OFFLINE, 容量 3）
        has_agent_role = await session.scalar(
            select(SubjectRoleModel.role_code).where(
                SubjectRoleModel.subject_id == subject_id,
                SubjectRoleModel.role_code == Role.AGENT.value,
            )
        )
        if has_agent_role is None:
            raise AppError(
                code="AGENT_PROFILE_NOT_FOUND",
                message="目标主体不是有效坐席账号",
                status_code=404,
            )
        profile = AgentProfileModel(
            subject_id=subject_id,
            agent_code=_agent_code_for_subject(subject_id),
            status=AgentPresenceStatus.OFFLINE.value,
            max_active_conversations=3,
            skill_tags=[],
        )
        session.add(profile)
        await session.flush()
        return profile

    async def _agent_occupancy(
        self, session: AsyncSession, subject_id: str, now: datetime
    ) -> tuple[int, int]:
        """返回坐席当前 (active_count, valid_offered_count)。"""

        active_count = int(
            (
                await session.scalar(
                    select(func.count(DispatchAssignmentModel.assignment_id)).where(
                        DispatchAssignmentModel.agent_subject_id == subject_id,
                        DispatchAssignmentModel.status == DispatchAssignmentStatus.ACTIVE.value,
                    )
                )
            )
            or 0
        )
        offered_count = int(
            (
                await session.scalar(
                    select(func.count(DispatchAssignmentModel.assignment_id)).where(
                        DispatchAssignmentModel.agent_subject_id == subject_id,
                        DispatchAssignmentModel.status == DispatchAssignmentStatus.OFFERED.value,
                        (
                            DispatchAssignmentModel.offer_expires_at.is_(None)
                            | (DispatchAssignmentModel.offer_expires_at > now)
                        ),
                    )
                )
            )
            or 0
        )
        return active_count, offered_count

    async def _build_agent_profile_view(
        self, session: AsyncSession, profile: AgentProfileModel, now: datetime
    ) -> AgentPresenceProfile:
        active_count, offered_count = await self._agent_occupancy(
            session, profile.subject_id, now
        )
        available_slots = max(0, profile.max_active_conversations - active_count - offered_count)
        return AgentPresenceProfile(
            subject_id=profile.subject_id,
            agent_code=profile.agent_code,
            status=AgentPresenceStatus(profile.status),
            max_active_conversations=profile.max_active_conversations,
            active_conversation_count=active_count,
            offered_conversation_count=offered_count,
            available_slots=available_slots,
            skill_tags=tuple(str(t) for t in (profile.skill_tags or [])),
            last_assigned_at=profile.last_assigned_at,
            updated_at=profile.updated_at,
        )

    async def _ensure_agent_customer_binding(
        self, session: AsyncSession, agent_subject_id: str, customer_id: str
    ) -> None:
        """坐席获派或受托接单时，确保具备该客户的 ASSIGNED_AGENT 访问授权绑定。"""

        binding_id = f"binding_disp_{uuid4().hex[:16]}"
        stmt = insert(SubjectCustomerBindingModel).values(
            binding_id=binding_id,
            subject_id=agent_subject_id,
            customer_id=customer_id,
            relationship="ASSIGNED_AGENT",
            active=True,
            expires_at=None,
        )
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=("subject_id", "customer_id", "relationship"),
                set_={"active": True, "expires_at": None},
            )
        )

    async def _select_candidate_agent(
        self,
        session: AsyncSession,
        *,
        now: datetime,
        required_skill: str | None = None,
        exclude_subject_ids: set[str] | None = None,
    ) -> AgentProfileModel | None:
        """在行锁保护下按在线状态、技能、最少占用与最久未派公平轮转挑选候选坐席。"""

        excluded = exclude_subject_ids or set()
        candidates = (
            await session.scalars(
                select(AgentProfileModel)
                .join(SubjectModel, SubjectModel.subject_id == AgentProfileModel.subject_id)
                .where(
                    AgentProfileModel.status == AgentPresenceStatus.AVAILABLE.value,
                    SubjectModel.status == "ACTIVE",
                )
                .order_by(AgentProfileModel.subject_id.asc())
                .with_for_update()
            )
        ).all()

        scored: list[tuple[int, datetime, str, AgentProfileModel]] = []
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        for profile in candidates:
            if profile.subject_id in excluded:
                continue
            skills = {str(s) for s in (profile.skill_tags or [])}
            if required_skill and required_skill not in skills:
                continue
            active_count, offered_count = await self._agent_occupancy(
                session, profile.subject_id, now
            )
            occupied = active_count + offered_count
            if occupied >= profile.max_active_conversations:
                continue
            scored.append(
                (occupied, profile.last_assigned_at or epoch, profile.subject_id, profile)
            )
        if not scored:
            return None
        scored.sort(key=lambda item: (item[0], item[1], item[2]))
        return scored[0][3]

    async def _create_offer_for_queue_item(
        self,
        session: AsyncSession,
        queue_item: DispatchQueueItemModel,
        agent: AgentProfileModel,
        *,
        actor_subject_id: str,
        now: datetime,
        offer_ttl_seconds: int,
        reason: str,
    ) -> DispatchAssignmentModel:
        expires_at = now + timedelta(seconds=offer_ttl_seconds)
        assignment = DispatchAssignmentModel(
            assignment_id=f"asgn_{uuid4().hex[:16]}",
            queue_item_id=queue_item.queue_item_id,
            conversation_id=queue_item.conversation_id,
            agent_subject_id=agent.subject_id,
            status=DispatchAssignmentStatus.OFFERED.value,
            offer_expires_at=expires_at,
            offered_at=now,
        )
        session.add(assignment)
        await session.flush()

        prev_status = queue_item.status
        queue_item.status = DispatchQueueStatus.OFFERED.value
        queue_item.current_assignment_id = assignment.assignment_id
        queue_item.offer_expires_at = expires_at
        queue_item.updated_at = now
        agent.last_assigned_at = now
        agent.updated_at = now

        await self._ensure_agent_customer_binding(
            session, agent.subject_id, queue_item.customer_id
        )
        session.add(
            DispatchHistoryEventModel(
                event_id=f"dhev_{uuid4().hex[:16]}",
                queue_item_id=queue_item.queue_item_id,
                assignment_id=assignment.assignment_id,
                conversation_id=queue_item.conversation_id,
                actor_subject_id=actor_subject_id,
                event_type=DispatchHistoryEventType.OFFERED.value,
                from_status=prev_status,
                to_status=DispatchQueueStatus.OFFERED.value,
                target_agent_subject_id=agent.subject_id,
                reason=reason,
            )
        )
        await append_event(
            session,
            conversation_id=queue_item.conversation_id,
            turn_id=None,
            event_type=RealtimeEventType.ASSIGNMENT_CREATED,
            payload={
                "queue_item_id": queue_item.queue_item_id,
                "assignment_id": assignment.assignment_id,
                "agent_subject_id": agent.subject_id,
                "agent_code": agent.agent_code,
                "status": DispatchAssignmentStatus.OFFERED.value,
                "offer_expires_at": expires_at.isoformat(),
            },
        )
        return assignment

    async def _to_queue_view(
        self, session: AsyncSession, item: DispatchQueueItemModel
    ) -> DispatchQueueItemView:
        position: int | None = None
        if item.status == DispatchQueueStatus.WAITING.value:
            ahead = int(
                (
                    await session.scalar(
                        select(func.count(DispatchQueueItemModel.queue_item_id)).where(
                            DispatchQueueItemModel.status == DispatchQueueStatus.WAITING.value,
                            (
                                (DispatchQueueItemModel.priority_rank > item.priority_rank)
                                | (
                                    (DispatchQueueItemModel.priority_rank == item.priority_rank)
                                    & (DispatchQueueItemModel.enqueued_at < item.enqueued_at)
                                )
                            ),
                        )
                    )
                )
                or 0
            )
            position = ahead + 1
        conv_row = await session.execute(
            select(ConversationModel.title, CustomerModel.display_name)
            .outerjoin(CustomerModel, CustomerModel.customer_id == ConversationModel.customer_id)
            .where(ConversationModel.conversation_id == item.conversation_id)
        )
        conv_meta = conv_row.first()
        conversation_title = conv_meta[0] if conv_meta is not None else None
        customer_display_name = conv_meta[1] if conv_meta is not None else None
        return DispatchQueueItemView(
            queue_item_id=item.queue_item_id,
            conversation_id=item.conversation_id,
            customer_id=item.customer_id,
            customer_display_name=customer_display_name,
            conversation_title=conversation_title,
            status=DispatchQueueStatus(item.status),
            priority=DispatchPriority(item.priority),
            priority_rank=item.priority_rank,
            required_skill=item.required_skill,
            reason=item.reason,
            requested_by_subject_id=item.requested_by_subject_id,
            current_assignment_id=item.current_assignment_id,
            offer_expires_at=item.offer_expires_at,
            enqueued_at=item.enqueued_at,
            updated_at=item.updated_at,
            queue_position=position,
        )

    async def _to_assignment_view(
        self, session: AsyncSession, row: DispatchAssignmentModel
    ) -> DispatchAssignmentView:
        agent_code = await session.scalar(
            select(AgentProfileModel.agent_code).where(
                AgentProfileModel.subject_id == row.agent_subject_id
            )
        )
        conv_row = await session.execute(
            select(
                ConversationModel.customer_id,
                ConversationModel.title,
                CustomerModel.display_name,
            )
            .outerjoin(CustomerModel, CustomerModel.customer_id == ConversationModel.customer_id)
            .where(ConversationModel.conversation_id == row.conversation_id)
        )
        conv_meta = conv_row.first()
        customer_id = conv_meta[0] if conv_meta is not None else None
        conversation_title = conv_meta[1] if conv_meta is not None else None
        customer_display_name = conv_meta[2] if conv_meta is not None else None
        return DispatchAssignmentView(
            assignment_id=row.assignment_id,
            queue_item_id=row.queue_item_id,
            conversation_id=row.conversation_id,
            customer_id=customer_id,
            customer_display_name=customer_display_name,
            conversation_title=conversation_title,
            agent_subject_id=row.agent_subject_id,
            agent_code=agent_code,
            status=DispatchAssignmentStatus(row.status),
            offer_expires_at=row.offer_expires_at,
            offered_at=row.offered_at,
            accepted_at=row.accepted_at,
            ended_at=row.ended_at,
            end_reason=row.end_reason,
            transferred_to_subject_id=row.transferred_to_subject_id,
        )

    async def _build_conversation_dispatch_state(
        self, session: AsyncSession, conversation_id: str
    ) -> ConversationDispatchStateResponse:
        queue_item = await session.scalar(
            select(DispatchQueueItemModel)
            .where(DispatchQueueItemModel.conversation_id == conversation_id)
            .order_by(DispatchQueueItemModel.enqueued_at.desc())
            .limit(1)
        )
        assignment_view: DispatchAssignmentView | None = None
        queue_view: DispatchQueueItemView | None = None
        if queue_item is not None:
            queue_view = await self._to_queue_view(session, queue_item)
            if queue_item.current_assignment_id is not None:
                asgn = await session.get(
                    DispatchAssignmentModel, queue_item.current_assignment_id
                )
                if asgn is not None:
                    assignment_view = await self._to_assignment_view(session, asgn)

        history_rows = (
            await session.scalars(
                select(DispatchHistoryEventModel)
                .where(DispatchHistoryEventModel.conversation_id == conversation_id)
                .order_by(DispatchHistoryEventModel.created_at.asc())
            )
        ).all()
        history = tuple(
            DispatchHistoryEventView(
                event_id=h.event_id,
                queue_item_id=h.queue_item_id,
                assignment_id=h.assignment_id,
                conversation_id=h.conversation_id,
                actor_subject_id=h.actor_subject_id,
                event_type=DispatchHistoryEventType(h.event_type),
                from_status=h.from_status,
                to_status=h.to_status,
                target_agent_subject_id=h.target_agent_subject_id,
                reason=h.reason,
                created_at=h.created_at,
            )
            for h in history_rows
        )
        return ConversationDispatchStateResponse(
            conversation_id=conversation_id,
            queue_item=queue_view,
            current_assignment=assignment_view,
            history=history,
        )

    # ── 公开业务用例 ────────────────────────────────────────────────────────────

    async def mark_agent_online_on_login(self, subject_id: str) -> None:
        """模式 A 真实在线语义：坐席登录工作台时，若当前为 OFFLINE 则自动切为 AVAILABLE。"""

        now = datetime.now(UTC)
        async with self._session_factory() as session, session.begin():
            profile = await session.scalar(
                select(AgentProfileModel)
                .where(AgentProfileModel.subject_id == subject_id)
                .with_for_update()
            )
            if profile is None:
                return
            if profile.status == AgentPresenceStatus.OFFLINE.value:
                profile.status = AgentPresenceStatus.AVAILABLE.value
                profile.updated_at = now

    async def mark_agent_offline_on_logout(self, subject_id: str) -> None:
        """模式 A 真实在线语义：坐席安全退出时自动切为 OFFLINE，避免向未值班坐席派单。"""

        now = datetime.now(UTC)
        async with self._session_factory() as session, session.begin():
            profile = await session.scalar(
                select(AgentProfileModel)
                .where(AgentProfileModel.subject_id == subject_id)
                .with_for_update()
            )
            if profile is None:
                return
            if profile.status != AgentPresenceStatus.OFFLINE.value:
                profile.status = AgentPresenceStatus.OFFLINE.value
                profile.updated_at = now

    async def update_agent_presence(
        self,
        principal: AuthPrincipal,
        target_subject_id: str,
        payload: UpdateAgentPresenceRequest,
        *,
        request_id: str | None = None,
    ) -> AgentPresenceProfile:
        """坐席更新自身在线状态；容量和技能由部署方的管理面配置。"""

        authorize_roles(principal, (Role.AGENT,))
        if target_subject_id != principal.subject_id:
            raise AppError(
                code="AGENT_PRESENCE_SELF_ONLY",
                message="坐席只能更新自己的在线状态",
                status_code=403,
            )
        if payload.max_active_conversations is not None or payload.skill_tags is not None:
            raise AppError(
                code="AGENT_CAPACITY_MANAGED_EXTERNALLY",
                message="接待容量和技能标签需由部署方管理面配置",
                status_code=403,
            )

        now = datetime.now(UTC)
        async with self._session_factory() as session, session.begin():
            profile = await self._ensure_agent_profile(session, target_subject_id, lock=True)
            profile.status = payload.status.value
            profile.updated_at = now

            return await self._build_agent_profile_view(session, profile, now)

    async def get_agent_board(
        self, principal: AuthPrincipal
    ) -> AgentDispatchBoardResponse:
        """坐席查看自身状态/容量、待接收邀请、服务中会话及等待队列。"""

        authorize_roles(principal, (Role.AGENT, Role.ADMIN))
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            profile = await self._ensure_agent_profile(session, principal.subject_id)
            agent_view = await self._build_agent_profile_view(session, profile, now)

            offered_rows = (
                await session.scalars(
                    select(DispatchAssignmentModel)
                    .where(
                        DispatchAssignmentModel.agent_subject_id == principal.subject_id,
                        DispatchAssignmentModel.status == DispatchAssignmentStatus.OFFERED.value,
                    )
                    .order_by(DispatchAssignmentModel.offered_at.asc())
                )
            ).all()
            active_rows = (
                await session.scalars(
                    select(DispatchAssignmentModel)
                    .where(
                        DispatchAssignmentModel.agent_subject_id == principal.subject_id,
                        DispatchAssignmentModel.status == DispatchAssignmentStatus.ACTIVE.value,
                    )
                    .order_by(DispatchAssignmentModel.accepted_at.asc())
                )
            ).all()
            waiting_rows = (
                await session.scalars(
                    select(DispatchQueueItemModel)
                    .where(DispatchQueueItemModel.status == DispatchQueueStatus.WAITING.value)
                    .order_by(
                        DispatchQueueItemModel.priority_rank.desc(),
                        DispatchQueueItemModel.enqueued_at.asc(),
                    )
                    .limit(50)
                )
            ).all()

            offered_views = tuple(
                [await self._to_assignment_view(session, r) for r in offered_rows]
            )
            active_views = tuple(
                [await self._to_assignment_view(session, r) for r in active_rows]
            )
            waiting_views = tuple(
                [await self._to_queue_view(session, q) for q in waiting_rows]
            )
            peer_rows = (
                await session.scalars(
                    select(AgentProfileModel)
                    .join(SubjectModel, SubjectModel.subject_id == AgentProfileModel.subject_id)
                    .where(
                        AgentProfileModel.subject_id != principal.subject_id,
                        SubjectModel.status == "ACTIVE",
                    )
                    .order_by(AgentProfileModel.agent_code.asc())
                )
            ).all()
            peer_views = tuple(
                [await self._build_agent_profile_view(session, p, now) for p in peer_rows]
            )
            return AgentDispatchBoardResponse(
                agent=agent_view,
                offered_assignments=offered_views,
                active_assignments=active_views,
                waiting_queue=waiting_views,
                peer_agents=peer_views,
            )

    async def enqueue_conversation(
        self,
        principal: AuthPrincipal,
        conversation_id: str,
        payload: EnqueueDispatchRequest,
        *,
        idempotency_key: str,
    ) -> tuple[ConversationDispatchStateResponse, bool]:
        """将授权会话加入人工排队，并在存在可用坐席时立即派发 OFFERED 邀请。"""

        if Role.ADMIN not in principal.roles and not await self._authorizer.can_access_conversation(
            principal.subject_id, conversation_id
        ):
            raise AppError(
                code="OBJECT_ACCESS_DENIED",
                message="无权访问该会话",
                status_code=403,
            )

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            conv = await session.scalar(
                select(ConversationModel)
                .where(ConversationModel.conversation_id == conversation_id)
                .with_for_update()
            )
            if conv is None:
                raise AppError(
                    code="CONVERSATION_NOT_FOUND",
                    message="会话不存在",
                    status_code=404,
                )
            if conv.status == ConversationStatus.FINISHED.value:
                raise AppError(
                    code="CONVERSATION_FINISHED",
                    message="已结束的会话不能进入人工派单队列",
                    status_code=409,
                )

            existing_open = await session.scalar(
                select(DispatchQueueItemModel)
                .where(
                    DispatchQueueItemModel.conversation_id == conversation_id,
                    DispatchQueueItemModel.status.in_(_OPEN_QUEUE_STATUSES),
                )
                .with_for_update()
            )
            if existing_open is not None:
                raise AppError(
                    code="DISPATCH_ALREADY_OPEN",
                    message="该会话已在人工队列或由坐席处理中",
                    status_code=409,
                )

            queue_item = DispatchQueueItemModel(
                queue_item_id=f"dq_{uuid4().hex[:16]}",
                conversation_id=conversation_id,
                customer_id=conv.customer_id,
                status=DispatchQueueStatus.WAITING.value,
                priority=payload.priority.value,
                priority_rank=_PRIORITY_RANK[payload.priority],
                required_skill=payload.required_skill,
                reason=payload.reason.strip(),
                requested_by_subject_id=principal.subject_id,
                enqueued_at=now,
                updated_at=now,
            )
            session.add(queue_item)
            await session.flush()

            session.add(
                DispatchHistoryEventModel(
                    event_id=f"dhev_{uuid4().hex[:16]}",
                    queue_item_id=queue_item.queue_item_id,
                    assignment_id=None,
                    conversation_id=conversation_id,
                    actor_subject_id=principal.subject_id,
                    event_type=DispatchHistoryEventType.ENQUEUED.value,
                    from_status=None,
                    to_status=DispatchQueueStatus.WAITING.value,
                    reason=payload.reason.strip(),
                )
            )
            await append_event(
                session,
                conversation_id=conversation_id,
                turn_id=None,
                event_type=RealtimeEventType.QUEUE_STATUS_CHANGED,
                payload={
                    "queue_item_id": queue_item.queue_item_id,
                    "status": DispatchQueueStatus.WAITING.value,
                    "priority": payload.priority.value,
                },
            )

            candidate = await self._select_candidate_agent(
                session,
                now=now,
                required_skill=payload.required_skill,
            )
            if candidate is not None:
                await self._create_offer_for_queue_item(
                    session,
                    queue_item,
                    candidate,
                    actor_subject_id=principal.subject_id,
                    now=now,
                    offer_ttl_seconds=payload.offer_ttl_seconds,
                    reason="系统按容量与公平轮转派发邀请",
                )

            state = await self._build_conversation_dispatch_state(session, conversation_id)
            return state.model_dump(mode="json")

        result = await self._idempotency.execute(
            subject_id=principal.subject_id,
            operation=f"DISPATCH_ENQUEUE:{conversation_id}",
            idempotency_key=idempotency_key,
            request_payload=payload.model_dump(mode="json"),
            response_status=201,
            mutation=mutation,
        )
        return (
            ConversationDispatchStateResponse.model_validate(result.response_body),
            result.replayed,
        )

    async def get_conversation_dispatch_state(
        self,
        principal: AuthPrincipal,
        conversation_id: str,
    ) -> ConversationDispatchStateResponse:
        """读取授权会话的当前排队、分配与完整流转历史。"""

        if Role.ADMIN not in principal.roles and not await self._authorizer.can_access_conversation(
            principal.subject_id, conversation_id
        ):
            raise AppError(
                code="OBJECT_ACCESS_DENIED",
                message="无权访问该会话",
                status_code=403,
            )
        async with self._session_factory() as session:
            return await self._build_conversation_dispatch_state(session, conversation_id)

    async def cancel_queue(
        self,
        principal: AuthPrincipal,
        conversation_id: str,
        payload: DispatchRejectOrReleaseRequest,
        *,
        idempotency_key: str,
    ) -> tuple[ConversationDispatchStateResponse, bool]:
        """客户或管理员取消尚未接管的等待/邀请排队项。"""

        if Role.ADMIN not in principal.roles and not await self._authorizer.can_access_conversation(
            principal.subject_id, conversation_id
        ):
            raise AppError(
                code="OBJECT_ACCESS_DENIED",
                message="无权访问该会话",
                status_code=403,
            )

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            queue_item = await session.scalar(
                select(DispatchQueueItemModel)
                .where(
                    DispatchQueueItemModel.conversation_id == conversation_id,
                    DispatchQueueItemModel.status.in_(
                        (DispatchQueueStatus.WAITING.value, DispatchQueueStatus.OFFERED.value)
                    ),
                )
                .with_for_update()
            )
            if queue_item is None:
                raise AppError(
                    code="DISPATCH_QUEUE_NOT_CANCELLABLE",
                    message="当前没有可取消的等待中排队记录",
                    status_code=409,
                )

            prev_status = queue_item.status
            if queue_item.current_assignment_id is not None:
                offer = await session.scalar(
                    select(DispatchAssignmentModel)
                    .where(
                        DispatchAssignmentModel.assignment_id
                        == queue_item.current_assignment_id
                    )
                    .with_for_update()
                )
                if offer is not None and offer.status == DispatchAssignmentStatus.OFFERED.value:
                    offer.status = DispatchAssignmentStatus.RELEASED.value
                    offer.ended_at = now
                    offer.end_reason = payload.reason.strip()
                    offer.updated_at = now

            queue_item.status = DispatchQueueStatus.CANCELLED.value
            queue_item.current_assignment_id = None
            queue_item.offer_expires_at = None
            queue_item.updated_at = now

            session.add(
                DispatchHistoryEventModel(
                    event_id=f"dhev_{uuid4().hex[:16]}",
                    queue_item_id=queue_item.queue_item_id,
                    assignment_id=None,
                    conversation_id=conversation_id,
                    actor_subject_id=principal.subject_id,
                    event_type=DispatchHistoryEventType.CANCELLED.value,
                    from_status=prev_status,
                    to_status=DispatchQueueStatus.CANCELLED.value,
                    reason=payload.reason.strip(),
                )
            )
            await append_event(
                session,
                conversation_id=conversation_id,
                turn_id=None,
                event_type=RealtimeEventType.QUEUE_STATUS_CHANGED,
                payload={
                    "queue_item_id": queue_item.queue_item_id,
                    "status": DispatchQueueStatus.CANCELLED.value,
                },
            )
            state = await self._build_conversation_dispatch_state(session, conversation_id)
            return state.model_dump(mode="json")

        result = await self._idempotency.execute(
            subject_id=principal.subject_id,
            operation=f"DISPATCH_CANCEL:{conversation_id}",
            idempotency_key=idempotency_key,
            request_payload=payload.model_dump(mode="json"),
            response_status=200,
            mutation=mutation,
        )
        return (
            ConversationDispatchStateResponse.model_validate(result.response_body),
            result.replayed,
        )

    async def accept_assignment(
        self,
        principal: AuthPrincipal,
        assignment_id: str,
        *,
        idempotency_key: str,
    ) -> tuple[DispatchAssignmentView, bool]:
        """坐席明确接受 OFFERED 分配；数据库锁与唯一部分索引保证并发仅一人成功且不超容量。"""

        authorize_roles(principal, (Role.AGENT,))

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            assignment = await session.scalar(
                select(DispatchAssignmentModel)
                .where(DispatchAssignmentModel.assignment_id == assignment_id)
                .with_for_update()
            )
            if assignment is None:
                raise AppError(
                    code="DISPATCH_ASSIGNMENT_NOT_FOUND",
                    message="派单分配记录不存在",
                    status_code=404,
                )
            if assignment.agent_subject_id != principal.subject_id:
                raise AppError(
                    code="DISPATCH_ASSIGNMENT_FORBIDDEN",
                    message="无权接受分配给其他坐席的邀请",
                    status_code=403,
                )
            if assignment.status != DispatchAssignmentStatus.OFFERED.value:
                raise AppError(
                    code="DISPATCH_ASSIGNMENT_NOT_OFFERED",
                    message="该派单邀请已被接受、取消或回收",
                    status_code=409,
                )
            if assignment.offer_expires_at is not None and assignment.offer_expires_at <= now:
                raise AppError(
                    code="DISPATCH_OFFER_EXPIRED",
                    message="该派单邀请已超过接收时限，无法接受",
                    status_code=410,
                )

            queue_item = await session.scalar(
                select(DispatchQueueItemModel)
                .where(DispatchQueueItemModel.queue_item_id == assignment.queue_item_id)
                .with_for_update()
            )
            if (
                queue_item is None
                or queue_item.status != DispatchQueueStatus.OFFERED.value
                or queue_item.current_assignment_id != assignment.assignment_id
            ):
                raise AppError(
                    code="DISPATCH_QUEUE_STATE_CONFLICT",
                    message="该会话已由其他坐席接管或已退出队列",
                    status_code=409,
                )

            profile = await self._ensure_agent_profile(session, principal.subject_id, lock=True)
            if profile.status not in {
                AgentPresenceStatus.AVAILABLE.value,
                AgentPresenceStatus.BUSY.value,
            }:
                raise AppError(
                    code="AGENT_NOT_ONLINE",
                    message="当前坐席未处于可接待状态，请先切换为在线后再接单",
                    status_code=409,
                )

            active_count, _ = await self._agent_occupancy(session, principal.subject_id, now)
            if active_count >= profile.max_active_conversations:
                raise AppError(
                    code="AGENT_CAPACITY_EXCEEDED",
                    message="当前接待会话已达容量上限，无法继续接受新派单",
                    status_code=409,
                )

            assignment.status = DispatchAssignmentStatus.ACTIVE.value
            assignment.accepted_at = now
            assignment.offer_expires_at = None
            assignment.updated_at = now

            queue_item.status = DispatchQueueStatus.ACCEPTED.value
            queue_item.offer_expires_at = None
            queue_item.updated_at = now

            conv = await session.scalar(
                select(ConversationModel)
                .where(ConversationModel.conversation_id == assignment.conversation_id)
                .with_for_update()
            )
            if conv is not None:
                conv.assigned_agent_subject_id = principal.subject_id
                conv.updated_at = now

            await self._ensure_agent_customer_binding(
                session, principal.subject_id, queue_item.customer_id
            )
            session.add(
                DispatchHistoryEventModel(
                    event_id=f"dhev_{uuid4().hex[:16]}",
                    queue_item_id=queue_item.queue_item_id,
                    assignment_id=assignment.assignment_id,
                    conversation_id=assignment.conversation_id,
                    actor_subject_id=principal.subject_id,
                    event_type=DispatchHistoryEventType.ACCEPTED.value,
                    from_status=DispatchAssignmentStatus.OFFERED.value,
                    to_status=DispatchAssignmentStatus.ACTIVE.value,
                    target_agent_subject_id=principal.subject_id,
                    reason="坐席明确接受派单邀请",
                )
            )
            await append_event(
                session,
                conversation_id=assignment.conversation_id,
                turn_id=None,
                event_type=RealtimeEventType.ASSIGNMENT_ACCEPTED,
                payload={
                    "queue_item_id": queue_item.queue_item_id,
                    "assignment_id": assignment.assignment_id,
                    "agent_subject_id": principal.subject_id,
                    "agent_code": profile.agent_code,
                    "status": DispatchAssignmentStatus.ACTIVE.value,
                },
            )
            view = await self._to_assignment_view(session, assignment)
            return view.model_dump(mode="json")

        result = await self._idempotency.execute(
            subject_id=principal.subject_id,
            operation=f"DISPATCH_ACCEPT:{assignment_id}",
            idempotency_key=idempotency_key,
            request_payload={"assignment_id": assignment_id},
            response_status=200,
            mutation=mutation,
        )
        return DispatchAssignmentView.model_validate(result.response_body), result.replayed

    async def reject_or_release_assignment(
        self,
        principal: AuthPrincipal,
        assignment_id: str,
        payload: DispatchRejectOrReleaseRequest,
        *,
        idempotency_key: str,
    ) -> tuple[ConversationDispatchStateResponse, bool]:
        """拒绝待接邀请并重派，或释放已接管会话且不再回到队列。"""

        authorize_roles(principal, (Role.AGENT, Role.ADMIN))

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            assignment = await session.scalar(
                select(DispatchAssignmentModel)
                .where(DispatchAssignmentModel.assignment_id == assignment_id)
                .with_for_update()
            )
            if assignment is None:
                raise AppError(
                    code="DISPATCH_ASSIGNMENT_NOT_FOUND",
                    message="派单分配记录不存在",
                    status_code=404,
                )
            if (
                Role.ADMIN not in principal.roles
                and assignment.agent_subject_id != principal.subject_id
            ):
                raise AppError(
                    code="DISPATCH_ASSIGNMENT_FORBIDDEN",
                    message="无权释放或拒绝其他坐席的分配记录",
                    status_code=403,
                )
            if assignment.status not in {
                DispatchAssignmentStatus.OFFERED.value,
                DispatchAssignmentStatus.ACTIVE.value,
            }:
                raise AppError(
                    code="DISPATCH_ASSIGNMENT_ALREADY_CLOSED",
                    message="该分配记录已关闭",
                    status_code=409,
                )

            was_offered = assignment.status == DispatchAssignmentStatus.OFFERED.value
            prev_status = assignment.status
            assignment.status = DispatchAssignmentStatus.RELEASED.value
            assignment.ended_at = now
            assignment.end_reason = payload.reason.strip()
            assignment.updated_at = now

            queue_item = await session.scalar(
                select(DispatchQueueItemModel)
                .where(DispatchQueueItemModel.queue_item_id == assignment.queue_item_id)
                .with_for_update()
            )
            if queue_item is not None:
                # 拒绝 OFFERED 邀请 -> 退回 WAITING 等待重派；
                # 释放 ACTIVE 会话 -> 结束本次人工服务并闭合排队项，不退回队列；
                # 业务会话本身保持 ACTIVE。
                queue_item.status = (
                    DispatchQueueStatus.WAITING.value
                    if was_offered
                    else DispatchQueueStatus.CANCELLED.value
                )
                queue_item.current_assignment_id = None
                queue_item.offer_expires_at = None
                queue_item.updated_at = now

            conv = await session.scalar(
                select(ConversationModel)
                .where(ConversationModel.conversation_id == assignment.conversation_id)
                .with_for_update()
            )
            if conv is not None and conv.assigned_agent_subject_id == assignment.agent_subject_id:
                conv.assigned_agent_subject_id = None
                conv.updated_at = now

            event_type = (
                DispatchHistoryEventType.REJECTED
                if was_offered
                else DispatchHistoryEventType.RELEASED
            )
            session.add(
                DispatchHistoryEventModel(
                    event_id=f"dhev_{uuid4().hex[:16]}",
                    queue_item_id=assignment.queue_item_id,
                    assignment_id=assignment.assignment_id,
                    conversation_id=assignment.conversation_id,
                    actor_subject_id=principal.subject_id,
                    event_type=event_type.value,
                    from_status=prev_status,
                    to_status=DispatchAssignmentStatus.RELEASED.value,
                    reason=payload.reason.strip(),
                )
            )
            await append_event(
                session,
                conversation_id=assignment.conversation_id,
                turn_id=None,
                event_type=RealtimeEventType.ASSIGNMENT_RELEASED,
                payload={
                    "queue_item_id": assignment.queue_item_id,
                    "assignment_id": assignment.assignment_id,
                    "agent_subject_id": assignment.agent_subject_id,
                    "event_type": event_type.value,
                },
            )

            # 仅拒绝 OFFERED 邀请时自动重派给其他可用坐席；
            # 已接管 ACTIVE 会话的释放代表本次人工服务结束，不再重派。
            if was_offered and queue_item is not None:
                next_agent = await self._select_candidate_agent(
                    session,
                    now=now,
                    required_skill=queue_item.required_skill,
                    exclude_subject_ids={assignment.agent_subject_id},
                )
                if next_agent is not None:
                    await self._create_offer_for_queue_item(
                        session,
                        queue_item,
                        next_agent,
                        actor_subject_id=principal.subject_id,
                        now=now,
                        offer_ttl_seconds=120,
                        reason="原坐席拒绝邀请后系统自动重派",
                    )

            state = await self._build_conversation_dispatch_state(
                session, assignment.conversation_id
            )
            return state.model_dump(mode="json")

        result = await self._idempotency.execute(
            subject_id=principal.subject_id,
            operation=f"DISPATCH_RELEASE:{assignment_id}",
            idempotency_key=idempotency_key,
            request_payload=payload.model_dump(mode="json"),
            response_status=200,
            mutation=mutation,
        )
        return (
            ConversationDispatchStateResponse.model_validate(result.response_body),
            result.replayed,
        )

    async def transfer_assignment(
        self,
        principal: AuthPrincipal,
        assignment_id: str,
        payload: DispatchTransferRequest,
        *,
        idempotency_key: str,
    ) -> tuple[ConversationDispatchStateResponse, bool]:
        """坐席将当前 ACTIVE 会话转交给另一位在线且未满容量的目标坐席，保留完整转交历史。"""

        authorize_roles(principal, (Role.AGENT, Role.ADMIN))

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            assignment = await session.scalar(
                select(DispatchAssignmentModel)
                .where(DispatchAssignmentModel.assignment_id == assignment_id)
                .with_for_update()
            )
            if assignment is None:
                raise AppError(
                    code="DISPATCH_ASSIGNMENT_NOT_FOUND",
                    message="派单分配记录不存在",
                    status_code=404,
                )
            if (
                Role.ADMIN not in principal.roles
                and assignment.agent_subject_id != principal.subject_id
            ):
                raise AppError(
                    code="DISPATCH_ASSIGNMENT_FORBIDDEN",
                    message="无权转交其他坐席负责的会话",
                    status_code=403,
                )
            if assignment.status != DispatchAssignmentStatus.ACTIVE.value:
                raise AppError(
                    code="DISPATCH_TRANSFER_REQUIRES_ACTIVE",
                    message="仅已接管的 ACTIVE 会话允许转交",
                    status_code=409,
                )
            if payload.target_agent_subject_id == assignment.agent_subject_id:
                raise AppError(
                    code="DISPATCH_TRANSFER_SAME_AGENT",
                    message="不能将会话转交给当前已负责的同一坐席",
                    status_code=400,
                )

            target_agent = await self._ensure_agent_profile(
                session, payload.target_agent_subject_id, lock=True
            )
            if target_agent.status != AgentPresenceStatus.AVAILABLE.value:
                raise AppError(
                    code="TARGET_AGENT_NOT_AVAILABLE",
                    message="目标坐席当前不处于可接待状态",
                    status_code=409,
                )
            active_c, offered_c = await self._agent_occupancy(
                session, target_agent.subject_id, now
            )
            if active_c + offered_c >= target_agent.max_active_conversations:
                raise AppError(
                    code="TARGET_AGENT_CAPACITY_FULL",
                    message="目标坐席当前接待容量已满，无法接收转交",
                    status_code=409,
                )

            queue_item = await session.scalar(
                select(DispatchQueueItemModel)
                .where(DispatchQueueItemModel.queue_item_id == assignment.queue_item_id)
                .with_for_update()
            )
            if queue_item is None:
                raise AppError(
                    code="DISPATCH_QUEUE_ITEM_MISSING",
                    message="关联派单队列记录不存在",
                    status_code=404,
                )

            assignment.status = DispatchAssignmentStatus.TRANSFERRED.value
            assignment.ended_at = now
            assignment.end_reason = payload.reason.strip()
            assignment.transferred_to_subject_id = target_agent.subject_id
            assignment.updated_at = now

            conv = await session.scalar(
                select(ConversationModel)
                .where(ConversationModel.conversation_id == assignment.conversation_id)
                .with_for_update()
            )
            if conv is not None:
                conv.assigned_agent_subject_id = None
                conv.updated_at = now

            session.add(
                DispatchHistoryEventModel(
                    event_id=f"dhev_{uuid4().hex[:16]}",
                    queue_item_id=queue_item.queue_item_id,
                    assignment_id=assignment.assignment_id,
                    conversation_id=assignment.conversation_id,
                    actor_subject_id=principal.subject_id,
                    event_type=DispatchHistoryEventType.TRANSFERRED.value,
                    from_status=DispatchAssignmentStatus.ACTIVE.value,
                    to_status=DispatchAssignmentStatus.TRANSFERRED.value,
                    target_agent_subject_id=target_agent.subject_id,
                    reason=payload.reason.strip(),
                )
            )
            await self._create_offer_for_queue_item(
                session,
                queue_item,
                target_agent,
                actor_subject_id=principal.subject_id,
                now=now,
                offer_ttl_seconds=payload.offer_ttl_seconds,
                reason=f"由坐席转交：{payload.reason.strip()}",
            )
            state = await self._build_conversation_dispatch_state(
                session, assignment.conversation_id
            )
            return state.model_dump(mode="json")

        result = await self._idempotency.execute(
            subject_id=principal.subject_id,
            operation=f"DISPATCH_TRANSFER:{assignment_id}",
            idempotency_key=idempotency_key,
            request_payload=payload.model_dump(mode="json"),
            response_status=200,
            mutation=mutation,
        )
        return (
            ConversationDispatchStateResponse.model_validate(result.response_body),
            result.replayed,
        )

    async def reclaim_expired_offers(
        self,
        principal: AuthPrincipal,
        *,
        limit: int = 50,
    ) -> DispatchReclaimResult:
        """扫描超时未接受的 OFFERED 邀请，自动回收至 WAITING 并尝试重派给其他可用坐席。"""

        authorize_roles(principal, (Role.AGENT, Role.ADMIN))
        return await self._reclaim_expired_offers_impl(
            actor_subject_id=principal.subject_id,
            limit=limit,
        )

    async def reclaim_expired_offers_background(
        self,
        *,
        limit: int = 50,
    ) -> DispatchReclaimResult:
        """供后台恢复进程定期调用，自动回收超时未确认的派单邀请并尝试重派。"""

        return await self._reclaim_expired_offers_impl(
            actor_subject_id=None,
            limit=limit,
        )

    async def _reclaim_expired_offers_impl(
        self,
        *,
        actor_subject_id: str | None,
        limit: int = 50,
    ) -> DispatchReclaimResult:
        now = datetime.now(UTC)
        reclaimed_ids: list[str] = []
        reassigned_count = 0

        async with self._session_factory() as session, session.begin():
            expired_offers = (
                await session.scalars(
                    select(DispatchAssignmentModel)
                    .where(
                        DispatchAssignmentModel.status == DispatchAssignmentStatus.OFFERED.value,
                        DispatchAssignmentModel.offer_expires_at.is_not(None),
                        DispatchAssignmentModel.offer_expires_at <= now,
                    )
                    .order_by(DispatchAssignmentModel.offer_expires_at.asc())
                    .limit(max(1, min(limit, 200)))
                    .with_for_update(skip_locked=True)
                )
            ).all()

            for offer in expired_offers:
                effective_actor = actor_subject_id or offer.agent_subject_id
                offer.status = DispatchAssignmentStatus.RELEASED.value
                offer.ended_at = now
                offer.end_reason = "接单邀请超时未接受，系统自动回收"
                offer.updated_at = now
                reclaimed_ids.append(offer.assignment_id)

                queue_item = await session.scalar(
                    select(DispatchQueueItemModel)
                    .where(DispatchQueueItemModel.queue_item_id == offer.queue_item_id)
                    .with_for_update()
                )
                if queue_item is None:
                    continue
                queue_item.status = DispatchQueueStatus.WAITING.value
                queue_item.current_assignment_id = None
                queue_item.offer_expires_at = None
                queue_item.updated_at = now

                session.add(
                    DispatchHistoryEventModel(
                        event_id=f"dhev_{uuid4().hex[:16]}",
                        queue_item_id=queue_item.queue_item_id,
                        assignment_id=offer.assignment_id,
                        conversation_id=offer.conversation_id,
                        actor_subject_id=effective_actor,
                        event_type=DispatchHistoryEventType.RECLAIMED_TIMEOUT.value,
                        from_status=DispatchAssignmentStatus.OFFERED.value,
                        to_status=DispatchAssignmentStatus.RELEASED.value,
                        reason="接单邀请超时自动回收",
                    )
                )
                await append_event(
                    session,
                    conversation_id=offer.conversation_id,
                    turn_id=None,
                    event_type=RealtimeEventType.ASSIGNMENT_RELEASED,
                    payload={
                        "queue_item_id": queue_item.queue_item_id,
                        "assignment_id": offer.assignment_id,
                        "agent_subject_id": offer.agent_subject_id,
                        "event_type": DispatchHistoryEventType.RECLAIMED_TIMEOUT.value,
                    },
                )

                next_agent = await self._select_candidate_agent(
                    session,
                    now=now,
                    required_skill=queue_item.required_skill,
                    exclude_subject_ids={offer.agent_subject_id},
                )
                if next_agent is not None:
                    await self._create_offer_for_queue_item(
                        session,
                        queue_item,
                        next_agent,
                        actor_subject_id=effective_actor,
                        now=now,
                        offer_ttl_seconds=120,
                        reason="原邀请超时回收后自动重派",
                    )
                    reassigned_count += 1

        return DispatchReclaimResult(
            reclaimed_count=len(reclaimed_ids),
            reassigned_count=reassigned_count,
            reclaimed_assignment_ids=tuple(reclaimed_ids),
        )
