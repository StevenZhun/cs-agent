/** Types generated from the BFF's own OpenAPI contract, never copied by hand. */
import type { components } from './openapi'

type Schemas = components['schemas']
export type Principal = Schemas['AuthPrincipal']
export type LoginResponse = Schemas['LoginResponse']
export type CustomerRegistration = Schemas['CustomerRegistrationResponse']
export type AccountVerification = Schemas['AccountVerificationResponse']
export type CustomerProfile = Schemas['CustomerProfile']
export type CustomerServiceContext = Schemas['CustomerServiceContext']
export type Conversation = Schemas['CreateConversationResponse']
export type ConversationSummary = Schemas['ConversationSummary']
export type CustomerWorkload = Schemas['CustomerConversationWorkload']

/** 一次读取所有授权客户的非结束会话数与人工待办数。 */
export async function listCustomerWorkloads(): Promise<CustomerWorkload[]> {
  const response = await call<{ data: CustomerWorkload[] }>(
    '/agent/customer-workloads',
  )
  return response.data
}

/** 从客户自己的列表软删除已结束咨询，不物理删除历史或业务审计。 */
export async function deleteConversation(
  conversationId: string,
): Promise<void> {
  await call(`/conversations/${encodeURIComponent(conversationId)}`, {
    method: 'DELETE',
  })
}
export type ConversationMessage = Schemas['ConversationMessage']
export type AgentCopilotDraft = Schemas['AgentCopilotDraftResponse']
export type AgentPresenceStatus = Schemas['AgentPresenceStatus']
export type AgentPresenceProfile = Schemas['AgentPresenceProfile']
export type DispatchPriority = Schemas['DispatchPriority']
export type DispatchAssignment = Schemas['DispatchAssignmentView']
export type ConversationDispatchState =
  Schemas['ConversationDispatchStateResponse']
export type AgentDispatchBoard = Schemas['AgentDispatchBoardResponse']
export type DispatchReclaimResult = Schemas['DispatchReclaimResult']
export type CustomerTurnResult = Schemas['CustomerTurnResult']
export type TurnTokenUsage = Schemas['TurnTokenUsage']
export type ModelSelectionCatalog = Schemas['ModelSelectionCatalog']
export type ModelSelection = Pick<
  Schemas['SendMessageRequest'],
  'conversation_model_profile' | 'decision_mode'
>
export type ConversationEvent = Schemas['RealtimeEventEnvelope']
export type Recommendation = Schemas['RecommendationResult']
export type RagReview = Schemas['RagReviewRequest']
export type RagReviewResult = Schemas['RagReviewResult']
export type ConversationWrapUp = Schemas['ConversationWrapUp']
export type SopAssistance = Schemas['SopAssistanceView']
export type SopReview = Schemas['SopReviewRequest']

/** 发送独立的坐席处理动作；同一操作重试使用原幂等键。 */
export async function processSopReview(
  conversationId: string,
  payload: SopReview,
  key: string,
): Promise<CustomerTurnResult> {
  const response = await call<Schemas['ApiResponse_CustomerTurnResult_']>(
    `/conversations/${encodeURIComponent(conversationId)}/sop/review`,
    {
      method: 'POST',
      headers: { 'Idempotency-Key': key },
      body: JSON.stringify(payload),
    },
  )
  return response.data
}

/** 获取坐席有权访问的流程进度，包含真实暂停原因。 */
export async function getSopAssistance(
  conversationId: string,
): Promise<SopAssistance | null> {
  const result = await call<{ data: SopAssistance | null }>(
    `/conversations/${encodeURIComponent(conversationId)}/sop`,
  )
  return result.data
}

/** 发送人工处理意见，不把文字回复当作审批通过。 */
export async function sendSopAssistanceReply(
  conversationId: string,
  payload: Schemas['SopAssistanceReply'],
  key: string,
): Promise<void> {
  await call(
    `/conversations/${encodeURIComponent(conversationId)}/sop/replies`,
    {
      method: 'POST',
      headers: { 'Idempotency-Key': key },
      body: JSON.stringify(payload),
    },
  )
}
type CustomerListResponse =
  Schemas['ApiResponse_tuple_CustomerProfile__________']
