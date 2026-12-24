<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, nextTick, shallowRef, watch } from 'vue';
import type {
  ApprovalDecision, ApprovalRequest, BackendEvent, Correction, KiCadSelection, Plan, RunAnswer, RunPart, RunQuestion, RunState,
  SessionInfo, SessionMessage, StreamToolEntry,
} from '../types/backend';
import { onEvent } from '../shared/backend';
import { applyEvent } from '../shared/runs';
import { addImages, imageFiles } from '../shared/images';
import { renderMarkdown } from '../shared/markdown';
import { clickedName, knownNames, NO_NAMES } from '../shared/names';
import ApprovalCard from './ApprovalCard.vue';
import AskingCard from './AskingCard.vue';
import MessageText from './MessageText.vue';
import PlanProgress from './PlanProgress.vue';
import PlacedDraft from './PlacedDraft.vue';
import ToolStep from './ToolStep.vue';
import type ApiActivityPanel from './ApiActivityPanel.vue';
import type { ApiActivityEntry } from './ApiActivityPanel.vue';
import { getApi, normalizeError, waitForApi } from '../composables/useApi';
import { openModelSettings, useProviders } from '../composables/useProviders';

// Props: parent passes the activity panel ref
const props = defineProps<{
  activityPanel?: InstanceType<typeof ApiActivityPanel> | null;
}>();

// ---------------------------------------------------------------------------
// API activity logging
// ---------------------------------------------------------------------------

