# -*- coding: utf-8 -*-
# Notes: ==== Runtime ====

"""由 tools/eidos_schema.py 从 Eidos v1 JSON Schema 生成，请勿手改。"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    RootModel,
)


class Record(BaseModel):
    model_config = ConfigDict(populate_by_name=True, validate_default=True)


class GranularAskForApprovalGranular(Record):
    mcp_elicitations: bool
    request_permissions: bool = False
    rules: bool
    sandbox_approval: bool
    skill_approval: bool = False


class GranularAskForApproval(Record):
    granular: GranularAskForApprovalGranular


class AskForApproval(RootModel):
    root: Literal['untrusted', 'on-request', 'never'] | GranularAskForApproval


class ApprovalsReviewer(Enum):
    user = 'user'
    auto_review = 'auto_review'
    guardian_subagent = 'guardian_subagent'


class AbsolutePathBuf(RootModel):
    root: str


class LegacyAppPathString(RootModel):
    root: str


class ReasoningEffort(RootModel):
    root: str


class DangerFullAccessSandboxPolicy(Record):
    type: Literal['dangerFullAccess']


class ReadOnlySandboxPolicy(Record):
    network_access: bool = Field(False, alias='networkAccess')
    type: Literal['readOnly']


class NetworkAccess(Enum):
    restricted = 'restricted'
    enabled = 'enabled'


class ExternalSandboxSandboxPolicy(Record):
    network_access: NetworkAccess = Field('restricted', alias='networkAccess')
    type: Literal['externalSandbox']


class WorkspaceWriteSandboxPolicy(Record):
    exclude_slash_tmp: bool = Field(False, alias='excludeSlashTmp')
    exclude_tmpdir_env_var: bool = Field(False, alias='excludeTmpdirEnvVar')
    network_access: bool = Field(False, alias='networkAccess')
    type: Literal['workspaceWrite']
    writable_roots: list[AbsolutePathBuf] = Field([], alias='writableRoots')


class SandboxPolicy(RootModel):
    root: DangerFullAccessSandboxPolicy | ReadOnlySandboxPolicy | ExternalSandboxSandboxPolicy | WorkspaceWriteSandboxPolicy


class GitInfo(Record):
    branch: str | None = None
    origin_url: str | None = Field(None, alias='originUrl')
    sha: str | None = None


class ThreadHistoryMode(Enum):
    legacy = 'legacy'
    paginated = 'paginated'


class ThreadSectionAppearance(Record):
    color: str | None = None
    icon: str | None = None


class ThreadSection(Record):
    appearance: ThreadSectionAppearance | None = None
    id: str
    name: str


class CustomSessionSource(Record):
    custom: str


class AgentPath(RootModel):
    root: str


class ThreadId(RootModel):
    root: str


class ThreadSpawnSubAgentSourceThread_spawn(Record):
    agent_nickname: str | None = None
    agent_path: AgentPath | None = None
    agent_role: str | None = None
    depth: int
    parent_thread_id: ThreadId


class ThreadSpawnSubAgentSource(Record):
    thread_spawn: ThreadSpawnSubAgentSourceThread_spawn


class OtherSubAgentSource(Record):
    other: str


class SubAgentSource(RootModel):
    root: Literal['review', 'compact', 'memory_consolidation'] | ThreadSpawnSubAgentSource | OtherSubAgentSource


class SubAgentSessionSource(Record):
    sub_agent: SubAgentSource = Field(alias='subAgent')


class SessionSource(RootModel):
    root: Literal['cli', 'vscode', 'exec', 'eidos', 'unknown'] | CustomSessionSource | SubAgentSessionSource


class NotLoadedThreadStatus(Record):
    type: Literal['notLoaded']


class IdleThreadStatus(Record):
    type: Literal['idle']


class SystemErrorThreadStatus(Record):
    type: Literal['systemError']


class ThreadActiveFlag(Enum):
    waiting_on_approval = 'waitingOnApproval'
    waiting_on_user_input = 'waitingOnUserInput'


class ActiveThreadStatus(Record):
    active_flags: list[ThreadActiveFlag] = Field(alias='activeFlags')
    type: Literal['active']


class ThreadStatus(RootModel):
    root: NotLoadedThreadStatus | IdleThreadStatus | SystemErrorThreadStatus | ActiveThreadStatus


class ThreadSource(RootModel):
    root: str


class HttpConnectionFailedErrorInfoHttpConnectionFailed(Record):
    http_status_code: int | None = Field(None, alias='httpStatusCode')


class HttpConnectionFailedErrorInfo(Record):
    http_connection_failed: HttpConnectionFailedErrorInfoHttpConnectionFailed = Field(alias='httpConnectionFailed')


class ResponseStreamConnectionFailedErrorInfoResponseStreamConnectionFailed(Record):
    http_status_code: int | None = Field(None, alias='httpStatusCode')


class ResponseStreamConnectionFailedErrorInfo(Record):
    response_stream_connection_failed: ResponseStreamConnectionFailedErrorInfoResponseStreamConnectionFailed = Field(alias='responseStreamConnectionFailed')


class ResponseStreamDisconnectedErrorInfoResponseStreamDisconnected(Record):
    http_status_code: int | None = Field(None, alias='httpStatusCode')


class ResponseStreamDisconnectedErrorInfo(Record):
    response_stream_disconnected: ResponseStreamDisconnectedErrorInfoResponseStreamDisconnected = Field(alias='responseStreamDisconnected')


class ResponseTooManyFailedAttemptsErrorInfoResponseTooManyFailedAttempts(Record):
    http_status_code: int | None = Field(None, alias='httpStatusCode')


class ResponseTooManyFailedAttemptsErrorInfo(Record):
    response_too_many_failed_attempts: ResponseTooManyFailedAttemptsErrorInfoResponseTooManyFailedAttempts = Field(alias='responseTooManyFailedAttempts')


class NonSteerableTurnKind(Enum):
    review = 'review'
    compact = 'compact'


class ActiveTurnNotSteerableErrorInfoActiveTurnNotSteerable(Record):
    turn_kind: NonSteerableTurnKind = Field(alias='turnKind')


class ActiveTurnNotSteerableErrorInfo(Record):
    active_turn_not_steerable: ActiveTurnNotSteerableErrorInfoActiveTurnNotSteerable = Field(alias='activeTurnNotSteerable')


class ErrorInfo(RootModel):
    root: Literal['contextWindowExceeded', 'sessionBudgetExceeded', 'usageLimitExceeded', 'apiKeySpendLimitExceeded', 'projectSpendLimitExceeded', 'organizationSpendLimitExceeded', 'gatewaySpendLimitExceeded', 'rateLimitExceeded', 'flexUnavailable', 'serverOverloaded', 'modelNotFound', 'policyCapacityUnavailable', 'cyberPolicy', 'bioPolicy', 'misalignmentPolicyViolation', 'tooManyDenials', 'internalServerError', 'unauthorized', 'badRequest', 'threadRollbackFailed', 'sandboxError', 'other'] | Literal['inferenceHookDenied'] | HttpConnectionFailedErrorInfo | ResponseStreamConnectionFailedErrorInfo | ResponseStreamDisconnectedErrorInfo | ResponseTooManyFailedAttemptsErrorInfo | ActiveTurnNotSteerableErrorInfo | str | dict[str, JsonValue]


class MisalignmentSteer(Record):
    message: str


class MisalignmentErrorDetails(Record):
    detailed_explanation: str | None = Field(None, alias='detailedExplanation')
    error_type: str | None = Field(None, alias='errorType')
    review_target: str | None = Field(None, alias='reviewTarget')
    steer: MisalignmentSteer | None = None


class TurnError(Record):
    additional_details: str | None = Field(None, alias='additionalDetails')
    error_info: ErrorInfo | None = Field(None, alias='errorInfo')
    message: str
    misalignment: MisalignmentErrorDetails | None = None


class ByteRange(Record):
    end: int
    start: int


class TextElement(Record):
    byte_range: ByteRange = Field(alias='byteRange')
    placeholder: str | None = None


class TextUserInput(Record):
    text: str
    text_elements: list[TextElement] = []
    type: Literal['text']


class ImageDetail(Enum):
    auto = 'auto'
    low = 'low'
    high = 'high'
    original = 'original'


class ImageUserInputUrlUserInput(Record):
    detail: ImageDetail | None = None
    type: Literal['image']
    url: str


class ImageUserInputFileIdUserInput(Record):
    detail: ImageDetail | None = None
    type: Literal['image']
    file_id: str = Field(alias='fileId')


class LocalImageUserInput(Record):
    detail: ImageDetail | None = None
    path: str
    type: Literal['localImage']


class AudioUserInputUrlUserInput(Record):
    type: Literal['audio']
    url: str


class AudioUserInputFileIdUserInput(Record):
    type: Literal['audio']
    file_id: str = Field(alias='fileId')


class LocalAudioUserInput(Record):
    path: str
    type: Literal['localAudio']


class SkillUserInput(Record):
    name: str
    path: str
    type: Literal['skill']


class MentionUserInput(Record):
    name: str
    path: str
    type: Literal['mention']


class UserInput(RootModel):
    root: TextUserInput | ImageUserInputUrlUserInput | ImageUserInputFileIdUserInput | LocalImageUserInput | AudioUserInputUrlUserInput | AudioUserInputFileIdUserInput | LocalAudioUserInput | SkillUserInput | MentionUserInput


class UserMessageThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    client_id: str | None = Field(None, alias='clientId')
    content: list[UserInput]
    id: str
    type: Literal['userMessage']


class HookPromptFragment(Record):
    hook_run_id: str = Field(alias='hookRunId')
    text: str


class HookPromptThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    fragments: list[HookPromptFragment]
    id: str
    type: Literal['hookPrompt']


class AgentMessageDelivery(Enum):
    async_ = 'async'


class MessageFileEnvironment(Record):
    cwd: LegacyAppPathString | None = None
    environment_id: str = Field(alias='environmentId')
    workspace_roots: list[LegacyAppPathString] = Field(alias='workspaceRoots')


class MemoryCitationEntry(Record):
    line_end: int = Field(alias='lineEnd')
    line_start: int = Field(alias='lineStart')
    note: str
    path: str


class MemoryCitation(Record):
    entries: list[MemoryCitationEntry]
    thread_ids: list[str] = Field(alias='threadIds')


class HelplineSubject(Enum):
    answer = 'answer'
    prompt = 'prompt'


class AnswerAnnotation0(Record):
    kind: Literal['wellbeingHelpline']
    subject: HelplineSubject


class AnswerAnnotation(RootModel):
    root: AnswerAnnotation0


class TrustedContacts(Enum):
    check = 'check'
    skip = 'skip'


class AgentMessageDisplay0(Record):
    annotation: AnswerAnnotation | None = None
    mode: Literal['show']
    trusted_contacts: TrustedContacts = Field(alias='trustedContacts')
    version: Literal[1]


class WellbeingPromptHelplineAnswerReplacement(Record):
    kind: Literal['wellbeingPromptHelpline']


class AnswerReplacement(RootModel):
    root: WellbeingPromptHelplineAnswerReplacement


class AgentMessageDisplay1(Record):
    mode: Literal['hide']
    replacement: AnswerReplacement
    version: Literal[1]


class BlockReason0(Record):
    kind: Literal['protection']
    protection_type: str = Field(alias='protectionType')


class KindBlockReason(Record):
    kind: Literal['cyber']
    trusted_access: bool | None = Field(None, alias='trustedAccess')


class BlockReason(RootModel):
    root: BlockReason0 | KindBlockReason


class AgentMessageDisplay2(Record):
    mode: Literal['block']
    reason: BlockReason
    version: Literal[1]


class AgentMessageDisplay(RootModel):
    root: AgentMessageDisplay0 | AgentMessageDisplay1 | AgentMessageDisplay2


class PromptWellbeingResult(Record):
    input_item_id: str = Field(alias='inputItemId')
    labels: list[str]
    scores: dict[str, float]


class AgentMessageModeration(Record):
    display: AgentMessageDisplay | None = None
    moderated: bool
    prompt_wellbeing_results: list[PromptWellbeingResult] | None = Field(None, alias='promptWellbeingResults')


class MessagePhase(Enum):
    commentary = 'commentary'
    partial_answer = 'partial_answer'
    final_answer = 'final_answer'


class AsyncUserInputQuestion(Record):
    options: list[str] | None = None
    title: str


class AgentMessageThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    delivery: AgentMessageDelivery | None = None
    file_environment: MessageFileEnvironment | None = Field(None, alias='fileEnvironment')
    id: str
    memory_citation: MemoryCitation | None = Field(None, alias='memoryCitation')
    moderation: AgentMessageModeration | None = None
    phase: MessagePhase | None = None
    questions: list[AsyncUserInputQuestion] | None = None
    text: str
    type: Literal['agentMessage']


class FunctionCallOutputKind(Enum):
    tool_result = 'toolResult'
    delegation = 'delegation'
    automation = 'automation'


class InputTextFunctionCallOutputContentItem(Record):
    text: str
    type: Literal['input_text']


class InputImageFunctionCallOutputContentItemImageUrlFunctionCallOutputContentItem(Record):
    detail: ImageDetail | None = None
    type: Literal['input_image']
    image_url: str


class InputImageFunctionCallOutputContentItemFileIdFunctionCallOutputContentItem(Record):
    detail: ImageDetail | None = None
    type: Literal['input_image']
    file_id: str


class InputAudioFunctionCallOutputContentItemAudioUrlFunctionCallOutputContentItem(Record):
    type: Literal['input_audio']
    audio_url: str


class InputAudioFunctionCallOutputContentItemFileIdFunctionCallOutputContentItem(Record):
    type: Literal['input_audio']
    file_id: str


class EncryptedContentFunctionCallOutputContentItem(Record):
    encrypted_content: str
    type: Literal['encrypted_content']


class FunctionCallOutputContentItem(RootModel):
    root: InputTextFunctionCallOutputContentItem | InputImageFunctionCallOutputContentItemImageUrlFunctionCallOutputContentItem | InputImageFunctionCallOutputContentItemFileIdFunctionCallOutputContentItem | InputAudioFunctionCallOutputContentItemAudioUrlFunctionCallOutputContentItem | InputAudioFunctionCallOutputContentItemFileIdFunctionCallOutputContentItem | EncryptedContentFunctionCallOutputContentItem


class FunctionCallOutputBody(RootModel):
    root: str | list[FunctionCallOutputContentItem]


class FunctionCallOutputThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    id: str
    is_steer: bool | None = Field(None, alias='isSteer')
    kind: FunctionCallOutputKind | None = None
    name: str
    namespace: str | None = None
    output: FunctionCallOutputBody
    type: Literal['functionCallOutput']


class PlanThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    id: str
    text: str
    type: Literal['plan']


class ReasoningThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    content: list[str] = []
    id: str
    summary: list[str] = []
    type: Literal['reasoning']


class ReadCommandAction(Record):
    command: str
    name: str
    path: LegacyAppPathString
    type: Literal['read']


class ListFilesCommandAction(Record):
    command: str
    path: str | None = None
    type: Literal['listFiles']


class SearchCommandAction(Record):
    command: str
    path: str | None = None
    query: str | None = None
    type: Literal['search']


class UnknownCommandAction(Record):
    command: str
    type: Literal['unknown']


class CommandAction(RootModel):
    root: ReadCommandAction | ListFilesCommandAction | SearchCommandAction | UnknownCommandAction


class CommandExecutionSource(Enum):
    agent = 'agent'
    user_shell = 'userShell'
    unified_exec_startup = 'unifiedExecStartup'
    unified_exec_interaction = 'unifiedExecInteraction'


class CommandExecutionStatus(Enum):
    in_progress = 'inProgress'
    completed = 'completed'
    failed = 'failed'
    declined = 'declined'


class CommandExecutionThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    aggregated_output: str | None = Field(None, alias='aggregatedOutput')
    command: str
    command_actions: list[CommandAction] = Field(alias='commandActions')
    cwd: LegacyAppPathString
    duration_ms: int | None = Field(None, alias='durationMs')
    exit_code: int | None = Field(None, alias='exitCode')
    id: str
    plugin_id: str | None = Field(None, alias='pluginId')
    process_id: str | None = Field(None, alias='processId')
    script_path: str | None = Field(None, alias='scriptPath')
    source: CommandExecutionSource = 'agent'
    status: CommandExecutionStatus
    type: Literal['commandExecution']


class AddPatchChangeKind(Record):
    type: Literal['add']


class DeletePatchChangeKind(Record):
    type: Literal['delete']


class UpdatePatchChangeKind(Record):
    move_path: str | None = None
    type: Literal['update']


class PatchChangeKind(RootModel):
    root: AddPatchChangeKind | DeletePatchChangeKind | UpdatePatchChangeKind


class FileUpdateChange(Record):
    diff: str
    kind: PatchChangeKind
    path: str


class PatchApplyStatus(Enum):
    in_progress = 'inProgress'
    completed = 'completed'
    failed = 'failed'
    declined = 'declined'


class FileChangeThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    changes: list[FileUpdateChange]
    id: str
    status: PatchApplyStatus
    type: Literal['fileChange']


class McpToolCallAppContext(Record):
    action_name: str | None = Field(None, alias='actionName')
    app_name: str | None = Field(None, alias='appName')
    connector_id: str = Field(alias='connectorId')
    link_id: str | None = Field(None, alias='linkId')
    resource_uri: str | None = Field(None, alias='resourceUri')


class McpToolCallError(Record):
    message: str


class McpAppDisplayMode(Enum):
    inline = 'inline'
    fullscreen = 'fullscreen'


class McpAppUi(Record):
    preferred_model_display_mode: McpAppDisplayMode = Field(alias='preferredModelDisplayMode')
    resource_uri: str = Field(alias='resourceUri')


class McpToolCallResult(Record):
    _meta: JsonValue | None = None
    content: list[JsonValue]
    structured_content: JsonValue | None = Field(None, alias='structuredContent')


class McpToolCallStatus(Enum):
    in_progress = 'inProgress'
    completed = 'completed'
    failed = 'failed'


class McpToolCallThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    app_context: McpToolCallAppContext | None = Field(None, alias='appContext')
    arguments: JsonValue
    duration_ms: int | None = Field(None, alias='durationMs')
    environment_id: str | None = Field(None, alias='environmentId')
    error: McpToolCallError | None = None
    id: str
    mcp_app_resource_uri: str | None = Field(None, alias='mcpAppResourceUri')
    mcp_app_ui: McpAppUi | None = Field(None, alias='mcpAppUi')
    plugin_id: str | None = Field(None, alias='pluginId')
    read_only_hint: bool | None = Field(None, alias='readOnlyHint')
    result: McpToolCallResult | None = None
    server: str
    status: McpToolCallStatus
    tool: str
    type: Literal['mcpToolCall']


class InputTextDynamicToolCallOutputContentItem(Record):
    text: str
    type: Literal['inputText']


class InputImageDynamicToolCallOutputContentItem(Record):
    image_url: str = Field(alias='imageUrl')
    type: Literal['inputImage']


class InputAudioDynamicToolCallOutputContentItem(Record):
    audio_url: str = Field(alias='audioUrl')
    type: Literal['inputAudio']


class DynamicToolCallOutputContentItem(RootModel):
    root: InputTextDynamicToolCallOutputContentItem | InputImageDynamicToolCallOutputContentItem | InputAudioDynamicToolCallOutputContentItem


class DynamicToolCallStatus(Enum):
    in_progress = 'inProgress'
    completed = 'completed'
    failed = 'failed'


class DynamicToolCallThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    arguments: JsonValue
    content_items: list[DynamicToolCallOutputContentItem] | None = Field(None, alias='contentItems')
    duration_ms: int | None = Field(None, alias='durationMs')
    id: str
    namespace: str | None = None
    status: DynamicToolCallStatus
    success: bool | None = None
    tool: str
    type: Literal['dynamicToolCall']


class CollabAgentStatus(Enum):
    pending_init = 'pendingInit'
    running = 'running'
    interrupted = 'interrupted'
    completed = 'completed'
    errored = 'errored'
    shutdown = 'shutdown'
    not_found = 'notFound'


class CollabAgentState(Record):
    message: str | None = None
    status: CollabAgentStatus


class CollabAgentToolCallStatus(Enum):
    in_progress = 'inProgress'
    completed = 'completed'
    failed = 'failed'
    interrupted = 'interrupted'


class CollabAgentTool(Enum):
    spawn_agent = 'spawnAgent'
    send_input = 'sendInput'
    resume_agent = 'resumeAgent'
    wait = 'wait'
    close_agent = 'closeAgent'
    send_message = 'sendMessage'
    followup_task = 'followupTask'
    interrupt_agent = 'interruptAgent'
    list_agents = 'listAgents'


class CollabAgentToolCallThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    agents_states: dict[str, CollabAgentState] = Field(alias='agentsStates')
    id: str
    model: str | None = None
    prompt: str | None = None
    reasoning_effort: ReasoningEffort | None = Field(None, alias='reasoningEffort')
    receiver_thread_ids: list[str] = Field(alias='receiverThreadIds')
    sender_thread_id: str = Field(alias='senderThreadId')
    status: CollabAgentToolCallStatus
    tool: CollabAgentTool
    type: Literal['collabAgentToolCall']


class SubAgentActivityKind(Enum):
    started = 'started'
    interacted = 'interacted'
    interrupted = 'interrupted'
    completed = 'completed'


class SubAgentActivityThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    agent_path: str = Field(alias='agentPath')
    agent_thread_id: str = Field(alias='agentThreadId')
    agent_turn_id: str | None = Field(None, alias='agentTurnId')
    id: str
    kind: SubAgentActivityKind
    model: str | None = None
    reasoning_effort: ReasoningEffort | None = Field(None, alias='reasoningEffort')
    type: Literal['subAgentActivity']


class SearchWebSearchAction(Record):
    queries: list[str] | None = None
    query: str | None = None
    type: Literal['search']


class OpenPageWebSearchAction(Record):
    type: Literal['openPage']
    url: str | None = None


class FindInPageWebSearchAction(Record):
    pattern: str | None = None
    type: Literal['findInPage']
    url: str | None = None


class OtherWebSearchAction(Record):
    type: Literal['other']


class WebSearchAction(RootModel):
    root: SearchWebSearchAction | OpenPageWebSearchAction | FindInPageWebSearchAction | OtherWebSearchAction


class WebSearchThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    action: WebSearchAction | None = None
    id: str
    query: str
    results: list[JsonValue] | None = None
    type: Literal['webSearch']


class ImageViewThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    id: str
    path: LegacyAppPathString
    type: Literal['imageView']


class SleepThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    duration_ms: int = Field(alias='durationMs')
    id: str
    type: Literal['sleep']


class UsageLimitExceededImageGenerationFailure(Record):
    limit_id: str = Field(alias='limitId')
    resets_at: int | None = Field(None, alias='resetsAt')
    type: Literal['usageLimitExceeded']


class ImageGenerationFailure(RootModel):
    root: UsageLimitExceededImageGenerationFailure


class ImageGenerationInputImage(Record):
    path: LegacyAppPathString
    sha256: str


class ImageGenerationThreadItemFileIdThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    failure: ImageGenerationFailure | None = None
    generation_id: str | None = Field(None, alias='generationId')
    id: str
    image_metadata: dict[str, JsonValue] | None = Field(None, alias='imageMetadata')
    input_images: list[ImageGenerationInputImage] | None = Field(None, alias='inputImages')
    revised_prompt: str | None = Field(None, alias='revisedPrompt')
    saved_path: AbsolutePathBuf | None = Field(None, alias='savedPath')
    status: str
    transparent_background: bool | None = Field(None, alias='transparentBackground')
    type: Literal['imageGeneration']
    file_id: str = Field(alias='fileId')


class ImageGenerationThreadItemResultThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    failure: ImageGenerationFailure | None = None
    generation_id: str | None = Field(None, alias='generationId')
    id: str
    image_metadata: dict[str, JsonValue] | None = Field(None, alias='imageMetadata')
    input_images: list[ImageGenerationInputImage] | None = Field(None, alias='inputImages')
    revised_prompt: str | None = Field(None, alias='revisedPrompt')
    saved_path: AbsolutePathBuf | None = Field(None, alias='savedPath')
    status: str
    transparent_background: bool | None = Field(None, alias='transparentBackground')
    type: Literal['imageGeneration']
    result: str


class EnteredReviewModeThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    id: str
    review: str
    type: Literal['enteredReviewMode']


class ExitedReviewModeThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    id: str
    review: str
    type: Literal['exitedReviewMode']


class ContextCompactionThreadItem(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    id: str
    type: Literal['contextCompaction']


class ThreadItem(RootModel):
    root: UserMessageThreadItem | HookPromptThreadItem | AgentMessageThreadItem | FunctionCallOutputThreadItem | PlanThreadItem | ReasoningThreadItem | CommandExecutionThreadItem | FileChangeThreadItem | McpToolCallThreadItem | DynamicToolCallThreadItem | CollabAgentToolCallThreadItem | SubAgentActivityThreadItem | WebSearchThreadItem | ImageViewThreadItem | SleepThreadItem | ImageGenerationThreadItemFileIdThreadItem | ImageGenerationThreadItemResultThreadItem | EnteredReviewModeThreadItem | ExitedReviewModeThreadItem | ContextCompactionThreadItem


class TurnItemsView(Enum):
    not_loaded = 'notLoaded'
    summary = 'summary'
    full = 'full'


class TurnStatus(Enum):
    completed = 'completed'
    interrupted = 'interrupted'
    failed = 'failed'
    in_progress = 'inProgress'


class Turn(Record):
    client_turn_id: str | None = Field(None, alias='clientTurnId')
    completed_at: int | None = Field(None, alias='completedAt')
    duration_ms: int | None = Field(None, alias='durationMs')
    error: TurnError | None = None
    id: str
    items: list[ThreadItem]
    items_view: TurnItemsView = Field('full', alias='itemsView')
    root_turn_id: str | None = Field(None, alias='rootTurnId')
    started_at: int | None = Field(None, alias='startedAt')
    status: TurnStatus


class Thread(Record):
    agent_nickname: str | None = Field(None, alias='agentNickname')
    agent_role: str | None = Field(None, alias='agentRole')
    cli_version: str = Field(alias='cliVersion')
    created_at: int = Field(alias='createdAt')
    cwd: AbsolutePathBuf
    ephemeral: bool
    forked_from_id: str | None = Field(None, alias='forkedFromId')
    git_info: GitInfo | None = Field(None, alias='gitInfo')
    history_mode: ThreadHistoryMode = Field('legacy', alias='historyMode')
    id: str
    model: str | None = None
    model_provider: str = Field(alias='modelProvider')
    name: str | None = None
    originator: str | None = None
    parent_thread_id: str | None = Field(None, alias='parentThreadId')
    path: str | None = None
    preview: str
    project_id: str | None = Field(alias='projectId')
    reasoning_effort: ReasoningEffort | None = Field(None, alias='reasoningEffort')
    recency_at: int | None = Field(None, alias='recencyAt')
    section: ThreadSection | None = None
    section_entered_at: int | None = Field(None, alias='sectionEnteredAt')
    session_id: str = Field(alias='sessionId')
    source: SessionSource
    status: ThreadStatus
    thread_source: ThreadSource | None = Field(None, alias='threadSource')
    turns: list[Turn]
    updated_at: int = Field(alias='updatedAt')


class ThreadStartResponse(Record):
    approval_policy: AskForApproval = Field(alias='approvalPolicy')
    approvals_reviewer: ApprovalsReviewer = Field(alias='approvalsReviewer')
    cwd: AbsolutePathBuf
    disabled_plugin_ids: list[str] = Field([], alias='disabledPluginIds')
    instruction_sources: list[LegacyAppPathString] = Field([], alias='instructionSources')
    model: str
    model_provider: str = Field(alias='modelProvider')
    reasoning_effort: ReasoningEffort | None = Field(None, alias='reasoningEffort')
    sandbox: SandboxPolicy
    service_tier: str | None = Field(None, alias='serviceTier')
    thread: Thread


class ModeKind(Enum):
    plan = 'plan'
    default = 'default'


class Settings(Record):
    developer_instructions: str | None = None
    model: str
    reasoning_effort: ReasoningEffort | None = None


class CollaborationMode(Record):
    mode: ModeKind
    settings: Settings


class ThreadResumeResponse(Record):
    approval_policy: AskForApproval = Field(alias='approvalPolicy')
    approvals_reviewer: ApprovalsReviewer = Field(alias='approvalsReviewer')
    collaboration_mode: CollaborationMode | None = Field(None, alias='collaborationMode')
    cwd: AbsolutePathBuf
    disabled_plugin_ids: list[str] = Field([], alias='disabledPluginIds')
    instruction_sources: list[LegacyAppPathString] = Field([], alias='instructionSources')
    items_backwards_cursor: str | None = Field(None, alias='itemsBackwardsCursor')
    items_revision: str | None = Field(None, alias='itemsRevision')
    model: str
    model_provider: str = Field(alias='modelProvider')
    reasoning_effort: ReasoningEffort | None = Field(None, alias='reasoningEffort')
    sandbox: SandboxPolicy
    service_tier: str | None = Field(None, alias='serviceTier')
    thread: Thread
    turns_backwards_cursor: str | None = Field(None, alias='turnsBackwardsCursor')


class ThreadReadResponse(Record):
    thread: Thread


class ThreadForkResponse(Record):
    approval_policy: AskForApproval = Field(alias='approvalPolicy')
    approvals_reviewer: ApprovalsReviewer = Field(alias='approvalsReviewer')
    cwd: AbsolutePathBuf
    disabled_plugin_ids: list[str] = Field([], alias='disabledPluginIds')
    instruction_sources: list[LegacyAppPathString] = Field([], alias='instructionSources')
    model: str
    model_provider: str = Field(alias='modelProvider')
    reasoning_effort: ReasoningEffort | None = Field(None, alias='reasoningEffort')
    sandbox: SandboxPolicy
    service_tier: str | None = Field(None, alias='serviceTier')
    thread: Thread


class ThreadCompactStartResponse(Record):
    pass


class TurnStartResponse(Record):
    turn: Turn


class TurnInterruptResponse(Record):
    pass


class TurnSteerResponse(Record):
    turn_id: str = Field(alias='turnId')


class ReviewStartResponse(Record):
    review_thread_id: str = Field(alias='reviewThreadId')
    turn: Turn


class ThreadDeleteResponse(Record):
    pass


class ThreadTurnsListTurn(Record):
    client_turn_id: str | None = Field(None, alias='clientTurnId')
    completed_at: int | None = Field(None, alias='completedAt')
    duration_ms: int | None = Field(None, alias='durationMs')
    error: TurnError | None = None
    id: str
    items: list[ThreadItem]
    items_view: TurnItemsView = Field('full', alias='itemsView')
    root_turn_id: str | None = Field(None, alias='rootTurnId')
    started_at: int | None = Field(None, alias='startedAt')
    status: TurnStatus


class ThreadTurnsListResponse(Record):
    backwards_cursor: str | None = Field(None, alias='backwardsCursor')
    data: list[ThreadTurnsListTurn]
    items_revision: str | None = Field(None, alias='itemsRevision')
    next_cursor: str | None = Field(None, alias='nextCursor')


class ThreadItemEntry(Record):
    completed_at_ms: int | None = Field(None, alias='completedAtMs')
    item: ThreadItem
    started_at_ms: int | None = Field(None, alias='startedAtMs')
    turn_id: str = Field(alias='turnId')


class ThreadItemsListResponse(Record):
    backwards_cursor: str | None = Field(None, alias='backwardsCursor')
    data: list[ThreadItemEntry]
    next_cursor: str | None = Field(None, alias='nextCursor')


class ThreadShellCommandResponse(Record):
    pass


class QueuedSubmission(Record):
    client_user_message_id: str = Field(alias='clientUserMessageId')
    id: str
    input: list[UserInput]
    responsesapi_client_metadata: dict[str, str] | None = Field(None, alias='responsesapiClientMetadata')


class UncommittedChangesReviewTarget(Record):
    type: Literal['uncommittedChanges']


class BaseBranchReviewTarget(Record):
    branch: str
    type: Literal['baseBranch']


class CommitReviewTarget(Record):
    sha: str
    title: str | None = None
    type: Literal['commit']


class CustomReviewTarget(Record):
    instructions: str
    type: Literal['custom']


class ReviewTarget(RootModel):
    root: UncommittedChangesReviewTarget | BaseBranchReviewTarget | CommitReviewTarget | CustomReviewTarget


class ThreadGoalStatus(Enum):
    active = 'active'
    paused = 'paused'
    blocked = 'blocked'
    usage_limited = 'usageLimited'
    budget_limited = 'budgetLimited'
    complete = 'complete'


class ThreadGoal(Record):
    created_at: int = Field(alias='createdAt')
    objective: str
    status: ThreadGoalStatus
    thread_id: str = Field(alias='threadId')
    time_used_seconds: int = Field(alias='timeUsedSeconds')
    token_budget: int | None = Field(None, alias='tokenBudget')
    tokens_used: int = Field(alias='tokensUsed')
    updated_at: int = Field(alias='updatedAt')


class ThreadGoalSetResponse(Record):
    goal: ThreadGoal


class ThreadGoalClearResponse(Record):
    cleared: bool


class ThreadGoalGetResponse(Record):
    goal: ThreadGoal | None = None


class ThreadGoalUpdatedNotification(Record):
    goal: ThreadGoal
    thread_id: str = Field(alias='threadId')
    turn_id: str | None = Field(None, alias='turnId')


class ThreadGoalClearedNotification(Record):
    thread_id: str = Field(alias='threadId')


class ThreadStatusChangedNotification(Record):
    status: ThreadStatus
    thread_id: str = Field(alias='threadId')


class TokenUsageBreakdown(Record):
    cache_write_input_tokens: int = Field(0, alias='cacheWriteInputTokens')
    cached_input_tokens: int = Field(alias='cachedInputTokens')
    input_tokens: int = Field(alias='inputTokens')
    output_tokens: int = Field(alias='outputTokens')
    reasoning_output_tokens: int = Field(alias='reasoningOutputTokens')
    total_tokens: int = Field(alias='totalTokens')


class ThreadTokenUsage(Record):
    last: TokenUsageBreakdown
    model_context_window: int | None = Field(None, alias='modelContextWindow')
    total: TokenUsageBreakdown


class ThreadTokenUsageUpdatedNotification(Record):
    thread_id: str = Field(alias='threadId')
    token_usage: ThreadTokenUsage = Field(alias='tokenUsage')
    turn_id: str = Field(alias='turnId')


class TurnCompletedNotification(Record):
    thread_id: str = Field(alias='threadId')
    turn: Turn


class TurnDiffUpdatedNotification(Record):
    diff: str
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class TurnPlanStepStatus(Enum):
    pending = 'pending'
    in_progress = 'inProgress'
    completed = 'completed'


class TurnPlanStep(Record):
    status: TurnPlanStepStatus
    step: str


class TurnPlanUpdatedNotification(Record):
    explanation: str | None = None
    plan: list[TurnPlanStep]
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class TurnStartedNotification(Record):
    thread_id: str = Field(alias='threadId')
    turn: Turn


class AgentMessageDeltaNotification(Record):
    delta: str
    item_id: str = Field(alias='itemId')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class ErrorNotification(Record):
    error: TurnError
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')
    will_retry: bool = Field(alias='willRetry')


class CommandExecutionOutputDeltaNotification(Record):
    delta: str
    item_id: str = Field(alias='itemId')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class GuardianCommandSource(Enum):
    shell = 'shell'
    unified_exec = 'unifiedExec'


class CommandGuardianApprovalReviewAction(Record):
    command: str
    cwd: LegacyAppPathString
    source: GuardianCommandSource
    type: Literal['command']


class ExecveGuardianApprovalReviewAction(Record):
    argv: list[str]
    cwd: AbsolutePathBuf
    program: str
    source: GuardianCommandSource
    type: Literal['execve']


class WriteStdinGuardianApprovalReviewAction(Record):
    approval_id: str = Field(alias='approvalId')
    cwd: LegacyAppPathString
    process_id: str = Field(alias='processId')
    stdin: str
    type: Literal['writeStdin']


class ApplyPatchGuardianApprovalReviewAction(Record):
    cwd: LegacyAppPathString
    files: list[LegacyAppPathString]
    type: Literal['applyPatch']


class NetworkApprovalProtocol(Enum):
    http = 'http'
    https = 'https'
    socks5_tcp = 'socks5Tcp'
    socks5_udp = 'socks5Udp'


class NetworkAccessGuardianApprovalReviewAction(Record):
    host: str
    port: int
    protocol: NetworkApprovalProtocol
    target: str
    type: Literal['networkAccess']


class McpToolCallGuardianApprovalReviewAction(Record):
    connector_id: str | None = Field(None, alias='connectorId')
    connector_name: str | None = Field(None, alias='connectorName')
    server: str
    tool_name: str = Field(alias='toolName')
    tool_title: str | None = Field(None, alias='toolTitle')
    type: Literal['mcpToolCall']


class FileSystemAccessMode(Enum):
    read = 'read'
    write = 'write'
    deny = 'deny'


class PathFileSystemPath(Record):
    path: LegacyAppPathString
    type: Literal['path']


class GlobPatternFileSystemPath(Record):
    pattern: str
    type: Literal['glob_pattern']


class RootFileSystemSpecialPath(Record):
    kind: Literal['root']


class MinimalFileSystemSpecialPath(Record):
    kind: Literal['minimal']


class KindFileSystemSpecialPath(Record):
    kind: Literal['project_roots']
    subpath: LegacyAppPathString | None = None


class TmpdirFileSystemSpecialPath(Record):
    kind: Literal['tmpdir']


class SlashTmpFileSystemSpecialPath(Record):
    kind: Literal['slash_tmp']


class FileSystemSpecialPath5(Record):
    kind: Literal['unknown']
    path: str
    subpath: LegacyAppPathString | None = None


class FileSystemSpecialPath(RootModel):
    root: RootFileSystemSpecialPath | MinimalFileSystemSpecialPath | KindFileSystemSpecialPath | TmpdirFileSystemSpecialPath | SlashTmpFileSystemSpecialPath | FileSystemSpecialPath5


class SpecialFileSystemPath(Record):
    type: Literal['special']
    value: FileSystemSpecialPath


class FileSystemPath(RootModel):
    root: PathFileSystemPath | GlobPatternFileSystemPath | SpecialFileSystemPath


class FileSystemSandboxEntry(Record):
    access: FileSystemAccessMode
    path: FileSystemPath


class AdditionalFileSystemPermissions(Record):
    entries: list[FileSystemSandboxEntry] | None = None
    glob_scan_max_depth: int | None = Field(None, alias='globScanMaxDepth')
    read: list[LegacyAppPathString] | None = None
    write: list[LegacyAppPathString] | None = None


class AdditionalNetworkPermissions(Record):
    enabled: bool | None = None


class RequestPermissionProfile(Record):
    file_system: AdditionalFileSystemPermissions | None = Field(None, alias='fileSystem')
    network: AdditionalNetworkPermissions | None = None


class RequestPermissionsGuardianApprovalReviewAction(Record):
    permissions: RequestPermissionProfile
    reason: str | None = None
    type: Literal['requestPermissions']


class GuardianApprovalReviewAction(RootModel):
    root: CommandGuardianApprovalReviewAction | ExecveGuardianApprovalReviewAction | WriteStdinGuardianApprovalReviewAction | ApplyPatchGuardianApprovalReviewAction | NetworkAccessGuardianApprovalReviewAction | McpToolCallGuardianApprovalReviewAction | RequestPermissionsGuardianApprovalReviewAction


class AutoReviewDecisionSource(Enum):
    agent = 'agent'


class GuardianRiskLevel(Enum):
    low = 'low'
    medium = 'medium'
    high = 'high'
    critical = 'critical'


class GuardianApprovalReviewStatus(Enum):
    in_progress = 'inProgress'
    approved = 'approved'
    denied = 'denied'
    timed_out = 'timedOut'
    aborted = 'aborted'


class GuardianUserAuthorization(Enum):
    unknown = 'unknown'
    low = 'low'
    medium = 'medium'
    high = 'high'


class GuardianApprovalReview(Record):
    rationale: str | None = None
    risk_level: GuardianRiskLevel | None = Field(None, alias='riskLevel')
    status: GuardianApprovalReviewStatus
    user_authorization: GuardianUserAuthorization | None = Field(None, alias='userAuthorization')


class ItemGuardianApprovalReviewCompletedNotification(Record):
    action: GuardianApprovalReviewAction
    completed_at_ms: int = Field(alias='completedAtMs')
    decision_source: AutoReviewDecisionSource = Field(alias='decisionSource')
    review: GuardianApprovalReview
    review_id: str = Field(alias='reviewId')
    started_at_ms: int = Field(alias='startedAtMs')
    target_item_id: str | None = Field(None, alias='targetItemId')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class ItemGuardianApprovalReviewStartedNotification(Record):
    action: GuardianApprovalReviewAction
    review: GuardianApprovalReview
    review_id: str = Field(alias='reviewId')
    started_at_ms: int = Field(alias='startedAtMs')
    target_item_id: str | None = Field(None, alias='targetItemId')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class ThreadApproveGuardianDeniedActionResponse(Record):
    pass


class StrictReviewRequiredNotification(Record):
    started_at_ms: int = Field(alias='startedAtMs')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class TextPosition(Record):
    column: int
    line: int


class TextRange(Record):
    end: TextPosition
    start: TextPosition


class ConfigWarningNotification(Record):
    details: str | None = None
    path: str | None = None
    range: TextRange | None = None
    summary: str


class GuardianWarningNotification(Record):
    message: str
    thread_id: str = Field(alias='threadId')


class WarningNotification(Record):
    message: str
    thread_id: str | None = Field(None, alias='threadId')


class FileChangeOutputDeltaNotification(Record):
    delta: str
    item_id: str = Field(alias='itemId')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class FuzzyFileSearchMatchType(Enum):
    file = 'file'
    directory = 'directory'


class FuzzyFileSearchResult(Record):
    file_name: str
    indices: list[int] | None = None
    match_type: FuzzyFileSearchMatchType
    path: str
    root: str
    score: int


class FuzzyFileSearchSessionUpdatedNotification(Record):
    files: list[FuzzyFileSearchResult]
    query: str
    session_id: str = Field(alias='sessionId')


class FuzzyFileSearchSessionCompletedNotification(Record):
    session_id: str = Field(alias='sessionId')


class HookOutputEntryKind(Enum):
    warning = 'warning'
    stop = 'stop'
    feedback = 'feedback'
    context = 'context'
    error = 'error'


class HookOutputEntry(Record):
    kind: HookOutputEntryKind
    text: str


class HookEventName(Enum):
    pre_model_request = 'preModelRequest'
    post_model_request = 'postModelRequest'
    pre_tool_use = 'preToolUse'
    permission_request = 'permissionRequest'
    post_tool_use = 'postToolUse'
    pre_compact = 'preCompact'
    post_compact = 'postCompact'
    session_start = 'sessionStart'
    session_end = 'sessionEnd'
    user_prompt_submit = 'userPromptSubmit'
    subagent_start = 'subagentStart'
    subagent_stop = 'subagentStop'
    stop = 'stop'
    interrupt = 'interrupt'


class HookExecutionMode(Enum):
    sync = 'sync'
    async_ = 'async'


class HookHandlerType(Enum):
    command = 'command'
    mcp_tool = 'mcpTool'
    prompt = 'prompt'
    agent = 'agent'


class HookScope(Enum):
    thread = 'thread'
    turn = 'turn'


class HookSource(Enum):
    system = 'system'
    user = 'user'
    project = 'project'
    mdm = 'mdm'
    session_flags = 'sessionFlags'
    plugin = 'plugin'
    cloud_requirements = 'cloudRequirements'
    cloud_managed_config = 'cloudManagedConfig'
    legacy_managed_config_file = 'legacyManagedConfigFile'
    legacy_managed_config_mdm = 'legacyManagedConfigMdm'
    unknown = 'unknown'


class HookRunStatus(Enum):
    running = 'running'
    completed = 'completed'
    failed = 'failed'
    blocked = 'blocked'
    stopped = 'stopped'


class HookRunSummary(Record):
    completed_at: int | None = Field(None, alias='completedAt')
    display_order: int = Field(alias='displayOrder')
    duration_ms: int | None = Field(None, alias='durationMs')
    entries: list[HookOutputEntry]
    event_name: HookEventName = Field(alias='eventName')
    execution_mode: HookExecutionMode = Field(alias='executionMode')
    handler_type: HookHandlerType = Field(alias='handlerType')
    id: str
    scope: HookScope
    source: HookSource = 'unknown'
    source_path: LegacyAppPathString = Field(alias='sourcePath')
    started_at: int = Field(alias='startedAt')
    status: HookRunStatus
    status_message: str | None = Field(None, alias='statusMessage')


class HookCompletedNotification(Record):
    run: HookRunSummary
    thread_id: str = Field(alias='threadId')
    turn_id: str | None = Field(None, alias='turnId')


class HookStartedNotification(Record):
    run: HookRunSummary
    thread_id: str = Field(alias='threadId')
    turn_id: str | None = Field(None, alias='turnId')


class HookErrorInfo(Record):
    message: str
    path: str


class HookTrustStatus(Enum):
    managed = 'managed'
    untrusted = 'untrusted'
    trusted = 'trusted'
    modified = 'modified'


class HookMetadata0(Record):
    additional_context_limit: int | None = Field(None, alias='additionalContextLimit')
    current_hash: str = Field(alias='currentHash')
    display_order: int = Field(alias='displayOrder')
    enabled: bool
    environment_id: str | None = Field(None, alias='environmentId')
    event_name: HookEventName = Field(alias='eventName')
    is_managed: bool = Field(alias='isManaged')
    key: str
    matcher: str | None = None
    plugin_id: str | None = Field(None, alias='pluginId')
    source: HookSource
    source_path: AbsolutePathBuf = Field(alias='sourcePath')
    status_message: str | None = Field(None, alias='statusMessage')
    timeout_sec: int = Field(alias='timeoutSec')
    trust_status: HookTrustStatus = Field(alias='trustStatus')
    async_: bool = Field(False, alias='async')
    command: str
    handler_type: Literal['command'] = Field(alias='handlerType')


class HookMetadata1(Record):
    additional_context_limit: int | None = Field(None, alias='additionalContextLimit')
    current_hash: str = Field(alias='currentHash')
    display_order: int = Field(alias='displayOrder')
    enabled: bool
    environment_id: str | None = Field(None, alias='environmentId')
    event_name: HookEventName = Field(alias='eventName')
    is_managed: bool = Field(alias='isManaged')
    key: str
    matcher: str | None = None
    plugin_id: str | None = Field(None, alias='pluginId')
    source: HookSource
    source_path: AbsolutePathBuf = Field(alias='sourcePath')
    status_message: str | None = Field(None, alias='statusMessage')
    timeout_sec: int = Field(alias='timeoutSec')
    trust_status: HookTrustStatus = Field(alias='trustStatus')
    handler_type: Literal['mcpTool'] = Field(alias='handlerType')
    server: str
    tool: str


class PromptHookMetadata(Record):
    additional_context_limit: int | None = Field(None, alias='additionalContextLimit')
    current_hash: str = Field(alias='currentHash')
    display_order: int = Field(alias='displayOrder')
    enabled: bool
    environment_id: str | None = Field(None, alias='environmentId')
    event_name: HookEventName = Field(alias='eventName')
    is_managed: bool = Field(alias='isManaged')
    key: str
    matcher: str | None = None
    plugin_id: str | None = Field(None, alias='pluginId')
    source: HookSource
    source_path: AbsolutePathBuf = Field(alias='sourcePath')
    status_message: str | None = Field(None, alias='statusMessage')
    timeout_sec: int = Field(alias='timeoutSec')
    trust_status: HookTrustStatus = Field(alias='trustStatus')
    handler_type: Literal['prompt'] = Field(alias='handlerType')


class AgentHookMetadata(Record):
    additional_context_limit: int | None = Field(None, alias='additionalContextLimit')
    current_hash: str = Field(alias='currentHash')
    display_order: int = Field(alias='displayOrder')
    enabled: bool
    environment_id: str | None = Field(None, alias='environmentId')
    event_name: HookEventName = Field(alias='eventName')
    is_managed: bool = Field(alias='isManaged')
    key: str
    matcher: str | None = None
    plugin_id: str | None = Field(None, alias='pluginId')
    source: HookSource
    source_path: AbsolutePathBuf = Field(alias='sourcePath')
    status_message: str | None = Field(None, alias='statusMessage')
    timeout_sec: int = Field(alias='timeoutSec')
    trust_status: HookTrustStatus = Field(alias='trustStatus')
    handler_type: Literal['agent'] = Field(alias='handlerType')


class HookMetadata(RootModel):
    root: HookMetadata0 | HookMetadata1 | PromptHookMetadata | AgentHookMetadata


class HooksListEntry(Record):
    cwd: str
    errors: list[HookErrorInfo]
    hooks: list[HookMetadata]
    warnings: list[str]


class HooksListResponse(Record):
    data: list[HooksListEntry]


class ItemCompletedNotification(Record):
    completed_at_ms: int = Field(alias='completedAtMs')
    content_token_count: int | None = Field(None, alias='contentTokenCount')
    item: ThreadItem
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class ItemStartedNotification(Record):
    item: ThreadItem
    started_at_ms: int = Field(alias='startedAtMs')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class McpAuthStatus(Enum):
    unknown = 'unknown'
    unsupported = 'unsupported'
    not_logged_in = 'notLoggedIn'
    bearer_token = 'bearerToken'
    o_auth = 'oAuth'


class ResourceTemplate(Record):
    annotations: JsonValue | None = None
    description: str | None = None
    mime_type: str | None = Field(None, alias='mimeType')
    name: str
    title: str | None = None
    uri_template: str = Field(alias='uriTemplate')


class Resource(Record):
    _meta: JsonValue | None = None
    annotations: JsonValue | None = None
    description: str | None = None
    icons: list[JsonValue] | None = None
    mime_type: str | None = Field(None, alias='mimeType')
    name: str
    size: int | None = None
    title: str | None = None
    uri: str


class McpServerConnectionStatus(Enum):
    not_started = 'notStarted'
    starting = 'starting'
    connected = 'connected'
    authentication_required = 'authenticationRequired'
    failed = 'failed'
    cancelled = 'cancelled'
    disabled = 'disabled'


class McpServerInfo(Record):
    description: str | None = None
    icons: list[JsonValue] | None = None
    name: str
    title: str | None = None
    version: str
    website_url: str | None = Field(None, alias='websiteUrl')


class Tool(Record):
    _meta: JsonValue | None = None
    annotations: JsonValue | None = None
    description: str | None = None
    icons: list[JsonValue] | None = None
    input_schema: JsonValue = Field(alias='inputSchema')
    name: str
    output_schema: JsonValue | None = Field(None, alias='outputSchema')
    title: str | None = None


class McpServerStatus(Record):
    auth_status: McpAuthStatus = Field(alias='authStatus')
    environment_id: str | None = Field(None, alias='environmentId')
    http_origin: str | None = Field(None, alias='httpOrigin')
    http_url: str | None = Field(None, alias='httpUrl')
    name: str
    plugin_id: str | None = Field(None, alias='pluginId')
    resource_templates: list[ResourceTemplate] = Field(alias='resourceTemplates')
    resources: list[Resource]
    runtime_status: McpServerConnectionStatus | None = Field(None, alias='runtimeStatus')
    server_capabilities: JsonValue | None = Field(None, alias='serverCapabilities')
    server_info: McpServerInfo | None = Field(None, alias='serverInfo')
    tool_list_meta: JsonValue | None = Field(None, alias='toolListMeta')
    tools: dict[str, Tool]
    tools_error: str | None = Field(None, alias='toolsError')


class ListMcpServerStatusResponse(Record):
    data: list[McpServerStatus]
    next_cursor: str | None = Field(None, alias='nextCursor')


class McpServerOauthCallbackResponse(Record):
    pass


class McpServerOauthLoginCompletedNotification(Record):
    error: str | None = None
    login_id: str | None = Field(None, alias='loginId')
    name: str
    success: bool
    thread_id: str | None = Field(None, alias='threadId')


class McpServerOauthLoginResponse(Record):
    authorization_url: str = Field(alias='authorizationUrl')
    login_id: str | None = Field(None, alias='loginId')


class McpServerOauthLogoutResponse(Record):
    removed: bool


class McpServerStartupFailureReason(Enum):
    reauthentication_required = 'reauthenticationRequired'


class McpServerStartupState(Enum):
    starting = 'starting'
    ready = 'ready'
    failed = 'failed'
    cancelled = 'cancelled'


class McpServerStatusUpdatedNotification(Record):
    duration_ms: int | None = Field(None, alias='durationMs')
    environment_id: str | None = Field(None, alias='environmentId')
    error: str | None = None
    failure_reason: McpServerStartupFailureReason | None = Field(None, alias='failureReason')
    name: str
    status: McpServerStartupState
    thread_id: str | None = Field(None, alias='threadId')


class McpToolCallProgressNotification(Record):
    item_id: str = Field(alias='itemId')
    message: str
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class PlanDeltaNotification(Record):
    delta: str
    item_id: str = Field(alias='itemId')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class ReasoningSummaryPartAddedNotification(Record):
    item_id: str = Field(alias='itemId')
    summary_index: int = Field(alias='summaryIndex')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class ReasoningSummaryTextDeltaNotification(Record):
    delta: str
    item_id: str = Field(alias='itemId')
    summary_index: int = Field(alias='summaryIndex')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class ReasoningTextDeltaNotification(Record):
    content_index: int = Field(alias='contentIndex')
    delta: str
    item_id: str = Field(alias='itemId')
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class SkillsChangedNotification(Record):
    pass


class SkillsExtraRootsSetResponse(Record):
    pass


class SkillErrorInfo(Record):
    message: str
    path: str


class SkillToolDependency(Record):
    command: str | None = None
    description: str | None = None
    transport: str | None = None
    type: str
    url: str | None = None
    value: str


class SkillDependencies(Record):
    tools: list[SkillToolDependency]


class SkillInterface(Record):
    brand_color: str | None = Field(None, alias='brandColor')
    default_prompt: str | None = Field(None, alias='defaultPrompt')
    display_name: str | None = Field(None, alias='displayName')
    icon_large: AbsolutePathBuf | None = Field(None, alias='iconLarge')
    icon_large_url: str | None = Field(None, alias='iconLargeUrl')
    icon_small: AbsolutePathBuf | None = Field(None, alias='iconSmall')
    icon_small_url: str | None = Field(None, alias='iconSmallUrl')
    short_description: str | None = Field(None, alias='shortDescription')


class SkillScope(Enum):
    user = 'user'
    repo = 'repo'
    system = 'system'
    admin = 'admin'


class SkillMetadata(Record):
    dependencies: SkillDependencies | None = None
    description: str
    enabled: bool
    interface: SkillInterface | None = None
    name: str
    path: LegacyAppPathString
    plugin_id: str | None = Field(None, alias='pluginId')
    scope: SkillScope
    short_description: str | None = Field(None, alias='shortDescription')


class SkillsListEntry(Record):
    cwd: str
    errors: list[SkillErrorInfo]
    skills: list[SkillMetadata]


class SkillsListResponse(Record):
    data: list[SkillsListEntry]


class TerminalInteractionNotification(Record):
    item_id: str = Field(alias='itemId')
    process_id: str = Field(alias='processId')
    stdin: str
    thread_id: str = Field(alias='threadId')
    turn_id: str = Field(alias='turnId')


class CommandExecOutputStream(Enum):
    stdout = 'stdout'
    stderr = 'stderr'


class CommandExecOutputDeltaNotification(Record):
    cap_reached: bool = Field(alias='capReached')
    delta_base64: str = Field(alias='deltaBase64')
    process_id: str = Field(alias='processId')
    stream: CommandExecOutputStream


class CommandExecResizeResponse(Record):
    pass


class CommandExecResponse(Record):
    exit_code: int = Field(alias='exitCode')
    stderr: str
    stdout: str


class CommandExecTerminateResponse(Record):
    pass


class CommandExecWriteResponse(Record):
    pass


EVENTS: dict[str, type[Record]] = {
    'error': ErrorNotification,
    'thread/status/changed': ThreadStatusChangedNotification,
    'skills/changed': SkillsChangedNotification,
    'thread/goal/updated': ThreadGoalUpdatedNotification,
    'thread/goal/cleared': ThreadGoalClearedNotification,
    'thread/tokenUsage/updated': ThreadTokenUsageUpdatedNotification,
    'turn/started': TurnStartedNotification,
    'hook/started': HookStartedNotification,
    'turn/completed': TurnCompletedNotification,
    'hook/completed': HookCompletedNotification,
    'turn/diff/updated': TurnDiffUpdatedNotification,
    'turn/plan/updated': TurnPlanUpdatedNotification,
    'item/started': ItemStartedNotification,
    'item/autoApprovalReview/started': ItemGuardianApprovalReviewStartedNotification,
    'item/autoApprovalReview/completed': ItemGuardianApprovalReviewCompletedNotification,
    'autoApprovalReview/strictReviewRequired': StrictReviewRequiredNotification,
    'item/completed': ItemCompletedNotification,
    'item/agentMessage/delta': AgentMessageDeltaNotification,
    'item/plan/delta': PlanDeltaNotification,
    'command/exec/outputDelta': CommandExecOutputDeltaNotification,
    'item/commandExecution/outputDelta': CommandExecutionOutputDeltaNotification,
    'item/commandExecution/terminalInteraction': TerminalInteractionNotification,
    'item/fileChange/outputDelta': FileChangeOutputDeltaNotification,
    'item/mcpToolCall/progress': McpToolCallProgressNotification,
    'mcpServer/oauthLogin/completed': McpServerOauthLoginCompletedNotification,
    'mcpServer/startupStatus/updated': McpServerStatusUpdatedNotification,
    'item/reasoning/summaryTextDelta': ReasoningSummaryTextDeltaNotification,
    'item/reasoning/summaryPartAdded': ReasoningSummaryPartAddedNotification,
    'item/reasoning/textDelta': ReasoningTextDeltaNotification,
    'warning': WarningNotification,
    'guardianWarning': GuardianWarningNotification,
    'configWarning': ConfigWarningNotification,
    'fuzzyFileSearch/sessionUpdated': FuzzyFileSearchSessionUpdatedNotification,
    'fuzzyFileSearch/sessionCompleted': FuzzyFileSearchSessionCompletedNotification,
}


if __name__ == '__main__':
    pass