type CustomerContextResponse = Schemas['ApiResponse_CustomerServiceContext_']
type ConversationResponse = Schemas['ApiResponse_CreateConversationResponse_']
type MessageListResponse =
  Schemas['ApiResponse_tuple_ConversationMessage__________']
type CustomerTurnResponse = Schemas['ApiResponse_CustomerTurnResult_']
type TokenUsageResponse =
  Schemas['ApiResponse_Union_TurnTokenUsage__NoneType__']
type ConversationListResponse =
  Schemas['ApiResponse_tuple_ConversationSummary__________']
type RecommendationListResponse =
  Schemas['ApiResponse_tuple_RecommendationResult__________']
type WrapUpResponse = Schemas['ApiResponse_ConversationWrapUp_']

const TOKEN_KEY = 'crs_access_token'
const REFRESH_TOKEN_KEY = 'crs_refresh_token'
const ACCESS_EXPIRES_AT_KEY = 'crs_access_expires_at'
const PRINCIPAL_KEY = 'crs_principal'
let refreshPromise: Promise<boolean> | null = null

export class ApiResponseError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message)
    this.name = 'ApiResponseError'
  }
}

export function isAuthenticationError(cause: unknown): boolean {
  return cause instanceof ApiResponseError && cause.status === 401
}

export function readSession(): {
  token: string
  refreshToken: string | null
  expiresAt: number | null
  principal: Principal
} | null {
  const token = sessionStorage.getItem(TOKEN_KEY)
  const refreshToken = sessionStorage.getItem(REFRESH_TOKEN_KEY)
  const expiresRaw = sessionStorage.getItem(ACCESS_EXPIRES_AT_KEY)
  const encoded = sessionStorage.getItem(PRINCIPAL_KEY)
  if (!token || !encoded) return null
  try {
    return {
      token,
      refreshToken: refreshToken || null,
      expiresAt:
        expiresRaw && Number.isFinite(Number(expiresRaw))
          ? Number(expiresRaw)
          : null,
      principal: JSON.parse(encoded) as Principal,
    }
  } catch {
    return null
  }
}

export function saveSession(session: LoginResponse): void {
  sessionStorage.setItem(TOKEN_KEY, session.access_token)
  sessionStorage.setItem(PRINCIPAL_KEY, JSON.stringify(session.principal))
  if (session.refresh_token) {
    sessionStorage.setItem(REFRESH_TOKEN_KEY, session.refresh_token)
  } else {
    sessionStorage.removeItem(REFRESH_TOKEN_KEY)
  }
  sessionStorage.setItem(
    ACCESS_EXPIRES_AT_KEY,
    String(Date.now() + Math.max(60, session.expires_in) * 1000),
  )
}

export function clearSession(): void {
  sessionStorage.removeItem(TOKEN_KEY)
  sessionStorage.removeItem(REFRESH_TOKEN_KEY)
  sessionStorage.removeItem(ACCESS_EXPIRES_AT_KEY)
  sessionStorage.removeItem(PRINCIPAL_KEY)
}

async function rotateSession(): Promise<boolean> {
  if (refreshPromise) return refreshPromise
  const refreshToken = readSession()?.refreshToken
  if (!refreshToken) return false
  refreshPromise = (async () => {
    try {
      const response = await fetch('/api/v2/auth/refresh', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ refresh_token: refreshToken }),
      })
      if (!response.ok) {
        if (response.status === 401 || response.status === 403) clearSession()
        return false
      }
      const session = (await response.json()) as LoginResponse
      saveSession(session)
      return true
    } catch {
      return false
    } finally {
      refreshPromise = null
    }
  })()
  return refreshPromise
}

async function ensureFreshAccessToken(leewayMs = 120_000): Promise<boolean> {
  const session = readSession()
  if (!session?.refreshToken || !session.expiresAt) return Boolean(session)
  if (session.expiresAt - Date.now() > leewayMs) return true
  return rotateSession()
}