function generateEntryId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 11)}`;
}

function summarize(val: unknown, maxLen = 120): string {
  if (val === undefined || val === null) return '';
  const s = typeof val === 'string' ? val : JSON.stringify(val);
  return s.length > maxLen ? s.substring(0, maxLen) + '…' : s;
}

function fullString(val: unknown, maxLen = 20_000): string {
  if (val === undefined || val === null) return '';
  const s = typeof val === 'string' ? val : JSON.stringify(val, null, 2);
  return s.length > maxLen ? s.substring(0, maxLen) + '\n…(truncated)' : s;
}

function logApi(method: string, args: unknown[], result: unknown, durationMs: number, success: boolean) {
  const entry: ApiActivityEntry = {
    id: generateEntryId(),
    timestamp: new Date(),
    method,
    requestSummary: summarize(args.length === 1 ? args[0] : args),
    requestFull: fullString(args.length === 1 ? args[0] : args),
    responseSummary: summarize(result),
    responseFull: fullString(result),
    durationMs,
    success,
  };
  props.activityPanel?.addEntry(entry);
}

async function trackedApiCall<T>(method: string, args: unknown[], fn: () => Promise<T>): Promise<T> {
  const start = Date.now();
  let result: unknown;
  let success = true;
  try {
    result = await fn();
    return result as T;
  } catch (e) {
    success = false;
    result = { error: String(e) };
    throw e;
  } finally {
    logApi(method, args, result, Date.now() - start, success);
  }
}

// ---------------------------------------------------------------------------
// Types & state
// ---------------------------------------------------------------------------

interface ContextQuestion {
  question: string;
  suggestions: string[];
}

/** Structured error metadata attached to an assistant message. */
interface ErrorCard {
  title: string;
  body: string;
  provider?: string;
  model?: string;
  logId?: string | null;
  /** Action hint for the "Open Settings" button: which provider needs setup. */
  openSettingsFor?: string;
  /** Whether to show the "Retry" button. */
  retryable?: boolean;
}

interface Message {
  id: string;
  /** History entry id in the backend session (used to rewind). */
  backendId?: string | null;
  text: string;
  sender: 'user' | 'assistant';
  timestamp: Date;
  isStreaming?: boolean;
  streamId?: string;
  thinking?: string;
  /** What the model does besides writing, and since when. */
  activity?: string | null;
  activitySince?: number;
  /** Changes waiting for the user's answer. */
  approval?: ApprovalRequest | null;
  /** What the assistant asks, or a plan to agree to. */
  question?: RunQuestion | null;
  plan?: Plan | null;
  /** Pictures sent with the message, as `data:` URLs. */
  images?: string[];
  /** Persistent record of tool calls executed during this turn. */
  toolHistory?: StreamToolEntry[];
  /** Text and tool calls in the order they came. */
  parts?: RunPart[];
  /** What was selected in KiCad when the user wrote this. */
  selection?: string;
  /** LLM log id (deep-link to the LLM panel row). */
  logId?: string | null;
  provider?: string;
  model?: string;
  usage?: Record<string, number>;
  /** Context window (tokens) of the model that produced this message. */
  contextWindow?: number;
  /** Structured error card when this assistant message represents a failure. */
  errorCard?: ErrorCard;
  /** Original user text used for retry of an error card. */
  retryText?: string;
  /** The user stopped this response. */
  cancelled?: boolean;
  /** Display-only note (not part of the model's conversation). */
  note?: boolean;
}

const LEGACY_STORAGE_KEY = 'kiassist-chat-messages';
const SCROLL_BOTTOM_THRESHOLD = 120; // px from bottom before the scroll-to-bottom button appears
const MAX_TEXTAREA_HEIGHT = 160; // px cap for the auto-resizing chat input

/** What a message box holds. */
interface Draft {
  text: string;
  images: string[];
}

const prov = useProviders();
const {
  selectedProvider, selectedModel, selectedSecondaryProvider, selectedSecondaryModel,
  currentProviderInfo, secondaryProviderInfo, providerReady, providerNotReadyReason,
  needsSetup, readyAgents, notice,
} = prov;

const rawMode = ref(false);
/** The assistant may edit this project without asking, in this chat. */
const editsAllowed = ref(false);
const copiedMessageId = ref<string | null>(null);
const copiedChatHistory = ref(false);
const messages = ref<Message[]>([]);
const inputMessage = ref('');
const inputImages = ref<string[]>([]);
const imageProblem = ref('');
const dropping = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
/** Messages to send one by one after the current response. */
const queue = ref<Draft[]>([]);
/** What the user added to the running reply and the model has not got yet. */
const corrections = ref<Correction[]>([]);
/** The same with its pictures, by id, to put it back into the message box. */
const sentCorrections = new Map<string, Draft>();
/** Parts and nets of the project, which are buttons in the chat. */
const names = shallowRef(NO_NAMES);
const isConfirmingClear = ref(false);
const isScrolledUp = ref(false);
const showSessionsModal = ref(false);
const sessions = ref<SessionInfo[]>([]);
const currentSessionId = ref<string | null>(null);
const sessionMessage = ref('');
const messagesContainer = ref<HTMLElement | null>(null);
const chatInputRef = ref<HTMLTextAreaElement | null>(null);
const editingMessageId = ref<string | null>(null);
const editingText = ref('');

/** Stream currently being generated (null when idle). */
const activeStreamId = ref<string | null>(null);
/** A start/steer request is in flight. */
const startingStream = ref(false);
/** A context-lifecycle request is running. */
const contextBusy = ref(false);
const isLoading = computed(() => activeStreamId.value !== null || startingStream.value || contextBusy.value);
const isStreaming = computed(() => activeStreamId.value !== null);

let unmounted = false;
let pendingSessionReload = false;

// Context lifecycle Q&A mode
const contextQAMode = ref(false);
const contextQAQuestions = ref<ContextQuestion[]>([]);
const contextQAIndex = ref(0);
/** Suggestions for the currently displayed question (empty if none). */
const contextQASuggestions = ref<string[]>([]);
let contextCancelled = false;

function generateMessageId(): string {
  return `${Date.now()}-${Math.random().toString(36).slice(2, 11)}`;
}

function modelLabel(providerId?: string, modelId?: string): string {
  if (!providerId || !modelId) return modelId ?? '';
  return prov.modelName(providerId, modelId);
}

// ---------------------------------------------------------------------------
// Scrolling / input helpers
// ---------------------------------------------------------------------------

function scrollToBottom() {
  nextTick(() => {
    if (messagesContainer.value) {
      messagesContainer.value.scrollTop = messagesContainer.value.scrollHeight;
      isScrolledUp.value = false;
    }
  });
}

let scrollThrottleScheduled = false;

function handleScroll() {
  if (!messagesContainer.value || scrollThrottleScheduled) return;
  scrollThrottleScheduled = true;
  requestAnimationFrame(() => {
    scrollThrottleScheduled = false;
    if (!messagesContainer.value) return;
    const { scrollTop, scrollHeight, clientHeight } = messagesContainer.value;
    isScrolledUp.value = scrollHeight - scrollTop - clientHeight > SCROLL_BOTTOM_THRESHOLD;
  });
}

function autoResizeTextarea() {
  nextTick(() => {
    if (!chatInputRef.value) return;
    chatInputRef.value.style.height = 'auto';
    chatInputRef.value.style.height = Math.min(chatInputRef.value.scrollHeight, MAX_TEXTAREA_HEIGHT) + 'px';
  });
}

function clearInput() {
  inputMessage.value = '';
  inputImages.value = [];
  imageProblem.value = '';
  autoResizeTextarea();
}

const inputEmpty = computed(() => !inputMessage.value.trim() && !inputImages.value.length);

/** Return what the message box holds, and empty it. */
function takeInput(): Draft {
  const draft = { text: inputMessage.value, images: inputImages.value };
  clearInput();
  return draft;
}

/** Put messages that were not sent back in front of what is in the message box. */
function giveBack(drafts: Draft[]) {
  const all = [...drafts, { text: inputMessage.value, images: inputImages.value }];
  inputMessage.value = all.map(draft => draft.text).filter(text => text.trim()).join('\n\n');
  inputImages.value = all.flatMap(draft => draft.images);
  autoResizeTextarea();
}

async function addPictures(files: File[]) {
  imageProblem.value = '';
  try {
    inputImages.value = await addImages(inputImages.value, files);
  } catch (error) {
    imageProblem.value = normalizeError(error);
  }
}

function pasteOrDrop(event: ClipboardEvent | DragEvent) {
  dropping.value = false;
  const files = imageFiles('clipboardData' in event ? event.clipboardData : event.dataTransfer);
  if (!files.length || contextQAMode.value) return;
  event.preventDefault();
  void addPictures(files);
}

function pickPictures(event: Event) {
  const input = event.target as HTMLInputElement;
  void addPictures([...(input.files ?? [])]);
  input.value = '';
}

async function loadNames() {
  const found = await getApi()?.get_design_names().catch(() => null);
  names.value = found?.success ? knownNames(found) : NO_NAMES;
}

/** Follow a click on a part or net that is named in the chat. */
async function followName(event: MouseEvent) {
  const name = clickedName(event.target);
  const api = getApi();
  if (!name || !api) return;
  const result = await trackedApiCall('show_in_kicad', [name.references, name.nets], () => api.show_in_kicad(name.references, name.nets));
  prov.setNotice(result.success ? null : { kind: 'error', text: result.error ?? 'KiCad could not show this.' });
}

const examplePrompts = [
  'Explain the schematic symbols for my current project',
  'Help me find a suitable footprint for a 0402 resistor',
  'Review my BOM for any missing components',
  'What are the DRC errors in my PCB?',
];

function insertExamplePrompt(prompt: string) {
  inputMessage.value = prompt;
  nextTick(() => {
    chatInputRef.value?.focus();
    autoResizeTextarea();
  });
}

// ---------------------------------------------------------------------------
// Session (history lives in the backend, per project)
// ---------------------------------------------------------------------------

function fromSessionMessage(m: SessionMessage): Message {
  const meta = m.meta || {};
  const msg: Message = {
    id: m.id || generateMessageId(),
    backendId: m.id,
    text: m.content || '',
    sender: m.role === 'user' ? 'user' : 'assistant',
    timestamp: m.timestamp ? new Date(m.timestamp) : new Date(),
    thinking: meta.thinking || undefined,
    toolHistory: meta.tool_history,
    parts: meta.parts,
    selection: meta.selection,
    plan: meta.plan,
    images: m.images,
    logId: meta.log_id ?? null,
    provider: meta.provider,
    model: meta.model,
    usage: meta.usage,
    cancelled: meta.cancelled || undefined,
    note: Boolean(m.ui_only && !meta.error && !meta.error_card),
  };
  if (meta.error_card) {
    msg.errorCard = { ...meta.error_card, provider: meta.provider, model: meta.model, logId: meta.log_id };
    msg.retryText = meta.retry_text;
  } else if (meta.error) {
    msg.errorCard = buildErrorCard(meta.error, { provider: meta.provider, model: meta.model, logId: meta.log_id });
  }
  return msg;
}

function mapSession(list: SessionMessage[]): Message[] {
  const mapped = list.map(fromSessionMessage);
  // Errors saved by the backend retry the user message that preceded them.
  let lastUserText = '';
  for (const m of mapped) {
    if (m.sender === 'user' && !m.note) lastUserText = m.text;
    else if (m.errorCard && !m.retryText) m.retryText = lastUserText;
  }
  return mapped;
}

/** Show the session the backend considers active (resumes the latest one). */
async function loadActiveSession() {
  if (startingStream.value || contextBusy.value) {
    pendingSessionReload = true;
    return;
  }
  const api = getApi();
  if (!api) return;
  try {
    const result = await api.get_active_session();
    if (result.success) {
      const run = liveRun && !liveRun.done ? liveRun : null;
      // A question that was just sent, or a reply in another chat, comes first.
      if (startingStream.value || (run && run.session_id !== result.session_id)) {
        pendingSessionReload = true;
        return;
      }
      exitContextQA();
      currentSessionId.value = result.session_id ?? null;
      editsAllowed.value = result.edits_allowed ?? false;
      messages.value = mapSession(result.messages ?? []);
      if (run) showRun(run); // only saved once it is done
      scrollToBottom();
    }
  } catch (e) {
    console.error('[ChatBox] get_active_session failed:', e);
  }
}

/** Persist a display-only bubble so it survives a reload. */
async function persistNote(msg: Message, meta?: Record<string, unknown>) {
  const api = getApi();
  if (!api) return;
  try {
    const result = await api.add_ui_note(msg.sender, msg.text, meta);
    if (result.success) msg.backendId = result.id ?? null;
  } catch {
    /* display-only; ignore */
  }
}

function pushNote(sender: 'user' | 'assistant', text: string): Message {
  const msg: Message = { id: generateMessageId(), text, sender, timestamp: new Date(), note: true };
  messages.value.push(msg);
  void persistNote(msg);
  return msg;
}

function clearMessages() {
  if (isLoading.value) return;
  if (!isConfirmingClear.value) {
    isConfirmingClear.value = true;
    return;
  }
  isConfirmingClear.value = false;
  messages.value = [];
  editsAllowed.value = false;
  // Start a fresh backend session; the old one stays in the history list.
  const api = getApi();
  if (api) {
    trackedApiCall('new_chat_session', [], () => api.new_chat_session())
      .catch((err) => console.error('[ChatBox] Failed to start new session:', err));
  }
}

function cancelClearConfirm() {
  isConfirmingClear.value = false;
}

async function openSessionsModal() {
  sessionMessage.value = '';
  const api = getApi();
  if (api) {
    try {
      const result = await trackedApiCall('get_sessions', [], () => api.get_sessions());
      if (result.success) {
        sessions.value = result.sessions ?? [];
        currentSessionId.value = result.current_session_id ?? currentSessionId.value;
      }
    } catch (e) {
      console.error('[UI] Failed to load sessions:', e);
    }
  }
  showSessionsModal.value = true;
}

async function resumeSession(sessionId: string) {
  const api = getApi();
  if (!api || isLoading.value) return;
  try {
    const result = await trackedApiCall('resume_session', [sessionId], () => api.resume_session(sessionId));
    if (result.success && result.messages) {
      exitContextQA();
      currentSessionId.value = sessionId;
      editsAllowed.value = result.edits_allowed ?? false;
      messages.value = mapSession(result.messages);
      scrollToBottom();
    }
  } catch (e) {
    console.error('[UI] Failed to resume session:', e);
  }
  showSessionsModal.value = false;
}

async function exportSession(sessionId: string) {
  const api = getApi();
  if (!api) return;
  try {
    const result = await trackedApiCall('save_session_export', [sessionId], () => api.save_session_export(sessionId));
    if (result.success) sessionMessage.value = `Saved to ${result.path}`;
    else if (!result.cancelled) sessionMessage.value = result.error || 'Export failed.';
  } catch (e) {
    sessionMessage.value = normalizeError(e);
  }
}

function formatSessionDate(iso: string): string {
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

// ---------------------------------------------------------------------------
// Debug / context helpers
// ---------------------------------------------------------------------------

/** Ask App.vue to focus the LLM activity panel on a log entry. */
function openLlmLogEntry(logId: string) {
  if (!logId) return;
  window.dispatchEvent(new CustomEvent('kiassist-open-llm-log', { detail: { logId } }));
}

function openSettings(provider?: string) {
  openModelSettings(provider);
}

// "Show context sent" modal state + loader.
const showContextSentModal = ref(false);
const contextSentLoading = ref(false);
const contextSentSystemPrompt = ref('');
const contextSentMessages = ref<Array<{ role: string; content: string }>>([]);
const contextSentToolNames = ref<string[]>([]);
const contextSentProvider = ref('');
const contextSentModel = ref('');

async function showContextSentFor(messageText: string) {
  const api = getApi();
  if (!api) return;
  showContextSentModal.value = true;
  contextSentLoading.value = true;
  try {
    const result = await trackedApiCall('dry_run_message', [messageText], () => api.dry_run_message(messageText));
    if (result.success) {
      contextSentSystemPrompt.value = result.system_prompt || '';
      contextSentMessages.value = result.messages || [];
      contextSentToolNames.value = result.tool_names || [];
      contextSentProvider.value = result.provider || '';
      contextSentModel.value = result.model || '';
    }
  } catch (e) {
    console.error('[ChatBox] dry_run_message failed:', e);
  } finally {
    contextSentLoading.value = false;
  }
}

/** Token-budget chip: most recent usage report and its model's window. */
const lastUsageMessage = computed<Message | undefined>(() => {
  for (let i = messages.value.length - 1; i >= 0; i--) {
    const u = messages.value[i].usage;
    if (u && Object.keys(u).length) return messages.value[i];
  }
  return undefined;
});

const usageTotalTokens = computed(() => {
  const u = lastUsageMessage.value?.usage ?? {};
  return (u.total_tokens as number | undefined)
    ?? ((u.input_tokens ?? 0) + (u.output_tokens ?? 0));
});

const contextWindowSize = computed<number>(() => {
  const reported = lastUsageMessage.value?.contextWindow;
  if (reported) return reported;
  const id = lastUsageMessage.value?.provider ?? selectedProvider.value;
  if (id === 'gemini') return 1_000_000;
  if (id === 'claude' || id === 'claude-code' || id === 'codex') return 200_000;
  if (id === 'openai') return 128_000;
  if (id === 'gemma4') return prov.gemmaServerStatus.value.n_ctx || 32_768;
  return 32_768;
});

const usagePercent = computed(() => {
  const total = usageTotalTokens.value;
  const window = contextWindowSize.value;
  if (!total || !window) return 0;
  return Math.min(100, Math.round((total / window) * 100));
});

// ---------------------------------------------------------------------------
// Streaming
// ---------------------------------------------------------------------------

/**
 * Build a structured ErrorCard from a backend error string + provider/model.
 * Recognised patterns produce an actionable title + body.
 */
function buildErrorCard(
  errorText: string,
  opts: { provider?: string; model?: string; logId?: string | null; retryable?: boolean } = {},
): ErrorCard {
  const err = (errorText || '').trim();
  const lower = err.toLowerCase();
  const provider = opts.provider || selectedProvider.value;
  const model = opts.model || selectedModel.value;
  const base = { provider, model, logId: opts.logId, retryable: opts.retryable ?? true };

  if (provider === 'claude-code' || provider === 'codex') {
    if (/is not (installed|signed in)|^kiassist needs/.test(lower)) {
      return { ...base, title: `${prov.providers.value.find(p => p.id === provider)?.name ?? provider} is not ready`, body: err, openSettingsFor: provider };
    }
    if (/\blimit\b/.test(lower) && !lower.includes('context')) {
      return { ...base, title: 'Usage limit reached', body: err, openSettingsFor: provider };
    }
  }
  if (lower.includes('model not downloaded') || lower.includes('no gemma model downloaded')) {
    return { ...base, title: 'Local model not downloaded', body: err + '\n\nDownload a model in Settings → Models & Keys.', openSettingsFor: 'gemma4' };
  }
  if (lower.includes('inference engine') || lower.includes('llama-server')) {
    return { ...base, title: 'Local inference engine problem', body: err, openSettingsFor: 'gemma4' };
  }
  if (lower.includes('context window') || lower.includes('context size')) {
    return { ...base, title: 'Prompt does not fit the context window', body: err, openSettingsFor: provider === 'gemma4' ? 'gemma4' : undefined };
  }
  if (lower.includes('no api key') || lower.includes('no ai provider configured')) {
    return { ...base, title: 'No API key configured', body: err, openSettingsFor: provider };
  }
  if (lower.includes('not reachable') || lower.includes('connection refused') || lower.includes('could not reach')) {
    return { ...base, title: 'Model server unreachable', body: err, openSettingsFor: provider };
  }
  return { ...base, title: 'Request failed', body: err || 'Unknown error' };
}

function sleep(ms: number) {
  return new Promise(resolve => setTimeout(resolve, ms));
}

/** Show the state of a run in its bubble. */
function copyRun(msg: Message, run: RunState) {
  msg.text = run.text;
  msg.thinking = run.thinking;
  msg.parts = run.parts;
  msg.toolHistory = run.tool_history;
  if (msg.activity !== run.activity) {
    msg.activity = run.activity;
    msg.activitySince = Date.now() - run.activity_ms;
  }
  const waits = run.approval ?? run.question;
  const isNewQuestion = waits && (msg.approval ?? msg.question)?.id !== waits.id;
  msg.approval = run.approval;
  msg.question = run.question;
  msg.plan = run.plan;
  corrections.value = run.done ? [] : run.corrections;
  if (isNewQuestion && !isScrolledUp.value) scrollToBottom();
  msg.logId = run.log_id;
  msg.contextWindow = run.context_window;
  msg.usage = run.usage;
}

const now = ref(Date.now());
const clock = setInterval(() => { if (isStreaming.value) now.value = Date.now(); }, 1_000);

function activitySeconds(msg: Message): number {
  return Math.max(0, Math.floor((now.value - (msg.activitySince ?? now.value)) / 1000));
}

/** What the assistant is doing besides its steps, with the time once it gets long. */
function activityText(msg: Message): string {
  if (!msg.activity || msg.toolHistory?.some(step => step.running)) return '';
  const seconds = activitySeconds(msg);
  return seconds >= 3 ? `${msg.activity}… (${seconds} s)` : `${msg.activity}…`;
}

/** A reply in order; chats of earlier versions only know its text and its tools. */
function partsOf(msg: Message): RunPart[] {
  if (msg.parts?.length) return msg.parts;
  const tools = (msg.toolHistory ?? []).map((_, index) => ({ type: 'tool' as const, index }));
  return msg.text ? [{ type: 'text', text: msg.text }, ...tools] : tools;
}

/** Drafts that this message put into the design. */
function placedDrafts(msg: Message): string[] {
  const placed = (msg.toolHistory ?? []).filter(entry => entry.name === 'kicad_place' && !entry.is_error);
  return [...new Set(placed.map(entry => String(entry.arguments.draft_id ?? '')))].filter(Boolean);
}

async function answerApproval(msg: Message, decision: ApprovalDecision, reason = '') {
  const api = getApi();
  if (!api || !msg.approval || !msg.streamId) return;
  const { id } = msg.approval;
  const { streamId } = msg;
  const result = await trackedApiCall(
    'respond_to_approval', [streamId, id, decision, reason],
    () => api.respond_to_approval(streamId, id, decision, reason),
  );
  // Ask again with a fresh card when the answer did not arrive.
  if (!result.success && msg.approval?.id === id) msg.approval = null;
}

async function answerQuestion(msg: Message, answer: RunAnswer): Promise<boolean> {
  const api = getApi();
  const { question, streamId } = msg;
  if (!api || !question || !streamId) return false;
  const result = await trackedApiCall('answer_question', [streamId, question.id, answer], () => api.answer_question(streamId, question.id, answer));
  if (!result.success) prov.setNotice({ kind: 'error', text: result.error ?? 'The answer did not arrive.' });
  return result.success;
}

/** The last message that shows a plan; a plan that goes on is shown once. */
const planShownAt = computed(() => {
  const last = new Map<string, number>();
  messages.value.forEach((message, index) => { if (message.plan) last.set(message.plan.title, index); });
  return new Set(last.values());
});

async function stopAllowingEdits() {
  const api = getApi();
  if (!api) return;
  const result = await trackedApiCall('set_edits_allowed', [false], () => api.set_edits_allowed(false));
  if (result.success) editsAllowed.value = false;
}

/** Show how a run ended. */
function finishBubble(msg: Message, run: RunState) {
  msg.isStreaming = false;
  msg.backendId = run.assistant_message_id;
  if (run.error) {
    msg.errorCard = buildErrorCard(run.error, { provider: run.provider, model: run.model, logId: run.log_id });
    msg.retryText = run.user_text;
  } else if (run.cancelled) {
    msg.cancelled = true;
  } else if (!run.text.trim()) {
    if (run.tool_history.length) {
      msg.parts = [...run.parts, { type: 'text', text: '_The model stopped without a closing text._' }];
    } else if (run.thinking.trim()) {
      msg.text = '_The model returned only reasoning — see "Thoughts" above._';
      msg.parts = undefined;
    } else {
      msg.errorCard = {
        title: 'No response received',
        body: 'The model returned no text, no reasoning and no tool activity. This usually means the provider closed the stream early.',
        provider: run.provider,
        model: run.model,
        logId: run.log_id,
        retryable: true,
      };
      msg.retryText = run.user_text;
    }
  }
}

/** The run shown right now, whichever window started it. */
let liveRun: RunState | null = null;

/** Return the bubble of *run*; adds it, with the question, when it is new. */
function bubbleOf(run: RunState): Message {
  const known = messages.value.find(m => m.streamId === run.stream_id || (run.assistant_message_id && m.backendId === run.assistant_message_id));
  if (known) return known;
  if (run.replaces) {
    const from = messages.value.findIndex(m => m.backendId === run.replaces);
    if (from >= 0) messages.value.splice(from);
  }
  let question = messages.value.find(m => m.sender === 'user' && m.backendId === run.user_message_id);
  // This window shows its own question before the backend knows it.
  question ??= messages.value.find(m => m.sender === 'user' && !m.backendId && !m.note && m.text === run.user_text);
  if (!question) {
    messages.value.push({ id: generateMessageId(), text: run.user_text, images: run.images, sender: 'user', timestamp: new Date() });
    question = messages.value[messages.value.length - 1];
  }
  question.backendId = run.user_message_id;
  question.selection = run.selection || undefined;
  messages.value.push({
    id: generateMessageId(),
    text: '',
    sender: 'assistant',
    timestamp: new Date(),
    isStreaming: true,
    streamId: run.stream_id,
    provider: run.provider,
    model: run.model,
  });
  return messages.value[messages.value.length - 1];
}

function showRun(run: RunState) {
  liveRun = run;
  currentSessionId.value = run.session_id;
  const bubble = bubbleOf(run);
  copyRun(bubble, run);
  if (!run.done) {
    activeStreamId.value = run.stream_id;
    return;
  }
  finishBubble(bubble, run);
  void afterRun(run);
}

async function afterRun(run: RunState) {
  logApi('run', [run.stream_id], {
    error: run.error, cancelled: run.cancelled, text_len: run.text.length, tools: run.tool_history.length, usage: run.usage,
  }, 0, !run.error);
  if (activeStreamId.value === run.stream_id) activeStreamId.value = null;
  // What the model did not get any more is not lost.
  const left = run.corrections.map(correction => sentCorrections.get(correction.id)).filter(draft => draft !== undefined);
  sentCorrections.clear();
  if (left.length) giveBack(left);
  void loadNames();
  if (isLoading.value) return;
  if (pendingSessionReload) {
    pendingSessionReload = false;
    await loadActiveSession();
  }
  await processQueue();
}

function handleEvent(event: BackendEvent) {
  switch (event.type) {
    case 'state':
      // First contact, or contact again: a reply may have started or ended since.
      editsAllowed.value = event.edits_allowed;
      void loadNames();
      if (event.run && (!event.run.done || activeStreamId.value === event.run.stream_id)) showRun(event.run);
      else if (activeStreamId.value) {
        activeStreamId.value = null;
        void loadActiveSession();
      }
      break;
    case 'run_started':
    case 'run_finished':
      showRun(event.run);
      break;
    case 'project':
      queue.value = [];
      void loadNames();
      void loadActiveSession();
      break;
    case 'session':
      if (event.session_id !== currentSessionId.value) void loadActiveSession();
      break;
    case 'edits_allowed':
      if (event.session_id === currentSessionId.value) editsAllowed.value = event.allowed;
      break;
    default:
      if (!liveRun) return;
      applyEvent(liveRun, event);
      if ('stream_id' in event && event.stream_id === liveRun.stream_id) copyRun(bubbleOf(liveRun), liveRun);
  }
}

// From the start: an event that is missed does not come again.
const stopEvents = onEvent(handleEvent);

function pushErrorBubble(error: string, retryText: string, provider?: string, model?: string) {
  messages.value.push({
    id: generateMessageId(),
    text: '',
    sender: 'assistant',
    timestamp: new Date(),
    errorCard: buildErrorCard(error, { provider, model }),
    retryText,
  });
}

/**
 * Show the user's message and stream a reply.
 *
 * @param replaceFromId  history entry to rewind to first (regenerate / edit /
 *                       retry), so the model never sees superseded turns.
 */
async function sendUserMessage(
  text: string, replaceFromId: string | null = null, selection: KiCadSelection | null = null, images: string[] = [],
) {
  if (!text.trim() && !images.length) return;
  const userMsg: Message = { id: generateMessageId(), text, images, sender: 'user', timestamp: new Date() };
  messages.value.push(userMsg);
  scrollToBottom();

  // They may have signed in since.
  if (!providerReady.value && currentProviderInfo.value?.agent) await prov.refreshProviderModels(selectedProvider.value);
  if (!providerReady.value) {
    messages.value.push({
      id: generateMessageId(),
      text: '',
      sender: 'assistant',
      timestamp: new Date(),
      errorCard: {
        title: `${currentProviderInfo.value?.name ?? selectedProvider.value} is not ready`,
        body: providerNotReadyReason.value,
        provider: selectedProvider.value,
        model: selectedModel.value,
        openSettingsFor: selectedProvider.value,
        retryable: true,
      },
      retryText: text,
    });
    return;
  }

  const api = getApi();
  if (!api) {
    pushErrorBubble('Application backend not available. Please restart the application.', text);
    return;
  }

  startingStream.value = true;
  try {
    const start = await trackedApiCall(
      'start_stream_message', [text, rawMode.value, replaceFromId, `${images.length} pictures`],
      () => api.start_stream_message(text, null, rawMode.value, replaceFromId, selection, images),
    );
    if (!start.success) {
      if (start.code === 'busy') {
        // Another response is still finishing; send this one right after.
        messages.value.splice(messages.value.indexOf(userMsg), 1);
        queue.value = [{ text, images }, ...queue.value];
        return;
      }
      pushErrorBubble(start.error || 'Unknown error', text, start.provider, start.model);
      return;
    }
    // The reply arrives with the "run_started" event.
  } catch (error) {
    pushErrorBubble(normalizeError(error), text);
  } finally {
    startingStream.value = false;
  }
}

async function sendMessage() {
  if (contextQAMode.value) {
    if (inputMessage.value.trim()) await handleContextAnswer();
    return;
  }
  if (inputEmpty.value) return;
  const { text, images } = takeInput();
  await sendUserMessage(text, null, null, images);
}

/** Add something to the running reply.  The model gets it with its next step. */
async function addToReply() {
  const api = getApi();
  if (inputEmpty.value || !api) return;
  const draft = takeInput();
  const result = await trackedApiCall(
    'correct_stream', [draft.text, `${draft.images.length} pictures`], () => api.correct_stream(draft.text, null, draft.images),
  ).catch(error => ({ success: false, error: normalizeError(error), code: '', correction_id: '' }));
  if (result.success) {
    sentCorrections.set(result.correction_id ?? '', draft);
  } else if (result.code === 'finished') {
    queue.value = [...queue.value, draft];
    await processQueue();
  } else {
    giveBack([draft]);
    prov.setNotice({ kind: 'error', text: result.error ?? 'This could not be added.' });
  }
}

/** Take back what the model has not got yet. */
async function withdrawCorrection(correction: Correction) {
  const api = getApi();
  if (!api) return;
  const result = await trackedApiCall('withdraw_correction', [correction.id], () => api.withdraw_correction(correction.id));
  if (!result.success) prov.setNotice({ kind: 'info', text: 'The assistant has this message already.' });
}

/** Interrupt the current response and continue with a new instruction. */
async function steerMessage() {
  const text = inputMessage.value.trim();
  const api = getApi();
  if (!text || !isStreaming.value || !api) return;
  clearInput();
  messages.value.push({ id: generateMessageId(), text, sender: 'user', timestamp: new Date() });

  startingStream.value = true;
  try {
    const result = await trackedApiCall('steer_stream', [text], () => api.steer_stream(text));
    if (!result.success) {
      pushErrorBubble(result.error || 'Could not redirect the model.', text);
      return;
    }
  } catch (error) {
    pushErrorBubble(normalizeError(error), text);
  } finally {
    startingStream.value = false;
  }
}

/** Stop the current response (the partial reply is kept). */
async function stopStreaming() {
  const api = getApi();
  if (!api || !activeStreamId.value) return;
  await trackedApiCall('cancel_stream', [activeStreamId.value], () => api.cancel_stream(activeStreamId.value));
}

function queueMessage() {
  if (inputEmpty.value) return;
  queue.value = [...queue.value, takeInput()];
}

async function processQueue() {
  const [next, ...rest] = queue.value;
  if (!next || isLoading.value) return;
  queue.value = rest;
  await sendUserMessage(next.text, null, null, next.images);
}

// ---------------------------------------------------------------------------
// Regenerate / edit / retry (all rewind the backend history first)
// ---------------------------------------------------------------------------

/** Remove messages from *index* on and resend *text*, rewinding the backend. */
async function resendFrom(index: number, text: string) {
  const replaceFromId =
    messages.value.slice(index).find(m => m.backendId)?.backendId ?? null;
  const images = messages.value[index]?.images ?? [];
  messages.value.splice(index);
  await sendUserMessage(text, replaceFromId, null, images);
}

function precedingUserIndex(index: number): number {
  for (let i = index - 1; i >= 0; i--) {
    const m = messages.value[i];
    if (m.sender === 'user' && !m.note) return i;
  }
  return -1;
}

async function regenerateMessage(messageIndex: number) {
  const msg = messages.value[messageIndex];
  if (!msg || msg.sender !== 'assistant' || isLoading.value) return;
  const u = precedingUserIndex(messageIndex);
  if (u < 0) return;
  await resendFrom(u, messages.value[u].text);
}

async function retryFromErrorCard(messageId: string) {
  if (isLoading.value) return;
  const idx = messages.value.findIndex(m => m.id === messageId);
  const msg = messages.value[idx];
  if (!msg?.retryText) return;
  const u = precedingUserIndex(idx);
  if (u >= 0 && messages.value[u].text === msg.retryText) {
    await resendFrom(u, msg.retryText);
  } else {
    await resendFrom(idx, msg.retryText);
  }
}

function startEdit(messageId: string, text: string) {
  editingMessageId.value = messageId;
  editingText.value = text;
}

function cancelEdit() {
  editingMessageId.value = null;
  editingText.value = '';
}

async function saveEdit(messageIndex: number) {
  const msg = messages.value[messageIndex];
  if (!msg || msg.sender !== 'user' || isLoading.value) return;
  const newText = editingText.value.trim();
  if (!newText) return;
  cancelEdit();
  await resendFrom(messageIndex, newText);
}

// ---------------------------------------------------------------------------
// Keyboard / clipboard
// ---------------------------------------------------------------------------

function handleKeyPress(event: KeyboardEvent) {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    if (contextQAMode.value) {
      if (!contextBusy.value) sendMessage();
    } else if (isStreaming.value) {
      // While streaming: Ctrl+Enter = steer, plain Enter = add to the reply
      if (event.ctrlKey) steerMessage();
      else addToReply();
    } else if (!isLoading.value) {
      sendMessage();
    }
  }
}

function handleGlobalKeydown(e: KeyboardEvent) {
  if (e.key !== 'Escape') return;
  if (showContextSentModal.value) {
    showContextSentModal.value = false;
    e.preventDefault();
  } else if (showSessionsModal.value) {
    showSessionsModal.value = false;
    e.preventDefault();
  } else if (isConfirmingClear.value) {
    cancelClearConfirm();
    e.preventDefault();
  }
}

function messageCopyText(m: Message): string {
  if (!m.text.trim() && m.errorCard) return `[Error] ${m.errorCard.title}\n${m.errorCard.body}`;
  return m.text;
}

async function copyMessage(message: Message) {
  try {
    const senderLabel = message.sender === 'user' ? 'User' : 'Assistant';
    const formatted = `[${message.timestamp.toLocaleString()}] ${senderLabel}:\n${messageCopyText(message)}`;
    await navigator.clipboard.writeText(formatted);
    copiedMessageId.value = message.id;
    setTimeout(() => { copiedMessageId.value = null; }, 2000);
  } catch (error) {
    console.error('Failed to copy message:', error);
  }
}

async function copyChatHistory() {
  try {
    const history = messages.value
      .map(m => `[${m.timestamp.toLocaleString()}] ${m.sender === 'user' ? 'User' : 'Assistant'}:\n${messageCopyText(m)}`)
      .join('\n\n---\n\n');
    await navigator.clipboard.writeText(history);
    copiedChatHistory.value = true;
    setTimeout(() => { copiedChatHistory.value = false; }, 2000);
  } catch (error) {
    console.error('Failed to copy chat history:', error);
  }
}

// ---------------------------------------------------------------------------
// Context lifecycle Q&A via chat
// ---------------------------------------------------------------------------

/** Start context Q&A mode: inject the first question as an assistant message. */
function startContextQA(questions: ContextQuestion[]) {
  if (!questions.length) return;
  contextCancelled = false;
  contextQAMode.value = true;
  contextQAQuestions.value = questions;
  contextQAIndex.value = 0;
  contextQASuggestions.value = [];
  pushNote(
    'assistant',
    `I'm building your project context. I have **${questions.length}** question${questions.length > 1 ? 's' : ''} to help me understand your project.\n\nAnswer each one, pick a suggestion, or press **Skip** to leave it out of the requirements.`,
  );
  showNextContextQuestion();
  scrollToBottom();
}

