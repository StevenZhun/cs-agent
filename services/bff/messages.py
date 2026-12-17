"""应用层受理客户消息，并创建这一轮图执行的首个 Run。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import NAMESPACE_URL, uuid4, uuid5

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from services.bff.errors import AppError
from services.bff.infrastructure.idempotency import PostgresIdempotencyExecutor
from services.bff.infrastructure.runtime_client import (
    RuntimeExecutionRejected,
    RuntimeExecutionUncertain,
)
from services.bff.security import AuthPrincipal, ObjectAuthorizationPort
from services.content.policy_answers import load_policy_answer
from shared.contracts.conversation import (
    AgentCopilotDraftRequest,
    AgentCopilotDraftResponse,
    AgentCopilotDraftSource,
    AgentDirectMessageRequest,
    ConversationMessage,
    CustomerTurnResult,
    RealtimeEventType,
    SendMessageRequest,
    TurnTokenUsage,
)
from shared.contracts.enums import (
    AnswerSourceType,
    ConversationModelProfile,
    DecisionMode,
    DecisionProfile,
    FaqMatchStatus,
    IntentDecisionStatus,
    MessageRole,
    QualityAction,
    ResponsePath,
    RunStatus,
    SopExecutionStatus,
    TurnStatus,
)
from shared.contracts.quality import QualityDecision
from shared.contracts.recommendation import AnswerSource, Escalation, RecommendationResult
from shared.contracts.routing import IntentDecision, RoutingDecision
from shared.contracts.runtime import (
    ChatHistoryMessage,
    DecisionSummary,
    DecisionTrace,
    ExecuteGraphTurnRequest,
    ExecuteGraphTurnResponse,
    GraphRunRecord,
    GraphTerminalSnapshot,
    InspectGraphTurnResponse,
    ModelCallRecord,
    PreviousAssistantMessage,
    TurnRecord,
)
from shared.guardrails import evaluate_output_content
from shared.safe_fallback import (
    HUMAN_HANDOFF_REPLY,
    RAG_REVIEW_PENDING_REPLY,
    SAFE_FALLBACK_ALLOWLIST,
)
from shared.sop_config import (
    SopConfig,
    load_sop_release,
    render_sop_lookup_message,
    render_sop_message,
)
from shared.sop_review import render_review_result
from shared.sop_tool_output import render_tool_reply

logger = logging.getLogger(__name__)


class MessageAcceptanceRepositoryPort(Protocol):
    """客户消息受理、运行恢复和终态持久化所需的仓储能力。"""

    _session_factory: async_sessionmaker[AsyncSession]

    async def claim_expired_run(self) -> tuple[ExecuteGraphTurnRequest, int] | None:
        """接管一条到期运行，并返回原请求与新的接管版本。"""
        ...

    async def renew_run_lease(self, request: ExecuteGraphTurnRequest) -> bool:
        """执行时间较长时，只延长当前活跃 Run 的租约。"""
        ...

    async def start_recovery_run(
        self, previous: ExecuteGraphTurnRequest
    ) -> ExecuteGraphTurnRequest | None:
        """从已接管但无终态的运行创建下一次尝试。"""
        ...

    async def lock_active_thread(
        self, session: AsyncSession, *, conversation_id: str, message_id: str
    ) -> str: ...

    async def record_customer_turn(
        self, session: AsyncSession, *, turn: TurnRecord, message: ChatHistoryMessage
    ) -> None: ...

    async def record_initial_run(self, session: AsyncSession, run: GraphRunRecord) -> None: ...

    async def previous_assistant_message(
        self,
        session: AsyncSession,
        *,
        conversation_id: str,
        before: datetime,
    ) -> PreviousAssistantMessage | None: ...

    async def complete_customer_turn(
        self,
        *,
        conversation_id: str,
        turn_id: str,
        run_id: str,
        content: str,
        terminal_response_path: ResponsePath,
        terminal_reason_code: str,
        context_cycle_id: str,
        expected_lease_version: int = 0,
        decision_trace: DecisionTrace | None = None,
        routing_decision: RoutingDecision | None = None,
        routing_trace: DecisionTrace | None = None,
        model_calls: tuple[ModelCallRecord, ...] = (),
        recommendation: RecommendationResult | None = None,
    ) -> CustomerTurnResult: ...

    async def get_turn_result(self, conversation_id: str, turn_id: str) -> CustomerTurnResult: ...

    async def get_conversation_token_usage(self, conversation_id: str) -> TurnTokenUsage | None: ...


class GraphExecutionPort(Protocol):
    """客户消息服务调用图执行和只读检查所需的最小方法约定。"""

    async def execute(self, request: ExecuteGraphTurnRequest) -> ExecuteGraphTurnResponse: ...

    async def execute_copilot(
        self, request: ExecuteGraphTurnRequest
    ) -> ExecuteGraphTurnResponse: ...

    async def inspect(self, request: ExecuteGraphTurnRequest) -> InspectGraphTurnResponse: ...


@dataclass(frozen=True)
class AcceptedCustomerTurn:
    """已经提交到应用库的客户输入；受理成功不代表助手已经回答。"""

    conversation_id: str
    thread_id: str
    turn_id: str
    run_id: str
    message_id: str
    request_id: str
    trace_id: str
    raw_query: str
    previous_assistant_message: PreviousAssistantMessage | None = None
    conversation_model_profile: ConversationModelProfile = ConversationModelProfile.DEFAULT
    decision_mode: DecisionMode = DecisionMode.LLM

    def graph_request(self) -> ExecuteGraphTurnRequest:
        """把受理记录转换为 Runtime 能理解的内部请求。"""

        return ExecuteGraphTurnRequest(
            conversation_id=self.conversation_id,
            thread_id=self.thread_id,
            turn_id=self.turn_id,
            run_id=self.run_id,
            request_id=self.request_id,
            trace_id=self.trace_id,
            raw_query=self.raw_query,
            message_id=self.message_id,
            previous_assistant_message=self.previous_assistant_message,
            conversation_model_profile=self.conversation_model_profile,
            shadow_decision_profile=(
                DecisionProfile.JEV
                if self.decision_mode is DecisionMode.LLM_WITH_JEV_COMPARE
                else None
            ),
        )


class CustomerMessageService:
    """先受理客户原文，再调用图；图有可信终态后才保存客户可见回复。"""

    def __init__(
        self,
        repository: MessageAcceptanceRepositoryPort,
        authorizer: ObjectAuthorizationPort,
        idempotency: PostgresIdempotencyExecutor,
        graph: GraphExecutionPort,
        sop_redis: Redis | None = None,
        rag_review_ttl_minutes: int = 30,
    ) -> None:
        self._repository = repository
        self._authorizer = authorizer
        self._idempotency = idempotency
        self._graph = graph
        self._sop_redis = sop_redis
        self._rag_review_ttl = timedelta(minutes=rag_review_ttl_minutes)

    async def accept(
        self,
        principal: AuthPrincipal,
        conversation_id: str,
        request: SendMessageRequest,
        *,
        idempotency_key: str,
        request_id: str,
        trace_id: str,
    ) -> tuple[AcceptedCustomerTurn, bool]:
        """持久化受理客户输入；图执行要等这笔事务提交后才开始。"""

        if not await self._authorizer.can_access_conversation(
            principal.subject_id, conversation_id
        ):
            raise AppError(
                code="OBJECT_ACCESS_DENIED", message="无权访问该会话对象", status_code=403
            )

        async def mutation(session: AsyncSession) -> dict[str, object]:
            """在幂等执行器提供的同一数据库事务中受理一条新消息。

            执行器只在幂等键首次出现时调用这里：先锁定会话并确认没有
            其他正在处理的 Turn，再生成 ID，写入客户原文、Turn 和首个
            Run。返回的字典仅包含 ID，由执行器连同这些记录一起提交为
            幂等结果；这里不调用 AI Runtime，也不生成助手回复。
            """

            thread_id = await self._repository.lock_active_thread(
                session, conversation_id=conversation_id, message_id=request.message_id
            )
            now = datetime.now(UTC)
            takeover_checker = getattr(self._repository, "has_active_agent_takeover", None)
            handled_by_agent = (
                bool(await takeover_checker(session, conversation_id))
                if callable(takeover_checker)
                else False
            )
            previous_assistant_message = await self._repository.previous_assistant_message(
                session,
                conversation_id=conversation_id,
                before=now,
            )
            turn_id = f"turn_{uuid4().hex}"
            run_id = f"run_{uuid4().hex}"
            accepted = AcceptedCustomerTurn(
                conversation_id=conversation_id,
                thread_id=thread_id,
                turn_id=turn_id,
                run_id=run_id,
                message_id=request.message_id,
                request_id=request_id,
                trace_id=trace_id,
                raw_query=request.content,
                conversation_model_profile=request.conversation_model_profile,
                decision_mode=request.decision_mode,
            )
            if handled_by_agent:
                # 真人坐席接管期间只落库并通知坐席，AI 不自动抢答或推进流程。
                turn = TurnRecord(
                    turn_id=turn_id,
                    conversation_id=conversation_id,
                    thread_id=thread_id,
                    request_id=request_id,
                    trace_id=trace_id,
                    user_message_id=request.message_id,
                    status=TurnStatus.COMPLETED,
                    terminal_response_path=ResponsePath.HUMAN,
                    terminal_reason_code="AGENT_ACTIVE_TAKEOVER",
                    active_run_id=None,
                    started_at=now,
                    completed_at=now,
                )
            else:
                turn = TurnRecord(
                    turn_id=turn_id,
                    conversation_id=conversation_id,
                    thread_id=thread_id,
                    request_id=request_id,
                    trace_id=trace_id,
                    user_message_id=request.message_id,
                    status=TurnStatus.RUNNING,
                    active_run_id=run_id,
                    started_at=now,
                )
            message = ChatHistoryMessage(
                conversation_id=conversation_id,
                thread_id=thread_id,
                turn_id=turn_id,
                message_id=request.message_id,
                role=MessageRole.CUSTOMER,
                content=request.content,
                request_id=request_id,
                trace_id=trace_id,
                created_at=now,
            )
            await self._repository.record_customer_turn(session, turn=turn, message=message)
            if not handled_by_agent:
                run = GraphRunRecord(
                    run_id=run_id,
                    turn_id=turn_id,
                    thread_id=thread_id,
                    status=RunStatus.RUNNING,
                    decision_profile=DecisionProfile.BASELINE,
                    started_at=now,
                )
                await self._repository.record_initial_run(session, run)
            # The idempotency result stores identifiers, not a second copy of raw text.
            return {
                "conversation_id": accepted.conversation_id,
                "thread_id": accepted.thread_id,
                "turn_id": accepted.turn_id,
                "run_id": accepted.run_id,
                "message_id": accepted.message_id,
                "request_id": accepted.request_id,
                "trace_id": accepted.trace_id,
                "conversation_model_profile": accepted.conversation_model_profile.value,
                "decision_mode": accepted.decision_mode.value,
                "previous_assistant_message": (
                    previous_assistant_message.model_dump(mode="json")
                    if previous_assistant_message
                    else None
                ),
            }

        # execute() owns session.begin(); it calls mutation(session) before committing.
        result = await self._idempotency.execute(
            subject_id=principal.subject_id,
            operation=f"ACCEPT_CUSTOMER_MESSAGE:{conversation_id}",
            idempotency_key=idempotency_key,
            request_payload={
                "conversation_id": conversation_id,
                **request.model_dump(mode="json"),
            },
            response_status=202,
            mutation=mutation,
        )
        return (
            AcceptedCustomerTurn(
                **{
                    **result.response_body,
                    "previous_assistant_message": (
                        PreviousAssistantMessage.model_validate(
                            result.response_body["previous_assistant_message"]
                        )
                        if result.response_body.get("previous_assistant_message")
                        else None
                    ),
                    "conversation_model_profile": ConversationModelProfile(
                        result.response_body["conversation_model_profile"]
                    ),
                    "decision_mode": DecisionMode(result.response_body["decision_mode"]),
                },
                raw_query=request.content,
            ),
            result.replayed,
        )

    async def execute(self, accepted: AcceptedCustomerTurn) -> ExecuteGraphTurnResponse:
        """受理事务已经结束；执行图时按需续租，响应不明时保留 Run。"""

        return await self._execute_with_heartbeat(accepted.graph_request())

    async def _execute_with_heartbeat(
        self, request: ExecuteGraphTurnRequest
    ) -> ExecuteGraphTurnResponse:
        """图调用超过十五秒才续租；短请求不会多做一次数据库查询。"""

        stop = asyncio.Event()

        async def heartbeat() -> None:
            """仅在图仍运行时延长当前版本的租约，失去接管权就停止。"""

            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=15)
                except TimeoutError:
                    try:
                        if not await self._repository.renew_run_lease(request):
                            return
                    except Exception:
                        logger.exception("Run heartbeat failed for run_id=%s", request.run_id)
                        return

        task = asyncio.create_task(heartbeat())
        try:
            return await self._graph.execute(request)
        finally:
            stop.set()
            await task

    async def inspect_checkpoint(self, accepted: AcceptedCustomerTurn) -> InspectGraphTurnResponse:
        """响应不明时只读 checkpoint；不会再次执行图节点。"""

        return await self._graph.inspect(accepted.graph_request())

    async def send(
        self,
        principal: AuthPrincipal,
        conversation_id: str,
        request: SendMessageRequest,
        *,
        idempotency_key: str,
        request_id: str,
        trace_id: str,
    ) -> tuple[CustomerTurnResult, bool]:
        """处理客户消息，只放行经检查的回复；客户消息本身不能批准业务动作。"""

        accepted, replayed = await self.accept(
            principal,
            conversation_id,
            request,
            idempotency_key=idempotency_key,
            request_id=request_id,
            trace_id=trace_id,
        )
        current = await self._repository.get_turn_result(conversation_id, accepted.turn_id)
        if current.status in {TurnStatus.COMPLETED, TurnStatus.INTERRUPTED}:
            return current, replayed

        if replayed:
            inspected = await self._inspect_or_none(accepted)
            if inspected is not None and inspected.terminal is not None:
                return await self._release(
                    accepted,
                    inspected.terminal,
                    context_cycle_id=inspected.snapshot.context_cycle_id,
                    decision_trace=inspected.decision_trace,
                    routing_decision=inspected.routing_decision,
                    routing_trace=inspected.routing_trace,
                    model_calls=inspected.model_calls,
                ), replayed

        try:
            executed = await self.execute(accepted)
            return await self._release(
                accepted,
                executed.terminal,
                context_cycle_id=executed.context_cycle_id,
                decision_trace=executed.decision_trace,
                routing_decision=executed.routing_decision,
                routing_trace=executed.routing_trace,
                model_calls=executed.model_calls,
            ), replayed
        except (RuntimeExecutionUncertain, RuntimeExecutionRejected):
            logger.warning("Graph result unresolved for turn_id=%s", accepted.turn_id)
            inspected = await self._inspect_or_none(accepted)
            if inspected is not None and inspected.terminal is not None:
                return await self._release(
                    accepted,
                    inspected.terminal,
                    context_cycle_id=inspected.snapshot.context_cycle_id,
                    decision_trace=inspected.decision_trace,
                    routing_decision=inspected.routing_decision,
                    routing_trace=inspected.routing_trace,
                    model_calls=inspected.model_calls,
                ), replayed
            return (
                await self._repository.get_turn_result(conversation_id, accepted.turn_id),
                replayed,
            )

    async def get_result(
        self, principal: AuthPrincipal, conversation_id: str, turn_id: str
    ) -> CustomerTurnResult:
        """核对访问权限后，从应用消息库读取客户可见的 Turn 状态。"""
        if not await self._authorizer.can_access_conversation(
            principal.subject_id, conversation_id
        ):
            raise AppError(
                code="OBJECT_ACCESS_DENIED", message="无权访问该会话对象", status_code=403
            )
        return await self._repository.get_turn_result(conversation_id, turn_id)

    async def get_token_usage(
        self, principal: AuthPrincipal, conversation_id: str
    ) -> TurnTokenUsage | None:
        """读取当前主体有权访问会话的累计 Token 用量。"""

        if not await self._authorizer.can_access_conversation(
            principal.subject_id, conversation_id
        ):
            raise AppError(
                code="OBJECT_ACCESS_DENIED", message="无权访问该会话对象", status_code=403
            )
        return await self._repository.get_conversation_token_usage(conversation_id)

    async def send_agent_direct_message(
        self,
        principal: AuthPrincipal,
        conversation_id: str,
        payload: AgentDirectMessageRequest,
        *,
        idempotency_key: str,
        request_id: str,
        trace_id: str,
    ) -> tuple[ConversationMessage, bool]:
        """人工坐席在接管期间向客户发送直聊回复，并经输出护栏与幂等事务落库。"""

        from sqlalchemy import select as sa_select

        from services.bff.infrastructure.events import append_event
        from services.bff.infrastructure.models import (
            ChatHistoryMessageModel,
            ConversationModel,
            ConversationThreadMappingModel,
            DispatchAssignmentModel,
            RecommendationRecordModel,
            TurnRecordModel,
        )
        from services.bff.security import Role, authorize_roles

        authorize_roles(principal, {Role.AGENT, Role.ADMIN})
        if not await self._authorizer.can_access_conversation(
            principal.subject_id, conversation_id
        ):
            raise AppError(
                code="OBJECT_ACCESS_DENIED", message="无权访问该会话对象", status_code=403
            )

        content = payload.content.strip()
        output_decision = evaluate_output_content(content, decision_id=f"out_ag_{uuid4().hex[:16]}")
        if output_decision.action is not QualityAction.PASS:
            raise AppError(
                code="AGENT_MESSAGE_GUARDRAIL_BLOCKED",
                message="回复内容触发敏感信息安全护栏（请勿包含密码、验证码或完整身份信息），请修改后再发送。",
                status_code=422,
            )

        async def mutation(session: AsyncSession) -> dict[str, object]:
            now = datetime.now(UTC)
            conv = await session.scalar(
                sa_select(ConversationModel)
                .where(ConversationModel.conversation_id == conversation_id)
                .with_for_update()
            )
            if conv is None:
                raise AppError(code="CONVERSATION_NOT_FOUND", message="会话不存在", status_code=404)
            if conv.status != "ACTIVE":
                raise AppError(
                    code="CONVERSATION_NOT_ACTIVE",
                    message="当前会话已结束或待收尾，不能发送新回复",
                    status_code=409,
                )

            asgn_stmt = sa_select(DispatchAssignmentModel).where(
                DispatchAssignmentModel.conversation_id == conversation_id,
                DispatchAssignmentModel.status == "ACTIVE",
            )
            if Role.ADMIN not in principal.roles:
                asgn_stmt = asgn_stmt.where(
                    DispatchAssignmentModel.agent_subject_id == principal.subject_id
                )
            active_asgn = await session.scalar(asgn_stmt.limit(1))
            if active_asgn is None:
                raise AppError(
                    code="AGENT_TAKEOVER_REQUIRED",
                    message="请先在派单中心接受该会话的人工接管，再向客户发送直聊回复",
                    status_code=409,
                )

            thread_id = await session.scalar(
                sa_select(ConversationThreadMappingModel.thread_id).where(
                    ConversationThreadMappingModel.conversation_id == conversation_id
                )
            )
            if thread_id is None:
                raise ValueError("conversation has no thread mapping")

            latest_turn_id = await session.scalar(
                sa_select(TurnRecordModel.turn_id)
                .where(TurnRecordModel.conversation_id == conversation_id)
                .order_by(TurnRecordModel.started_at.desc())
                .limit(1)
            )
            message_id = f"msg_ag_{uuid4().hex}"
            if latest_turn_id is None:
                latest_turn_id = f"turn_{uuid4().hex}"
                session.add(
                    TurnRecordModel(
                        turn_id=latest_turn_id,
                        conversation_id=conversation_id,
                        thread_id=thread_id,
                        request_id=request_id,
                        trace_id=trace_id,
                        user_message_id=message_id,
                        status=TurnStatus.COMPLETED.value,
                        terminal_response_path=ResponsePath.HUMAN.value,
                        terminal_reason_code="AGENT_DIRECT_INITIATED",
                        started_at=now,
                        completed_at=now,
                    )
                )
                await session.flush()

            session.add(
                ChatHistoryMessageModel(
                    message_id=message_id,
                    conversation_id=conversation_id,
                    thread_id=thread_id,
                    turn_id=latest_turn_id,
                    role=MessageRole.AGENT.value,
                    content=content,
                    request_id=request_id,
                    trace_id=trace_id,
                    created_at=now,
                )
            )
            conv.updated_at = now
            await session.flush()
            # 采纳标记与客户可见消息在同一事务提交，始终保留原稿正文。
            rec_id = payload.copilot_recommendation_id
            if rec_id:
                row = await session.scalar(
                    sa_select(RecommendationRecordModel)
                    .where(
                        RecommendationRecordModel.recommendation_id == rec_id,
                        RecommendationRecordModel.conversation_id == conversation_id,
                        RecommendationRecordModel.status == "RELEASED",
                    )
                    .with_for_update()
                )
                if not rec_id.startswith("rec_cop_") or row is None:
                    raise AppError(
                        code="COPILOT_DRAFT_UNAVAILABLE",
                        message="参考建议已被采用或不属于当前会话，请重新核对后发送",
                        status_code=409,
                    )
                original = RecommendationResult.model_validate(row.payload)
                row.status = "SENT"
                row.payload = original.model_copy(
                    update={
                        "review_status": "SENT",
                        "review_action": "APPROVE"
                        if original.answer.strip() == content
                        else "EDIT",
                        "reviewed_at": now,
                        "final_message_id": message_id,
                        "notices": ("坐席已发送回复，此处保留 AI 原稿供核对。",),
                    }
                ).model_dump(mode="json")
            await append_event(
                session,
                conversation_id=conversation_id,
                turn_id=latest_turn_id,
                event_type=RealtimeEventType.MESSAGE_CREATED,
                payload={
                    "message_id": message_id,
                    "role": MessageRole.AGENT.value,
                    "agent_subject_id": principal.subject_id,
                },
            )
            msg = ConversationMessage(
                message_id=message_id,
                conversation_id=conversation_id,
                turn_id=latest_turn_id,
                role=MessageRole.AGENT,
                content=content,
                created_at=now,
            )
            return msg.model_dump(mode="json")

        result = await self._idempotency.execute(
            subject_id=principal.subject_id,
            operation=f"AGENT_DIRECT_MESSAGE:{conversation_id}",
            idempotency_key=idempotency_key,
            request_payload={
                "conversation_id": conversation_id,
                **payload.model_dump(exclude_none=True),
                "content": content,
            },
            response_status=201,
            mutation=mutation,
        )
        return ConversationMessage.model_validate(result.response_body), result.replayed

    async def _is_read_only_answer(self, terminal: GraphTerminalSnapshot) -> bool:
        """仅保留已完成且能按发布模板复核的只读结果，补槽或审批仍交由坐席处理。"""

        progress = terminal.sop_progress
        results = terminal.business_tool_results
        if (
            progress is None
            or progress.status is not SopExecutionStatus.COMPLETED
            or terminal.business_operation is not None
            or terminal.pending_sop_lookup is not None
            or not results
            or any(
                item.status != "SUCCEEDED" or item.sop_execution_id != progress.sop_execution_id
                for item in results
            )
        ):
            return False
        try:
            release = await load_sop_release(self._sop_redis, terminal.sop_release_version)
            config = SopConfig.model_validate(release["definitions"][progress.sop_id])
            return config.version == progress.sop_version and terminal.content == render_tool_reply(
                config, progress, results, terminal.reason_code
            )
        except (ValueError, RedisError, KeyError, TypeError):
            return False

    async def generate_copilot_draft(
        self,
        principal: AuthPrincipal,
        conversation_id: str,
        payload: AgentCopilotDraftRequest,
        *,
        request_id: str,
        trace_id: str,
    ) -> AgentCopilotDraftResponse:
        """坐席按需生成 AI 参考建议：隔离只读执行，不落聊天表、不推送客户、不推进 SOP。"""

        from sqlalchemy import select as sa_select

        from services.bff.infrastructure.models import (
            ChatHistoryMessageModel,
            DispatchAssignmentModel,
            RecommendationRecordModel,
        )
        from services.bff.security import Role, authorize_roles

        authorize_roles(principal, {Role.AGENT, Role.ADMIN})
        if not await self._authorizer.can_access_conversation(
            principal.subject_id, conversation_id
        ):
            raise AppError(
                code="OBJECT_ACCESS_DENIED", message="无权访问该会话对象", status_code=403
            )

        session_factory = self._repository._session_factory
        async with session_factory() as session:
            assignment = sa_select(DispatchAssignmentModel.assignment_id).where(
                DispatchAssignmentModel.conversation_id == conversation_id,
                DispatchAssignmentModel.status == "ACTIVE",
            )
            if Role.ADMIN not in principal.roles:
                assignment = assignment.where(
                    DispatchAssignmentModel.agent_subject_id == principal.subject_id
                )
            if not await session.scalar(assignment.limit(1)):
                raise AppError(
                    code="AGENT_TAKEOVER_REQUIRED",
                    message="请先接管当前会话，再生成参考建议",
                    status_code=409,
                )
            latest = (
                await session.execute(
                    sa_select(ChatHistoryMessageModel.content, ChatHistoryMessageModel.turn_id)
                    .where(
                        ChatHistoryMessageModel.conversation_id == conversation_id,
                        ChatHistoryMessageModel.role == MessageRole.CUSTOMER.value,
                    )
                    .order_by(
                        ChatHistoryMessageModel.created_at.desc(),
                        ChatHistoryMessageModel.message_id.desc(),
                    )
                    .limit(1)
                )
            ).first()
        # 坐席自拟的问题不能冒充客户原文，只有能定位到客户提问的建议才记入该轮。
        query_text = (payload.query or (latest[0] if latest else "")).strip()
        latest_turn_id = latest[1] if latest and latest[0].strip() == query_text else None
        if not query_text:
            raise AppError(
                code="COPILOT_NO_CUSTOMER_QUERY",
                message="当前会话尚无客户提问，无法生成参考建议",
                status_code=400,
            )

        # 使用一次性隔离 thread_id 执行只读辅助推理，绝不污染真实会话 checkpoint 或推进 SOP 状态机
        ephemeral_request = ExecuteGraphTurnRequest(
            conversation_id=conversation_id,
            thread_id=f"copilot_{uuid4().hex}",
            turn_id=f"turn_cop_{uuid4().hex[:16]}",
            run_id=f"run_cop_{uuid4().hex[:16]}",
            request_id=request_id,
            trace_id=trace_id,
            raw_query=query_text,
            message_id=f"msg_cop_{uuid4().hex[:16]}",
        )
        try:
            # 隔离接口不可用时终止建议生成，避免误走正式客户流程。
            executed = await self._graph.execute_copilot(ephemeral_request)
        except Exception as cause:
            logger.warning("Copilot draft generation failed: %s", cause)
            raise AppError(
                code="COPILOT_UNAVAILABLE",
                message="AI 参考建议暂时不可用，请结合已审核知识直接回复客户",
                status_code=503,
                retryable=True,
            ) from cause

        terminal = executed.terminal
        sources: list[AgentCopilotDraftSource] = []
        note: str | None = None
        draft_text = terminal.content
        path_label = terminal.response_path.value

        if terminal.rag_draft is not None:
            draft_text = terminal.rag_draft.answer
            path_label = "RAG"
            note = "基于已审核知识生成，仅供坐席参考，填入输入框后可编辑再发送。"
            for cite in terminal.rag_draft.citations:
                sources.append(
                    AgentCopilotDraftSource(
                        source_type="RAG_DOCUMENT",
                        source_id=cite.document_id,
                        title=f"{cite.title}（第 {cite.page} 页 · {cite.section_title}）",
                        excerpt=cite.excerpt[:400],
                    )
                )
        elif terminal.response_path is ResponsePath.FAQ and terminal.faq_resolution is not None:
            draft_text = terminal.faq_resolution.answer or terminal.content
            note = "命中已发布 FAQ，填入后可结合客户实际情况补充说明。"
            if terminal.faq_resolution.faq_item_id:
                sources.append(
                    AgentCopilotDraftSource(
                        source_type="FAQ",
                        source_id=terminal.faq_resolution.faq_item_id,
                        title=terminal.faq_resolution.faq_title or "已发布 FAQ",
                        excerpt=draft_text[:300],
                    )
                )
        elif terminal.response_path is ResponsePath.SOP and await self._is_read_only_answer(
            terminal
        ):
            note = "已按发布的只读查询结果生成参考建议，请核对后再发送。"
        elif terminal.response_path in {ResponsePath.SOP, ResponsePath.CLARIFICATION}:
            path_label = "AGENT_GUIDANCE"
            draft_text = (
                "您好，我已接管本次咨询。请补充需要核实或办理的具体信息，"
                "我会根据现有服务记录为您继续处理。"
            )
            note = (
                "客户问题涉及业务办理或需核实具体条件；人工接管期间 AI 不会自动推进流程，"
                "请结合客户资料直接沟通，或释放会话以恢复智能流程。"
            )
        else:
            note = "AI 未命中确切依据或触发安全边界，请人工核对后回复。"

        now = datetime.now(UTC)
        recommendation_id = None
        if latest_turn_id and draft_text.strip():
            quality = evaluate_output_content(draft_text, decision_id=f"copilot_{uuid4().hex}")
            if quality.action is QualityAction.PASS:
                rec_id = f"rec_cop_{uuid4().hex}"
                try:
                    record = self._copilot_recommendation(
                        ephemeral_request.model_copy(update={"turn_id": latest_turn_id}),
                        executed,
                        quality,
                        rec_id,
                        draft_text,
                        path_label,
                    )
                    async with session_factory() as session, session.begin():
                        session.add(
                            RecommendationRecordModel(
                                recommendation_id=rec_id,
                                conversation_id=conversation_id,
                                turn_id=latest_turn_id,
                                status="RELEASED",
                                trace_id=trace_id,
                                payload=record.model_dump(mode="json"),
                                created_at=now,
                            )
                        )
                    recommendation_id = rec_id
                except (SQLAlchemyError, ValueError):
                    logger.warning("副驾驶建议未保存，trace_id=%s", trace_id)
                    note = "本次建议未保存，仍可编辑后手动发送。"

        return AgentCopilotDraftResponse(
            recommendation_id=recommendation_id,
            conversation_id=conversation_id,
            query=query_text,
            response_path=path_label,
            draft_text=draft_text,
            sources=tuple(sources),
            note=note,
            generated_at=now,
        )

    def _copilot_recommendation(
        self,
        request: ExecuteGraphTurnRequest,
        executed: ExecuteGraphTurnResponse,
        quality: QualityDecision,
        recommendation_id: str,
        draft_text: str,
        path_label: str,
    ) -> RecommendationResult:
        """把参考建议挂到客户原提问，保留可核验的依据，不创建正式审核停点。"""

        terminal = executed.terminal
        routing = executed.routing_decision
        trace = executed.routing_trace
        notices = ("仅供坐席参考，未自动发送给客户。",)
        if routing is not None and trace is not None and path_label in {"FAQ", "RAG"}:
            build = self._rag_recommendation if path_label == "RAG" else self._faq_recommendation
            result = build(request, terminal, routing, trace, quality)
            return result.model_copy(
                update={
                    "recommendation_id": recommendation_id,
                    "answer": draft_text,
                    "review_status": "RELEASED",
                    "review_expires_at": None,
                    "notices": notices,
                }
            )

        # 护栏和控制命令可能在路由前结束。缺少依据时只保存人工参考，不冒充知识命中。
        is_query = path_label == "SOP" and terminal.sop_progress is not None
        return RecommendationResult(
            request_id=request.request_id,
            trace_id=request.trace_id,
            recommendation_id=recommendation_id,
            conversation_id=request.conversation_id,
            turn_id=request.turn_id,
            response_path=ResponsePath.SOP if is_query else ResponsePath.HUMAN,
            sop_progress=terminal.sop_progress if is_query else None,
            intent_decision=(
                routing.intent_decision
                if routing is not None
                else IntentDecision(
                    status=IntentDecisionStatus.UNKNOWN, catalog_version="copilot-fallback"
                )
            ),
            decision_summary=(
                DecisionSummary(
                    decision_id=trace.decision_id,
                    active_profile=trace.active_profile,
                    fallback_from=trace.fallback_from,
                    fallback_reason=trace.fallback_reason,
                )
                if trace is not None
                else DecisionSummary(
                    decision_id=f"copilot:{executed.turn_id}",
                    active_profile=DecisionProfile.BASELINE,
                )
            ),
            answer=draft_text,
            quality_decision=quality,
            escalation=Escalation(required=False),
            notices=notices,
        )

    async def recover_one(self) -> bool:
        """接管超时 Run；已有结果就补记，未完成则沿用已保存指令和原操作编号恢复。"""

        claim = await self._repository.claim_expired_run()
        if claim is None:
            return False
        request, lease_version = claim
        try:
            inspected = await self._graph.inspect(request)
        except RuntimeExecutionUncertain:
            logger.warning("Recovery inspection unresolved for run_id=%s", request.run_id)
            return True
        except RuntimeExecutionRejected as error:
            if error.status_code != 409:
                # 401 说明服务间凭据配置错误，不能盲目创建新 Run。
                logger.warning("Recovery inspection rejected for run_id=%s", request.run_id)
                return True
            # 409 的常见情况是：图还没有写入当前 Turn 的 checkpoint，
            # 只保留了同一会话上一轮的终态。此时应进入下面的恢复执行，
            # 而不是把这条 Run 永久留在 RUNNING。
            inspected = None
        if inspected is not None and inspected.terminal is not None:
            await self._release(
                request,
                inspected.terminal,
                context_cycle_id=inspected.snapshot.context_cycle_id,
                expected_lease_version=lease_version,
                decision_trace=inspected.decision_trace,
                routing_decision=inspected.routing_decision,
                routing_trace=inspected.routing_trace,
                model_calls=inspected.model_calls,
            )
            return True

        # 只对无业务副作用的最小图自动续跑；包含业务工具的流程必须依赖
        # 稳定操作号和结果核对，不能在这里盲目重放。
        next_request = await self._repository.start_recovery_run(request)
        if next_request is None:
            return True
        try:
            executed = await self._execute_with_heartbeat(next_request)
            await self._release(
                next_request,
                executed.terminal,
                context_cycle_id=executed.context_cycle_id,
                decision_trace=executed.decision_trace,
                routing_decision=executed.routing_decision,
                routing_trace=executed.routing_trace,
                model_calls=executed.model_calls,
            )
        except (RuntimeExecutionUncertain, RuntimeExecutionRejected):
            logger.warning("Resumed Run result unresolved for run_id=%s", next_request.run_id)
            try:
                latest = await self._graph.inspect(next_request)
            except (RuntimeExecutionUncertain, RuntimeExecutionRejected):
                return True
            if latest.terminal is not None:
                await self._release(
                    next_request,
                    latest.terminal,
                    context_cycle_id=latest.snapshot.context_cycle_id,
                    decision_trace=latest.decision_trace,
                    routing_decision=latest.routing_decision,
                    routing_trace=latest.routing_trace,
                    model_calls=latest.model_calls,
                )
        return True

    async def _inspect_or_none(
        self, accepted: AcceptedCustomerTurn
    ) -> InspectGraphTurnResponse | None:
        """只读取 checkpoint 终态；读取失败不等于图未执行。"""
        try:
            return await self.inspect_checkpoint(accepted)
        except (RuntimeExecutionUncertain, RuntimeExecutionRejected):
            logger.warning("Graph inspection unresolved for turn_id=%s", accepted.turn_id)
            return None

    async def _release(
        self,
        accepted: AcceptedCustomerTurn | ExecuteGraphTurnRequest,
        terminal: GraphTerminalSnapshot,
        *,
        expected_lease_version: int = 0,
        decision_trace: DecisionTrace | None = None,
        routing_decision: RoutingDecision | None = None,
        routing_trace: DecisionTrace | None = None,
        model_calls: tuple[ModelCallRecord, ...] = (),
        context_cycle_id: str,
    ) -> CustomerTurnResult:
        """核对安全提示、FAQ、澄清和 SOP 模板，再保存允许发出的回复。"""

        safe_fallback = (
            terminal.response_path is ResponsePath.SAFE_FALLBACK
            and terminal.reason_code in SAFE_FALLBACK_ALLOWLIST
            and terminal.content in SAFE_FALLBACK_ALLOWLIST[terminal.reason_code]
        )
        safe_policy_answer = False
        if (
            terminal.response_path is ResponsePath.SAFE_FALLBACK
            and terminal.reason_code == "POLICY_ANSWER"
            and terminal.policy_intent_id
            and terminal.policy_answer_version
            and terminal.answer_content_hash
            and routing_decision is not None
            and routing_decision.response_path is ResponsePath.SAFE_FALLBACK
            and routing_decision.request_kind.value == "HIGH_RISK"
            and routing_decision.intent_decision.intent_id == terminal.policy_intent_id
        ):
            try:
                published = await load_policy_answer(self._sop_redis, terminal.policy_intent_id)
                safe_policy_answer = bool(
                    published
                    and published["policy_answer_version"] == terminal.policy_answer_version
                    and published["answer_content_hash"] == terminal.answer_content_hash
                    and published["answer_text"] == terminal.content
                )
            except (ValueError, RedisError, TypeError, KeyError):
                safe_policy_answer = False
        faq = terminal.faq_resolution
        safe_faq = (
            terminal.response_path is ResponsePath.FAQ
            and terminal.reason_code in {"FAQ_EXACT_MATCH", "FAQ_SEMANTIC_MATCH"}
            and faq is not None
            and faq.match_status is FaqMatchStatus.MATCHED
            and faq.answer == terminal.content
            and faq.answer_id is not None
            and faq.answer_source_ref is not None
            and faq.answer_content_hash is not None
        )
        safe_clarification = (
            terminal.response_path is ResponsePath.CLARIFICATION
            and terminal.reason_code
            in {
                "QUERY_AMBIGUOUS",
                "INTENT_AMBIGUOUS",
                "FAQ_AMBIGUOUS",
                "HISTORY_CONTEXT_REQUIRED",
            }
            and terminal.pending_clarification is not None
            and terminal.pending_clarification.question == terminal.content
        )
        safe_human = (
            terminal.response_path is ResponsePath.HUMAN
            and terminal.reason_code == "HUMAN_HANDOFF_REQUESTED"
            and terminal.content == HUMAN_HANDOFF_REPLY
            and routing_decision is not None
            and routing_decision.response_path is ResponsePath.HUMAN
            and "CONTROL:HUMAN" in routing_decision.scope_reason_codes
        )
        rag = terminal.rag_draft
        safe_rag = (
            terminal.response_path is ResponsePath.RAG
            and terminal.reason_code == "RAG_REVIEW_REQUIRED"
            and terminal.content == RAG_REVIEW_PENDING_REPLY
            and terminal.retrieval_result is not None
            and terminal.retrieval_result.assessment.status.value == "SUFFICIENT"
            and rag is not None
            and rag.retrieval_id == terminal.retrieval_result.retrieval_id
        )
        safe_sop = False
        if terminal.response_path is ResponsePath.SOP and terminal.sop_progress is not None:
            try:
                # 用同一固定模板重建文字。未知流程、非法槽位或任意改写都不能放行。
                release = await load_sop_release(self._sop_redis, terminal.sop_release_version)
                payload = release.get("definitions", {}).get(terminal.sop_progress.sop_id)
                if payload:
                    config = SopConfig.model_validate(payload)
                    display_progress = terminal.sop_progress
                    if display_progress.status.value == "WAITING_APPROVAL":
                        display_progress = display_progress.model_copy(
                            update={"status": type(display_progress.status).SUSPENDED}
                        )
                    checked_content = (
                        render_review_result(
                            config,
                            terminal.sop_progress,
                            terminal.business_operation,
                            terminal.business_tool_results,
                        )
                        if terminal.business_operation
                        else (
                            render_sop_lookup_message(
                                config,
                                display_progress,
                                terminal.reason_code,
                                terminal.pending_sop_lookup,
                            )
                            if terminal.reason_code.startswith("SOP_LOOKUP_")
                            else render_tool_reply(
                                config,
                                display_progress,
                                terminal.business_tool_results,
                                terminal.reason_code,
                            )
                            if terminal.business_tool_results
                            else render_sop_message(
                                config,
                                display_progress,
                                terminal.reason_code,
                                include_notice=terminal.sop_notice_included,
                            )
                        )
                    )
                    safe_sop = terminal.content == checked_content
            except (ValueError, RedisError, KeyError, TypeError):
                safe_sop = False
        output_quality = evaluate_output_content(
            terminal.content,
            decision_id=f"output-quality:{accepted.run_id}",
        )
        if (
            (
                not safe_fallback
                and not safe_policy_answer
                and not safe_faq
                and not safe_clarification
                and not safe_human
                and not safe_sop
                and not safe_rag
            )
            or not terminal.content.strip()
            or output_quality.action is not QualityAction.PASS
        ):
            raise AppError(
                code="OUTPUT_NOT_RELEASABLE",
                message="当前回复未通过安全检查",
                status_code=503,
                retryable=True,
            )
        recommendation = None
        if safe_faq:
            if routing_decision is None or routing_trace is None:
                raise AppError(
                    code="OUTPUT_NOT_RELEASABLE",
                    message="FAQ 回复缺少路由依据",
                    status_code=503,
                    retryable=True,
                )
            recommendation = self._faq_recommendation(
                accepted,
                terminal,
                routing_decision,
                routing_trace,
                output_quality,
            )
        if safe_rag:
            if routing_decision is None or routing_trace is None:
                raise AppError(
                    code="OUTPUT_NOT_RELEASABLE",
                    message="RAG 草稿缺少路由依据",
                    status_code=503,
                    retryable=True,
                )
            recommendation = self._rag_recommendation(
                accepted,
                terminal,
                routing_decision,
                routing_trace,
                output_quality,
            )
        try:
            completion = {
                "conversation_id": accepted.conversation_id,
                "turn_id": accepted.turn_id,
                "run_id": accepted.run_id,
                "content": terminal.content,
                "terminal_response_path": terminal.response_path,
                "terminal_reason_code": terminal.reason_code,
                "context_cycle_id": context_cycle_id,
                "expected_lease_version": expected_lease_version,
                "decision_trace": decision_trace,
                "routing_decision": routing_decision,
                "routing_trace": routing_trace,
                "recommendation": recommendation,
            }
            if model_calls:
                completion["model_calls"] = model_calls
            if terminal.business_tool_results:
                completion["business_tool_results"] = terminal.business_tool_results
            if terminal.sop_progress is not None:
                completion["sop_snapshot"] = terminal.model_dump(mode="json")
            if terminal.response_path is ResponsePath.RAG:
                completion["rag_snapshot"] = terminal.model_dump(mode="json")
            return await self._repository.complete_customer_turn(**completion)
        except AppError as error:
            if error.code not in {"RUN_LEASE_REPLACED", "RUN_NOT_ACTIVE"}:
                raise
            # 老工作者被接管后只读新状态，不再尝试写第二条助手消息。
            return await self._repository.get_turn_result(
                accepted.conversation_id, accepted.turn_id
            )

    def _rag_recommendation(
        self,
        accepted: AcceptedCustomerTurn | ExecuteGraphTurnRequest,
        terminal: GraphTerminalSnapshot,
        routing_decision: RoutingDecision,
        routing_trace: DecisionTrace,
        quality_decision: QualityDecision,
    ) -> RecommendationResult:
        """把通过引用校验的 RAG 草稿保存为坐席待审核推荐，不写入客户答案。"""

        draft = terminal.rag_draft
        retrieval = terminal.retrieval_result
        if draft is None or retrieval is None:
            raise ValueError("RAG recommendation requires retrieval and draft")
        return RecommendationResult(
            request_id=accepted.request_id,
            trace_id=accepted.trace_id,
            recommendation_id=f"rec_{uuid5(NAMESPACE_URL, 'rag:' + accepted.turn_id).hex}",
            conversation_id=accepted.conversation_id,
            turn_id=accepted.turn_id,
            response_path=ResponsePath.RAG,
            intent_decision=routing_decision.intent_decision,
            decision_summary=DecisionSummary(
                decision_id=routing_trace.decision_id,
                active_profile=routing_trace.active_profile,
                fallback_from=routing_trace.fallback_from,
                fallback_reason=routing_trace.fallback_reason,
            ),
            answer=draft.answer,
            rag_draft_id=draft.draft_id,
            retrieval_id=draft.retrieval_id,
            faq_resolution_summary=terminal.faq_resolution,
            retrieval_assessment=retrieval.assessment,
            answer_sources=tuple(
                AnswerSource(
                    source_type=AnswerSourceType.RAG,
                    source_id=citation.parent_doc_id,
                    version=next(
                        (
                            getattr(document.metadata, "release_version", None)
                            or getattr(document.metadata, "version", None)
                            or retrieval.index_version
                            for document in retrieval.documents
                            if document.document_id == citation.document_id
                        ),
                        retrieval.index_version,
                    ),
                    title=citation.title,
                    excerpt=citation.excerpt,
                    content_hash=citation.content_hash,
                )
                for citation in draft.citations
            ),
            quality_decision=quality_decision.model_copy(
                update={
                    "reason_codes": (
                        *quality_decision.reason_codes,
                        "EVIDENCE_VALIDATED_MANUAL_REVIEW_REQUIRED",
                    )
                }
            ),
            notices=("该草稿仅供坐席审核，客户尚未看到生成内容。",),
            escalation=Escalation(required=False),
            review_status="DRAFT",
            review_expires_at=datetime.now(UTC) + self._rag_review_ttl,
        )

    @staticmethod
    def _faq_recommendation(
        accepted: AcceptedCustomerTurn | ExecuteGraphTurnRequest,
        terminal: GraphTerminalSnapshot,
        routing_decision: RoutingDecision,
        routing_trace: DecisionTrace,
        quality_decision: QualityDecision,
    ) -> RecommendationResult:
        """把已通过检查的 FAQ 终态转换成坐席可查看、可反馈的推荐。"""

        faq = terminal.faq_resolution
        if faq is None or faq.answer_content_hash is None or faq.faq_item_id is None:
            raise ValueError("FAQ recommendation requires a complete FAQ result")
        return RecommendationResult(
            request_id=accepted.request_id,
            trace_id=accepted.trace_id,
            recommendation_id=f"rec_{uuid5(NAMESPACE_URL, 'faq:' + accepted.turn_id).hex}",
            conversation_id=accepted.conversation_id,
            turn_id=accepted.turn_id,
            response_path=ResponsePath.FAQ,
            intent_decision=routing_decision.intent_decision,
            decision_summary=DecisionSummary(
                decision_id=routing_trace.decision_id,
                active_profile=routing_trace.active_profile,
                fallback_from=routing_trace.fallback_from,
                fallback_reason=routing_trace.fallback_reason,
            ),
            answer=terminal.content,
            faq_resolution_summary=faq,
            answer_sources=(
                AnswerSource(
                    source_type=AnswerSourceType.FAQ,
                    source_id=faq.faq_item_id,
                    version=faq.faq_version,
                    title=faq.faq_title,
                    content_hash=faq.answer_content_hash,
                ),
            ),
            quality_decision=quality_decision.model_copy(
                update={
                    "reason_codes": (
                        *quality_decision.reason_codes,
                        f"PUBLISHED_{terminal.reason_code}",
                    )
                }
            ),
            escalation=Escalation(required=False),
        )