async function call<T>(path: string, options: RequestInit = {}): Promise<T> {
  const isAuthEndpoint =
    path === '/auth/login' ||
    path === '/auth/register' ||
    path === '/auth/verify' ||
    path === '/auth/refresh' ||
    path === '/auth/logout'
  if (!isAuthEndpoint) await ensureFreshAccessToken()
  const doFetch = () => {
    const token = readSession()?.token
    return fetch(`/api/v2${path}`, {
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...(token && !isAuthEndpoint
          ? { Authorization: `Bearer ${token}` }
          : {}),
        ...options.headers,
      },
    })
  }
  let response = await doFetch()
  if (
    response.status === 401 &&
    !isAuthEndpoint &&
    readSession()?.refreshToken
  ) {
    if (await rotateSession()) response = await doFetch()
  }
  const payload: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    if (response.status === 401 && !isAuthEndpoint) clearSession()
    const message =
      payload &&
      typeof payload === 'object' &&
      'message' in payload &&
      typeof payload.message === 'string'
        ? payload.message
        : `请求失败 (${response.status})`
    throw new ApiResponseError(message, response.status)
  }
  return payload as T
}

export function login(
  username: string,
  password: string,
): Promise<LoginResponse> {
  return call('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  })
}

export async function registerCustomer(payload: {
  username: string
  password: string
  display_name: string
  contact_last4: string
}): Promise<CustomerRegistration> {
  const response = await call<{ data: CustomerRegistration }>(
    '/auth/register',
    {
      method: 'POST',
      headers: { 'Idempotency-Key': crypto.randomUUID() },
      body: JSON.stringify(payload),
    },
  )
  return response.data
}

export async function verifyCustomerRegistration(payload: {
  username: string
  verification_id: string
  verification_code: string
}): Promise<AccountVerification> {
  const response = await call<{ data: AccountVerification }>('/auth/verify', {
    method: 'POST',
    headers: { 'Idempotency-Key': crypto.randomUUID() },
    body: JSON.stringify(payload),
  })
  return response.data
}

export async function logout(): Promise<void> {
  const session = readSession()
  try {
    if (session?.refreshToken || session?.token) {
      await fetch('/api/v2/auth/logout', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(session.token
            ? { Authorization: `Bearer ${session.token}` }
            : {}),
        },
        body: JSON.stringify({ refresh_token: session.refreshToken }),
        keepalive: true,
      })
    }
  } finally {
    clearSession()
  }
}

/** 读取坐席在线状态、接待容量、待确认邀请、服务中会话和等待队列。 */
export async function getAgentDispatchBoard(): Promise<AgentDispatchBoard> {
  return (await call<{ data: AgentDispatchBoard }>('/dispatch/agent/board'))
    .data
}

/** 坐席更新自身接待状态。 */
export async function updateAgentPresence(
  subjectId: string,
  status: AgentPresenceStatus,
): Promise<AgentPresenceProfile> {
  return (
    await call<{ data: AgentPresenceProfile }>(
      `/dispatch/agents/${encodeURIComponent(subjectId)}/presence`,
      { method: 'PUT', body: JSON.stringify({ status }) },
    )
  ).data
}

/** 查询授权会话的排队位次、当前分配和流转历史。 */
export async function getConversationDispatchState(
  conversationId: string,
): Promise<ConversationDispatchState> {
  return (
    await call<{ data: ConversationDispatchState }>(
      `/conversations/${encodeURIComponent(conversationId)}/dispatch`,
    )
  ).data
}

/** 将会话加入人工派单队列。 */
export async function enqueueConversationDispatch(
  conversationId: string,
  payload: { priority?: DispatchPriority; reason?: string },
  idempotencyKey: string,
): Promise<ConversationDispatchState> {
  return (
    await call<{ data: ConversationDispatchState }>(
      `/conversations/${encodeURIComponent(conversationId)}/dispatch/enqueue`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey },
        body: JSON.stringify(payload),
      },
    )
  ).data
}

/** 客户取消尚未被坐席接管的人工排队项。 */
export async function cancelConversationDispatch(
  conversationId: string,
  reason: string,
  idempotencyKey: string,
): Promise<ConversationDispatchState> {
  return (
    await call<{ data: ConversationDispatchState }>(
      `/conversations/${encodeURIComponent(conversationId)}/dispatch/cancel`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey },
        body: JSON.stringify({ reason }),
      },
    )
  ).data
}