function showNextContextQuestion() {
  const idx = contextQAIndex.value;
  if (idx >= contextQAQuestions.value.length) return;
  const total = contextQAQuestions.value.length;
  const q = contextQAQuestions.value[idx];
  const qText = typeof q === 'string' ? q : q.question;
  pushNote('assistant', `**Question ${idx + 1} of ${total}:**\n\n${qText}`);
  contextQASuggestions.value = (typeof q === 'string' ? [] : q.suggestions) ?? [];
  scrollToBottom();
}

function skipContextQuestion() {
  handleContextAnswer('__SKIP__');
}

function normalizeQuestions(raw: unknown[]): ContextQuestion[] {
  return raw.map((q: any) => (typeof q === 'string' ? { question: q, suggestions: [] } : q));
}

async function handleContextAnswer(overrideAnswer?: string) {
  const answerText = overrideAnswer ?? inputMessage.value.trim();
  if (!answerText || contextBusy.value) return;
  const isSkip = answerText === '__SKIP__';
  contextQASuggestions.value = [];
  pushNote('user', isSkip ? '*Skipped*' : answerText);
  clearInput();

  contextBusy.value = true;
  try {
    const api = getApi();
    if (!api) throw new Error('Backend not available');
    const result = await api.submit_context_answer(answerText);
    if (!result.success) {
      pushNote('assistant', `Error: ${result.error || 'Failed to submit answer'}`);
      return;
    }
    contextQAIndex.value = result.current_question_index ?? contextQAIndex.value + 1;
    if (result.state === 'questioning') {
      contextQAQuestions.value = normalizeQuestions(result.questions ?? contextQAQuestions.value);
      showNextContextQuestion();
    } else if (result.state === 'extracting' || result.state === 'refining') {
      pushNote('assistant', 'Thanks! Analyzing your project to generate follow-up questions…');
      await pollContextFinalization();
    } else if (result.state === 'generating') {
      pushNote('assistant', 'All questions answered! Generating requirements and synthesized context…');
      await pollContextFinalization();
    } else if (result.state === 'done') {
      finishContextQA(result);
    }
  } catch (e) {
    pushNote('assistant', `Error: ${normalizeError(e)}`);
  } finally {
    contextBusy.value = false;
    scrollToBottom();
  }
}