/** 坐席接受待确认邀请并正式接管会话。 */
export async function acceptDispatchAssignment(
  assignmentId: string,
  idempotencyKey: string,
): Promise<DispatchAssignment> {
  return (
    await call<{ data: DispatchAssignment }>(
      `/dispatch/assignments/${encodeURIComponent(assignmentId)}/accept`,
      { method: 'POST', headers: { 'Idempotency-Key': idempotencyKey } },
    )
  ).data
}

/** 坐席拒绝邀请或释放已经接管的会话。 */
export async function releaseDispatchAssignment(
  assignmentId: string,
  reason: string,
  idempotencyKey: string,
): Promise<ConversationDispatchState> {
  return (
    await call<{ data: ConversationDispatchState }>(
      `/dispatch/assignments/${encodeURIComponent(assignmentId)}/release`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey },
        body: JSON.stringify({ reason }),
      },
    )
  ).data
}

/** 坐席将已经接管的会话转交给另一位可用坐席。 */
export async function transferDispatchAssignment(
  assignmentId: string,
  payload: { target_agent_subject_id: string; reason: string },
  idempotencyKey: string,
): Promise<ConversationDispatchState> {
  return (
    await call<{ data: ConversationDispatchState }>(
      `/dispatch/assignments/${encodeURIComponent(assignmentId)}/transfer`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey },
        body: JSON.stringify(payload),
      },
    )
  ).data
}

/** 回收超时未确认的派单邀请并尝试重派。 */
export async function reclaimExpiredDispatchOffers(): Promise<DispatchReclaimResult> {
  return (
    await call<{ data: DispatchReclaimResult }>('/dispatch/reclaim-expired', {
      method: 'POST',
    })
  ).data
}

/** 人工坐席在接管期间向客户发送直聊消息。 */
export async function sendAgentDirectMessage(
  conversationId: string,
  content: string,
  idempotencyKey: string,
  recommendationId: string | null,
): Promise<ConversationMessage> {
  return (
    await call<{ data: ConversationMessage }>(
      `/conversations/${encodeURIComponent(conversationId)}/agent/messages`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey },
        body: JSON.stringify({
          content,
          copilot_recommendation_id: recommendationId,
        }),
      },
    )
  ).data
}

/** 生成只供坐席参考和编辑的隔离 AI 草稿。 */
export async function generateAgentCopilotDraft(
  conversationId: string,
  query?: string,
): Promise<AgentCopilotDraft> {
  return (
    await call<{ data: AgentCopilotDraft }>(
      `/conversations/${encodeURIComponent(conversationId)}/agent/assist-draft`,
      {
        method: 'POST',
        body: JSON.stringify({ query: query?.trim() || null }),
      },
    )
  ).data
}

export async function listCustomers(): Promise<CustomerProfile[]> {
  return (await call<CustomerListResponse>('/customers')).data
}

export async function getContext(
  customerId: string,
): Promise<CustomerServiceContext> {
  return (
    await call<CustomerContextResponse>(
      `/customers/${encodeURIComponent(customerId)}/context`,
    )
  ).data
}

export async function listConversations(
  customerId: string,
): Promise<ConversationSummary[]> {
  return [
    ...(
      await call<ConversationListResponse>(
        `/customers/${encodeURIComponent(customerId)}/conversations`,
      )
    ).data,
  ]
}

export async function createConversation(
  customerId: string,
  key: string,
): Promise<Conversation> {
  return (
    await call<ConversationResponse>('/conversations', {
      method: 'POST',
      headers: { 'Idempotency-Key': key },
      body: JSON.stringify({ customer_id: customerId, channel: 'WEB' }),
    })
  ).data
}

export async function getConversation(
  conversationId: string,
): Promise<Conversation> {
  return (
    await call<ConversationResponse>(
      `/conversations/${encodeURIComponent(conversationId)}`,
    )
  ).data
}

/** 保存会话标题，并返回可直接替换最近咨询列表项的新数据。 */
export async function renameConversationTitle(
  conversationId: string,
  title: string,
): Promise<ConversationSummary> {
  return (
    await call<Schemas['ApiResponse_ConversationSummary_']>(
      `/conversations/${encodeURIComponent(conversationId)}/title`,
      {
        method: 'PATCH',
        body: JSON.stringify({ title }),
      },
    )
  ).data
}

/** 保存当前登录账户自己的会话置顶状态。 */
export async function setConversationPinned(
  conversationId: string,
  pinned: boolean,
): Promise<ConversationSummary> {
  return (
    await call<Schemas['ApiResponse_ConversationSummary_']>(
      `/conversations/${encodeURIComponent(conversationId)}/pin`,
      {
        method: 'PATCH',
        body: JSON.stringify({ pinned }),
      },
    )
  ).data
}

/** 客户结束咨询后，后端决定直接结束还是进入坐席收尾。 */
export async function finishConversation(
  conversationId: string,
): Promise<Conversation> {
  return (
    await call<ConversationResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/finish`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': crypto.randomUUID() },
      },
    )
  ).data
}

export async function listMessages(
  conversationId: string,
): Promise<ConversationMessage[]> {
  const response = await call<MessageListResponse>(
    `/conversations/${encodeURIComponent(conversationId)}/messages?limit=50`,
  )
  return [...response.data]
}

export async function sendCustomerMessage(
  conversationId: string,
  payload: {
    message_id: string
    content: string
    sent_at: string
    conversation_model_profile: ModelSelection['conversation_model_profile']
    decision_mode: ModelSelection['decision_mode']
  },
  idempotencyKey: string,
): Promise<CustomerTurnResult> {
  return (
    await call<CustomerTurnResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/messages`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': idempotencyKey },
        body: JSON.stringify({
          message_id: payload.message_id,
          content: payload.content,
          sent_at: payload.sent_at,
          conversation_model_profile: payload.conversation_model_profile,
          decision_mode: payload.decision_mode,
        }),
      },
    )
  ).data
}

/** 读取后端允许客户选择的对话模型和决策模式。 */
export async function getModelOptions(): Promise<ModelSelectionCatalog> {
  return (
    await call<Schemas['ApiResponse_ModelSelectionCatalog_']>('/model-options')
  ).data
}

export async function getCustomerTurn(
  conversationId: string,
  turnId: string,
): Promise<CustomerTurnResult> {
  return (
    await call<CustomerTurnResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/turns/${encodeURIComponent(turnId)}`,
    )
  ).data
}

/** 读取已打开会话在当前上下文周期内截至最近一轮的累计 Token 用量。 */
export async function getConversationTokenUsage(
  conversationId: string,
): Promise<TurnTokenUsage | null> {
  return (
    await call<TokenUsageResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/token-usage`,
    )
  ).data
}

export async function listRecommendations(
  conversationId: string,
): Promise<Recommendation[]> {
  return [
    ...(
      await call<RecommendationListResponse>(
        `/conversations/${encodeURIComponent(conversationId)}/recommendations`,
      )
    ).data,
  ]
}

/** 明确处理一份待审核 RAG 草稿；采用、编辑和拒绝共用同一审计入口。 */
export async function reviewRagDraft(
  conversationId: string,
  payload: RagReview,
  key: string,
): Promise<RagReviewResult> {
  return (
    await call<Schemas['ApiResponse_RagReviewResult_']>(
      `/conversations/${encodeURIComponent(conversationId)}/rag/review`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': key },
        body: JSON.stringify(payload),
      },
    )
  ).data
}

export async function recordRecommendationInteraction(
  conversationId: string,
  recommendationId: string,
  action: Schemas['InteractionAction'],
): Promise<void> {
  await call(
    `/conversations/${encodeURIComponent(conversationId)}/recommendations/${encodeURIComponent(recommendationId)}/interactions`,
    {
      method: 'POST',
      headers: { 'Idempotency-Key': crypto.randomUUID() },
      body: JSON.stringify({ action }),
    },
  )
}

export async function submitRecommendationFeedback(
  conversationId: string,
  recommendationId: string,
  helpful: boolean,
): Promise<void> {
  await call(
    `/conversations/${encodeURIComponent(conversationId)}/recommendations/${encodeURIComponent(recommendationId)}/feedback`,
    {
      method: 'POST',
      headers: { 'Idempotency-Key': crypto.randomUUID() },
      body: JSON.stringify({
        adoption_status: helpful ? 'ADOPTED' : 'NOT_ADOPTED',
        helpfulness: helpful ? 'HELPFUL' : 'NOT_HELPFUL',
        reason_codes: [],
      }),
    },
  )
}