/** Wait for the background context step; no time limit (local models can be slow). */
async function pollContextFinalization() {
  const api = getApi();
  if (!api) return;
  const started = Date.now();
  const progress = pushNote('assistant', '_Working…_');
  let failures = 0;
  while (!unmounted && !contextCancelled) {
    await sleep(1000);
    progress.text = `_Working… ${Math.round((Date.now() - started) / 1000)}s_`;
    let st;
    try {
      st = await api.get_context_lifecycle_state();
      failures = 0;
    } catch {
      if (++failures >= 10) {
        pushNote('assistant', 'Lost contact with the backend while building the context.');
        exitContextQA();
        return;
      }
      continue;
    }
    if (st.state === 'done') {
      progress.text = '_Done._';
      finishContextQA(st);
      return;
    }
    if (st.state === 'questioning') {
      progress.text = '_Done._';
      contextQAQuestions.value = normalizeQuestions(st.questions ?? []);
      contextQAIndex.value = st.current_question_index ?? 0;
      pushNote('assistant', `The model has **${contextQAQuestions.value.length - contextQAIndex.value}** additional question(s):`);
      showNextContextQuestion();
      scrollToBottom();
      return;
    }
    if (st.state === 'idle') {
      progress.text = '_Stopped._';
      pushNote('assistant', st.error ? `Context generation failed: ${st.error}` : 'Context generation stopped.');
      exitContextQA();
      return;
    }
  }
}

/** Abandon the context Q&A (also stops the backend step). */
async function cancelContextQA() {
  contextCancelled = true;
  exitContextQA();
  try {
    await getApi()?.cancel_context_lifecycle();
  } catch {
    /* ignore */
  }
  pushNote('assistant', 'Context building cancelled.');
}

function finishContextQA(result: any) {
  exitContextQA();
  let summary = '**Context generation complete!**\n\n';
  if (result.requirements) summary += '### Requirements\n\n' + result.requirements + '\n\n';
  if (result.synthesized_context) summary += '### Synthesized Context\n\n' + result.synthesized_context;
  pushNote('assistant', summary);
  scrollToBottom();
}

function exitContextQA() {
  contextQAMode.value = false;
  contextQAQuestions.value = [];
  contextQAIndex.value = 0;
  contextQASuggestions.value = [];
}

function selectContextSuggestion(suggestion: string) {
  handleContextAnswer(suggestion);
}

/** Insert text into the chat input (called externally). */
/** Ask something from elsewhere in the window; after the running reply if there is one. */
async function ask(text: string) {
  exitContextQA();
  if (isLoading.value) queue.value = [...queue.value, { text, images: [] }];
  else await sendUserMessage(text);
}

function insertText(text: string) {
  inputMessage.value = text;
  nextTick(() => chatInputRef.value?.focus());
}

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

watch(() => messages.value.length, () => { if (!isScrolledUp.value) scrollToBottom(); });
watch(() => {
  const last = messages.value[messages.value.length - 1];
  return last?.text?.length ?? 0;
}, () => { if (!isScrolledUp.value) scrollToBottom(); });

onMounted(async () => {
  // Chat history now lives in the backend (per project); drop the old
  // global localStorage copy so it can't resurface.
  try { localStorage.removeItem(LEGACY_STORAGE_KEY); } catch { /* ignore */ }
  nextTick(() => {
    chatInputRef.value?.focus();
    messagesContainer.value?.addEventListener('scroll', handleScroll, { passive: true });
  });
  document.addEventListener('keydown', handleGlobalKeydown);
  if (await waitForApi(10_000)) {
    await prov.loadProviders();
    void prov.loadGemmaModels();
    await loadActiveSession();
  }
});

onBeforeUnmount(() => {
  unmounted = true;
  stopEvents();
  messagesContainer.value?.removeEventListener('scroll', handleScroll);
  document.removeEventListener('keydown', handleGlobalKeydown);
  clearInterval(clock);
});

defineExpose({ ask, insertText, startContextQA, exitContextQA, contextQAMode });
</script>

<template>
  <div class="chat-container">
    <!-- Sessions Modal -->
    <div v-if="showSessionsModal" class="modal-overlay" @click.self="showSessionsModal = false">
      <div class="modal-content modal-wide" role="dialog" aria-label="Conversation Sessions">
        <div class="modal-header-row">
          <h3>Conversations</h3>
          <button class="modal-close-btn" @click="showSessionsModal = false" title="Close">
            <span class="material-icons">close</span>
          </button>
        </div>
        <p class="settings-hint">Conversations are saved with the selected project.</p>
        <div v-if="sessions.length === 0" class="sessions-empty">
          No saved conversations yet.
        </div>
        <div v-else class="sessions-list">
          <div
            v-for="session in sessions"
            :key="session.session_id"
            :class="['session-item', { 'session-current': session.session_id === currentSessionId }]"
          >
            <div class="session-info">
              <span class="session-title">{{ session.title || session.session_id.substring(0, 8) + '…' }}</span>
              <span class="session-date">
                {{ formatSessionDate(session.last_at || session.started_at) }} · {{ session.message_count }} messages
                <template v-if="session.session_id === currentSessionId"> · current</template>
              </span>
            </div>
            <div class="session-actions">
              <button
                @click="resumeSession(session.session_id)"
                class="btn-primary btn-sm"
                :disabled="isLoading || session.session_id === currentSessionId"
              >Open</button>
              <button @click="exportSession(session.session_id)" class="btn-secondary btn-sm">Export</button>
            </div>
          </div>
        </div>
        <p v-if="sessionMessage" class="settings-hint">{{ sessionMessage }}</p>
        <div class="modal-actions">
          <button @click="showSessionsModal = false" class="btn-secondary">Close</button>
        </div>
      </div>
    </div>

    <div class="chat-header">
      <div class="header-controls">
        <!-- Compact model summary -->
        <button class="model-summary-btn" @click="openSettings()" title="Change model settings">
          <span class="provider-status-dot" :class="providerReady ? 'ready' : 'unavailable'"></span>
          <span class="material-icons model-summary-icon">smart_toy</span>
          <span class="model-summary-text">
            {{ currentProviderInfo?.name ?? 'AI' }}
            <span class="model-summary-name">{{ modelLabel(selectedProvider, selectedModel) }}</span>
          </span>
        </button>
        <button
          v-if="secondaryProviderInfo && (selectedSecondaryProvider !== selectedProvider || selectedSecondaryModel !== selectedModel)"
          class="model-summary-btn secondary-model-summary"
          @click="openSettings(selectedSecondaryProvider)"
          :title="`Quick model: ${secondaryProviderInfo?.name} / ${selectedSecondaryModel}`"
        >
          <span class="provider-status-dot" :class="secondaryProviderInfo?.ready ? 'ready' : 'unavailable'"></span>
          <span class="model-summary-text">
            <span class="secondary-label">Quick</span>
            <span class="model-summary-name">{{ modelLabel(selectedSecondaryProvider, selectedSecondaryModel) }}</span>
          </span>
        </button>
        <div class="header-spacer"></div>
        <button v-if="messages.length > 0" @click="copyChatHistory" class="icon-btn" :title="copiedChatHistory ? 'Copied!' : 'Copy chat history'" :aria-label="copiedChatHistory ? 'Copied!' : 'Copy chat history'">
          <span class="material-icons">{{ copiedChatHistory ? 'check' : 'copy_all' }}</span>
        </button>
        <template v-if="messages.length > 0 && !isLoading">
          <template v-if="isConfirmingClear">
            <span class="clear-confirm-label">Start a new chat?</span>
            <button @click="clearMessages" class="icon-btn icon-btn-danger" title="Confirm" aria-label="Confirm new chat">
              <span class="material-icons">check</span>
            </button>
            <button @click="cancelClearConfirm" class="icon-btn" title="Cancel" aria-label="Cancel">
              <span class="material-icons">close</span>
            </button>
          </template>
          <button v-else @click="clearMessages" class="icon-btn" title="New chat (the current one stays in history)" aria-label="New chat">
            <span class="material-icons">add_comment</span>
          </button>
        </template>
        <button @click="openSessionsModal" class="icon-btn" title="Conversation history" aria-label="Conversation history">
          <span class="material-icons">history</span>
        </button>
        <button @click="openSettings()" class="icon-btn" title="Settings" aria-label="Settings">
          <span class="material-icons">settings</span>
        </button>
      </div>
    </div>

    <div class="messages-wrapper">
      <div class="chat-messages" ref="messagesContainer" @click="followName">
      <div v-if="messages.length === 0" class="welcome-message">
        <span class="material-icons welcome-icon">smart_toy</span>
        <p>Welcome to KiAssist!</p>
        <template v-if="needsSetup">
          <p class="hint">No AI provider is ready yet. Choose how you'd like to get started:</p>
          <div class="onboarding-actions">
            <button v-for="info in readyAgents" :key="info.id" class="btn-primary onboarding-btn" @click="prov.setProvider(info.id)">
              <span class="material-icons">terminal</span>
              Use {{ info.name }} ({{ info.agent?.account }})
            </button>
            <button v-if="!readyAgents.length" class="btn-secondary onboarding-btn" @click="openSettings('claude-code')">
              <span class="material-icons">terminal</span>
              Use a Claude or ChatGPT subscription
            </button>
            <button class="onboarding-btn" :class="readyAgents.length ? 'btn-secondary' : 'btn-primary'" @click="openSettings('gemma4')">
              <span class="material-icons">download</span>
              Run a model on this computer
            </button>
            <button class="btn-secondary onboarding-btn" @click="openSettings('gemini')">
              <span class="material-icons">key</span>
              Add a cloud API key
            </button>
            <button class="btn-secondary onboarding-btn" @click="openSettings('local')">
              <span class="material-icons">dns</span>
              Connect to Ollama / LM Studio
            </button>
          </div>
        </template>
        <template v-else>
          <p class="hint">Ask me anything about KiCAD or PCB design. Powered by {{ currentProviderInfo?.name ?? 'AI' }}.</p>
          <div class="example-prompts">
            <p class="example-prompts-label">Try asking:</p>
            <button
              v-for="prompt in examplePrompts"
              :key="prompt"
              class="example-prompt-btn"
              @click="insertExamplePrompt(prompt)"
            >{{ prompt }}</button>
          </div>
        </template>
      </div>

      <div
        v-for="(message, index) in messages"
        :key="message.id"
        :class="['message', message.sender, { 'message-note': message.note }]"
      >
        <div class="message-content">
          <!-- Editing mode -->
          <div v-if="editingMessageId === message.id" class="edit-area">
            <textarea v-model="editingText" class="edit-textarea" rows="3" aria-label="Edit message"></textarea>
            <div class="edit-actions">
              <button @click="saveEdit(index)" class="btn-primary btn-sm" :disabled="isLoading">Save &amp; Resend</button>
              <button @click="cancelEdit" class="btn-secondary btn-sm">Cancel</button>
            </div>
          </div>
          <!-- Normal display -->
          <template v-else>
            <details
              v-if="message.thinking && message.sender === 'assistant'"
              class="thinking-block"
              :open="message.isStreaming || !(message.text || '').trim()"
            >
              <summary class="thinking-summary">
                <span class="material-icons thinking-icon">psychology</span>
                <span>{{ message.isStreaming ? 'Thinking...' : 'Thoughts' }}</span>
                <span v-if="message.isStreaming" class="thinking-pulse"></span>
              </summary>
              <div class="thinking-content" v-html="renderMarkdown(message.thinking)"></div>
            </details>

            <div
              v-if="message.errorCard && message.sender === 'assistant'"
              class="error-card"
              role="alert"
            >
              <div class="error-card-header">
                <span class="material-icons error-card-icon">error_outline</span>
                <span class="error-card-title">{{ message.errorCard.title }}</span>
              </div>
              <div v-if="message.errorCard.provider || message.errorCard.model" class="error-card-meta">
                {{ message.errorCard.provider }} / {{ message.errorCard.model }}
              </div>
              <div class="error-card-body" v-html="renderMarkdown(message.errorCard.body)"></div>
              <div class="error-card-actions">
                <button
                  v-if="message.errorCard.openSettingsFor"
                  class="btn-primary btn-sm"
                  @click="openSettings(message.errorCard.openSettingsFor)"
                >Open Settings</button>
                <button
                  v-if="message.errorCard.retryable && message.retryText"
                  class="btn-secondary btn-sm"
                  @click="retryFromErrorCard(message.id)"
                  :disabled="isLoading"
                >Retry</button>
                <button
                  v-if="message.errorCard.logId"
                  class="btn-secondary btn-sm"
                  @click="openLlmLogEntry(message.errorCard.logId!)"
                >View log</button>
              </div>
            </div>

            <div
              v-if="message.sender === 'assistant' && message.isStreaming && !partsOf(message).length && !message.errorCard"
              class="streaming-stub"
            >
              <span v-if="message.provider" class="model-badge">
                {{ message.provider }} / {{ modelLabel(message.provider, message.model) || '?' }}
              </span>
              <span v-if="activityText(message)" class="tool-activity-label">{{ activityText(message) }}</span>
              <span v-else class="tool-activity-label muted">Waiting for response…</span>
            </div>

            <template v-if="message.sender === 'assistant'">
              <template v-for="(part, partIndex) in partsOf(message)" :key="partIndex">
                <MessageText v-if="part.type === 'text'" class="markdown-content" :text="part.text" :names="names" />
                <div v-else-if="part.type === 'user'" class="added-text">You added: {{ part.text }}</div>
                <div v-else-if="part.type === 'note'" class="added-note">{{ part.text }}</div>
                <ToolStep
                  v-else-if="part.type === 'tool' && message.toolHistory?.[part.index]"
                  :step="message.toolHistory[part.index]" :seconds="activitySeconds(message)"
                />
              </template>
            </template>
            <template v-else>
              <div v-if="message.images?.length" class="pictures">
                <img v-for="(image, imageIndex) in message.images" :key="imageIndex" :src="image" :alt="`Picture ${imageIndex + 1}`">
              </div>
              <MessageText v-if="message.text" :text="message.text" user />
              <div v-if="message.selection" class="message-selection">Selected in KiCad: {{ message.selection }}</div>
            </template>

            <PlacedDraft v-for="id in placedDrafts(message)" :key="id" :draft-id="id" />

            <ApprovalCard
              v-if="message.isStreaming && message.approval"
              :request="message.approval"
              @answer="(decision, reason) => answerApproval(message, decision, reason)"
            />
            <AskingCard
              v-if="message.isStreaming && message.question"
              :key="message.question.id" :question="message.question" :send="answer => answerQuestion(message, answer)"
            />
            <PlanProgress v-if="message.plan?.agreed && planShownAt.has(index)" :plan="message.plan" />

            <div class="message-footer">
              <span class="message-time">{{ message.timestamp.toLocaleTimeString() }}</span>
              <span v-if="message.cancelled" class="cancelled-badge" title="You stopped this response">stopped</span>
              <span
                v-if="message.sender === 'assistant' && message.provider && !message.isStreaming"
                class="model-badge"
                :title="`Generated by ${message.provider} / ${message.model}`"
              >{{ message.provider }} / {{ modelLabel(message.provider, message.model) }}</span>
              <button
                v-if="message.sender === 'assistant' && message.logId && !message.isStreaming"
                class="log-link"
                @click="openLlmLogEntry(message.logId!)"
                title="Open in LLM log"
              >🪵 log</button>
              <span v-if="message.isStreaming" class="streaming-indicator">
                <span class="streaming-dot"></span>
                <span v-if="activityText(message)" class="tool-activity-label">{{ activityText(message) }}</span>
              </span>
              <div class="message-actions" v-if="!message.note">
                <button
                  @click="copyMessage(message)"
                  class="action-btn"
                  :title="copiedMessageId === message.id ? 'Copied!' : 'Copy'"
                >
                  <span class="material-icons">{{ copiedMessageId === message.id ? 'check' : 'content_copy' }}</span>
                </button>
                <button
                  v-if="message.sender === 'assistant' && !message.isStreaming && !message.errorCard"
                  @click="regenerateMessage(index)"
                  class="action-btn"
                  title="Regenerate"
                  :disabled="isLoading"
                >
                  <span class="material-icons">refresh</span>
                </button>
                <button
                  v-if="message.sender === 'user'"
                  @click="startEdit(message.id, message.text)"
                  class="action-btn"
                  title="Edit and resend"
                  :disabled="isLoading"
                >
                  <span class="material-icons">edit</span>
                </button>
                <button
                  v-if="message.sender === 'user'"
                  @click="showContextSentFor(message.text)"
                  class="action-btn"
                  title="Show context that would be sent for this message"
                >
                  <span class="material-icons">insights</span>
                </button>
              </div>
            </div>
          </template>
        </div>
      </div>

      <div v-if="startingStream && !messages.some(m => m.isStreaming)" class="loading-indicator">
        <div class="typing-dots">
          <span></span>
          <span></span>
          <span></span>
        </div>
      </div>
    </div>

    <button
      v-if="isScrolledUp"
      class="scroll-to-bottom-btn"
      @click="scrollToBottom"
      title="Scroll to bottom"
      aria-label="Scroll to latest message"
    >
      <span class="material-icons">arrow_downward</span>
    </button>
    </div>

    <div v-if="notice" :class="['notice-banner', `notice-${notice.kind}`]" role="status">
      <span class="material-icons">{{ notice.kind === 'error' ? 'error_outline' : 'info' }}</span>
      <span class="notice-text">{{ notice.text }}</span>
      <button class="notice-close" @click="prov.setNotice(null)" title="Dismiss">
        <span class="material-icons">close</span>
      </button>
    </div>

    <div v-for="correction in corrections" :key="correction.id" class="queued-banner">
      <span class="material-icons queued-icon">subdirectory_arrow_right</span>
      <span class="queued-text">With the next step: {{ correction.text || 'Picture' }}</span>
      <button class="queued-cancel" @click="withdrawCorrection(correction)" title="Take it back" aria-label="Take it back">
        <span class="material-icons">close</span>
      </button>
    </div>
    <div v-for="(queued, queuedIndex) in queue" :key="`queued-${queuedIndex}`" class="queued-banner">
      <span class="material-icons queued-icon">schedule</span>
      <span class="queued-text">After this response: {{ queued.text || 'Picture' }}</span>
      <button
        class="queued-cancel" title="Remove from the queue" aria-label="Remove from the queue"
        @click="queue = queue.filter(entry => entry !== queued)"
      >
        <span class="material-icons">close</span>
      </button>
    </div>

    <div
      class="chat-input" :class="{ dropping }"
      @paste="pasteOrDrop" @drop="pasteOrDrop" @dragover.prevent="dropping = !contextQAMode" @dragleave="dropping = false"
    >
      <div
        v-if="usageTotalTokens > 0"
        class="usage-chip"
        :class="{ warn: usagePercent >= 80 }"
        :title="`Last turn used ${usageTotalTokens.toLocaleString()} of ${contextWindowSize.toLocaleString()} tokens`"
      >
        <span class="usage-chip-bar">
          <span class="usage-chip-bar-fill" :style="{ width: usagePercent + '%' }"></span>
        </span>
        <span class="usage-chip-label">
          {{ usageTotalTokens.toLocaleString() }} / {{ contextWindowSize.toLocaleString() }} tok ({{ usagePercent }}%)
          <span v-if="usagePercent >= 80"> — context near limit</span>
        </span>
      </div>
      <!-- Context Q&A answer card (suggestions + custom input in one area) -->
      <div v-if="contextQAMode" class="context-answer-card">
        <div v-if="contextQASuggestions.length > 0" class="context-suggestions">
          <button
            v-for="(suggestion, i) in contextQASuggestions"
            :key="i"
            class="suggestion-chip"
            :disabled="contextBusy"
            @click="selectContextSuggestion(suggestion)"
            :title="suggestion"
          >{{ suggestion }}</button>
        </div>
        <div class="context-custom-input">
          <textarea
            ref="chatInputRef"
            v-model="inputMessage"
            @keypress="handleKeyPress"
            @input="autoResizeTextarea"
            placeholder="Type your own answer..."
            aria-label="Your answer"
            rows="2"
          />
          <button @click="skipContextQuestion" :disabled="contextBusy" class="skip-btn" title="Skip this question">
            <span class="material-icons">skip_next</span>
          </button>
          <button @click="sendMessage" :disabled="!inputMessage.trim() || contextBusy" class="send-btn" title="Send answer">
            <span class="material-icons">send</span>
          </button>
          <button @click="cancelContextQA" class="skip-btn" title="Stop building the project context">
            <span class="material-icons">close</span>
          </button>
        </div>
      </div>
      <div v-if="inputImages.length && !contextQAMode" class="pictures added">
        <span v-for="(image, imageIndex) in inputImages" :key="imageIndex">
          <img :src="image" :alt="`Picture ${imageIndex + 1}`">
          <button
            :aria-label="`Remove picture ${imageIndex + 1}`" title="Remove"
            @click="inputImages = inputImages.filter((_, other) => other !== imageIndex)"
          >×</button>
        </span>
      </div>
      <p v-if="imageProblem" class="picture-problem" role="alert">{{ imageProblem }}</p>
      <!-- Normal chat input -->
      <div v-if="!contextQAMode" class="input-row">
        <textarea
          ref="chatInputRef"
          v-model="inputMessage"
          @keypress="handleKeyPress"
          @input="autoResizeTextarea"
          :placeholder="isStreaming ? 'Add something. The assistant gets it with its next step' : 'Type your message here... (Press Enter to send)'"
          aria-label="Message"
          rows="2"
        />
        <div v-if="!isStreaming" class="send-actions">
          <button @click="sendMessage" :disabled="inputEmpty || isLoading" class="send-btn" title="Send message">
            <span class="material-icons">send</span>
          </button>
        </div>
        <div v-else class="send-actions two">
          <button @click="stopStreaming" class="send-btn stop-btn" title="Stop generating (keeps the partial reply)">
            <span class="material-icons">stop</span>
          </button>
          <button @click="addToReply" :disabled="inputEmpty" class="send-btn" title="Add to this response (Enter)" aria-label="Add to this response">
            <span class="material-icons">subdirectory_arrow_right</span>
          </button>
          <button @click="queueMessage" :disabled="inputEmpty" class="send-btn queue-btn" title="Send after this response" aria-label="Send after this response">
            <span class="material-icons">schedule_send</span>
          </button>
          <button @click="steerMessage" :disabled="!inputMessage.trim()" class="send-btn steer-btn" title="Stop this response and go on with the message (Ctrl+Enter)" aria-label="Stop and go on with the message">
            <span class="material-icons">alt_route</span>
          </button>
        </div>
      </div>
      <div class="input-toolbar">
        <input ref="fileInput" type="file" accept="image/*" multiple hidden @change="pickPictures">
        <button class="raw-mode-btn" title="Add a picture. You can also paste one." :disabled="contextQAMode" @click="fileInput?.click()">
          <span class="material-icons">image</span>
          <span class="raw-label">Picture</span>
        </button>
        <button
          class="raw-mode-btn"
          :class="{ active: rawMode }"
          @click="rawMode = !rawMode"
          :title="rawMode ? 'Raw mode ON – no context sent' : 'Raw mode OFF – context included'"
        >
          <span class="material-icons">{{ rawMode ? 'code_off' : 'code' }}</span>
          <span class="raw-label">Raw</span>
        </button>
        <button
          v-if="editsAllowed"
          class="raw-mode-btn active"
          title="The assistant edits this project without asking. Click to be asked again."
          @click="stopAllowingEdits"
        >
          <span class="material-icons">edit</span>
          <span class="raw-label">Edits allowed</span>
          <span class="material-icons">close</span>
        </button>
      </div>
    </div>

    <!-- "Show context sent" modal -->
    <div v-if="showContextSentModal" class="modal-overlay" @click.self="showContextSentModal = false">
      <div class="modal-card context-sent-modal">
        <div class="modal-header">
          <span class="material-icons">insights</span>
          <h3>Context that would be sent</h3>
          <button class="icon-btn" @click="showContextSentModal = false" title="Close" aria-label="Close">
            <span class="material-icons">close</span>
          </button>
        </div>
        <div class="modal-body">
          <p v-if="contextSentLoading" class="muted">Building context…</p>
          <template v-else>
            <p class="muted">Provider: {{ contextSentProvider }} / {{ contextSentModel }}</p>
            <h4>System prompt ({{ contextSentSystemPrompt.length }} chars)</h4>
            <pre class="context-sent-block">{{ contextSentSystemPrompt || '(empty)' }}</pre>
            <h4>Conversation messages ({{ contextSentMessages.length }})</h4>
            <ul class="context-sent-msg-list">
              <li v-for="(m, mi) in contextSentMessages" :key="mi" class="context-sent-msg">
                <strong>{{ m.role }}</strong>
                <pre>{{ m.content || '(no content)' }}</pre>
              </li>
            </ul>
            <h4>Tools available ({{ contextSentToolNames.length }})</h4>
            <p class="context-sent-tools">{{ contextSentToolNames.join(', ') || '(none)' }}</p>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.chat-container {
  display: flex;
  flex-direction: column;
  height: 100%;
  max-height: 100%;
  overflow: hidden;
  background-color: var(--bg-primary);
}