export async function createWrapUp(
  conversationId: string,
): Promise<ConversationWrapUp> {
  return (
    await call<WrapUpResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/wrap-up`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': crypto.randomUUID() },
      },
    )
  ).data
}

/** 读取会话已经生成的小结；不存在时由调用方按 404 处理为空。 */
export async function getWrapUp(
  conversationId: string,
): Promise<ConversationWrapUp> {
  return (
    await call<WrapUpResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/wrap-up`,
    )
  ).data
}

/** 保存坐席对规则小结的完整修改，expected_version 防止覆盖并发编辑。 */
export async function editWrapUp(
  conversationId: string,
  payload: Schemas['EditWrapUpRequest'],
): Promise<ConversationWrapUp> {
  return (
    await call<WrapUpResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/wrap-up`,
      {
        method: 'PATCH',
        headers: { 'Idempotency-Key': crypto.randomUUID() },
        body: JSON.stringify(payload),
      },
    )
  ).data
}

export async function confirmWrapUp(
  conversationId: string,
  version: string,
): Promise<ConversationWrapUp> {
  return (
    await call<WrapUpResponse>(
      `/conversations/${encodeURIComponent(conversationId)}/wrap-up/confirm`,
      {
        method: 'POST',
        headers: { 'Idempotency-Key': crypto.randomUUID() },
        body: JSON.stringify({ expected_version: Number(version) }),
      },
    )
  ).data
}

export async function streamConversationEvents(
  conversationId: string,
  afterSequence: number,
  signal: AbortSignal,
  onOpen: () => void,
  onEvent: (event: ConversationEvent) => Promise<void>,
): Promise<void> {
  await streamEventSource(
    `/conversations/${encodeURIComponent(conversationId)}/events?after_sequence=${afterSequence}`,
    signal,
    onOpen,
    onEvent,
  )
}

/** 监听当前坐席可查看的全部客户事件；事件只用于提醒，不会替坐席切换会话。 */
export async function streamAgentEvents(
  afterSequence: number,
  signal: AbortSignal,
  onOpen: () => void,
  onEvent: (event: ConversationEvent) => Promise<void>,
): Promise<void> {
  await streamEventSource(
    `/agent/events?after_sequence=${afterSequence}`,
    signal,
    onOpen,
    onEvent,
  )
}

/** 读取一个 SSE 事件流并把完整事件交给页面；消息正文仍从历史接口读取。 */
async function streamEventSource(
  path: string,
  signal: AbortSignal,
  onOpen: () => void,
  onEvent: (event: ConversationEvent) => Promise<void>,
): Promise<void> {
  await ensureFreshAccessToken()
  const openStream = (): Promise<Response> => {
    const token = readSession()?.token
    if (!token) {
      return Promise.reject(
        new ApiResponseError('登录状态已过期，请重新登录', 401),
      )
    }
    return fetch(`/api/v2${path}`, {
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: 'text/event-stream',
      },
      signal,
    })
  }
  let response = await openStream()
  if (response.status === 401 && readSession()?.refreshToken) {
    if (await rotateSession()) response = await openStream()
  }
  if (!response.ok || !response.body) {
    if (response.status === 401) clearSession()
    throw new ApiResponseError(
      response.status === 401
        ? '登录状态已过期，请重新登录'
        : `实时连接失败 (${response.status})`,
      response.status,
    )
  }
  onOpen()
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffered = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) return
      buffered += decoder
        .decode(value, { stream: true })
        .replaceAll('\r\n', '\n')
      let boundary = buffered.indexOf('\n\n')
      while (boundary !== -1) {
        const frame = buffered.slice(0, boundary)
        buffered = buffered.slice(boundary + 2)
        const data = frame
          .split('\n')
          .filter((line) => line.startsWith('data: '))
          .map((line) => line.slice(6))
          .join('\n')
        if (data) await onEvent(JSON.parse(data) as ConversationEvent)
        boundary = buffered.indexOf('\n\n')
      }
    }
  } finally {
    reader.releaseLock()
  }
}