.chat-header {
  padding: 0.625rem 1rem;
  background-color: var(--bg-primary);
  border-bottom: 1px solid var(--border-color);
  flex-shrink: 0;
  box-shadow: var(--shadow-sm);
}

.header-controls {
  display: flex;
  align-items: center;
  gap: 0.625rem;
}

.header-spacer {
  flex: 1;
}

.model-select {
  padding: 0.375rem 0.625rem;
  background-color: var(--bg-input);
  color: var(--text-primary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  font-size: 0.8125rem;
  cursor: pointer;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.model-select:hover {
  border-color: var(--accent-color);
}

.model-select:focus {
  outline: none;
  border-color: var(--accent-color);
  box-shadow: 0 0 0 2px rgba(88, 101, 242, 0.2);
}

/* Compact model summary button in header */
.model-summary-btn {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  padding: 0.3125rem 0.625rem;
  background-color: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
  color: var(--text-primary);
  font-size: 0.8125rem;
}

.model-summary-btn:hover {
  border-color: var(--accent-color);
  background-color: var(--bg-input);
}

.provider-status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
  transition: background-color 0.2s ease;
}
.provider-status-dot.ready {
  background-color: #22c55e;
  box-shadow: 0 0 4px rgba(34, 197, 94, 0.4);
}
.provider-status-dot.unavailable {
  background-color: #ef4444;
  box-shadow: 0 0 4px rgba(239, 68, 68, 0.4);
}

.model-summary-icon {
  font-size: 1.125rem;
  color: var(--accent-color);
}

.model-summary-text {
  display: flex;
  align-items: center;
  gap: 0.25rem;
  color: var(--text-secondary);
  font-size: 0.75rem;
}

.model-summary-name {
  color: var(--text-primary);
  font-weight: 500;
}

/* Settings modal sections */
.settings-section {
  margin-bottom: 1.25rem;
  padding-bottom: 1rem;
  border-bottom: 1px solid var(--border-color);
}

.settings-section:last-of-type {
  border-bottom: none;
  margin-bottom: 0;
  padding-bottom: 0;
}

.settings-section-title {
  font-size: 0.875rem;
  font-weight: 600;
  color: var(--text-primary);
  margin: 0 0 0.75rem 0;
}

.settings-model-row {
  margin-bottom: 0.75rem;
}

.settings-model-row:last-child {
  margin-bottom: 0;
}

.settings-hint {
  font-size: 0.75rem;
  color: var(--text-secondary);
  margin: 0 0 0.5rem 0;
}

.settings-model-selects {
  display: flex;
  gap: 0.5rem;
}

.settings-model-selects .model-select {
  flex: 1;
}

.icon-btn {
  padding: 0.375rem;
  background: transparent;
  border: none;
  border-radius: var(--radius-sm);
  display: flex;
  align-items: center;
  justify-content: center;
}

.icon-btn .material-icons {
  font-size: 1.375rem;
  color: var(--text-secondary);
}

.icon-btn:hover {
  background-color: var(--bg-tertiary);
}

.icon-btn:hover .material-icons {
  color: var(--accent-color);
}

.icon-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.chat-messages {
  flex: 1;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 1.25rem;
  background-color: var(--bg-primary);
  min-height: 0;
}

/* ---- Messages wrapper (relative container for scroll button) ---- */
.messages-wrapper {
  flex: 1;
  position: relative;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.welcome-message {
  text-align: center;
  padding: 3rem 1.5rem;
  color: var(--text-secondary);
}

.welcome-icon {
  font-size: 3rem;
  opacity: 0.3;
  margin-bottom: 0.75rem;
}

.welcome-message p:first-of-type {
  font-size: 1.375rem;
  margin-bottom: 0.625rem;
  font-weight: 500;
}

.hint {
  font-size: 0.875rem;
  opacity: 0.85;
}

.message {
  display: flex;
  gap: 0.625rem;
  margin-bottom: 1rem;
  animation: fadeIn 0.2s ease-out;
}

@keyframes fadeIn {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
}

.message.user {
  flex-direction: row-reverse;
}

.message.assistant {
  justify-content: flex-start;
}

/* Message Content */
.message-content {
  max-width: min(75%, 700px);
  padding: 0.75rem 1rem;
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  position: relative;
  min-width: 0;
}

.message.user .message-content {
  background: linear-gradient(135deg, var(--accent-color) 0%, var(--accent-hover) 100%);
  color: white;
  border-bottom-right-radius: var(--radius-sm);
}

.message.assistant .message-content {
  background-color: var(--bg-primary);
  color: var(--text-primary);
  border: 1px solid var(--border-color);
  border-bottom-left-radius: var(--radius-sm);
}

.message-selection {
  margin-top: 0.25rem;
  font-size: 0.75rem;
  opacity: 0.8;
}

.message-text {
  word-wrap: break-word;
  word-break: break-word;
  overflow-wrap: break-word;
  line-height: 1.5;
  user-select: text;
  -webkit-user-select: text;
  max-width: 100%;
  font-size: 0.9375rem;
}

/* Message Footer */
.message-footer {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin-top: 0.375rem;
}

.message-time {
  font-size: 0.6875rem;
  opacity: 0.6;
}

.message-actions {
  display: flex;
  gap: 0.125rem;
  margin-left: auto;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.message:hover .message-actions {
  opacity: 1;
}

.action-btn {
  padding: 0.1875rem;
  background: transparent;
  border: none;
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: all 0.15s ease;
  display: flex;
  align-items: center;
  justify-content: center;
  color: var(--text-secondary);
}

.action-btn .material-icons {
  font-size: 0.9375rem;
}

.action-btn:hover {
  background-color: rgba(0, 0, 0, 0.08);
  color: var(--accent-color);
}

.message.user .action-btn {
  color: rgba(255, 255, 255, 0.7);
}

.message.user .action-btn:hover {
  background-color: rgba(255, 255, 255, 0.15);
  color: white;
}

.action-btn:disabled {
  opacity: 0.3;
  cursor: not-allowed;
}

/* Streaming Indicator */
.streaming-indicator {
  display: flex;
  align-items: center;
  gap: 0.35rem;
}

.streaming-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: var(--accent-color);
  animation: pulse 1s infinite;
}

.tool-activity-label {
  font-size: 0.7rem;
  color: var(--accent-color);
  font-weight: 500;
  animation: pulse 1.5s infinite;
}

@keyframes pulse {
  0%, 100% { opacity: 0.4; }
  50% { opacity: 1; }
}

/* Thinking/Reasoning Block */
.thinking-block {
  margin-bottom: 0.5rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  background-color: var(--bg-tertiary);
  overflow: hidden;
}

.thinking-summary {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.4rem 0.6rem;
  cursor: pointer;
  font-size: 0.8rem;
  color: var(--text-secondary);
  user-select: none;
}

.thinking-summary:hover {
  color: var(--text-primary);
}

.thinking-icon {
  font-size: 1rem;
  color: var(--accent-color);
}

.thinking-pulse {
  display: inline-block;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background-color: var(--accent-color);
  animation: pulse 1s infinite;
  margin-left: 0.25rem;
}

.thinking-content {
  padding: 0.4rem 0.6rem 0.6rem;
  font-size: 0.8rem;
  line-height: 1.5;
  color: var(--text-secondary);
  border-top: 1px solid var(--border-color);
  max-height: 300px;
  overflow-y: auto;
}

.thinking-content :deep(p) {
  margin: 0.25rem 0;
}

/* Edit Area */
.edit-area {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}

.edit-textarea {
  width: 100%;
  padding: 0.5rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  font-family: inherit;
  font-size: 0.875rem;
  resize: vertical;
  background-color: var(--bg-input);
  color: var(--text-primary);
}

.edit-textarea:focus {
  outline: none;
  border-color: var(--accent-color);
}

.edit-actions {
  display: flex;
  gap: 0.5rem;
  justify-content: flex-end;
}

.btn-sm {
  padding: 0.25rem 0.75rem !important;
  font-size: 0.75rem !important;
}

/* Markdown Content Styles */
.markdown-content :deep(p) {
  margin: 0 0 0.5em 0;
}

.markdown-content :deep(p:last-child) {
  margin-bottom: 0;
}

.markdown-content :deep(pre) {
  margin: 0.75em 0;
  border-radius: var(--radius-md);
  overflow-x: auto;
}

.markdown-content :deep(pre code) {
  display: block;
  padding: 0.75rem 1rem;
  font-size: 0.8125rem;
  line-height: 1.5;
  font-family: 'SF Mono', 'Consolas', 'Monaco', 'Courier New', monospace;
}

.markdown-content :deep(code:not(pre code)) {
  background-color: var(--bg-tertiary);
  padding: 0.125rem 0.375rem;
  border-radius: 3px;
  font-size: 0.85em;
  font-family: 'SF Mono', 'Consolas', 'Monaco', 'Courier New', monospace;
}

.markdown-content :deep(ul),
.markdown-content :deep(ol) {
  margin: 0.5em 0;
  padding-left: 1.5em;
}

.markdown-content :deep(li) {
  margin-bottom: 0.25em;
}

.markdown-content :deep(h1),
.markdown-content :deep(h2),
.markdown-content :deep(h3),
.markdown-content :deep(h4) {
  margin: 0.75em 0 0.25em;
  font-weight: 600;
}

.markdown-content :deep(h1) { font-size: 1.25em; }
.markdown-content :deep(h2) { font-size: 1.125em; }
.markdown-content :deep(h3) { font-size: 1em; }

.markdown-content :deep(blockquote) {
  border-left: 3px solid var(--accent-color);
  padding-left: 0.75em;
  margin: 0.5em 0;
  opacity: 0.85;
}

.markdown-content :deep(table) {
  border-collapse: collapse;
  margin: 0.5em 0;
  width: 100%;
}

.markdown-content :deep(th),
.markdown-content :deep(td) {
  border: 1px solid var(--border-color);
  padding: 0.375rem 0.625rem;
  font-size: 0.875rem;
}

.markdown-content :deep(th) {
  background-color: var(--bg-tertiary);
  font-weight: 600;
}

.markdown-content :deep(a) {
  color: var(--accent-color);
  text-decoration: none;
}

.markdown-content :deep(a:hover) {
  text-decoration: underline;
}

.markdown-content :deep(hr) {
  border: none;
  border-top: 1px solid var(--border-color);
  margin: 0.75em 0;
}

.chat-input {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
  padding: 1rem;
  background-color: var(--bg-primary);
  border-top: 1px solid var(--border-color);
  flex-shrink: 0;
  box-shadow: 0 -2px 8px rgba(0, 0, 0, 0.04);
}

/* ---- Context Q&A answer card ---- */
.context-answer-card {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  padding: 0.625rem;
  border-radius: var(--radius-md, 6px);
  border: 1px solid var(--accent-color, #4f8cff);
  background: var(--bg-secondary, #f8f9fa);
}

.context-suggestions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}

.context-custom-input {
  display: flex;
  gap: 0.5rem;
  align-items: flex-end;
}

.context-custom-input textarea {
  flex: 1;
  resize: none;
  border: 1px solid var(--border-color, #ddd);
  border-radius: var(--radius-sm, 4px);
  padding: 0.4rem 0.5rem;
  font-size: 0.85rem;
  font-family: inherit;
  background: var(--bg-input, #fff);
  color: var(--text-primary, #1a1a1a);
}

.context-custom-input .send-btn {
  flex-shrink: 0;
}

.context-custom-input .skip-btn {
  flex-shrink: 0;
  background: transparent;
  border: 1px solid var(--border-color, #ccc);
  border-radius: var(--radius-sm, 4px);
  color: var(--text-secondary, #888);
  cursor: pointer;
  padding: 0.3rem 0.5rem;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background 0.15s ease, color 0.15s ease;
}

.context-custom-input .skip-btn:hover:not(:disabled) {
  background: var(--bg-hover, #f0f0f0);
  color: var(--text-primary, #333);
}

.context-custom-input .skip-btn:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.suggestion-chip {
  display: inline-flex;
  align-items: center;
  padding: 0.35rem 0.75rem;
  font-size: 0.8rem;
  line-height: 1.3;
  border-radius: var(--radius-md, 6px);
  background: var(--bg-input, #f3f4f6);
  color: var(--accent-color, #4f8cff);
  border: 1px solid var(--accent-color, #4f8cff);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
  max-width: 100%;
  text-align: left;
  white-space: normal;
  word-break: break-word;
}

.suggestion-chip:hover:not(:disabled) {
  background: var(--accent-color, #4f8cff);
  color: #fff;
}

.suggestion-chip:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.input-row {
  display: flex;
  gap: 0.75rem;
}

.input-toolbar {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}

.raw-mode-btn {
  display: flex;
  align-items: center;
  gap: 0.25rem;
  padding: 0.2rem 0.5rem;
  font-size: 0.75rem;
  border-radius: var(--radius-md);
  background: var(--bg-input);
  color: var(--text-secondary);
  border: 1px solid var(--border-color);
  cursor: pointer;
  transition: all 0.15s ease;
}

.raw-mode-btn:hover {
  border-color: var(--accent-color);
  color: var(--text-primary);
}

.raw-mode-btn.active {
  background: var(--accent-color);
  color: white;
  border-color: var(--accent-color);
}

.raw-mode-btn .material-icons {
  font-size: 0.95rem;
}

.raw-label {
  font-weight: 500;
}

textarea {
  flex: 1;
  padding: 0.625rem 0.875rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  font-family: inherit;
  font-size: 0.9375rem;
  resize: none;
  background-color: var(--bg-input);
  color: var(--text-primary);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

textarea:focus {
  outline: none;
  border-color: var(--accent-color);
  box-shadow: 0 0 0 2px rgba(88, 101, 242, 0.15);
}

button {
  cursor: pointer;
  border: none;
  border-radius: var(--radius-md);
  font-family: inherit;
  font-size: 0.9375rem;
  font-weight: 500;
  transition: all 0.15s ease;
}

button:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.send-btn {
  padding: 0.625rem;
  background: linear-gradient(135deg, var(--accent-color) 0%, var(--accent-hover) 100%);
  color: white;
  box-shadow: var(--shadow-sm);
  display: flex;
  align-items: center;
  justify-content: center;
}

.send-btn:hover:not(:disabled) {
  transform: translateY(-1px);
  box-shadow: var(--shadow-md);
}

.send-btn:active:not(:disabled) {
  transform: translateY(0);
}

.send-actions {
  display: flex;
  flex-direction: column;
  gap: 0.375rem;
}

.send-actions.two {
  display: grid;
  grid-template-columns: auto auto;
  align-content: start;
}

.input-row textarea {
  align-self: flex-start; /* or its height would follow the buttons */
}

.steer-btn {
  background: linear-gradient(135deg, #e67e22 0%, #d35400 100%);
}

.queue-btn {
  background: linear-gradient(135deg, #27ae60 0%, #1e8449 100%);
}

.added-text,
.added-note {
  margin: 0.5rem 0;
  color: var(--text-secondary);
  font-size: 0.875rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.added-text {
  padding-left: 0.625rem;
  border-left: 3px solid var(--accent-color);
  color: var(--text-primary);
}

.message-text :deep(.name) {
  padding: 0;
  border: 0;
  border-bottom: 1px dotted currentcolor;
  background: none;
  color: var(--accent-color);
  font: inherit;
  cursor: pointer;
}

.message-text :deep(.name:hover) {
  border-bottom-style: solid;
}

.message-text :deep(.name:focus-visible) {
  outline: 2px solid var(--accent-color);
  outline-offset: 2px;
}

.pictures {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-bottom: 0.375rem;
}

.pictures img {
  display: block;
  max-width: 14rem;
  max-height: 10rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
}

.pictures.added span {
  position: relative;
}

.pictures.added img {
  width: 3.5rem;
  height: 3.5rem;
  object-fit: cover;
}

.pictures.added button {
  position: absolute;
  top: -0.375rem;
  right: -0.375rem;
  width: 1.25rem;
  height: 1.25rem;
  padding: 0;
  border: 1px solid var(--border-color);
  border-radius: 50%;
  background: var(--bg-primary);
  color: var(--text-primary);
  line-height: 1;
  cursor: pointer;
}

.picture-problem {
  margin: 0 0 0.375rem;
  color: #c4522b;
  font-size: 0.8125rem;
}

.chat-input.dropping {
  outline: 2px dashed var(--accent-color);
  outline-offset: -4px;
}

.queued-banner {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.375rem 1rem;
  background-color: rgba(39, 174, 96, 0.1);
  border-top: 1px solid rgba(39, 174, 96, 0.3);
  font-size: 0.8125rem;
  color: var(--text-secondary);
  flex-shrink: 0;
}

.queued-icon {
  font-size: 1rem;
  color: #27ae60;
}

.queued-text {
  flex: 1;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.queued-cancel {
  padding: 0.125rem;
  background: none;
  color: var(--text-secondary);
  opacity: 0.7;
}

.queued-cancel:hover {
  opacity: 1;
  color: #e74c3c;
}

.queued-cancel .material-icons {
  font-size: 1rem;
}

.send-btn .material-icons {
  font-size: 1.375rem;
}

/* Modal styles */
.modal-overlay {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background-color: rgba(0, 0, 0, 0.6);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
  backdrop-filter: blur(4px);
}

.modal-content {
  background-color: var(--bg-primary);
  padding: 1.75rem;
  border-radius: var(--radius-lg);
  max-width: 450px;
  width: 90%;
  box-shadow: 0 8px 32px rgba(0, 0, 0, 0.2);
  border: 1px solid var(--border-color);
  max-height: 90vh;
  display: flex;
  flex-direction: column;
}

.modal-content h3 {
  margin: 0 0 1rem 0;
  color: var(--text-primary);
  font-size: 1.125rem;
  font-weight: 600;
}

.modal-description {
  color: var(--text-secondary);
  margin-bottom: 1.25rem;
  line-height: 1.5;
  font-size: 0.9375rem;
}

.modal-description a {
  color: var(--accent-color);
  text-decoration: none;
  font-weight: 500;
}

.modal-description a:hover {
  text-decoration: underline;
}

.api-key-input {
  width: 100%;
  padding: 0.625rem 0.875rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  font-family: inherit;
  font-size: 0.9375rem;
  background-color: var(--bg-input);
  color: var(--text-primary);
  margin-bottom: 1rem;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.api-key-input:focus {
  outline: none;
  border-color: var(--accent-color);
  box-shadow: 0 0 0 2px rgba(88, 101, 242, 0.15);
}

.error-banner {
  display: flex;
  align-items: center;
  gap: 0.625rem;
  padding: 0.75rem;
  margin-bottom: 1rem;
  background-color: rgba(220, 38, 38, 0.08);
  border: 1px solid rgba(220, 38, 38, 0.2);
  border-radius: var(--radius-md);
  color: #ef4444;
  font-size: 0.875rem;
}

.error-icon {
  font-size: 1.25rem;
  flex-shrink: 0;
  color: #ef4444;
}

.modal-actions {
  display: flex;
  gap: 0.75rem;
  justify-content: flex-end;
}

.btn-primary {
  padding: 0.625rem 1.25rem;
  background: linear-gradient(135deg, var(--accent-color) 0%, var(--accent-hover) 100%);
  color: white;
  border: none;
  border-radius: var(--radius-md);
  font-size: 0.9375rem;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.btn-primary:hover:not(:disabled) {
  transform: translateY(-1px);
  box-shadow: var(--shadow-md);
}

.btn-secondary {
  padding: 0.625rem 1.25rem;
  background: transparent;
  color: var(--text-primary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  font-size: 0.9375rem;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.btn-secondary:hover {
  background-color: var(--bg-tertiary);
  border-color: var(--text-secondary);
}

/* Loading indicator */
.loading-indicator {
  display: flex;
  justify-content: flex-start;
  margin-bottom: 1rem;
  padding-left: 42px;
}

.typing-dots {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  padding: 0.75rem 1rem;
  background-color: var(--bg-primary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-lg);
  border-bottom-left-radius: var(--radius-sm);
}

.typing-dots span {
  width: 8px;
  height: 8px;
  background-color: var(--accent-color);
  border-radius: 50%;
  animation: typing 1.4s infinite;
}

.typing-dots span:nth-child(2) {
  animation-delay: 0.2s;
}

.typing-dots span:nth-child(3) {
  animation-delay: 0.4s;
}

@keyframes typing {
  0%, 60%, 100% {
    transform: translateY(0);
    opacity: 0.5;
  }
  30% {
    transform: translateY(-8px);
    opacity: 1;
  }
}

/* Scrollbar styling */
.chat-messages::-webkit-scrollbar {
  width: 8px;
}

.chat-messages::-webkit-scrollbar-track {
  background: transparent;
}

.chat-messages::-webkit-scrollbar-thumb {
  background: var(--border-color);
  border-radius: 4px;
}

.chat-messages::-webkit-scrollbar-thumb:hover {
  background: var(--text-secondary);
}

/* Multi-provider modal styles */
.modal-provider-selector {
  margin-bottom: 1rem;
}

.modal-label {
  display: block;
  font-size: 0.8125rem;
  color: var(--text-secondary);
  font-weight: 500;
  margin-bottom: 0.375rem;
}

.provider-tabs {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
}

.provider-tab {
  padding: 0.375rem 0.75rem;
  background: transparent;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  font-size: 0.8125rem;
  cursor: pointer;
  color: var(--text-secondary);
  transition: all 0.15s ease;
  display: flex;
  align-items: center;
  gap: 0.25rem;
}

.provider-tab.active {
  border-color: var(--accent-color);
  color: var(--accent-color);
  background-color: rgba(88, 101, 242, 0.08);
}

.provider-tab.has-key {
  color: var(--text-primary);
}

.provider-tab:hover:not(.active) {
  border-color: var(--text-secondary);
  color: var(--text-primary);
}

.key-indicator {
  font-size: 0.6875rem;
  font-weight: 700;
  line-height: 1;
}

.key-ok {
  color: #22c55e;
}

.key-missing {
  color: #ef4444;
}

.key-local {
  color: var(--text-secondary);
  font-size: 0.5rem;
}

.provider-tab.needs-attention {
  border-color: rgba(251, 188, 4, 0.4);
  color: var(--text-secondary);
}

.provider-tab.needs-attention:not(.active):hover {
  border-color: rgba(251, 188, 4, 0.7);
}

/* Wide modal for settings / sessions */
.modal-wide {
  max-width: 600px;
}

.settings-modal {
  max-height: 85vh;
}

.settings-scroll-area {
  overflow-y: auto;
  flex: 1;
  min-height: 0;
  padding-right: 0.25rem;
}

.settings-scroll-area::-webkit-scrollbar {
  width: 6px;
}

.settings-scroll-area::-webkit-scrollbar-track {
  background: transparent;
}

.settings-scroll-area::-webkit-scrollbar-thumb {
  background: var(--border-color);
  border-radius: 3px;
}

.settings-scroll-area::-webkit-scrollbar-thumb:hover {
  background: var(--text-secondary);
}

.modal-header-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 0.75rem;
  flex-shrink: 0;
}

.modal-header-row h3 {
  margin: 0;
}

.modal-close-btn {
  background: transparent;
  border: none;
  padding: 0.25rem;
  border-radius: var(--radius-sm);
  cursor: pointer;
  color: var(--text-secondary);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: color 0.15s ease, background-color 0.15s ease;
}

.modal-close-btn:hover {
  color: var(--text-primary);
  background-color: var(--bg-tertiary);
}

.modal-close-btn .material-icons {
  font-size: 1.25rem;
}

/* Provider status indicators */
.model-status-warning {
  display: flex;
  align-items: center;
  gap: 0.375rem;
  margin-top: 0.375rem;
  padding: 0.375rem 0.625rem;
  border-radius: var(--radius-sm);
  background-color: rgba(251, 188, 4, 0.08);
  border: 1px solid rgba(251, 188, 4, 0.25);
  font-size: 0.75rem;
  color: #f9a825;
}

.model-status-warning .material-icons {
  font-size: 0.9375rem;
  flex-shrink: 0;
}

.btn-link {
  background: none;
  border: none;
  color: var(--accent-color);
  font-size: 0.75rem;
  font-weight: 600;
  cursor: pointer;
  padding: 0;
  text-decoration: underline;
  margin-left: auto;
}

.btn-link:hover {
  color: var(--accent-hover);
}

.select-warning {
  border-color: rgba(251, 188, 4, 0.5) !important;
}

/* Sessions list */
.sessions-empty {
  color: var(--text-secondary);
  font-size: 0.9375rem;
  margin: 1rem 0;
}

.sessions-list {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  max-height: 320px;
  overflow-y: auto;
  margin-bottom: 1rem;
}

.session-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0.625rem 0.75rem;
  background-color: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  gap: 0.75rem;
}

.session-info {
  display: flex;
  flex-direction: column;
  gap: 0.125rem;
  min-width: 0;
}

.session-id {
  font-family: 'SF Mono', 'Consolas', 'Monaco', monospace;
  font-size: 0.8125rem;
  color: var(--text-primary);
}

.session-date {
  font-size: 0.75rem;
  color: var(--text-secondary);
}

.session-count {
  font-size: 0.75rem;
  color: var(--text-secondary);
}

.session-actions {
  display: flex;
  gap: 0.5rem;
  flex-shrink: 0;
}

/* Local model settings */
.local-url-row {
  display: flex;
  gap: 0.5rem;
  align-items: center;
  margin-bottom: 0.75rem;
}

.local-url-row .api-key-input {
  flex: 1;
}

.local-detect-row {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  margin-bottom: 0.5rem;
}

.local-models-found {
  font-size: 0.8125rem;
  color: #22c55e;
  font-weight: 500;
}

.local-models-list {
  display: flex;
  flex-wrap: wrap;
  gap: 0.375rem;
  margin-bottom: 0.75rem;
}

.local-model-chip {
  padding: 0.25rem 0.5rem;
  background-color: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  font-size: 0.75rem;
  color: var(--text-primary);
  font-family: 'SF Mono', 'Consolas', 'Monaco', monospace;
}

.btn-icon {
  font-size: 1rem;
  vertical-align: middle;
  margin-right: 0.25rem;
}

code {
  font-family: 'SF Mono', 'Consolas', 'Monaco', monospace;
  font-size: 0.8125rem;
  background-color: var(--bg-tertiary);
  padding: 0.1em 0.3em;
  border-radius: 3px;
}

/* ---- Gemma 4 local model styles ---- */

.gemma-server-status {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.5rem 0.75rem;
  border-radius: var(--radius-sm);
  background-color: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  margin-bottom: 0.75rem;
  font-size: 0.8125rem;
}

.gemma-server-status.server-running {
  border-color: #34a853;
  background-color: rgba(52, 168, 83, 0.08);
}

.gemma-server-status.server-starting {
  border-color: #fbbc04;
  background-color: rgba(251, 188, 4, 0.08);
}

.gemma-server-status.server-starting .status-icon {
  color: #fbbc04;
}

.gemma-server-status .status-icon {
  font-size: 1.125rem;
  color: var(--text-secondary);
}

.gemma-server-status.server-running .status-icon {
  color: #34a853;
}

.gemma-stop-btn {
  margin-left: auto;
}

.gemma-download-progress {
  margin-bottom: 0.75rem;
  padding: 0.5rem 0.75rem;
  background-color: var(--bg-tertiary);
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
}

.gemma-download-progress .progress-info {
  display: flex;
  justify-content: space-between;
  font-size: 0.8125rem;
  margin-bottom: 0.375rem;
}

.progress-bar-bg {
  width: 100%;
  height: 6px;
  background-color: var(--border-color);
  border-radius: 3px;
  overflow: hidden;
}

.progress-bar-fill {
  height: 100%;
  background-color: var(--accent-color, #4285f4);
  border-radius: 3px;
  transition: width 0.3s ease;
}

.progress-details {
  display: flex;
  gap: 0.75rem;
  font-size: 0.75rem;
  color: var(--text-secondary);
  margin-top: 0.375rem;
  align-items: center;
}

.gemma-models-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: 0.75rem;
  margin-bottom: 0.75rem;
}

.gemma-model-card {
  padding: 0.75rem;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-sm);
  background-color: var(--bg-secondary);
  transition: border-color 0.2s;
}

.gemma-model-card.downloaded {
  border-color: var(--accent-color, #4285f4);
}

.gemma-model-card.active {
  border-color: #34a853;
  background-color: rgba(52, 168, 83, 0.05);
}

.gemma-model-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 0.375rem;
  font-size: 0.8125rem;
}

.gemma-size-badge {
  font-size: 0.6875rem;
  padding: 0.125rem 0.375rem;
  border-radius: 9999px;
  background-color: var(--bg-tertiary);
  color: var(--text-secondary);
  white-space: nowrap;
}

.gemma-model-desc {
  font-size: 0.75rem;
  color: var(--text-secondary);
  margin: 0 0 0.5rem;
  line-height: 1.35;
}

.gemma-model-actions {
  display: flex;
  gap: 0.375rem;
  align-items: center;
}

.gemma-active-label {
  display: inline-flex;
  align-items: center;
  gap: 0.125rem;
  font-size: 0.75rem;
  color: #34a853;
  font-weight: 600;
}

.btn-danger {
  color: #ea4335;
  border-color: #ea4335;
}

.btn-danger:hover:not(:disabled) {
  background-color: rgba(234, 67, 53, 0.1);
}

.gemma-download-done {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.5rem 0.75rem;
  border-radius: var(--radius-sm);
  font-size: 0.8125rem;
  margin-bottom: 0.75rem;
}

.success-banner {
  background-color: rgba(52, 168, 83, 0.08);
  border: 1px solid #34a853;
  color: #34a853;
}

.warning-banner {
  background-color: rgba(251, 188, 4, 0.08);
  border: 1px solid #fbbc04;
  color: #f9a825;
}

.gemma-no-model-hint {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.5rem 0.75rem;
  border-radius: var(--radius-sm);
  background-color: rgba(66, 133, 244, 0.08);
  border: 1px solid rgba(66, 133, 244, 0.25);
  font-size: 0.8125rem;
  color: var(--accent-color);
  margin-bottom: 0.75rem;
}

.gemma-no-model-hint .material-icons {
  font-size: 1rem;
  flex-shrink: 0;
}

.gemma-loading {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 1.5rem;
  justify-content: center;
  color: var(--text-secondary);
  font-size: 0.875rem;
}

.gemma-loading .material-icons {
  font-size: 1.25rem;
  color: var(--accent-color);
}

.spinning {
  animation: spin 1.2s linear infinite;
}

@keyframes spin {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

.gemma-empty-state {
  text-align: center;
  padding: 1.5rem 1rem;
  color: var(--text-secondary);
}

.gemma-empty-state .material-icons {
  font-size: 2.5rem;
  opacity: 0.35;
  margin-bottom: 0.5rem;
  display: block;
}

.gemma-empty-state p {
  margin: 0 0 0.375rem 0;
  font-size: 0.875rem;
}

.gemma-empty-state .btn-primary {
  margin-top: 0.75rem;
}

/* ---- Clear confirmation ---- */
.clear-confirm-label {
  font-size: 0.75rem;
  color: #ef4444;
  font-weight: 500;
  white-space: nowrap;
}

.icon-btn-danger .material-icons {
  color: #ef4444;
}

.icon-btn-danger:hover {
  background-color: rgba(239, 68, 68, 0.1);
}

/* ---- Scroll-to-bottom button ---- */
.scroll-to-bottom-btn {
  position: absolute;
  bottom: 12px;
  right: 1.25rem;
  width: 36px;
  height: 36px;
  border-radius: 50%;
  background-color: var(--bg-primary);
  border: 1px solid var(--border-color);
  box-shadow: var(--shadow-md);
  color: var(--text-secondary);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  transition: all 0.15s ease;
  z-index: 10;
}

.scroll-to-bottom-btn:hover {
  background-color: var(--accent-color);
  border-color: var(--accent-color);
  color: white;
  box-shadow: var(--shadow-md);
}

.scroll-to-bottom-btn .material-icons {
  font-size: 1.125rem;
}

/* ---- Welcome screen example prompts ---- */
.example-prompts {
  margin-top: 1.5rem;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.5rem;
}

.example-prompts-label {
  font-size: 0.8125rem;
  color: var(--text-secondary);
  margin-bottom: 0.25rem;
}

.example-prompt-btn {
  background: transparent;
  border: 1px solid var(--border-color);
  border-radius: var(--radius-md);
  padding: 0.4375rem 0.875rem;
  font-size: 0.8125rem;
  color: var(--text-secondary);
  cursor: pointer;
  transition: all 0.15s ease;
  text-align: left;
  max-width: 380px;
  width: 100%;
}

.example-prompt-btn:hover {
  border-color: var(--accent-color);
  color: var(--accent-color);
  background-color: rgba(88, 101, 242, 0.05);
}

/* === Onboarding inline card (P1.6) === */
.onboarding-actions {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  margin-top: 1rem;
  align-items: stretch;
  max-width: 320px;
  margin-left: auto;
  margin-right: auto;
}
.onboarding-btn {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  justify-content: flex-start;
  padding: 0.5rem 0.75rem;
}

/* === Per-message badges + log link (P1.9 / P1.11) === */
.model-badge {
  display: inline-flex;
  align-items: center;
  gap: 0.25rem;
  font-size: 0.7rem;
  padding: 0.1rem 0.4rem;
  border-radius: 999px;
  background-color: var(--bg-tertiary, rgba(127, 127, 127, 0.15));
  color: var(--text-secondary, inherit);
  border: 1px solid var(--border-color, transparent);
  white-space: nowrap;
}
.secondary-model-summary {
  opacity: 0.85;
}
.secondary-label {
  font-size: 0.65rem;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  margin-right: 0.25rem;
  opacity: 0.7;
}
.log-link {
  background: none;
  border: none;
  color: var(--text-secondary, inherit);
  cursor: pointer;
  font-size: 0.75rem;
  padding: 0 0.25rem;
}
.log-link:hover {
  color: var(--accent-color);
}

/* === Streaming stub (P1.19) === */
.streaming-stub {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.5rem 0;
  font-size: 0.85rem;
  color: var(--text-secondary, inherit);
}
.streaming-stub .tool-activity-label.muted {
  opacity: 0.6;
  font-style: italic;
}

/* === Tool history strip (P1.13) === */

/* === Inline error card (P1.12) === */
.error-card {
  border: 1px solid var(--error-color, #d33);
  border-radius: 6px;
  padding: 0.75rem;
  margin: 0.5rem 0;
  background-color: rgba(220, 50, 50, 0.05);
}
.error-card-header {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  font-weight: 600;
  color: var(--error-color, #d33);
}
.error-card-icon {
  font-size: 1.2rem;
}
.error-card-meta {
  font-size: 0.75rem;
  opacity: 0.7;
  margin: 0.25rem 0;
}
.error-card-body {
  margin: 0.5rem 0;
  font-size: 0.9rem;
}
.error-card-actions {
  display: flex;
  gap: 0.5rem;
  flex-wrap: wrap;
  margin-top: 0.5rem;
}

/* === Usage / context-budget chip (P1.15) === */
.usage-chip {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.25rem 0.5rem;
  font-size: 0.7rem;
  color: var(--text-secondary, inherit);
  border-top: 1px solid var(--border-color, rgba(127, 127, 127, 0.15));
}
.usage-chip.warn {
  color: #c0822f;
}
.usage-chip-bar {
  flex: 0 0 80px;
  height: 4px;
  background-color: var(--bg-tertiary, rgba(127, 127, 127, 0.2));
  border-radius: 2px;
  overflow: hidden;
}
.usage-chip-bar-fill {
  display: block;
  height: 100%;
  background-color: var(--accent-color, #5865f2);
  transition: width 200ms ease;
}
.usage-chip.warn .usage-chip-bar-fill {
  background-color: #c0822f;
}
.usage-chip-label {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* === Show context sent modal (P1.16) === */
.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
}
.modal-card {
  background-color: var(--bg-primary, #fff);
  border-radius: 8px;
  max-width: 720px;
  width: 90%;
  max-height: 80vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  box-shadow: 0 8px 32px rgba(0, 0, 0, 0.25);
}
.context-sent-modal {
  font-size: 0.85rem;
}
.context-sent-modal .modal-header {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.75rem 1rem;
  border-bottom: 1px solid var(--border-color, rgba(127, 127, 127, 0.15));
}
.context-sent-modal .modal-header h3 {
  margin: 0;
  flex: 1;
  font-size: 1rem;
}
.context-sent-modal .modal-body {
  padding: 0.75rem 1rem;
  overflow-y: auto;
}
.context-sent-modal h4 {
  margin: 0.75rem 0 0.25rem;
  font-size: 0.85rem;
}
.context-sent-block {
  white-space: pre-wrap;
  word-wrap: break-word;
  background-color: var(--bg-secondary, rgba(127, 127, 127, 0.05));
  padding: 0.5rem;
  border-radius: 4px;
  max-height: 240px;
  overflow-y: auto;
  font-size: 0.75rem;
}
.context-sent-msg-list {
  list-style: none;
  padding: 0;
  margin: 0;
}
.context-sent-msg {
  border: 1px solid var(--border-color, rgba(127, 127, 127, 0.15));
  border-radius: 4px;
  padding: 0.4rem;
  margin-bottom: 0.4rem;
}
.context-sent-msg pre {
  white-space: pre-wrap;
  word-wrap: break-word;
  margin: 0.25rem 0 0;
  font-size: 0.75rem;
}
.context-sent-tools {
  font-family: monospace;
  font-size: 0.75rem;
  background-color: var(--bg-secondary, rgba(127, 127, 127, 0.05));
  padding: 0.5rem;
  border-radius: 4px;
}
.muted {
  opacity: 0.7;
  font-style: italic;
}

/* ---- Added: stop button, notices, notes, sessions ---- */
.stop-btn {
  background: #ef4444 !important;
}
.notice-banner {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin: 0 1rem 0.5rem;
  padding: 0.4rem 0.75rem;
  border-radius: var(--radius-sm);
  font-size: 0.8125rem;
}
.notice-banner .material-icons { font-size: 1rem; }
.notice-text { flex: 1; }
.notice-close { background: none; border: none; cursor: pointer; color: inherit; display: flex; }
.notice-error { background: rgba(220, 38, 38, 0.08); border: 1px solid rgba(220, 38, 38, 0.25); color: #ef4444; }
.notice-warning { background: rgba(251, 188, 4, 0.08); border: 1px solid rgba(251, 188, 4, 0.3); color: #f9a825; }
.notice-info { background: rgba(88, 101, 242, 0.08); border: 1px solid rgba(88, 101, 242, 0.25); color: var(--accent-color); }
.cancelled-badge {
  font-size: 0.6875rem;
  padding: 0 0.375rem;
  border-radius: 999px;
  background: var(--bg-tertiary);
  color: var(--text-secondary);
}
.message-note .message-content { opacity: 0.92; }
.session-title {
  font-size: 0.8125rem;
  color: var(--text-primary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 360px;
}
.session-current { border-color: var(--accent-color); }
.settings-hint { font-size: 0.75rem; color: var(--text-secondary); margin: 0 0 0.5rem 0; }
</style>
