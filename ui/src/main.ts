import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';
import {z} from 'zod';

interface ToolImage { index?: number; mimeType: string; description?: string; data?: string }
interface ToolMeta {
  path?: string; start_line?: number; end_line?: number; command?: string; exit_code?: number;
  diff?: {kind: 'add' | 'remove' | 'context'; text: string}[];
  added?: number; deleted?: number; images?: ToolImage[]; code?: string;
}
interface Usage {input: number; output: number; cacheRead: number; cacheWrite: number; totalTokens?: number; cost: number}
interface SpeedInfo {tokens_per_sec: number | null; mode: 'live' | 'avg' | 'idle'; gen_duration_sec?: number | null}
interface StepItem {
  kind: 'think' | 'commentary' | 'tool' | 'retry_warn' | 'error' | 'compaction';
  turn?: number;
  id?: string;
  text?: string;
  name?: string;
  args_summary?: string;
  args_full?: string;
  output_preview?: string;
  is_error?: boolean;
  duration_ms?: number | null;
  running?: boolean;
  status?: string;
  truncated?: boolean;
  args_truncated?: boolean;
  output_truncated?: boolean;
  tool_meta?: ToolMeta;
}

interface DiffFile {
  path: string;
  added: number | null;
  deleted: number | null;
  binary?: boolean;
}

interface AgentIdentity {
  id: string; name: string; color: string; sandbox: string; builtin?: boolean;
  routing_mode?: string; routing_reason?: string; mutation_violation?: boolean; mutation_check_skipped?: boolean;
}
interface Agent extends AgentIdentity {
  enabled: boolean; auto_select: boolean; model_mode: 'inherit' | 'pinned'; provider?: string | null; model?: string | null;
  effort: string; description: string; developer_instructions: string; no_mcp?: boolean | null;
  updated_at?: string | null;
  budget?: Record<string, number>; customized_fields?: string[]; resolved?: ExecConfig & {available?: boolean; effort_adjusted?: boolean};
}
interface PipelineStage {
  slug: string; stage: string; agent_name?: string; agent_color?: string; status: string; running: boolean;
}
interface ChatRound {
  mutation_violation?: boolean; mutation_check_skipped?: boolean;
  agent?: AgentIdentity | null; pipeline?: {id: string; stage: string} | null;
  round: number;
  command: string;
  status: string;
  running: boolean;
  started_at?: string | null;
  finished_at?: string | null;
  started_epoch?: number | null;
  duration_sec?: number | null;
  brief_name: string;
  brief_title: string;
  brief_summary: string;
  brief_full: string;
  model_display: string;
  provider?: string | null;
  model?: string | null;
  effort?: string | null;
  model_confirmed?: boolean | null;
  active_tool?: {name?: string; summary?: string; started_epoch?: number} | null;
  steps: StepItem[];
  steps_total?: number;
  steps_omitted?: number;
  written_files?: string[];
  messages_count: number;
  turns_total: number;
  tool_calls_count: number;
  final_markdown: string;
  streaming_markdown?: string;
  error_message?: string | null;
  usage: {
    input: number;
    output: number;
    cacheRead: number;
    cacheWrite: number;
    totalTokens: number;
    cost: number;
  };
  head_changed?: boolean;
  commits_created?: string[];
  files_changed?: string[];
  diff_stat?: {files?: DiffFile[]; total_files?: number; total_added?: number; total_deleted?: number};
  tool_touched_paths?: string[];
  tool_calls?: Record<string, number>;
}

interface TaskRow {
  slug: string;
  rounds_count: number;
  last_status?: string;
  total_tokens?: number;
  total_cost?: number;
}

interface ActiveRunRow {
  repo: string; slug: string; round: number; status: string; running: boolean;
  conversation_id?: string | null; updated_at?: string | null;
}

interface ExecConfig {
  agents_summary?: {enabled: number; total: number; auto_selectable: number; builtin_deleted_count: number};
  provider?: string | null; model?: string | null; full_id?: string | null; effort?: string;
  source?: string; valid?: boolean; warning?: string | null; stale_config?: boolean;
  has_global?: boolean; has_repo_override?: boolean; env_overridden?: boolean;
}
interface ConfigModel {
  provider: string; model: string; full_id: string; name?: string; context?: string | number;
  max_out?: string | number; thinking?: boolean; images?: boolean; thinking_level_map?: Record<string, string> | null;
}
interface ConfigSnapshot {
  conflict?: boolean; config_corrupted?: boolean; config_warning?: string;
  agents?: Agent[]; deleted_builtins?: {id: string; name: string}[];
  ok?: boolean; error?: string; repo?: string | null; config_path?: string;
  global_config?: ExecConfig | null; repo_config?: ExecConfig | null;
  repo_overrides?: Record<string, ExecConfig>; env_override?: Record<string, unknown> | boolean;
  pi_default?: ExecConfig; effective: ExecConfig;
  providers: {id: string; label: string; model_count: number; thinking_count?: number; is_pi_default?: boolean}[];
  models: ConfigModel[]; valid_efforts?: string[]; catalog_source?: string; catalog_note?: string | null;
}

interface MonitorPayload {
  pipeline_stages?: PipelineStage[];
  exec_config?: ExecConfig;
  unbound?: boolean; unbound_running_count?: number;
  task_usage?: Usage;
  repo_usage?: Usage;
  context?: {used: number; capacity: number | null; percent: number | null} | null;
  speed?: SpeedInfo | null;
  has_data?: boolean;
  repo?: string | null;
  slug?: string | null;
  pinned_slug?: boolean;
  pinned_repo?: boolean;
  pinned_conversation?: boolean;
  conversation_id?: string | null;
  active_runs?: ActiveRunRow[];
  switched_repo?: boolean;
  state?: {
    repo?: string;
    slug?: string;
    session_id?: string | null;
    round?: number;
    status?: string;
    running?: boolean;
    started_epoch?: number | null;
    duration_sec?: number | null;
    model_display?: string;
    locked?: {provider?: string; model?: string; effort?: string};
    model_confirmed?: boolean | null;
    active_tool?: {name?: string; summary?: string} | null;
    current_turn?: number;
    usage?: {input: number; output: number; cacheRead: number; cacheWrite: number; totalTokens: number; cost: number};
    cache_hit_pct?: number;
    speed?: SpeedInfo | null;
    head_changed?: boolean;
    commits_created?: string[];
    files_changed?: string[];
    diff_stat?: {files?: DiffFile[]; total_files?: number; total_added?: number; total_deleted?: number};
    tool_touched_paths?: string[];
    tool_calls?: Record<string, number>;
    error_message?: string | null;
  } | null;
  rounds?: ChatRound[];
  tasks_summary?: {
    repo?: string | null;
    tasks_count: number;
    grand_tokens: number;
    grand_cost: number;
    tasks: TaskRow[];
  };
}

declare const __APP_VERSION__: string | undefined;
const APP_VERSION: string = typeof __APP_VERSION__ === 'string' ? __APP_VERSION__ : '2.0.0';

interface UpdateCheckResult {
  ok: boolean;
  cached?: boolean;
  no_releases?: boolean;
  current_version?: string;
  disk_version?: string;
  latest_version?: string | null;
  has_update?: boolean;
  auto_update?: boolean;
  restart_required?: boolean;
  panel_reload_required?: boolean;
  installed_version?: string | null;
  is_git_checkout?: boolean;
  release_url?: string;
  release_notes?: string;
  error?: string;
}

interface UpdateInstallResult {
  ok: boolean;
  already_latest?: boolean;
  previous_version?: string;
  current_version?: string;
  installed_version?: string;
  sha256_verified?: boolean;
  restart_required?: boolean;
  panel_reload_required?: boolean;
  hot_reloaded?: boolean;
  reload_scope?: 'none' | 'panel' | 'mcp_server';
  auto?: boolean;
  rolled_back?: boolean;
  release_url?: string;
  message?: string;
  error?: string;
}

const app = new App({name: 'agy-pi-flow', version: APP_VERSION}, {});

const byId = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;
const el = {
  pipelineBar: byId('pipelineBar'), pillAgents: byId('pillAgents'),
  taskPill: document.getElementById('taskPill')!,
  statusDot: document.getElementById('statusDot')!,
  taskSelect: document.getElementById('taskSelect') as HTMLSelectElement,
  roundBadge: document.getElementById('roundBadge')!,
  unreadBadge: document.getElementById('unreadBadge')!,
  filesTabBtn: document.getElementById('filesTabBtn') as HTMLButtonElement,
  filesCountBadge: document.getElementById('filesCountBadge')!,
  searchToggleBtn: document.getElementById('searchToggleBtn') as HTMLButtonElement,
  autoFollowBtn: document.getElementById('autoFollowBtn') as HTMLButtonElement,
  refreshBtn: document.getElementById('refreshBtn') as HTMLButtonElement,
  updateBanner: document.getElementById('updateBanner')!,
  updateBannerTitle: document.getElementById('updateBannerTitle')!,
  updateBannerVersion: document.getElementById('updateBannerVersion')!,
  updateBannerText: document.getElementById('updateBannerText')!,
  updateAutoToggleBtn: document.getElementById('updateAutoToggleBtn') as HTMLButtonElement,
  updateNotesBtn: document.getElementById('updateNotesBtn') as HTMLButtonElement,
  updateApplyBtn: document.getElementById('updateApplyBtn') as HTMLButtonElement,
  updateDismissBtn: document.getElementById('updateDismissBtn') as HTMLButtonElement,
  searchBar: document.getElementById('searchBar')!,
  searchInput: document.getElementById('searchInput') as HTMLInputElement,
  searchCount: document.getElementById('searchCount')!,
  searchPrevBtn: document.getElementById('searchPrevBtn') as HTMLButtonElement,
  searchNextBtn: document.getElementById('searchNextBtn') as HTMLButtonElement,
  searchCloseBtn: document.getElementById('searchCloseBtn') as HTMLButtonElement,
  roundNav: document.getElementById('roundNav')!,
  scrollArea: document.getElementById('scrollArea')!,
  viewChat: document.getElementById('viewChat')!,
  viewFiles: document.getElementById('viewFiles')!,
  scrollBottomBtn: document.getElementById('scrollBottomBtn') as HTMLButtonElement,
  bottomGlow: document.getElementById('bottomGlow')!,
  bottomMeta: document.getElementById('bottomMeta')!,
  versionBtn: document.getElementById('versionBtn') as HTMLButtonElement,
  cleanBtn: document.getElementById('cleanBtn') as HTMLButtonElement,
  sendBtn: document.getElementById('sendBtn') as HTMLButtonElement,
  settingsBtn: document.getElementById('settingsBtn') as HTMLButtonElement,
  configPillBtn: document.getElementById('configPillBtn') as HTMLButtonElement,
  configPillText: document.getElementById('configPillText')!,
  configPillSource: document.getElementById('configPillSource')!,
  settingsModal: document.getElementById('settingsModal') as HTMLDialogElement,
  settingsCloseBtn: document.getElementById('settingsCloseBtn') as HTMLButtonElement,
  settingsRefreshBtn: document.getElementById('settingsRefreshBtn') as HTMLButtonElement,
  configGlobalTab: document.getElementById('configGlobalTab') as HTMLButtonElement,
  configRepoTab: document.getElementById('configRepoTab') as HTMLButtonElement,
  configEnvNotice: document.getElementById('configEnvNotice')!,
  configWarning: document.getElementById('configWarning')!,
  configStatus: document.getElementById('configStatus')!,
  configFields: document.getElementById('configFields') as HTMLFieldSetElement,
  configProvider: document.getElementById('configProvider') as HTMLSelectElement,
  configModel: document.getElementById('configModel') as HTMLSelectElement,
  configCapabilities: document.getElementById('configCapabilities')!,
  configEfforts: document.getElementById('configEfforts')!,
  configEffortHint: document.getElementById('configEffortHint')!,
  configPreview: document.getElementById('configPreview')!,
  configResetBtn: document.getElementById('configResetBtn') as HTMLButtonElement,
  configCancelBtn: document.getElementById('configCancelBtn') as HTMLButtonElement,
  configSaveBtn: document.getElementById('configSaveBtn') as HTMLButtonElement,
  toast: document.getElementById('toast')!,
};

let currentRepo: string | null = null;
let currentSlug: string | null = null;
let currentConversationId: string | null = null;
let boundConversationId: string | null = null;
let boundRepo: string | null = null;
let isGlobalSurface = false;
let receivedToolTarget = false;
let initTimer: number | null = null;
let currentPayload: MonitorPayload | null = null;
let activeView: 'chat' | 'files' = 'chat';
let autoFollow = false;
let pollingTimer: number | null = null;
let pollSeq = 0;
let lastSuccessAt: number | null = null;
let canMessage = false;
let lastRenderSignature = '';
let toastTimer: number | null = null;

// Preserve user expand/collapse choices across 1s polls
const expandedProcessRounds = new Set<string>();
const collapsedProcessRounds = new Set<string>();
const expandedBriefRounds = new Set<string>();
const expandedToolIds = new Set<string>();
const collapsedToolIds = new Set<string>();
const codeBlockCollapsed = new Map<string, boolean>();
const thinkingOpen = new Map<string, boolean>();
const detailCache = new Map<string, StepItem>();
const detailVersions = new Map<string, number>();
const detailPollPayloads = new Map<string, MonitorPayload | null>();
const detailRequests = new Map<string, Promise<StepItem>>();
const taskScroll = new Map<string, {top: number; atBottom: boolean}>();
const knownTaskStatuses = new Map<string, string>();
const unreadTasks = new Set<string>();
let renderedTaskKey = '';
let searchOpen = false;
let searchQuery = '';
let searchHits: HTMLElement[] = [];
let searchIndex = -1;
const CODE_COLLAPSE_THRESHOLD = 24;
let updateInfo: UpdateCheckResult | null = null;
let updateInstalling = false;
let autoInstallingActive = false;
let autoUpdateEnabled = true;
let autoUpdateToggling = false;
let autoUpdateAttemptedVersion: string | null = null;
let dismissedUpdateVersion: string | null = null;
let updateErrorText: string | null = null;
let updateCheckTimer: number | null = null;
let lastUpdateCheckAt = 0;
const UPDATE_CHECK_INTERVAL_MS = 30 * 60 * 1000;

function taskKey(repo: string | null = currentRepo, slug: string | null = currentSlug): string {
  return `${repo || ''}::${slug || 'default'}`;
}

function setAutoFollowUi(on: boolean): void {
  autoFollow = on;
  el.autoFollowBtn.classList.toggle('on', on);
  el.autoFollowBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
}

function patchChildren(parent: Node, next: Node): void {
  const desired = Array.from(next.childNodes);
  const oldByKey = new Map(Array.from(parent.childNodes).filter((n) => n.nodeType === 1)
    .map((n) => [(n as HTMLElement).dataset.patchKey, n]).filter(([key]) => Boolean(key)) as [string, Node][]);
  let cursor = parent.firstChild;
  for (const candidate of desired) {
    const key = candidate.nodeType === 1 ? (candidate as HTMLElement).dataset.patchKey : undefined;
    let existing = key ? oldByKey.get(key) : cursor;
    if (existing && (existing.nodeType !== candidate.nodeType || existing.nodeName !== candidate.nodeName ||
      (!key && existing.nodeType === 1 && (existing as HTMLElement).dataset.patchKey))) existing = undefined;
    if (!existing) {
      parent.insertBefore(candidate, cursor);
      continue;
    }
    if (existing !== cursor) parent.insertBefore(existing, cursor);
    if (existing.nodeType === 3) {
      const selection = document.getSelection?.();
      const selected = selection && !selection.isCollapsed &&
        (selection.anchorNode === existing || selection.focusNode === existing);
      if (!selected && existing.nodeValue !== candidate.nodeValue) existing.nodeValue = candidate.nodeValue;
    } else if (existing.nodeType === 1) {
      const old = existing as HTMLElement;
      const fresh = candidate as HTMLElement;
      if (!old.dataset.preserve || old.dataset.preserve !== fresh.dataset.preserve) {
        for (const attr of Array.from(old.attributes)) {
          if (attr.name === 'open' || attr.name === 'aria-expanded') continue;
          if (!fresh.hasAttribute(attr.name)) old.removeAttribute(attr.name);
        }
        for (const attr of Array.from(fresh.attributes)) {
          if (attr.name === 'open' || attr.name === 'aria-expanded') continue;
          let value = attr.value;
          if (attr.name === 'class' && fresh.classList.contains('markdown-code-block')) {
            const ck = fresh.dataset.codeKey;
            if (ck && codeBlockCollapsed.has(ck)) {
              value = codeBlockCollapsed.get(ck) ? 'markdown-code-block collapsed' : 'markdown-code-block';
            } else if (old.classList.contains('collapsed') && !value.includes('collapsed')) {
              value += ' collapsed';
            }
          }
          if (old.getAttribute(attr.name) !== value) old.setAttribute(attr.name, value);
        }
        patchChildren(old, fresh);
      }
    }
    cursor = existing.nextSibling;
  }
  while (cursor) {
    const nextSibling = cursor.nextSibling;
    parent.removeChild(cursor);
    cursor = nextSibling;
  }
}

function keyed(node: HTMLElement, key: string): HTMLElement {
  node.dataset.patchKey = key;
  return node;
}

function showToast(msg: string): void {
  el.toast.textContent = msg;
  el.toast.classList.add('show');
  if (toastTimer !== null) window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => el.toast.classList.remove('show'), 2200);
}

function escapeHtml(str: string): string {
  return str
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function fmtCompactNum(n: number | undefined): string {
  const v = Number(n || 0);
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}k`;
  return String(v);
}

function fmtSec(sec: number | null | undefined): string {
  if (typeof sec !== 'number' || Number.isNaN(sec)) return '0s';
  if (sec < 60) return `${Math.round(sec)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}m${s}s`;
}

function fmtCnTime(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const month = d.getMonth() + 1;
  const day = d.getDate();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  return `${month}月${day}日 ${hh}:${mm}`;
}

function repoBasename(p: string | null | undefined): string {
  if (!p) return '';
  const parts = p.replace(/\/+$/, '').split('/');
  return parts[parts.length - 1] || p;
}

function isNearBottom(): boolean {
  const sa = el.scrollArea;
  return sa.scrollHeight - sa.scrollTop - sa.clientHeight < 90;
}

function updateScrollButton(): void {
  const show = activeView === 'chat' && !isNearBottom() && el.scrollArea.scrollHeight > el.scrollArea.clientHeight + 120;
  el.scrollBottomBtn.classList.toggle('visible', show);
}

function langFromPath(path: string | undefined): string {
  if (!path) return 'text';
  const ext = (path.split('.').pop() || '').toLowerCase();
  const map: Record<string, string> = {
    ts: 'ts', tsx: 'tsx', js: 'js', jsx: 'jsx', mjs: 'js', cjs: 'js',
    py: 'python', sh: 'bash', zsh: 'zsh', bash: 'bash',
    json: 'json', yml: 'yaml', yaml: 'yaml', toml: 'toml',
    md: 'md', html: 'html', css: 'css', scss: 'css',
    go: 'go', rs: 'rust', java: 'java', c: 'c', cpp: 'cpp', h: 'c', sql: 'sql', diff: 'diff', patch: 'diff',
  };
  return map[ext] || 'text';
}

const SHELL_TOKEN_RE = /(?:#.*$)|(?:"(?:\\.|[^"\\])*")|(?:'[^']*')|(?:(?:^|\s)(--?[A-Za-z0-9][A-Za-z0-9_-]*))|\b(?:sudo|git|cd|ls|rm|cp|mv|mkdir|cat|echo|python3|python|node|npm|npx|pi|pi-exec|curl|pytest|rg|grep|find|sed|awk|chmod|export|source|test|dd|sync|umount|if|then|else|fi|for|do|done|while|case|esac)\b/g;
const CODE_TOKEN_RE = /(?:\/\/.*$|#.*$)|(?:"(?:\\.|[^"\\])*")|(?:'(?:\\.|[^'\\])*')|(?:`(?:\\.|[^`\\])*`)|\b\d+(?:\.\d+)?\b|\b(?:def|class|return|import|from|as|const|let|var|function|async|await|if|elif|else|for|while|try|except|finally|catch|throw|raise|export|default|interface|type|extends|implements|new|this|self|super|true|false|null|None|True|False|void|pub|fn|struct|enum|impl|match|use|mod|package|func|go|defer|select|chan|in|of|not|and|or|yield|with|pass|break|continue)\b/g;

// Single-pass tokenizer: escapes every slice individually and never re-scans emitted HTML.
function highlightCodeLine(line: string, lang: string): string {
  if (!line) return '&nbsp;';
  if (/^(diff|patch)$/i.test(lang)) {
    if (line.startsWith('+') && !line.startsWith('+++')) return `<span class="tok-diff-add">${escapeHtml(line)}</span>`;
    if (line.startsWith('-') && !line.startsWith('---')) return `<span class="tok-diff-del">${escapeHtml(line)}</span>`;
    if (line.startsWith('@@')) return `<span class="tok-diff-hunk">${escapeHtml(line)}</span>`;
    return escapeHtml(line);
  }
  const isShell = /^(bash|sh|zsh|shell)$/i.test(lang);
  const re = isShell ? SHELL_TOKEN_RE : CODE_TOKEN_RE;
  re.lastIndex = 0;
  let out = '';
  let last = 0;
  let m: RegExpExecArray | null;
  while ((m = re.exec(line)) !== null) {
    const start = m.index;
    const tok = m[0];
    if (start > last) out += escapeHtml(line.slice(last, start));
    if (isShell && m[1]) {
      const lead = tok.slice(0, tok.length - m[1].length);
      if (lead) out += escapeHtml(lead);
      out += `<span class="tok-flag">${escapeHtml(m[1])}</span>`;
    } else if (tok.startsWith('#') || tok.startsWith('//')) {
      out += `<span class="tok-cmt">${escapeHtml(tok)}</span>`;
    } else if (tok.startsWith('"') || tok.startsWith("'") || tok.startsWith('`')) {
      out += `<span class="tok-str">${escapeHtml(tok)}</span>`;
    } else if (/^\d/.test(tok)) {
      out += `<span class="tok-num">${escapeHtml(tok)}</span>`;
    } else {
      out += `<span class="tok-kw">${escapeHtml(tok)}</span>`;
    }
    last = start + tok.length;
  }
  if (last < line.length) out += escapeHtml(line.slice(last));
  return out || '&nbsp;';
}

function safeDecodeSegment(raw: string): string | null {
  try { return decodeURIComponent(raw); } catch { return null; }
}

function parseFileLinkTarget(raw: string): {path: string; line?: number} | null {
  const trimmed = raw.trim();
  if (!trimmed || /[\u0000-\u0020\u007f\\]/.test(trimmed) || /&#/.test(trimmed)) return null;
  let candidate = trimmed;
  let line: number | undefined;
  const hashLine = candidate.match(/#L(\d+)(?:-L?\d+)?$/i);
  if (hashLine) {
    line = Number(hashLine[1]);
    candidate = candidate.slice(0, hashLine.index);
  } else {
    const colonLine = candidate.match(/:(\d+)(?:-\d+)?$/);
    if (colonLine) {
      line = Number(colonLine[1]);
      candidate = candidate.slice(0, colonLine.index);
    }
  }
  if (!candidate || candidate.includes(':')) return null;
  const decoded = safeDecodeSegment(candidate);
  if (decoded === null || /[\u0000-\u001f\\]/.test(decoded)) return null;
  if (decoded.startsWith('//')) return null;
  const segs = decoded.split('/');
  if (segs.some((s) => s === '..')) return null;
  if (decoded.startsWith('/')) return {path: decoded, line};
  // Relative file path must look like a path or file with extension (avoids bare words).
  if (/^(?:\.\/)?[A-Za-z0-9._@+-]+(?:\/[A-Za-z0-9._@+-]+)*$/.test(decoded) && (decoded.includes('/') || /\.[A-Za-z0-9]{1,10}$/.test(decoded))) {
    return {path: decoded.replace(/^\.\//, ''), line};
  }
  return null;
}

function encodeFileUri(fullPath: string): string {
  const encoded = fullPath.split('/').map((seg) => encodeURIComponent(seg)).join('/');
  return `file://${encoded.startsWith('/') ? encoded : `/${encoded}`}`;
}

function sanitizeHref(raw: string): string | null {
  const href = raw.trim();
  if (!href || /[\u0000-\u0020\u007f\\]/.test(href) || /&#/.test(href)) return null;
  if (href.startsWith('#')) return href;
  if (/^(https?:|mailto:)/i.test(href)) {
    try { return new URL(href).href; } catch { return null; }
  }
  if (/^file:\/\//i.test(href)) {
    try {
      const url = new URL(href);
      if (url.hostname || url.search) return null;
      const path = safeDecodeSegment(url.pathname);
      if (!path || !path.startsWith('/') || /[\u0000-\u001f\\]/.test(path)) return null;
      const hashLine = url.hash.match(/^#L(\d+)(?:-L?\d+)?$/i);
      if (url.hash && !hashLine) return null;
      return hashLine ? `${path}:${hashLine[1]}` : path;
    } catch { return null; }
  }
  // Reject any remaining protocol scheme (e.g. javascript:, data:, vbscript:, ftp:) unless it is a valid path:line.
  const fileTarget = parseFileLinkTarget(href);
  if (fileTarget) return fileTarget.line ? `${fileTarget.path}:${fileTarget.line}` : fileTarget.path;
  return null;
}

function renderInlineMarkdown(text: string): string {
  // Protect inline code spans first
  const codeSlots: string[] = [];
  let s = text.replace(/`([^`]+)`/g, (_m, code) => {
    const idx = codeSlots.length;
    codeSlots.push(`<code class="inline-code">${escapeHtml(code)}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  // Protect markdown images ![alt](url) before links
  const linkSlots: string[] = [];
  s = s.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (_m, alt, url) => {
    const idx = linkSlots.length;
    const href = sanitizeHref(url);
    if (href && /^https?:/i.test(href)) {
      linkSlots.push(`<img class="md-image" src="${escapeHtml(href)}" alt="${escapeHtml(alt || '图片')}" loading="lazy" />`);
    } else {
      linkSlots.push(`<span class="inline-code">[图片: ${escapeHtml(alt || url)}]</span>`);
    }
    return `\u0000LINK${idx}\u0000`;
  });
  // Protect links before escaping, so HTML entities cannot hide a protocol.
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label, url) => {
    const href = sanitizeHref(url);
    const idx = linkSlots.length;
    const isWeb = Boolean(href && /^(https?:|mailto:|#)/i.test(href));
    linkSlots.push(href ? `<a href="${isWeb ? escapeHtml(href) : '#'}" data-md-link="${escapeHtml(href)}">${escapeHtml(label)}</a>` : escapeHtml(label));
    return `\u0000LINK${idx}\u0000`;
  });
  s = escapeHtml(s);
  // Strikethrough, bold & italic
  s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*]+)\*/g, '$1<em>$2</em>');
  s = s.replace(/\u0000LINK(\d+)\u0000/g, (_m, i) => linkSlots[Number(i)] || '');
  // Restore code spans
  s = s.replace(/\u0000CODE(\d+)\u0000/g, (_m, i) => codeSlots[Number(i)] || '');
  return s;
}

const SVG_CHEVRON = '<svg width="11" height="11" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 2.5 8 6 4.5 9.5"/></svg>';
const SVG_UP = '<svg width="9" height="9" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 10.5V1.5M2.5 5 6 1.5 9.5 5"/></svg>';
const SVG_DOWN = '<svg width="9" height="9" viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 1.5v9M2.5 7 6 10.5 9.5 7"/></svg>';
const SVG_FILE = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M4 2.5h5.5L13 6v7.5a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-10a1 1 0 0 1 1-1z"/><path d="M9.5 2.5V6H13"/></svg>';
const SVG_COPY = '<svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5V3.5a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h2"/></svg>';
const SVG_CHECK = '<svg width="11" height="11" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 8.5 6.5 11.5 12.5 4.5"/></svg>';
const SVG_BOLT = '<svg width="10" height="10" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M9.2 1.5 3.3 9h4.1l-.6 5.5L12.7 7H8.6l.6-5.5z"/></svg>';

const FENCE_START = /^\s{0,3}(`{3,}|~{3,})(.*)$/;
const HR_RE = /^\s{0,3}(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})\s*$/;
const LIST_ITEM_RE = /^(\s*)(?:([-*•])|(\d+)\.)\s+(.*)$/;

function splitTableRow(row: string): string[] {
  const cleaned = row.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '');
  const cells: string[] = [];
  let cur = '';
  for (let i = 0; i < cleaned.length; i++) {
    if (cleaned[i] === '\\' && cleaned[i + 1] === '|') {
      cur += '|';
      i++;
    } else if (cleaned[i] === '|') {
      cells.push(cur.trim());
      cur = '';
    } else {
      cur += cleaned[i];
    }
  }
  cells.push(cur.trim());
  return cells;
}

function renderListBlock(lines: string[], startIndex: number): {html: string; nextIndex: number} {
  interface ListItem { indent: number; ordered: boolean; startNum: number; text: string; task?: boolean; }
  const rawItems: ListItem[] = [];
  let i = startIndex;
  while (i < lines.length) {
    const m = lines[i].match(LIST_ITEM_RE);
    if (!m) break;
    const indent = m[1].replace(/\t/g, '  ').length;
    const ordered = Boolean(m[3]);
    const startNum = ordered ? Number(m[3]) : 1;
    let body = m[4];
    let task: boolean | undefined;
    if (!ordered) {
      const tm = body.match(/^\[([ xX])\]\s+(.*)$/);
      if (tm) {
        task = tm[1].toLowerCase() === 'x';
        body = tm[2];
      }
    }
    rawItems.push({indent, ordered, startNum, text: body, task});
    i++;
  }

  function buildNested(pos: number, minIndent: number): {html: string; next: number} {
    const first = rawItems[pos];
    const tag = first.ordered ? 'ol' : 'ul';
    const startAttr = first.ordered && first.startNum !== 1 ? ` start="${first.startNum}"` : '';
    const out: string[] = [`<${tag}${startAttr}>`];
    let p = pos;
    while (p < rawItems.length && rawItems[p].indent >= minIndent) {
      const item = rawItems[p];
      if (item.indent > minIndent) {
        const sub = buildNested(p, item.indent);
        const lastIdx = out.length - 1;
        if (lastIdx >= 1 && out[lastIdx].endsWith('</li>')) {
          out[lastIdx] = `${out[lastIdx].slice(0, -5)}${sub.html}</li>`;
        } else {
          out.push(sub.html);
        }
        p = sub.next;
        continue;
      }
      if (item.ordered !== first.ordered) break;
      const content = renderInlineMarkdown(item.text);
      if (item.task !== undefined) {
        out.push(`<li class="task-item"><input type="checkbox" disabled${item.task ? ' checked' : ''} aria-label="${item.task ? '已完成' : '未完成'}" /><span>${content}</span></li>`);
      } else {
        out.push(`<li>${content}</li>`);
      }
      p++;
    }
    out.push(`</${tag}>`);
    return {html: out.join(''), next: p};
  }

  const parts: string[] = [];
  let idx = 0;
  while (idx < rawItems.length) {
    const built = buildNested(idx, rawItems[idx].indent);
    parts.push(built.html);
    idx = built.next;
  }
  return {html: parts.join(''), nextIndex: i};
}

function renderMarkdown(md: string, scopeKey = '', depth = 0): string {
  if (!md || !md.trim()) return '';
  const lines = md.replace(/\r\n/g, '\n').split('\n');
  const html: string[] = [];
  let i = 0;
  let codeIdx = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block matching agegr/pi-web .markdown-code-block
    const fence = line.match(FENCE_START);
    if (fence) {
      const lang = fence[2].trim().split(/\s+/)[0] || 'text';
      const closing = new RegExp(`^\\s{0,3}${fence[1][0]}{${fence[1].length},}\\s*$`);
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !closing.test(lines[i])) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      const rawCode = codeLines.join('\n');
      const encodedRaw = encodeURIComponent(rawCode);
      const codeKey = scopeKey ? `${scopeKey}::code-${codeIdx}` : `code-${codeIdx}`;
      codeIdx++;
      const isLong = codeLines.length > CODE_COLLAPSE_THRESHOLD;
      const collapsed = codeBlockCollapsed.has(codeKey) ? Boolean(codeBlockCollapsed.get(codeKey)) : isLong;
      const renderedLines = codeLines
        .map(
          (cl, idx) =>
            `<div class="markdown-code-line"><span class="markdown-code-line-number" data-line-number="${idx + 1}"></span><span class="markdown-code-line-text">${highlightCodeLine(cl, lang)}</span></div>`,
        )
        .join('');
      const lineBadge = isLong ? `<span class="markdown-code-lines-badge">· ${codeLines.length} 行</span>` : '';
      html.push(
        `<div class="markdown-code-block${collapsed ? ' collapsed' : ''}" data-code-key="${escapeHtml(codeKey)}">` +
          `<div class="markdown-code-header">` +
            `<button type="button" class="markdown-code-fold" data-toggle-code="1" aria-expanded="${collapsed ? 'false' : 'true'}" aria-label="折叠或展开代码块">${SVG_CHEVRON}<span>${escapeHtml(lang)}</span>${lineBadge}</button>` +
            `<button type="button" class="markdown-code-action" data-copy-code="${encodedRaw}" aria-label="复制代码">复制</button>` +
          `</div>` +
          `<div class="markdown-code-body">${renderedLines}</div>` +
          (isLong ? `<button type="button" class="markdown-code-expand" data-toggle-code="1" aria-label="展开全部代码">展开全部 ${codeLines.length} 行</button>` : '') +
        `</div>`,
      );
      continue;
    }

    // Blank line
    if (!line.trim()) {
      i++;
      continue;
    }

    // Horizontal rule
    if (HR_RE.test(line)) {
      html.push('<hr />');
      i++;
      continue;
    }

    // Headings H1-H6
    const hm = line.match(/^(#{1,6})\s+(.+)$/);
    if (hm) {
      const lvl = hm[1].length;
      html.push(`<h${lvl}>${renderInlineMarkdown(hm[2].trim())}</h${lvl}>`);
      i++;
      continue;
    }

    // Blockquote
    if (/^\s{0,3}>\s?/.test(line)) {
      const qLines: string[] = [];
      while (i < lines.length && /^\s{0,3}>\s?/.test(lines[i])) {
        qLines.push(lines[i].replace(/^\s{0,3}>\s?/, ''));
        i++;
      }
      const inner = depth < 4 ? renderMarkdown(qLines.join('\n'), `${scopeKey}::q${i}`, depth + 1) : `<p>${renderInlineMarkdown(qLines.join(' '))}</p>`;
      html.push(`<blockquote>${inner}</blockquote>`);
      continue;
    }

    // Table (wrapped in scrollable .table-wrap for narrow side panes)
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const headers = splitTableRow(line);
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
        bodyRows.push(splitTableRow(lines[i]));
        i++;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${renderInlineMarkdown(h)}</th>`).join('')}</tr></thead>`;
      const tbody = `<tbody>${bodyRows.map((row) => `<tr>${row.map((c) => `<td>${renderInlineMarkdown(c)}</td>`).join('')}</tr>`).join('')}</tbody>`;
      html.push(`<div class="table-wrap"><table>${thead}${tbody}</table></div>`);
      continue;
    }

    // Ordered / Unordered / Nested / Task list
    if (LIST_ITEM_RE.test(line)) {
      const listRes = renderListBlock(lines, i);
      html.push(listRes.html);
      i = listRes.nextIndex;
      continue;
    }

    // Paragraph
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !FENCE_START.test(lines[i]) &&
      !HR_RE.test(lines[i]) &&
      !lines[i].match(/^#{1,6}\s+/) &&
      !/^\s{0,3}>\s?/.test(lines[i]) &&
      !LIST_ITEM_RE.test(lines[i]) &&
      !(lines[i].includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1]))
    ) {
      para.push(renderInlineMarkdown(lines[i]));
      i++;
    }
    if (para.length === 0) para.push(renderInlineMarkdown(lines[i++]));
    html.push(`<p>${para.join('<br />')}</p>`);
  }

  return html.join('');
}

async function openFileInSidePane(relOrAbs: string): Promise<void> {
  const parsed = parseFileLinkTarget(relOrAbs);
  const rawPath = parsed ? parsed.path : relOrAbs;
  if (!currentRepo && !rawPath.startsWith('/')) return;
  const fullPath = rawPath.startsWith('/') ? rawPath : `${currentRepo!.replace(/\/+$/, '')}/${rawPath}`;
  const uri = encodeFileUri(fullPath);
  const params: Record<string, any> = {tabType: 'fileView', uri};
  if (parsed?.line) params.line = parsed.line;
  try {
    const res = await app.request(
      {method: 'com.google.antigravity/toggle-aux-pane', params},
      z.object({isError: z.boolean().optional()}).passthrough(),
    );
    if (res?.isError) showToast('当前视图不支持侧边栏打开文件');
  } catch {
    showToast('当前视图不支持打开文件');
  }
}

function wireProseInteractions(container: HTMLElement): void {
  container.querySelectorAll<HTMLButtonElement>('[data-copy-code]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const text = safeDecodeSegment(btn.dataset.copyCode || '') ?? '';
      try {
        await navigator.clipboard.writeText(text);
        btn.textContent = '已复制';
        window.setTimeout(() => (btn.textContent = '复制'), 1500);
      } catch {
        showToast('剪贴板不可用');
      }
    });
  });

  container.querySelectorAll<HTMLButtonElement>('[data-toggle-code]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const box = btn.closest('.markdown-code-block') as HTMLElement | null;
      if (!box) return;
      const collapsed = box.classList.toggle('collapsed');
      const key = box.dataset.codeKey;
      if (key) codeBlockCollapsed.set(key, collapsed);
      const foldBtn = box.querySelector<HTMLButtonElement>('.markdown-code-fold');
      if (foldBtn) foldBtn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    });
  });

  container.querySelectorAll<HTMLAnchorElement>('[data-md-link]').forEach((a) => {
    a.addEventListener('click', (e) => {
      e.preventDefault();
      const href = sanitizeHref(a.dataset.mdLink || '');
      if (!href) return;
      if (/^(https?:|mailto:)/i.test(href)) {
        void app.openLink({url: href});
      } else if (href.startsWith('#')) {
        const anchor = safeDecodeSegment(href.slice(1));
        if (anchor) document.getElementById(anchor)?.scrollIntoView();
      } else {
        void openFileInSidePane(href);
      }
    });
  });
}

const SVG_THINK = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="7" r="4.5"/><path d="M6.5 13h3M7 11.2v1.8M9 11.2v1.8"/></svg>';

function imageDataUrl(image: ToolImage): string | null {
  if (!/^image\/(png|jpeg|gif|webp|avif)$/i.test(image.mimeType) || !image.data || !/^[A-Za-z0-9+/=\r\n]+$/.test(image.data)) return null;
  return `data:${image.mimeType};base64,${image.data}`;
}

function showImagePreview(image: ToolImage): void {
  const src = imageDataUrl(image);
  if (!src) return;
  const dialog = document.createElement('dialog');
  dialog.className = 'image-preview-dialog';
  dialog.setAttribute('aria-label', image.description || '图片预览');
  const close = document.createElement('button');
  close.textContent = '关闭预览';
  close.addEventListener('click', () => dialog.close());
  const img = document.createElement('img');
  img.src = src;
  img.alt = image.description || '工具返回的图片';
  dialog.append(close, img);
  dialog.addEventListener('close', () => dialog.remove());
  document.body.appendChild(dialog);
  dialog.showModal();
  close.focus();
}

async function loadStepDetail(step: StepItem, roundKey: string, round: number): Promise<StepItem> {
  const key = `${roundKey}::${step.id}`;
  const cached = detailCache.get(key);
  if (cached && !cached.running && !step.running) return cached;
  const pending = detailRequests.get(key);
  if (pending) return pending;
  const repo = currentRepo;
  const slug = currentSlug;
  const conversationId = currentConversationId;
  detailPollPayloads.set(key, currentPayload);
  const request = (async () => {
    const result = await app.callServerTool({name: 'get_tool_detail', arguments: {repo, slug, round, call_id: step.id, conversation_id: conversationId || undefined}});
    const detail = (result?.structuredContent as {step?: StepItem} | undefined)?.step;
    if (result?.isError || !detail) throw new Error('无法读取详情');
    if (repo !== currentRepo || slug !== currentSlug || conversationId !== currentConversationId) throw new Error('任务已切换');
    detailCache.set(key, detail);
    detailVersions.set(key, (detailVersions.get(key) || 0) + 1);
    return detail;
  })();
  detailRequests.set(key, request);
  try { return await request; } finally { detailRequests.delete(key); }
}

function renderToolBody(step: StepItem): HTMLElement {
  const body = document.createElement('div');
  body.className = 'tool-card-body';
  const meta = step.tool_meta || {};
  const name = (step.name || '').toLowerCase();
  const pre = (text: string, cls = 'tool-code-preview', lang?: string) => {
    const node = document.createElement('pre');
    node.className = cls;
    if (lang && lang !== 'text') {
      node.innerHTML = text.split('\n').map((l) => highlightCodeLine(l, lang)).join('\n');
    } else {
      node.textContent = text;
    }
    return node;
  };
  const fileLang = langFromPath(meta.path);
  if (meta.path) {
    const path = document.createElement('div'); path.className = 'tool-path';
    path.textContent = `${meta.path}${meta.start_line ? `:${meta.start_line}${meta.end_line ? `–${meta.end_line}` : ''}` : ''}`;
    body.appendChild(path);
  }
  if (meta.diff && /edit|patch/.test(name)) {
    const stats = document.createElement('div'); stats.className = 'tool-diff-stats';
    stats.textContent = `+${meta.added || 0} / -${meta.deleted || 0}`;
    const diff = document.createElement('pre'); diff.className = 'tool-diff';
    for (const line of meta.diff) {
      const row = document.createElement('div'); row.className = `diff-line diff-${line.kind}`;
      row.textContent = `${line.kind === 'add' ? '+' : line.kind === 'remove' ? '-' : ' '}${line.text}`;
      diff.appendChild(row);
    }
    body.append(stats, diff);
  } else if (name === 'bash' || name === 'powershell') {
    body.appendChild(pre(meta.command || step.args_full || '', 'tool-command', 'bash'));
    if (meta.exit_code !== undefined) {
      const exit = document.createElement('span'); exit.className = meta.exit_code === 0 ? 'tag-ok' : 'tag-err';
      exit.textContent = `exit ${meta.exit_code}`; body.appendChild(exit);
    }
  } else if (name === 'write') {
    body.appendChild(pre(meta.code || step.args_full || '', 'tool-code-preview', fileLang));
  } else if (name !== 'read' && step.args_full) {
    body.appendChild(pre(step.args_full));
  }
  if (step.output_preview) {
    if (name === 'bash' || name === 'powershell') {
      const terminal = document.createElement('details'); terminal.className = 'terminal-output';
      const summary = document.createElement('summary'); summary.textContent = '终端输出';
      terminal.append(summary, pre(step.output_preview)); body.appendChild(terminal);
    } else if (name === 'read') {
      body.appendChild(pre(step.output_preview, 'tool-code-preview', fileLang));
    } else body.appendChild(pre(step.output_preview));
  }
  for (const image of meta.images || []) {
    const src = imageDataUrl(image);
    if (!src) {
      const label = document.createElement('div'); label.className = 'tool-image-placeholder';
      label.textContent = `${image.description || '图片结果'} · ${image.mimeType}（展开全文加载预览）`;
      body.appendChild(label);
      continue;
    }
    const button = document.createElement('button'); button.className = 'tool-image-button';
    button.setAttribute('aria-label', '放大图片');
    const img = document.createElement('img'); img.src = src; img.alt = image.description || '工具返回的图片'; img.loading = 'lazy';
    button.appendChild(img); button.addEventListener('click', () => showImagePreview(image)); body.appendChild(button);
  }
  if (!body.childNodes.length) body.textContent = '(无输出)';
  return body;
}

const SVG_READ = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4"><path d="M1.5 8s2.5-4.5 6.5-4.5S14.5 8 14.5 8s-2.5 4.5-6.5 4.5S1.5 8 1.5 8Z"/><circle cx="8" cy="8" r="2"/></svg>';
const SVG_EDIT = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"><path d="m10.5 2 3.5 3.5-8 8-4 .5.5-4Z M8.5 4l3.5 3.5"/></svg>';
const SVG_EXEC = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="m2 4 4 4-4 4m6 0h6"/></svg>';

function toolIconKind(name: string | undefined): string {
  const n = (name || '').toLowerCase();
  if (['read', 'grep', 'find', 'ls'].includes(n)) return 'read';
  if (['edit', 'write', 'multi_edit', 'apply_patch', 'notebook_edit'].includes(n)) return 'edit';
  if (['bash', 'powershell'].includes(n)) return 'exec';
  return 'think';
}

function activityIcon(kind: string, running?: boolean): HTMLElement {
  const icon = document.createElement('span');
  icon.className = `act-ico ${running ? 'live' : kind}`;
  icon.setAttribute('aria-hidden', 'true');
  icon.innerHTML = kind === 'read' ? SVG_READ : kind === 'edit' ? SVG_EDIT : kind === 'exec' ? SVG_EXEC : SVG_THINK;
  return icon;
}

function renderStep(step: StepItem, roundKey: string, idx: number, round = Number(roundKey.match(/::r(\d+)$/)?.[1] || 1)): HTMLElement {
  const stepId = step.id || `${step.kind}:${step.turn || 0}:${idx}`;
  const toolKey = `${roundKey}::${stepId}`;
  const detail = detailCache.get(toolKey);
  if (detail?.running && (!step.running || detailPollPayloads.get(toolKey) !== currentPayload) && !detailRequests.has(toolKey)) {
    void loadStepDetail(step, roundKey, round).then(() => {
      if (currentPayload) renderChat(currentPayload);
    }).catch(() => {});
  }
  const shown = detail ? {...step, ...detail, running: step.running, status: step.status} : step;
  if (step.kind === 'retry_warn' || step.kind === 'error' || step.kind === 'compaction') {
    const d = keyed(document.createElement('div'), toolKey);
    d.className = 'step-retry-warn';
    const label = step.kind === 'retry_warn' ? '重试' : step.kind === 'error' ? '错误' : '上下文压缩';
    d.textContent = `${label}：${step.text || ''}`;
    return d;
  }
  if (step.kind === 'commentary') {
    const d = keyed(document.createElement('div'), toolKey);
    d.className = 'step-commentary';
    d.innerHTML = renderMarkdown(step.text || '', toolKey);
    wireProseInteractions(d);
    return d;
  }
  const det = keyed(document.createElement('details'), toolKey) as HTMLDetailsElement;
  const isThinking = step.kind === 'think';
  det.className = isThinking ? 'thinking-block' : 'tool-card';
  det.open = isThinking ? (thinkingOpen.get(toolKey) ?? false) : expandedToolIds.has(toolKey) || (Boolean(step.running) && !collapsedToolIds.has(toolKey));
  det.addEventListener('toggle', () => {
    if (isThinking) thinkingOpen.set(toolKey, det.open);
    else if (det.open) { expandedToolIds.add(toolKey); collapsedToolIds.delete(toolKey); }
    else { expandedToolIds.delete(toolKey); collapsedToolIds.add(toolKey); }
  });
  const sum = document.createElement('summary');
  sum.className = isThinking ? 'thinking-summary' : 'tool-card-head';
  if (isThinking) {
    const label = document.createElement('span');
    label.textContent = step.running ? '思考中…' : '思考过程';
    sum.append(activityIcon('think', step.running), label);
  } else {
    const left = document.createElement('div'); left.className = 'tool-head-left';
    const dot = activityIcon(toolIconKind(step.name), step.running);
    const name = document.createElement('span'); name.className = 'tool-name'; name.textContent = step.name || 'tool';
    const arg = document.createElement('span'); arg.className = 'tool-arg-preview'; arg.textContent = step.tool_meta?.path || step.args_summary || '';
    left.append(dot, name, arg);
    const meta = document.createElement('div'); meta.className = 'tool-meta';
    const stateCls = step.is_error || step.status === 'interrupted' ? 'tag-err' : 'tag-ok';
    const stateTxt = step.status === 'interrupted' ? '已中断' : step.is_error ? 'ERR' : 'ok';
    const dur = typeof step.duration_ms === 'number' ? ` ${step.duration_ms}ms` : '';
    const hasDiffCounts = typeof step.tool_meta?.added === 'number' || typeof step.tool_meta?.deleted === 'number';
    const diffHtml = hasDiffCounts
      ? `<span class="tool-meta-diff"><span class="diff-add">+${step.tool_meta?.added || 0}</span><span class="diff-del">-${step.tool_meta?.deleted || 0}</span></span>`
      : '';
    meta.innerHTML = step.running ? `${diffHtml}<span class="tag-run">运行中…</span>` : `${diffHtml}<span class="${stateCls}">${stateTxt}${dur}</span>`;
    sum.append(left, meta);
  }
  det.appendChild(sum);
  const body = isThinking ? document.createElement('div') : renderToolBody(shown);
  body.dataset.patchKey = 'step-body';
  if (isThinking) { body.className = 'thinking-body prose'; body.innerHTML = renderMarkdown(shown.text || '', `${toolKey}::think`); wireProseInteractions(body); }
  if (detail) body.dataset.preserve = String(detailVersions.get(toolKey) || 1);
  det.appendChild(body);
  if (step.truncated || step.args_truncated || step.output_truncated || (step.tool_meta?.images?.length && !detail)) {
    const button = keyed(document.createElement('button'), 'load-detail') as HTMLButtonElement;
    button.className = 'detail-load'; button.textContent = detail ? '全文已加载' : '展开全文'; button.disabled = Boolean(detail);
    button.addEventListener('click', async () => {
      button.disabled = true; button.textContent = '正在加载…';
      try {
        const full = await loadStepDetail(step, roundKey, round);
        const replacement = isThinking ? document.createElement('div') : renderToolBody(full);
        if (isThinking) { replacement.className = 'thinking-body prose'; replacement.innerHTML = renderMarkdown(full.text || '', `${toolKey}::think`); wireProseInteractions(replacement); }
        replacement.dataset.patchKey = 'step-body'; replacement.dataset.preserve = String(detailVersions.get(toolKey) || 1);
        const visibleBody = det.querySelector('[data-patch-key="step-body"]');
        if (visibleBody) det.replaceChild(replacement, visibleBody);
        button.textContent = '全文已加载';
      } catch {
        button.disabled = false; button.textContent = '加载失败，重试';
      }
    });
    det.appendChild(button);
  }
  return det;
}

function renderChat(payload: MonitorPayload): void {
  const rounds = payload.rounds || [];
  const nextTaskKey = currentConversationId ? `${JSON.stringify(currentConversationId)}::${taskKey()}` : taskKey();
  const switching = renderedTaskKey !== nextTaskKey;
  if (switching && renderedTaskKey) taskScroll.set(renderedTaskKey, {top: el.scrollArea.scrollTop, atBottom: isNearBottom()});
  const savedScroll = switching ? taskScroll.get(nextTaskKey) : undefined;
  const wasAtBottom = switching ? (savedScroll?.atBottom ?? true) : isNearBottom();
  const previousTop = savedScroll?.top ?? el.scrollArea.scrollTop;
  const nextChat = document.createElement('div');

  if (rounds.length === 0) {
    if (payload.unbound) {
      const empty = document.createElement('div'); empty.className = 'empty-state';
      empty.innerHTML = '<h3>当前会话尚未运行 /pi-exec 任务</h3><p>侧边栏面板已按会话隔离，不会显示其他会话或项目的任务。<br/>在左侧对话中发送 <code>/pi-exec &lt;计划&gt;</code>，将自动绑定并实时展示本会话进度。</p>';
      const count = Number(payload.unbound_running_count || 0);
      if (Number.isSafeInteger(count) && count > 0) {
        const hint = document.createElement('div'); hint.className = 'empty-follow';
        const label = document.createElement('span'); label.textContent = `检测到后台有 ${count} 个正在运行的任务`;
        const follow = document.createElement('button'); follow.type = 'button'; follow.className = 'detail-load';
        follow.textContent = '一键开启跟随查看';
        follow.addEventListener('click', () => changeAutoFollow(true));
        hint.append(label, follow); empty.appendChild(hint);
      }
      nextChat.appendChild(empty);
    } else if (payload.pinned_conversation) {
      const slugTitle = payload.slug ? ` · 准备任务 ${escapeHtml(payload.slug)}` : '';
      const repoLine = payload.repo ? `当前仓库：<code>${escapeHtml(repoBasename(payload.repo))}</code><br/>` : '';
      nextChat.innerHTML =
        `<div class="empty-state"><h3>已绑定当前会话${slugTitle}</h3><p>${repoLine}正在等待 <code>/pi-exec</code> 派发启动，启动后将自动实时展示本会话进度。</p></div>`;
    } else {
      nextChat.innerHTML =
        '<div class="empty-state"><h3>等待 /pi-exec 任务</h3><p>在 Antigravity 对话中发送 <code>/pi-exec &lt;计划&gt;</code>，这里将以 Pi Web 对话形式实时展示执行过程与结果。</p></div>';
    }
  }

  for (const r of rounds) {
    const roundKey = `${nextTaskKey}::r${r.round}`;
    const block = keyed(document.createElement('div'), roundKey);
    block.className = 'round-block';

    // 1. User Bubble (right-aligned)
    const userWrap = document.createElement('div');
    userWrap.className = 'user-wrap';
    userWrap.dataset.patchKey = 'brief';
    const bubble = document.createElement('div');
    bubble.className = 'user-bubble';
    const headRow = document.createElement('div');
    headRow.className = 'user-bubble-body';
    const bubbleFoot = document.createElement('div');
    bubbleFoot.className = 'user-bubble-foot';
    const bTitle = document.createElement('div');
    bTitle.className = 'user-bubble-title';
    bTitle.textContent = r.brief_title || `Round ${r.round}`;
    const briefCopyText = r.brief_full || r.brief_summary || r.brief_title || '';
    const bCopy = document.createElement('button');
    bCopy.type = 'button';
    bCopy.className = 'msg-copy-btn';
    bCopy.title = '复制简报全文';
    bCopy.setAttribute('aria-label', '复制简报全文');
    bCopy.innerHTML = SVG_COPY;
    bCopy.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(briefCopyText);
        bCopy.innerHTML = SVG_CHECK;
        showToast('已复制简报');
        window.setTimeout(() => (bCopy.innerHTML = SVG_COPY), 1400);
      } catch {
        showToast('剪贴板不可用');
      }
    });
    headRow.appendChild(bTitle);
    bubble.appendChild(headRow);

    if (r.brief_summary && r.brief_summary !== r.brief_title) {
      const bSub = document.createElement('div');
      bSub.className = 'user-bubble-sub';
      bSub.innerHTML = renderMarkdown(r.brief_summary, `${roundKey}::brief-sub`);
      wireProseInteractions(bSub);
      headRow.appendChild(bSub);
    }

    if (r.brief_full && r.brief_full.length > (r.brief_summary?.length || 0) + 40) {
      const isExp = expandedBriefRounds.has(roundKey);
      const toggle = document.createElement('button');
      toggle.type = 'button';
      toggle.className = 'brief-toggle';
      toggle.textContent = isExp ? '收起完整简报 ▴' : '查看完整简报 ▾';
      const fullDiv = document.createElement('div');
      fullDiv.className = 'brief-full';
      fullDiv.style.display = isExp ? 'block' : 'none';
      fullDiv.innerHTML = renderMarkdown(r.brief_full, `${roundKey}::brief-full`);
      wireProseInteractions(fullDiv);
      toggle.setAttribute('aria-expanded', String(isExp));
      toggle.addEventListener('click', () => {
        if (expandedBriefRounds.has(roundKey)) {
          expandedBriefRounds.delete(roundKey);
          fullDiv.style.display = 'none';
          toggle.textContent = '查看完整简报 ▾';
        } else {
          expandedBriefRounds.add(roundKey);
          fullDiv.style.display = 'block';
          toggle.textContent = '收起完整简报 ▴';
        }
        toggle.setAttribute('aria-expanded', String(expandedBriefRounds.has(roundKey)));
      });
      bubble.appendChild(fullDiv);
      bubbleFoot.appendChild(toggle);
    }

    bubbleFoot.appendChild(bCopy);
    bubble.appendChild(bubbleFoot);
    const userMeta = document.createElement('div');
    userMeta.className = 'user-meta';
    const badge = document.createElement('span');
    badge.className = 'user-rbadge';
    badge.textContent = `R${r.round}`;
    const ts = document.createElement('span');
    const tsStart = fmtCnTime(r.started_at);
    ts.textContent = tsStart ? `任务简报 · ${tsStart}` : '任务简报';
    userMeta.append(badge, ts);
    userWrap.append(userMeta, bubble);
    block.appendChild(userWrap);

    const card = keyed(document.createElement('div'), 'assistant');
    card.className = `pi-card${r.running ? ' live' : ''}`;
    const elapsedSec = r.running && typeof r.started_epoch === 'number'
      ? Math.max(0, Date.now() / 1000 - r.started_epoch) : r.duration_sec;
    const cardHead = keyed(document.createElement('div'), 'model');
    cardHead.className = 'pi-card-head';
    const identity = document.createElement('div');
    identity.className = 'pi-head-l';
    const orb = document.createElement('span');
    orb.className = 'pi-orb'; orb.textContent = 'π'; orb.setAttribute('aria-hidden', 'true');
    const model = document.createElement('span');
    model.className = 'pi-name'; model.textContent = r.model_display || 'PI AGENT';
    identity.append(orb, model);
    if (r.agent) {
      const a = r.agent;
      const mode = ({auto: '自动路由', explicit: '显式指定', pipeline: '流水线', direct: '直接执行'} as Record<string,string>)[a.routing_mode || ''];
      const badge = roleLabel(a.name, a.color, 'agent-badge');
      const tooltip = [`@${a.id}`, sandboxNames[a.sandbox] || a.sandbox, mode, a.routing_reason].filter(Boolean).join(' · ');
      badge.setAttribute('title', tooltip);
      badge.setAttribute('aria-label', `${a.name}：${tooltip}`);
      identity.appendChild(badge);
    }
    if (r.effort) {
      const effort = document.createElement('span');
      effort.className = 'effort-tag'; effort.textContent = `· ${r.effort}`;
      identity.appendChild(effort);
    }
    const status = document.createElement('span');
    let tone = 'ok';
    if (r.running) {
      tone = 'live';
      const dot = document.createElement('span'); dot.className = 'status-dot running'; dot.setAttribute('aria-hidden', 'true');
      status.append(dot, document.createTextNode(r.active_tool?.name ? `执行 ${r.active_tool.name}…` : '思考中…'));
    } else if (r.status === 'mutation_violation') {
      tone = 'err'; status.textContent = '⚠ 越权改动';
    } else if (r.model_confirmed === false) {
      tone = 'err'; status.textContent = '✗ 漂移';
    } else if (r.status !== 'ok' || r.error_message || r.head_changed) {
      tone = ['error', 'model_mismatch'].includes(r.status) || r.error_message ? 'err' : 'warn';
      const label = r.error_message && r.status === 'ok' ? '报错' : r.head_changed && r.status === 'ok' ? 'HEAD 变更' : formatTaskStatus(r.status).label;
      status.textContent = `${label} · ${fmtSec(elapsedSec)}`;
    } else {
      status.textContent = `${r.model_confirmed === true ? '✓ 已核验' : '已完成'} · ${fmtSec(elapsedSec)}`;
      if (r.model_confirmed === true) status.title = '模型与思考强度已核验一致';
    }
    status.className = `pi-status-pill ${tone}`;
    cardHead.append(identity, status);
    card.appendChild(cardHead);

    // 2. Pi Web Collapsible Process Summary Line (> N 条消息 · M 次工具调用 · 耗时 Xs · $0.XXXX)
    const hasSteps = (r.steps && r.steps.length > 0) || r.running || r.tool_calls_count > 0;
    if (hasSteps) {
      const det = document.createElement('details');
      det.className = 'process-details';
      det.dataset.patchKey = 'process';
      const defaultOpen = r.running && !collapsedProcessRounds.has(roundKey);
      det.open = expandedProcessRounds.has(roundKey) || defaultOpen;
      det.addEventListener('toggle', () => {
        if (det.open) {
          expandedProcessRounds.add(roundKey);
          collapsedProcessRounds.delete(roundKey);
        } else {
          expandedProcessRounds.delete(roundKey);
          collapsedProcessRounds.add(roundKey);
        }
      });

      const sum = document.createElement('summary');
      sum.className = 'process-summary';
      const msgCount = Math.max(0, r.messages_count || 0);
      const costStr = `$${(r.usage?.cost || 0).toFixed(4)}`;

      const chev = document.createElement('span');
      chev.className = 'process-chevron';
      chev.innerHTML = SVG_CHEVRON;
      const txt = document.createElement('span');
      txt.textContent = `${msgCount} 条消息 · ${r.tool_calls_count} 次工具调用 · 耗时 ${fmtSec(elapsedSec)} · ${costStr}`;
      sum.append(chev, txt);

      if (r.running) {
        const pill = document.createElement('span');
        pill.className = 'live-pill';
        pill.textContent = '实时更新';
        sum.appendChild(pill);
      }
      det.appendChild(sum);

      const stepsWrap = document.createElement('div');
      stepsWrap.className = 'process-steps';
      stepsWrap.dataset.patchKey = 'steps';
      if (r.steps_omitted) {
        const omitted = keyed(document.createElement('div'), 'omitted');
        omitted.className = 'steps-omitted';
        omitted.textContent = `已省略较早 ${r.steps_omitted} 步 · 共 ${r.steps_total || r.steps.length + r.steps_omitted} 步`;
        stepsWrap.appendChild(omitted);
      }
      if (r.steps.length === 0 && r.running) {
        const waitEl = document.createElement('div');
        waitEl.className = 'step-think';
        waitEl.textContent = 'Pi 正在初始化并分析任务简报…';
        stepsWrap.appendChild(waitEl);
      } else {
        r.steps.forEach((st, idx) => stepsWrap.appendChild(renderStep(st, roundKey, idx + (r.steps_omitted || 0), r.round)));
      }
      det.appendChild(stepsWrap);
      const drawer = keyed(document.createElement('div'), 'drawer');
      drawer.className = 'drawer-wrap';
      drawer.appendChild(det);
      card.appendChild(drawer);
    }

    const cardBody = keyed(document.createElement('div'), 'body');
    cardBody.className = 'pi-card-body';
    card.appendChild(cardBody);

    // 4. Assistant Final / Streaming Markdown Reply
    const reply = r.running && r.streaming_markdown ? r.streaming_markdown : r.final_markdown;
    if (reply) {
      const prose = document.createElement('div');
      prose.className = 'prose';
      prose.dataset.patchKey = 'reply';
      prose.innerHTML = renderMarkdown(reply, `${roundKey}::reply`);
      wireProseInteractions(prose);
      cardBody.appendChild(prose);
    } else if (r.running) {
      const typing = document.createElement('div');
      typing.className = 'typing-row';
      typing.dataset.patchKey = 'typing';
      const label = r.active_tool?.name ? `Pi 正在执行 ${r.active_tool.name}…` : 'Pi 正在思考与执行中…';
      typing.innerHTML = `<span class="status-dot running"></span><span>${escapeHtml(label)}</span>`;
      cardBody.appendChild(typing);
    }

    if (r.mutation_violation === true || r.agent?.mutation_violation === true || r.status === 'mutation_violation') {
      const warning = document.createElement('div'); warning.className = 'inline-alert err';
      warning.dataset.patchKey = 'mutation-warning'; warning.setAttribute('role', 'alert');
      warning.textContent = '检测到只读或审验智能体越权改动仓库，已禁止自动续跑，请核查改动清单。';
      cardBody.appendChild(warning);
    }
    if (r.mutation_check_skipped === true || r.agent?.mutation_check_skipped === true) {
      const notice = document.createElement('div'); notice.className = 'inline-alert warn';
      notice.dataset.patchKey = 'mutation-skipped';
      notice.textContent = '本次未能完整执行写入审计：仓库不支持 Git 核验，或未取得完整的前后快照。';
      cardBody.appendChild(notice);
    }
    if (r.error_message || r.status === 'mutation_violation') {
      const errBox = document.createElement('div');
      errBox.className = 'inline-alert err';
      errBox.dataset.patchKey = 'error';
      errBox.textContent = r.status === 'mutation_violation'
        ? `越权改动，已阻断执行：${r.error_message || [...(r.files_changed || []), r.head_changed ? 'HEAD 变更' : ''].filter(Boolean).join('、') || '请检查仓库变更'}`
        : `${r.status.toUpperCase()}：${r.error_message}`;
      cardBody.appendChild(errBox);
    }

    if (r.head_changed) {
      const warnBox = document.createElement('div');
      warnBox.className = 'inline-alert warn';
      warnBox.dataset.patchKey = 'head-warning';
      warnBox.textContent = `⚠ 检测到新增 Git Commit：${(r.commits_created || []).join(' · ')}`;
      cardBody.appendChild(warnBox);
    }

    // 4b. Pi Web TurnWrittenFiles inline split chips (click to open in side pane, right icon copies path)
    const writtenPaths = r.written_files || [];
    if (writtenPaths.length > 0) {
      const bar = document.createElement('div');
      bar.className = 'written-files-bar';
      bar.dataset.patchKey = 'written-files';
      for (const fp of writtenPaths) {
        const chip = document.createElement('span');
        chip.className = 'written-file-chip';
        chip.dataset.patchKey = fp;
        const openBtn = document.createElement('button');
        openBtn.type = 'button';
        openBtn.className = 'written-file-open';
        openBtn.title = fp;
        const fname = fp.split('/').pop() || fp;
        openBtn.innerHTML = `${SVG_FILE}<span>${escapeHtml(fname)}</span>`;
        openBtn.addEventListener('click', () => void openFileInSidePane(fp));

        const cpBtn = document.createElement('button');
        cpBtn.type = 'button';
        cpBtn.className = 'written-file-copy';
        cpBtn.title = '复制路径';
        cpBtn.innerHTML = SVG_COPY;
        cpBtn.addEventListener('click', async () => {
          const full = fp.startsWith('/') || !currentRepo ? fp : `${currentRepo.replace(/\/+$/, '')}/${fp}`;
          try {
            await navigator.clipboard.writeText(full);
            cpBtn.innerHTML = SVG_CHECK;
            window.setTimeout(() => (cpBtn.innerHTML = SVG_COPY), 1400);
          } catch {
            showToast('剪贴板不可用');
          }
        });
        chip.append(openBtn, cpBtn);
        bar.appendChild(chip);
      }
      cardBody.appendChild(bar);
    }

    // 5. Pi Web Bottom Telemetry Row with crisp 9px SVG arrows
    const foot = document.createElement('div');
    foot.className = 'assistant-footer';
    foot.dataset.patchKey = 'telemetry';
    foot.setAttribute('aria-label', '本轮用量');
    const items = document.createElement('div');
    items.className = 'telemetry-items';
    const u = r.usage || {input: 0, output: 0, cacheRead: 0, cacheWrite: 0, cost: 0};
    items.innerHTML =
      `<span class="stat-part stat-in">${SVG_UP}<span>${fmtCompactNum(u.input)}</span></span>` +
      `<span class="stat-part stat-out">${SVG_DOWN}<span>${fmtCompactNum(u.output)}</span></span>` +
      `<span class="stat-part stat-read">R${fmtCompactNum(u.cacheRead)}</span>` +
      (u.cacheWrite > 0 ? `<span class="stat-part stat-write">W${fmtCompactNum(u.cacheWrite)}</span>` : '') +
      `<span class="stat-part stat-cost">$${(u.cost || 0).toFixed(4)}</span>`;
    const footRight = document.createElement('div');
    footRight.className = 'footer-right';
    if (reply) {
      const replyCopy = document.createElement('button');
      replyCopy.type = 'button';
      replyCopy.className = 'msg-copy-btn';
      replyCopy.title = '复制助手回复';
      replyCopy.setAttribute('aria-label', '复制助手回复');
      replyCopy.innerHTML = `${SVG_COPY}<span>复制</span>`;
      replyCopy.addEventListener('click', async () => {
        try {
          await navigator.clipboard.writeText(reply);
          replyCopy.innerHTML = `${SVG_CHECK}<span>已复制</span>`;
          showToast('已复制回复');
          window.setTimeout(() => (replyCopy.innerHTML = `${SVG_COPY}<span>复制</span>`), 1400);
        } catch {
          showToast('剪贴板不可用');
        }
      });
      footRight.appendChild(replyCopy);
    }
    const tsEnd = document.createElement('span');
    tsEnd.className = 'telemetry-ts';
    tsEnd.textContent = r.running ? '运行中…' : fmtCnTime(r.finished_at || r.started_at);
    footRight.appendChild(tsEnd);
    foot.append(items, footRight);
    card.appendChild(foot);
    block.appendChild(card);

    nextChat.appendChild(block);
  }

  patchChildren(el.viewChat, nextChat);
  renderedTaskKey = nextTaskKey;
  if (searchOpen && searchQuery) applySearchHighlights(false);
  if (wasAtBottom && activeView === 'chat') el.scrollArea.scrollTop = el.scrollArea.scrollHeight;
  else el.scrollArea.scrollTop = previousTop;
  taskScroll.set(nextTaskKey, {top: el.scrollArea.scrollTop, atBottom: wasAtBottom});
  updateScrollButton();
}

function diffCount(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : 0;
}

function renderFiles(payload: MonitorPayload): void {
  const c = el.viewFiles;
  c.innerHTML = '';
  const st = payload.state;
  if (!st) {
    c.innerHTML = '<div class="empty-state"><h3>暂无改动记录</h3></div>';
    return;
  }

  if (st.head_changed) {
    const w = document.createElement('div');
    w.className = 'inline-alert warn';
    w.style.marginBottom = '12px';
    w.textContent = `⚠ 检测到 HEAD 提交变更：${(st.commits_created || []).join(' · ')}`;
    c.appendChild(w);
  }

  const diffFiles = st.diff_stat?.files || [];
  const h1 = document.createElement('div');
  h1.className = 'section-head';
  h1.textContent = `Git 改动文件 (${diffFiles.length} · +${diffCount(st.diff_stat?.total_added)} / -${diffCount(st.diff_stat?.total_deleted)})`;
  c.appendChild(h1);

  if (diffFiles.length === 0) {
    const p = document.createElement('div');
    p.style.color = 'var(--fg-3)';
    p.style.fontSize = '12px';
    p.textContent = '暂无 Git 工作区改动';
    c.appendChild(p);
  } else {
    const list = document.createElement('div');
    list.className = 'file-list';
    for (const f of diffFiles) {
      const btn = document.createElement('button');
      btn.className = 'file-row';
      btn.title = '点击在侧边栏打开源码';
      const pSpan = document.createElement('span');
      pSpan.className = 'file-path';
      pSpan.textContent = f.path;
      const dSpan = document.createElement('span');
      dSpan.className = 'diff-nums';
      if (f.binary) {
        dSpan.textContent = 'binary';
      } else {
        const added = document.createElement('span'); added.className = 'diff-add'; added.textContent = `+${diffCount(f.added)}`;
        const deleted = document.createElement('span'); deleted.className = 'diff-del'; deleted.textContent = `-${diffCount(f.deleted)}`;
        dSpan.append(added, deleted);
      }
      btn.append(pSpan, dSpan);
      btn.addEventListener('click', () => void openFileInSidePane(f.path));
      list.appendChild(btn);
    }
    c.appendChild(list);
  }

  const touched = st.tool_touched_paths || [];
  const h2 = document.createElement('div');
  h2.className = 'section-head';
  h2.textContent = `工具直接编辑文件 (${touched.length})`;
  c.appendChild(h2);
  if (touched.length === 0) {
    const p = document.createElement('div');
    p.style.color = 'var(--fg-3)';
    p.style.fontSize = '12px';
    p.textContent = '无 write / edit 写入记录';
    c.appendChild(p);
  } else {
    const list = document.createElement('div');
    list.className = 'file-list';
    for (const tp of touched) {
      const btn = document.createElement('button');
      btn.className = 'file-row';
      btn.title = '点击在侧边栏打开文件';
      const sp = document.createElement('span');
      sp.className = 'file-path';
      sp.textContent = tp;
      btn.appendChild(sp);
      btn.addEventListener('click', () => void openFileInSidePane(tp));
      list.appendChild(btn);
    }
    c.appendChild(list);
  }

  const tc = Object.entries(st.tool_calls || {});
  const h3 = document.createElement('div');
  h3.className = 'section-head';
  h3.textContent = '工具调用统计';
  c.appendChild(h3);
  const chips = document.createElement('div');
  chips.className = 'chips-wrap';
  if (tc.length === 0) {
    chips.innerHTML = '<span class="chip">无</span>';
  } else {
    for (const [k, v] of tc.sort((a, b) => b[1] - a[1])) {
      const sp = document.createElement('span');
      sp.className = 'chip';
      sp.textContent = `${k} ×${v}`;
      chips.appendChild(sp);
    }
  }
  c.appendChild(chips);
}

function usageLabel(usage: Usage | undefined): string {
  if (!usage) return '';
  return `↑${fmtCompactNum(usage.input)} ↓${fmtCompactNum(usage.output)} R${fmtCompactNum(usage.cacheRead)} W${fmtCompactNum(usage.cacheWrite)} $${(usage.cost || 0).toFixed(4)}`;
}

function formatTaskStatus(status: string | undefined): {icon: string; label: string} {
  const s = (status || 'idle').toLowerCase();
  if (s === 'running') return {icon: '●', label: '运行中'};
  if (s === 'ok') return {icon: '✓', label: '完成'};
  if (s === 'timeout') return {icon: '⏱', label: '超时'};
  if (s === 'fallback') return {icon: '⚠', label: '限流'};
  if (s === 'mutation_violation') return {icon: '⚠', label: '越权改动'};
  if (s === 'budget_exceeded') return {icon: '⚠', label: '熔断'};
  if (s === 'interrupted') return {icon: '⚠', label: '中断'};
  if (s === 'error' || s === 'model_mismatch') return {icon: '✗', label: '报错'};
  return {icon: '○', label: '空闲'};
}

function clearSearchHighlights(): void {
  const marks = el.viewChat.querySelectorAll('mark.search-hit');
  for (const m of marks) {
    const parent = m.parentNode;
    if (!parent) continue;
    parent.replaceChild(document.createTextNode(m.textContent || ''), m);
  }
  searchHits = [];
  searchIndex = -1;
}

function applySearchHighlights(scrollToFirst = true): void {
  clearSearchHighlights();
  const q = searchQuery.trim();
  if (!q) {
    el.searchCount.textContent = '0 / 0';
    return;
  }
  const needle = q.toLowerCase();
  const hits: HTMLElement[] = [];

  function walk(node: Node): void {
    if (node.nodeType === 1) {
      const elem = node as HTMLElement;
      const tag = elem.tagName;
      if (tag === 'BUTTON' || tag === 'INPUT' || tag === 'SCRIPT' || tag === 'STYLE' || tag === 'SVG' || tag === 'MARK') return;
      if (elem.classList.contains('markdown-code-line-number')) return;
      for (const child of Array.from(elem.childNodes)) walk(child);
      return;
    }
    if (node.nodeType === 3 && node.nodeValue) {
      const text = node.nodeValue;
      const lower = text.toLowerCase();
      let idx = lower.indexOf(needle);
      if (idx === -1) return;
      const parent = node.parentNode;
      if (!parent) return;
      let cursor = 0;
      const frag: Node[] = [];
      while (idx !== -1) {
        if (idx > cursor) frag.push(document.createTextNode(text.slice(cursor, idx)));
        const mark = document.createElement('mark');
        mark.className = 'search-hit';
        mark.textContent = text.slice(idx, idx + q.length);
        frag.push(mark);
        hits.push(mark);
        cursor = idx + q.length;
        idx = lower.indexOf(needle, cursor);
      }
      if (cursor < text.length) frag.push(document.createTextNode(text.slice(cursor)));
      for (const part of frag) parent.insertBefore(part, node);
      parent.removeChild(node);
    }
  }

  walk(el.viewChat);
  searchHits = hits;
  if (hits.length === 0) {
    searchIndex = -1;
    el.searchCount.textContent = '0 / 0';
    return;
  }
  searchIndex = 0;
  focusSearchHit(scrollToFirst);
}

function focusSearchHit(scroll = true): void {
  searchHits.forEach((h, i) => h.classList.toggle('active', i === searchIndex));
  el.searchCount.textContent = searchHits.length > 0 ? `${searchIndex + 1} / ${searchHits.length}` : '0 / 0';
  if (scroll && searchIndex >= 0 && searchHits[searchIndex]) {
    searchHits[searchIndex].scrollIntoView?.({behavior: 'smooth', block: 'center'});
  }
}

function stepSearch(delta: number): void {
  if (searchHits.length === 0) return;
  searchIndex = (searchIndex + delta + searchHits.length) % searchHits.length;
  focusSearchHit(true);
}

function openSearch(): void {
  searchOpen = true;
  el.searchBar.classList.add('open');
  el.searchToggleBtn.classList.add('on');
  el.searchInput.focus();
  if (searchQuery) applySearchHighlights(true);
}

function closeSearch(): void {
  searchOpen = false;
  searchQuery = '';
  el.searchInput.value = '';
  el.searchBar.classList.remove('open');
  el.searchToggleBtn.classList.remove('on');
  clearSearchHighlights();
  el.searchCount.textContent = '0 / 0';
}

function renderRoundNav(payload: MonitorPayload): void {
  const rounds = payload.rounds || [];
  el.roundNav.innerHTML = '';
  if (rounds.length <= 1 || activeView !== 'chat') {
    el.roundNav.classList.remove('visible');
    return;
  }
  el.roundNav.classList.add('visible');
  const lbl = document.createElement('span');
  lbl.className = 'round-nav-label';
  lbl.textContent = '轮次:';
  el.roundNav.appendChild(lbl);
  const tKey = taskKey();
  for (const r of rounds) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'round-pill';
    const rStatus = (r.running ? 'running' : (r.status || 'ok')).toLowerCase();
    if (rStatus === 'running') btn.classList.add('running');
    else if (rStatus === 'ok') btn.classList.add('ok');
    else if (rStatus === 'timeout' || rStatus === 'fallback' || rStatus === 'budget_exceeded' || rStatus === 'interrupted') btn.classList.add('warn');
    else if (rStatus === 'mutation_violation' || rStatus === 'error' || rStatus === 'model_mismatch') btn.classList.add('err');
    const st = formatTaskStatus(rStatus);
    const dot = document.createElement('span');
    dot.className = 'round-pill-dot';
    dot.setAttribute('aria-hidden', 'true');
    btn.append(dot, document.createTextNode(`R${r.round} ${st.label}`));
    btn.title = `跳转到 Round ${r.round}（${st.label}）`;
    btn.setAttribute('aria-label', `跳转到第 ${r.round} 轮，状态${st.label}`);
    const targetKey = `${tKey}::r${r.round}`;
    btn.addEventListener('click', () => {
      const target = el.viewChat.querySelector(`[data-patch-key="${targetKey}"]`) as HTMLElement | null;
      target?.scrollIntoView?.({behavior: 'smooth', block: 'start'});
    });
    el.roundNav.appendChild(btn);
  }
}

function renderMicroRingSvg(percent: number | null): string {
  const size = 13;
  const stroke = 2;
  const r = (size - stroke) / 2;
  const cx = size / 2;
  if (percent === null || Number.isNaN(percent)) {
    return (
      `<svg class="ft-ring-svg" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-hidden="true">` +
        `<circle cx="${cx}" cy="${cx}" r="${r}" fill="none" stroke="var(--ft-track)" stroke-width="${stroke}" stroke-dasharray="2.4 2.4" />` +
      `</svg>`
    );
  }
  const clamped = Math.max(0, Math.min(100, percent));
  const c = 2 * Math.PI * r;
  const offset = c * (1 - clamped / 100);
  return (
    `<svg class="ft-ring-svg" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-hidden="true">` +
      `<circle cx="${cx}" cy="${cx}" r="${r}" fill="none" stroke="var(--ft-track)" stroke-width="${stroke}" />` +
      `<circle class="ft-ring-arc" cx="${cx}" cy="${cx}" r="${r}" fill="none" stroke="currentColor"` +
        ` stroke-width="${stroke}" stroke-linecap="round" stroke-opacity="${clamped > 0 ? 1 : 0}"` +
        ` stroke-dasharray="${c.toFixed(2)}" stroke-dashoffset="${offset.toFixed(2)}"` +
        ` transform="rotate(-90 ${cx} ${cx})" />` +
    `</svg>`
  );
}

function renderBottomTelemetry(payload: MonitorPayload): void {
  const st = payload.state;
  if (!currentRepo) {
    el.bottomGlow.className = 'bottom-glow-fill';
    el.bottomGlow.style.width = '0%';
    el.bottomMeta.innerHTML = `<span class="ft-idle">${payload.unbound ? '当前会话等待 /pi-exec 任务…' : '等待 /pi-exec 任务…'}</span>`;
    el.bottomMeta.title = '';
    return;
  }
  if (!st && payload.pinned_conversation) {
    const repoName = repoBasename(currentRepo);
    el.bottomGlow.className = 'bottom-glow-fill';
    el.bottomGlow.style.width = '0%';
    el.bottomMeta.innerHTML = `<span class="ft-idle">已绑定本会话 · ${escapeHtml(repoName)} · 等待启动…</span>`;
    el.bottomMeta.title = currentRepo;
    return;
  }

  // 1. Context percentage & top 2px glow strip
  const ctxCap = payload.context && typeof payload.context.capacity === 'number' && payload.context.capacity > 0 ? payload.context.capacity : null;
  const ctxPct = ctxCap !== null && typeof payload.context?.percent === 'number'
    ? Math.max(0, Math.min(100, payload.context.percent))
    : null;
  const ctxTone = ctxPct === null ? 'ft-tone-dim' : ctxPct >= 80 ? 'ft-tone-danger' : ctxPct >= 60 ? 'ft-tone-warn' : 'ft-tone-ok';
  const ctxFull = ctxPct !== null
    ? `上下文 ${ctxPct.toFixed(1)}% (${fmtCompactNum(payload.context?.used)} / ${fmtCompactNum(ctxCap!)})`
    : payload.context?.used
      ? `上下文已用 ${fmtCompactNum(payload.context.used)}（模型窗口容量未知）`
      : '上下文容量未知';

  if (ctxPct !== null) {
    const glowTone = ctxPct >= 80 ? 'danger' : ctxPct >= 60 ? 'warn' : 'ok';
    el.bottomGlow.className = `bottom-glow-fill ${glowTone}`;
    el.bottomGlow.style.width = `${Math.max(4, ctxPct)}%`;
  } else {
    el.bottomGlow.className = 'bottom-glow-fill';
    el.bottomGlow.style.width = '0%';
  }

  // 2. Cache hit percentage (aligned with displayed task_usage when available)
  const taskU = payload.task_usage || st?.usage;
  const hitDenom = taskU ? (taskU.input || 0) + (taskU.cacheRead || 0) : 0;
  const hitPct = hitDenom > 0
    ? (100 * (taskU!.cacheRead || 0)) / hitDenom
    : typeof st?.cache_hit_pct === 'number' && st.cache_hit_pct > 0
      ? st.cache_hit_pct
      : null;
  const hitTone = hitPct === null ? 'ft-tone-dim' : hitPct >= 70 ? 'ft-tone-ok' : hitPct >= 40 ? 'ft-tone-mid' : 'ft-tone-warn';
  const hitFull = hitPct !== null
    ? (hitDenom > 0
        ? `缓存命中率 ${hitPct.toFixed(1)}% (R${fmtCompactNum(taskU?.cacheRead)} / ${fmtCompactNum(hitDenom)})`
        : `缓存命中率 ${hitPct.toFixed(1)}%`)
    : '暂无缓存命中数据';

  // 3. Real-time / average token generation speed
  const sp = payload.speed || st?.speed || null;
  const tps = typeof sp?.tokens_per_sec === 'number' && sp.tokens_per_sec > 0 ? sp.tokens_per_sec : null;
  const isLiveSpeed = Boolean(st?.running && sp?.mode === 'live' && tps !== null);
  const speedCls = isLiveSpeed ? 'ft-speed-pill live' : tps !== null ? 'ft-speed-pill' : 'ft-speed-pill dim';
  const speedText = tps !== null ? `${tps.toFixed(1)}tok/s` : '--tok/s';
  const speedTitle = isLiveSpeed
    ? `实时生成速度 ${tps!.toFixed(1)} tok/s（近 4s 滑动窗口）`
    : tps !== null
      ? `本轮平均输出速度 ${tps.toFixed(1)} tok/s`
      : '等待输出速率统计';

  // 4. Repo & costs
  const repoName = repoBasename(currentRepo);
  const taskCost = taskU ? `$${(taskU.cost || 0).toFixed(4)}` : '';
  const repoCostNum = payload.repo_usage ? (payload.repo_usage.cost || 0) : payload.tasks_summary ? payload.tasks_summary.grand_cost : null;
  const repoCost = repoCostNum !== null ? `$${repoCostNum.toFixed(4)}` : '';
  const sid = st?.session_id ? st.session_id.slice(0, 8) : '';

  const row1Parts: string[] = [
    `<span class="ft-ring-item ${ctxTone}" title="${escapeHtml(ctxFull)}">${renderMicroRingSvg(ctxPct)}<span>Ctx ${ctxPct !== null ? `${Math.round(ctxPct)}%` : '--'}</span></span>`,
    `<span class="ft-ring-item ${hitTone}" title="${escapeHtml(hitFull)}">${renderMicroRingSvg(hitPct)}<span>缓存 ${hitPct !== null ? `${Math.round(hitPct)}%` : '--'}</span></span>`,
    `<span class="${speedCls}" title="${escapeHtml(speedTitle)}">${isLiveSpeed ? '<span class="ft-speed-dot" aria-hidden="true"></span>' : ''}${SVG_BOLT}<span>${escapeHtml(speedText)}</span></span>`,
    `<span class="ft-sep" aria-hidden="true">|</span>`,
    `<span class="ft-repo" title="${escapeHtml(currentRepo)}">${escapeHtml(repoName)}</span>`,
  ];
  if (taskCost || repoCost) {
    const costHtml = [
      taskCost ? `<span class="ft-cost" title="当前任务累计费用">${escapeHtml(taskCost)}</span>` : '',
      taskCost && repoCost ? '<span class="ft-cost-slash" aria-hidden="true">/</span>' : '',
      repoCost ? `<span class="ft-repo-cost" title="当前仓库累计费用">${escapeHtml(repoCost)}</span>` : '',
    ].join('');
    row1Parts.push(costHtml);
  }

  const row2Parts: string[] = [];
  if (taskU) {
    row2Parts.push(
      `<span class="ft-tok ft-tok-in" title="任务输入 Token"><span class="ft-tok-dot" aria-hidden="true"></span>↑${fmtCompactNum(taskU.input)}</span>`,
      `<span class="ft-tok ft-tok-out" title="任务输出 Token"><span class="ft-tok-dot" aria-hidden="true"></span>↓${fmtCompactNum(taskU.output)}</span>`,
      `<span class="ft-tok ft-tok-read" title="缓存读取 Token"><span class="ft-tok-dot" aria-hidden="true"></span>R${fmtCompactNum(taskU.cacheRead)}</span>`,
    );
    if (taskU.cacheWrite > 0) {
      row2Parts.push(
        `<span class="ft-tok ft-tok-write" title="缓存写入 Token"><span class="ft-tok-dot" aria-hidden="true"></span>W${fmtCompactNum(taskU.cacheWrite)}</span>`,
      );
    }
  }
  if (sid) {
    row2Parts.push(`<span class="ft-sid" title="Session ID: ${escapeHtml(st?.session_id || sid)}">· ${escapeHtml(sid)}</span>`);
  }

  el.bottomMeta.innerHTML =
    `<div class="ft-row-top">${row1Parts.join('')}</div>` +
    (row2Parts.length ? `<div class="ft-row-sub">${row2Parts.join('')}</div>` : '');

  const cacheWriteNote = taskU && !(taskU.cacheWrite > 0) ? '缓存写入：0（上游自动前缀缓存未单独上报写入量，不代表缓存未生效）' : '';
  const taskLine = taskU ? `任务 ${usageLabel(taskU)}` : '';
  const repoFull = payload.repo_usage ? `仓库累计 ${usageLabel(payload.repo_usage)}` : repoCost ? `仓库 ${repoCost}` : '';
  el.bottomMeta.title = [currentRepo, ctxFull, hitFull, speedTitle, taskLine, repoFull, cacheWriteNote].filter(Boolean).join('\n');
}

function renderChrome(payload: MonitorPayload): void {
  const st = payload.state;
  const s = (st?.status || 'idle').toLowerCase();
  const stInfo = formatTaskStatus(s);
  const tone = s === 'running'
    ? 'running'
    : s === 'ok'
      ? 'ok'
      : s === 'timeout' || s === 'fallback' || s === 'budget_exceeded' || s === 'interrupted'
        ? 'warn'
        : s === 'mutation_violation' || s === 'error' || s === 'model_mismatch'
          ? 'err'
          : '';
  el.statusDot.className = tone ? `status-dot ${tone}` : 'status-dot';
  el.taskPill.className = tone ? `task-pill ${tone}` : 'task-pill';
  el.statusDot.setAttribute('aria-label', `任务状态：${stInfo.label}`);
  el.statusDot.title = `当前状态：${stInfo.label}`;

  const roundCount = payload.rounds?.length || st?.round || 0;
  el.roundBadge.classList.toggle('visible', roundCount > 0);
  el.roundBadge.textContent = roundCount > 0 ? `r${roundCount}` : '';

  const fCount = st?.files_changed?.length || st?.tool_touched_paths?.length || 0;
  el.filesCountBadge.classList.toggle('visible', fCount > 0);
  el.filesCountBadge.textContent = fCount > 0 ? String(fCount) : '';
  el.filesTabBtn.setAttribute('aria-label', fCount > 0 ? `改动 (${fCount})` : '改动');

  // Track background task completion/failure unread markers
  const tasks = payload.tasks_summary?.tasks || [];
  const activeKey = taskKey();
  unreadTasks.delete(activeKey);
  for (const t of tasks) {
    const key = taskKey(currentRepo, t.slug);
    const nextStatus = (t.last_status || 'idle').toLowerCase();
    const prevStatus = knownTaskStatuses.get(key);
    if (prevStatus && prevStatus !== nextStatus && key !== activeKey && nextStatus !== 'running') {
      unreadTasks.add(key);
    }
    knownTaskStatuses.set(key, nextStatus);
  }
  const repoUnread = tasks.filter((t) => unreadTasks.has(taskKey(currentRepo, t.slug))).length;
  el.unreadBadge.classList.toggle('visible', repoUnread > 0);
  el.unreadBadge.textContent = repoUnread > 0 ? `${repoUnread} 新` : '';
  el.unreadBadge.title = repoUnread > 0 ? `${repoUnread} 个后台任务状态已更新` : '';

  // Populate task selector with status tags & unread markers
  el.taskSelect.innerHTML = '';
  if (payload.unbound) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = '当前会话 · 等待任务';
    opt.selected = true;
    el.taskSelect.appendChild(opt);
    renderRoundNav(payload);
    renderBottomTelemetry(payload);
    return;
  }
  const scopedRuns = (payload.active_runs || []).filter(r => !currentConversationId || !r.conversation_id || r.conversation_id === currentConversationId);
  const running = [...new Map(scopedRuns.filter(r => r.running)
    .map(r => [taskKey(r.repo, r.slug), r])).values()];
  const showRunning = running.length > 1 || running.some(r => r.repo !== currentRepo);
  const otherRecent = [...new Map(scopedRuns
    .filter(r => !r.running && r.repo !== currentRepo)
    .map(r => [taskKey(r.repo, r.slug), r])).values()].slice(0, 8);
  const grouped = showRunning || otherRecent.length > 0;
  let taskOptions: HTMLElement = el.taskSelect;
  if (showRunning) {
    const liveGroup = document.createElement('optgroup');
    liveGroup.label = currentConversationId ? '正在运行（当前会话）' : '正在运行（全部会话）';
    for (const r of running) {
      const opt = document.createElement('option');
      opt.value = taskKey(r.repo, r.slug);
      opt.textContent = `● [${repoBasename(r.repo)}] ${r.slug} · r${r.round} [运行中]`;
      liveGroup.appendChild(opt);
    }
    el.taskSelect.appendChild(liveGroup);
  }
  if (otherRecent.length) {
    const recentGroup = document.createElement('optgroup');
    recentGroup.label = '近期其他仓库';
    for (const r of otherRecent) {
      const opt = document.createElement('option');
      const ti = formatTaskStatus(r.status);
      opt.value = taskKey(r.repo, r.slug);
      opt.textContent = `${ti.icon} [${repoBasename(r.repo)}] ${r.slug} · r${r.round} [${ti.label}]`;
      recentGroup.appendChild(opt);
    }
    el.taskSelect.appendChild(recentGroup);
  }
  if (grouped) {
    const localGroup = document.createElement('optgroup');
    localGroup.label = '当前仓库任务';
    el.taskSelect.appendChild(localGroup);
    taskOptions = localGroup;
  }
  if (tasks.length === 0) {
    const opt = document.createElement('option');
    opt.value = currentSlug || '';
    if (payload.pinned_conversation) {
      const repoPrefix = currentRepo ? `[${repoBasename(currentRepo)}] ` : '';
      opt.textContent = currentSlug ? `${repoPrefix}${currentSlug} · 准备中` : `${repoPrefix}当前会话 · 等待任务`;
    } else {
      opt.textContent = currentSlug || 'Agy Pi Flow';
    }
    opt.selected = true;
    taskOptions.appendChild(opt);
  } else {
    let found = false;
    for (const t of tasks) {
      const opt = document.createElement('option');
      opt.value = t.slug;
      const ti = formatTaskStatus(t.last_status);
      const isUnread = unreadTasks.has(taskKey(currentRepo, t.slug));
      opt.textContent = `${ti.icon} ${t.slug} · r${t.rounds_count} [${ti.label}]${isUnread ? ' · 新' : ''}`;
      if (t.slug === currentSlug) {
        opt.selected = true;
        found = true;
      }
      taskOptions.appendChild(opt);
    }
    if (!found && currentSlug) {
      const opt = document.createElement('option');
      opt.value = currentSlug;
      opt.textContent = payload.state ? `● ${currentSlug} · live [运行中]` : `○ ${currentSlug} · 准备中`;
      opt.selected = true;
      taskOptions.prepend(opt);
    }
  }

  renderRoundNav(payload);
  renderBottomTelemetry(payload);
}

const sandboxNames: Record<string, string> = {'read-only':'只读', audit:'审验', 'workspace-write':'读写'};
const roleColors = {indigo:'靛蓝', emerald:'翠绿', amber:'琥珀', cyan:'青蓝', rose:'玫红', violet:'紫罗兰', slate:'岩灰'};
function roleLabel(name: string, color = 'slate', css = '') {
  const label = document.createElement('span');
  label.className = `role-dot ${css}`.trim();
  label.dataset.color = Object.hasOwn(roleColors, color) ? color : 'slate';
  label.textContent = name;
  return label;
}
let stageSignature = '';
function renderPipeline(payload: MonitorPayload) {
  const stages = payload.pipeline_stages || [];
  const signature = JSON.stringify([payload.repo, payload.slug, stages.map(s => [s.slug,s.stage,s.agent_name,s.agent_color,s.running,s.status])]);
  if (stageSignature === signature) return;
  stageSignature = signature;
  el.pipelineBar.hidden = stages.length < 2;
  el.pipelineBar.replaceChildren();
  if (el.pipelineBar.hidden) return;
  for (const stage of stages) {
    const btn = document.createElement('button');
    const icon = stage.running ? '●' : stage.status === 'ok' ? '✓' : ['idle','pending','queued'].includes(stage.status) ? '○' : '✗';
    const name = stage.agent_name || stage.stage || stage.slug;
    btn.className = 'pipeline-stage' + (icon === '✗' ? ' failed' : '');
    btn.title = `${name} · ${stage.stage} · ${formatTaskStatus(stage.status).label}`;
    btn.setAttribute('aria-label', btn.title);
    if (stage.slug === payload.slug) btn.setAttribute('aria-current','step');
    btn.append(roleLabel(name, stage.agent_color), icon);
    btn.addEventListener('click', () => selectTask(stage.slug));
    el.pipelineBar.appendChild(btn);
  }
}

function applyPayload(payload: MonitorPayload | undefined, force = false): void {
  if (!payload) return;
  currentPayload = payload;
  if (payload.repo !== undefined) currentRepo = payload.repo || null;
  if (payload.slug !== undefined) currentSlug = payload.slug || null;
  if (payload.pinned_conversation && payload.conversation_id) {
    currentConversationId = payload.conversation_id;
    boundConversationId = payload.conversation_id;
    if (payload.repo) boundRepo = payload.repo;
  }
  if (payload.pinned_slug || payload.pinned_repo || payload.pinned_conversation || (payload.unbound && !isGlobalSurface)) {
    setAutoFollowUi(false);
  }

  // Cheap signature check to avoid unnecessary DOM rebuilds when idle
  const sig = JSON.stringify({unbound: payload.unbound, unbound_running_count: payload.unbound_running_count, repo: payload.repo, slug: payload.slug, conversation_id: payload.conversation_id, state: payload.state, rounds: payload.rounds, tasks: payload.tasks_summary});

  renderChrome(payload);
  renderPipeline(payload);
  renderConfigPill(payload.exec_config);
  if (force || sig !== lastRenderSignature || payload.state?.running) {
    lastRenderSignature = sig;
    renderChat(payload);
    renderFiles(payload);
  }
}

async function pollOnce(force = false, notify = false): Promise<void> {
  if (document.hidden && !force) return;
  const seq = ++pollSeq;
  const repo = currentRepo;
  const slug = currentSlug;
  const follow = autoFollow;
  const conversation = currentConversationId;
  const isCurrent = () => seq === pollSeq && repo === currentRepo && slug === currentSlug && conversation === currentConversationId && follow === autoFollow;
  if (pollingTimer !== null) window.clearTimeout(pollingTimer);
  try {
    const res = await app.callServerTool({
      name: 'poll_pi_progress',
      arguments: {repo: repo || undefined, slug: slug || undefined,
        conversation_id: conversation || undefined, auto_follow_latest: follow},
    });
    if (!isCurrent()) return;
    const payload = res?.structuredContent as MonitorPayload | undefined;
    if (res?.isError || !payload) throw new Error('无有效看板数据');
    if (!follow && (
      (repo && payload.repo !== repo)
      || (slug && payload.slug !== slug)
      || (conversation && payload.conversation_id && payload.conversation_id !== conversation)
    )) {
      throw new Error('返回任务与当前选择不一致');
    }
    lastSuccessAt = Date.now();
    applyPayload(payload, force);
    if (notify) showToast('已刷新');
    else if (payload.switched_repo && payload.repo) showToast(`已切换仓库：${repoBasename(payload.repo)}`);
  } catch {
    if (!isCurrent()) return;
    const updated = lastSuccessAt === null ? '尚未成功更新' : `最后成功更新 ${new Date(lastSuccessAt).toLocaleTimeString()}`;
    el.bottomGlow.className = 'bottom-glow-fill';
    el.bottomGlow.style.width = '0%';
    el.bottomMeta.innerHTML = `<span class="ft-stale">数据可能已过期 · ${escapeHtml(updated)}</span>`;
    el.statusDot.className = 'status-dot warn';
    el.taskPill.className = 'task-pill warn';
    if (notify) showToast('刷新失败，请重试');
  } finally {
    if (seq === pollSeq) scheduleNextPoll();
  }
}

function scheduleNextPoll(): void {
  if (pollingTimer !== null) window.clearTimeout(pollingTimer);
  const delay = currentPayload?.state?.running
    ? 1000
    : currentPayload?.pinned_conversation && !currentPayload?.has_data
      ? 1500
      : 3500;
  pollingTimer = window.setTimeout(() => void pollOnce(false), delay);
}

// Configuration is fetched only on demand; monitor polls carry a small summary.
const CONFIG_EFFORTS = [['off', '关闭'], ['minimal', '极低'], ['low', '轻度'], ['medium', '中度'], ['high', '高度'], ['xhigh', '极高'], ['max', '最大']];
let configSnapshot: ConfigSnapshot | null = null;
let configScope: 'global' | 'repo' = 'global';
let configRepo: string | null = null;
let configEffort = 'low';
let lastThinkingEffort = 'low';
let effortLockedOff = false;
let userPickedScope = false;
let configBusy = false;
let configRequest = 0;
let configReturnFocus: HTMLElement | null = null;
let validatedConfig: {repo: string | null; effective: ExecConfig} | null = null;

function renderConfigPill(config?: ExecConfig): void {
  const value = config || {};
  const fullId = value.full_id || [value.provider, value.model].filter(Boolean).join('/');
  const label = fullId ? `${fullId} · ${value.effort || 'low'}` : '选择默认配置';
  const sources: Record<string, string> = {repo: '本仓', global: '全局', pi_settings: 'Pi默认', env: 'Env', catalog_fallback: '目录'};
  // The fast monitor deliberately does not inspect the catalog. Keep a previously
  // validated stale warning while the same repo/model configuration is unchanged.
  const known = validatedConfig?.repo === currentRepo ? validatedConfig.effective : null;
  const same = known && known.full_id === value.full_id && known.source === value.source && known.effort === value.effort;
  const warning = value.warning || (same ? known.warning : null);
  const stale = value.valid === false || value.stale_config || (same && known.valid === false);
  el.configPillText.textContent = label;
  el.configPillSource.textContent = sources[value.source || ''] || '默认';
  const summary = value.agents_summary;
  const staleAgent = configRepo === currentRepo && summary?.enabled !== 0 && configSnapshot?.agents?.some(a => a.enabled && a.resolved?.stale_config);
  el.pillAgents.textContent = summary ? (summary.enabled ? `${summary.enabled} 智能体` : '智能体已全禁用') : '';
  el.configPillBtn.classList.toggle('warn', !!(stale || staleAgent));
  el.configPillBtn.title = [label, el.configPillSource.textContent, el.pillAgents.textContent, warning, staleAgent && '智能体绑定模型已失效'].filter(Boolean).join(' · ');
  el.configPillBtn.setAttribute('aria-label', `默认执行配置：${el.configPillBtn.title}，点击设置`);
}

function selectedConfigModel(): ConfigModel | undefined {
  return configSnapshot?.models.find(model => model.provider === el.configProvider.value && model.model === el.configModel.value);
}

function setConfigBusy(busy: boolean): void {
  configBusy = busy;
  el.settingsModal.setAttribute('aria-busy', String(busy));
  ui.grid.disabled = busy || !configSnapshot;
  el.configFields.disabled = busy || !configSnapshot;
  el.configGlobalTab.disabled = busy;
  el.configRepoTab.disabled = busy || !configRepo;
  el.settingsRefreshBtn.disabled = busy;
  const hasSaved = configScope === 'repo' ? !!configSnapshot?.repo_config : !!configSnapshot?.global_config;
  el.configResetBtn.disabled = busy || !hasSaved;
  el.configSaveBtn.disabled = busy || !selectedConfigModel();
}

function renderConfigEfforts(): void {
  const model = selectedConfigModel();
  if (model?.thinking === false) {
    if (configEffort !== 'off') lastThinkingEffort = configEffort;
    configEffort = 'off';
    effortLockedOff = true;
  } else if (model) {
    if (effortLockedOff) configEffort = lastThinkingEffort !== 'off' ? lastThinkingEffort : 'low';
    effortLockedOff = false;
    if (configEffort !== 'off') lastThinkingEffort = configEffort;
  }
  el.configEfforts.replaceChildren();
  for (const [value, label] of CONFIG_EFFORTS) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'config-effort';
    button.dataset.effort = value;
    button.setAttribute('aria-pressed', String(configEffort === value));
    button.disabled = !model || (model.thinking === false && value !== 'off');
    const name = document.createElement('span'); name.textContent = label;
    const code = document.createElement('small'); code.textContent = value;
    button.append(name, code);
    button.addEventListener('click', () => {
      if (button.disabled || configBusy) return;
      configEffort = value;
      renderConfigEfforts();
    });
    el.configEfforts.appendChild(button);
  }
  const mapped = model?.thinking_level_map?.[configEffort];
  el.configEffortHint.textContent = model?.thinking === false ? '此模型不支持推理，深度已锁定为关闭。' :
    mapped && mapped !== configEffort ? `此模型会将 ${configEffort} 映射为 ${mapped}。` : '推理深度仅用于后续新任务，当前任务保持原配置。';
  renderCapabilities(el.configCapabilities, model);
  el.configPreview.textContent = model ? `${model.full_id}:${configEffort}` : '请先选择可用模型';
  el.configSaveBtn.disabled = configBusy || !model;
}

function renderCapabilities(container: HTMLElement, model?: ConfigModel) {
  container.replaceChildren();
  if (model) {
    for (const label of [`上下文 ${model.context || '未知'}`, `最大输出 ${model.max_out || '未知'}`, model.thinking ? '支持推理' : '无推理', model.images ? '支持图片' : '仅文本']) {
      const tag = document.createElement('span'); tag.textContent = label; container.appendChild(tag);
    }
  }
}

function renderConfigModels(preferred?: string): void {
  const models = configSnapshot?.models.filter(model => model.provider === el.configProvider.value) || [];
  el.configModel.replaceChildren();
  for (const model of models) {
    const option = document.createElement('option'); option.value = model.model;
    option.textContent = model.name && model.name !== model.model ? `${model.name} (${model.model})` : model.model;
    el.configModel.appendChild(option);
  }
  el.configModel.value = models.find(model => model.model === preferred)?.model || models[0]?.model || '';
  renderConfigEfforts();
}

function renderConfigForm(): void {
  if (!configSnapshot) return;
  const saved = configScope === 'repo' ? configSnapshot.repo_config : configSnapshot.global_config;
  // A global form must never inherit an unrelated repository override.
  const inherited = configScope === 'repo' ? configSnapshot.global_config : null;
  const piDefault = configSnapshot.pi_default?.model ? configSnapshot.pi_default : null;
  const fallback = configSnapshot.effective.source === 'repo' ? configSnapshot.models.find(model => model.thinking) || configSnapshot.models[0] : configSnapshot.effective;
  const chosen = saved || inherited || piDefault || fallback;
  effortLockedOff = false;
  configEffort = chosen?.effort || 'low';
  if (!CONFIG_EFFORTS.some(([value]) => value === configEffort)) configEffort = 'low';
  el.configProvider.replaceChildren();
  for (const provider of configSnapshot.providers) {
    const option = document.createElement('option'); option.value = provider.id;
    option.textContent = `${provider.label} · ${provider.model_count} 个模型${provider.is_pi_default ? ' · Pi默认' : ''}`;
    el.configProvider.appendChild(option);
  }
  const chosenProvider = chosen?.provider || configSnapshot.models.find(model => model.model === chosen?.model)?.provider;
  el.configProvider.value = configSnapshot.providers.find(provider => provider.id === chosenProvider)?.id || configSnapshot.providers[0]?.id || '';
  el.configGlobalTab.setAttribute('aria-selected', String(configScope === 'global'));
  el.configRepoTab.setAttribute('aria-selected', String(configScope === 'repo'));
  el.configRepoTab.textContent = configRepo ? `当前仓库 (${repoBasename(configRepo)})` : '当前仓库 (未选择)';
  el.configRepoTab.title = configRepo || '请先选择一个仓库';
  el.configRepoTab.classList.toggle('has-override', !!configSnapshot.repo_config);
  el.configResetBtn.textContent = configScope === 'repo' ? '清除本仓覆盖' : '恢复跟随 Pi 默认';
  const env = configSnapshot.env_override;
  const envActive = env === true || (typeof env === 'object' && env !== null && Object.values(env).some(Boolean));
  el.configEnvNotice.hidden = !envActive;
  const envDetails = typeof env === 'object' && env !== null
    ? [['PI_EXEC_DEFAULT_MODEL', env.model], ['PI_EXEC_DEFAULT_EFFORT', env.effort]].filter(([, value]) => !!value).map(([name, value]) => `${name}=${value}`).join('；') : '';
  el.configEnvNotice.textContent = `环境变量正在覆盖默认配置${envDetails ? `：${envDetails}` : ''}。保存后配置会保留，移除环境变量后生效。`;
  const selectedMissing = saved?.model && !configSnapshot.models.some(model => model.provider === saved.provider && model.model === saved.model);
  const warning = [configSnapshot.config_warning || (configSnapshot.config_corrupted ? '配置文件已损坏，请备份并修复后再保存。' : ''),
    selectedMissing ? '已保存的账号或模型已不可用，请重新选择并保存，或清除该覆盖。' : configSnapshot.effective.warning].filter(Boolean).join(' ');
  el.configWarning.hidden = !warning && configSnapshot.effective.valid !== false;
  el.configWarning.textContent = warning || (configSnapshot.effective.valid === false ? '当前默认配置不可用，请重新选择账号与模型。' : '');
  const inheritance = configScope === 'repo' && !saved && !warning && configSnapshot.effective.valid !== false
    ? `当前仓库尚未设置独立覆盖，将继承${configSnapshot.global_config ? '全局' : 'Pi'}默认配置。` : '';
  el.configStatus.textContent = configSnapshot.models.length ? configSnapshot.catalog_note || inheritance : '暂无可用模型。请先在 Pi 中配置账号与模型，再点击刷新模型。';
  renderConfigModels(chosen?.model || undefined);
  setConfigBusy(false);
}

function closeConfigModal(): void {
  protectDraft(() => {
    ++configRequest;
    el.settingsModal.close();
    configReturnFocus?.focus();
  });
}

async function loadConfig(refreshModels = false): Promise<void> {
  const request = ++configRequest;
  const repo = configRepo;
  setConfigBusy(true);
  el.configStatus.textContent = refreshModels ? '正在刷新 Pi 模型…' : '正在读取配置…';
  try {
    const result = await app.callServerTool({name: 'get_pi_config', arguments: {repo: repo || undefined, ...(refreshModels ? {refresh_models: true} : {})}});
    if (request !== configRequest || !el.settingsModal.open) return;
    const snapshot = result?.structuredContent as ConfigSnapshot | undefined;
    if (result?.isError || !snapshot || snapshot.ok === false || !Array.isArray(snapshot.models) || !Array.isArray(snapshot.providers)) throw new Error(snapshot?.error || '无法读取配置，请重试。');
    if (!configSnapshot && !userPickedScope && repo && snapshot.repo_config) configScope = 'repo';
    configSnapshot = snapshot;
    validatedConfig = {repo, effective: snapshot.effective};
    if (repo === currentRepo) renderConfigPill(snapshot.effective);
    renderConfigForm();
    renderAgentList();
    if (editingAgent?.id) syncAgentDraft(snapshot.agents?.find(a => a.id === editingAgent?.id));
    else if (editingAgent) renderAgentModels(true);
    else if (!byId('agentsPanel').hidden) editAgent(snapshot.agents?.[0], false);
    if (!editingAgent?.id || snapshot.agents?.some(a => a.id === editingAgent?.id)) ui.status.textContent = '';
  } catch (error) {
    if (request !== configRequest || !el.settingsModal.open) return;
    ui.status.textContent = el.configStatus.textContent = error instanceof Error ? error.message : '无法读取配置，请重试。';
  } finally {
    if (request === configRequest) setConfigBusy(false);
  }
}

function openConfigModal(): void {
  if (el.settingsModal.open) return;
  configReturnFocus = document.activeElement as HTMLElement | null;
  configRepo = currentRepo;
  configScope = configRepo && (currentPayload?.exec_config?.has_repo_override || currentPayload?.exec_config?.source === 'repo') ? 'repo' : 'global';
  userPickedScope = false;
  lastThinkingEffort = 'low';
  effortLockedOff = false;
  configSnapshot = null;
  editingAgent = null;
  dirtyFields.clear(); clearDraftPrompt(); byId('agentConflict').hidden = true;
  ui.status.textContent = '';
  ui.grid.classList.remove('editing');
  showAgentTab(false);
  renderAgentList();
  el.configProvider.replaceChildren(); el.configModel.replaceChildren();
  el.configEfforts.replaceChildren(); el.configCapabilities.replaceChildren();
  el.configPreview.textContent = '正在读取配置…';
  el.configWarning.hidden = true; el.configEnvNotice.hidden = true;
  el.configGlobalTab.setAttribute('aria-selected', String(configScope === 'global')); el.configRepoTab.setAttribute('aria-selected', String(configScope === 'repo'));
  el.configRepoTab.textContent = configRepo ? `当前仓库 (${repoBasename(configRepo)})` : '当前仓库 (未选择)';
  if (!el.settingsModal.open) el.settingsModal.showModal();
  void loadConfig();
}

async function saveConfig(action: 'set' | 'reset'): Promise<void> {
  if (configBusy || !configSnapshot || (configScope === 'repo' && !configRepo)) return;
  if (action === 'reset' && !(configScope === 'repo' ? configSnapshot.repo_config : configSnapshot.global_config)) return;
  const model = selectedConfigModel();
  if (action === 'set' && !model) return;
  const request = ++configRequest;
  const repo = configRepo;
  setConfigBusy(true);
  el.configStatus.textContent = action === 'reset' ? '正在重置配置…' : '正在保存配置…';
  try {
    const result = await app.callServerTool({name: 'save_pi_config', arguments: {
      scope: configScope, action, repo: repo || undefined,
      ...(action === 'set' && model ? {provider: model.provider, model: model.model, effort: configEffort} : {}),
    }});
    const snapshot = result?.structuredContent as ConfigSnapshot | undefined;
    if (request !== configRequest || !el.settingsModal.open) return;
    if (result?.isError || !snapshot || snapshot.ok === false || !Array.isArray(snapshot.models)) throw new Error(snapshot?.error || '配置未保存，请重试。');
    configSnapshot = snapshot;
    validatedConfig = {repo, effective: snapshot.effective};
    if (repo === currentRepo) {
      renderConfigPill(snapshot.effective);
      if (currentPayload) currentPayload.exec_config = snapshot.effective;
    }
    renderConfigForm();
    closeConfigModal();
    showToast(action === 'reset' ? '已重置默认配置' : '已保存默认执行配置');
  } catch (error) {
    if (request !== configRequest || !el.settingsModal.open) return;
    el.configStatus.textContent = error instanceof Error ? error.message : '配置未保存，请重试。';
  } finally {
    if (request === configRequest) setConfigBusy(false);
  }
}

// Keep raw input in native controls, and rebase only fields the user has not edited.
const agentInput = (id: string) => byId<HTMLInputElement>(id);
const button = (id: string) => byId<HTMLButtonElement>(id);
const ui = {
  tabs: [button('defaultsTab'), button('agentsTab')], count: byId('agentCount'),
  grid: byId<HTMLFieldSetElement>('agentGrid'), editor: byId('agentEditor'), list: byId('agentList'),
  status: byId('agentStatus'), warning: byId('agentWarning'), restore: button('agentRestore'),
  name: agentInput('agentName'), id: agentInput('agentId'), enabled: agentInput('agentEnabled'), auto: agentInput('agentAuto'),
  colors: byId('agentColors'), provider: byId<HTMLSelectElement>('agentProvider'), model: byId<HTMLSelectElement>('agentModel'),
  inherit: button('agentInherit'), pinned: button('agentPinned'), efforts: byId('agentEfforts'),
  sandbox: byId<HTMLSelectElement>('agentSandbox'), mcp: byId<HTMLSelectElement>('agentMcp'),
  description: byId<HTMLTextAreaElement>('agentDescription'), guide: byId<HTMLTextAreaElement>('agentGuide'),
  expand: button('agentExpand'), remove: button('agentDelete'), reset: button('agentReset'), copy: button('agentCopy'),
  save: button('agentSave'), cancel: button('agentCancel'), back: button('agentBack'), create: button('agentNew'),
};
const budgetFields = {timeout: agentInput('agentTimeout'), idle_timeout: agentInput('agentIdle'), max_turns: agentInput('agentTurns'), max_cost: agentInput('agentCost')};
let editingAgent: Agent | null = null;
const dirtyFields = new Set<string>();
function trackDraft(key: string, differs: boolean) {
  if (differs) dirtyFields.add(key);
  else dirtyFields.delete(key);
}
let pendingDraftAction: (() => void) | null = null;
let draftReturnFocus: HTMLElement | null = null;
function clearDraftPrompt() {
  pendingDraftAction = null;
  byId('agentDraftPrompt').hidden = true;
}
function protectDraft(action: () => void) {
  if (!dirtyFields.size) {action(); return;}
  if (!pendingDraftAction) draftReturnFocus = document.activeElement as HTMLElement | null;
  pendingDraftAction = action;
  byId('agentDraftPrompt').hidden = false;
  button('agentKeepEditing').focus();
}
button('agentDiscardDraft').addEventListener('click', () => {
  const action = pendingDraftAction;
  clearDraftPrompt();
  if (!action) return;
  cancelAgent();
  action();
});
button('agentKeepEditing').addEventListener('click', () => {clearDraftPrompt(); draftReturnFocus?.focus();});
button('agentLoadLatest').addEventListener('click', () => void loadConfig(true));
let agentColor = 'slate', agentEffort = 'medium', pinned = false, confirming = false;
const isWide = () => window.matchMedia?.('(min-width: 560px)').matches ?? false;

function confirmDelete(on = false) {
  confirming = on;
  ui.remove.classList.toggle('confirm', on);
  ui.remove.textContent = on ? '确认删除？' : '删除';
}
function showAgentTab(on: boolean) {
  confirmDelete();
  ui.tabs.forEach((tab, i) => {
    const active = i === Number(on);
    tab.setAttribute('aria-selected', String(active)); tab.tabIndex = active ? 0 : -1;
  });
  byId('defaultsPanel').hidden = on;
  byId('agentsPanel').hidden = !on;
  el.settingsModal.classList.toggle('agents-open', on);
  if (on && !editingAgent && configSnapshot) editAgent(configSnapshot.agents?.[0], false);
}
ui.tabs.forEach((tab, index) => {
  const select = (next: number) => {
    const action = () => {showAgentTab(next === 1); ui.tabs[next].focus();};
    if (next === 0 && ui.tabs[1].getAttribute('aria-selected') === 'true') protectDraft(action);
    else action();
  };
  tab.addEventListener('click', () => select(index));
  tab.addEventListener('keydown', e => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    const next = e.key === 'Home' ? 0 : e.key === 'End' ? 1 : 1-index;
    select(next);
  });
});

function renderAgentList() {
  const rows = configSnapshot?.agents || [];
  const enabled = rows.filter(a => a.enabled);
  const stale = enabled.some(a => a.resolved?.stale_config);
  ui.count.textContent = String(enabled.length);
  ui.count.classList.toggle('stale', stale);
  ui.count.setAttribute('aria-label', `已启用 ${enabled.length} 个${stale ? '，存在失效绑定' : ''}`);
  const deleted = configSnapshot?.deleted_builtins?.length || 0;
  ui.restore.hidden = !deleted;
  ui.restore.textContent = `恢复内置 (${deleted})`;
  ui.list.replaceChildren();
  for (const a of rows) {
    const card = document.createElement('div');
    card.className = 'agent-card';
    card.classList.toggle('disabled', !a.enabled);
    card.classList.toggle('selected', editingAgent?.id === a.id);
    const open = document.createElement('button'); open.className = 'agent-open';
    open.setAttribute('aria-pressed', String(editingAgent?.id === a.id));
    const title = document.createElement('strong'); title.append(roleLabel(a.name, a.color));
    const id = document.createElement('code'); id.textContent = `@${a.id}`;
    const meta = document.createElement('span');
    meta.append(id, a.builtin ? ' · 内置' : '', a.customized_fields?.length ? ' · 已改' : '');
    const model = document.createElement('span'); model.className = 'agent-model';
    const r = a.resolved;
    const modelName = a.model_mode === 'inherit' ? '继承默认' : `${a.provider}/${a.model}`;
    const adjusted = inheritedEffortNotice(a);
    model.textContent = `${r?.stale_config ? '⚠ 已失效 · ' : ''}${modelName} · ${adjusted || r?.effort || a.effort}`;
    model.title = r?.warning || r?.full_id || modelName;
    model.classList.toggle('stale', !!r?.stale_config);
    const info = document.createElement('span');
    info.textContent = [sandboxNames[a.sandbox], !a.auto_select && '仅 @调用', !a.enabled && '已禁用'].filter(Boolean).join(' · ');
    const desc = document.createElement('span'); desc.textContent = a.description; desc.title = a.description;
    open.append(title, meta, model, info, desc);
    open.addEventListener('click', () => {
      if (editingAgent?.id === a.id) {ui.grid.classList.add('editing'); ui.name.focus();}
      else protectDraft(() => {
        const selected = configSnapshot?.agents?.find(row => row.id === a.id);
        if (selected) editAgent(selected);
      });
    });
    const toggle = document.createElement('button'); toggle.className = 'agent-switch';
    toggle.setAttribute('role', 'switch'); toggle.setAttribute('aria-checked', String(a.enabled));
    toggle.setAttribute('aria-label', `启用 ${a.name}`);
    toggle.addEventListener('click', () => void manageAgent('toggle', {id:a.id, enabled:!a.enabled}));
    card.append(open, toggle); ui.list.appendChild(card);
  }
  if (!rows.length) ui.list.textContent = configSnapshot ? '暂无智能体。新建角色或恢复内置角色。' : '正在读取智能体…';
}

function editAgent(source?: Agent, detail = true) {
  dirtyFields.clear(); clearDraftPrompt(); byId('agentConflict').hidden = true;
  editingAgent = source || {id:'', name:'', color:'slate', sandbox:'workspace-write', enabled:true,
    auto_select:true, model_mode:'inherit', effort:'medium', description:'', developer_instructions:''};
  const a = editingAgent;
  ui.grid.classList.toggle('editing', detail);
  ui.status.textContent = '';
  ui.editor.scrollTop = 0;
  ui.name.value = a.name; ui.id.value = a.id; ui.id.readOnly = !!a.id;
  byId('agentIdHint').hidden = !!a.id;
  ui.enabled.checked = a.enabled; ui.auto.checked = a.auto_select;
  ui.sandbox.value = a.sandbox; ui.mcp.value = a.no_mcp == null ? '' : String(a.no_mcp);
  for (const [key, field] of Object.entries(budgetFields)) field.value = String(a.budget?.[key] ?? '');
  byId<HTMLDetailsElement>('agentAdvanced').open = false;
  ui.description.value = a.description; ui.guide.value = a.developer_instructions;
  agentColor = a.color; agentEffort = a.effort; pinned = a.model_mode === 'pinned';
  ui.reset.hidden = !a.builtin || !a.customized_fields?.length;
  ui.copy.hidden = ui.remove.hidden = !a.id;
  confirmDelete(); expandGuide(false); renderAgentList(); renderAgentModels(); renderBoundary(); countDraft();
  for (const swatch of ui.colors.children) swatch.setAttribute('aria-pressed', String((swatch as HTMLElement).dataset.color === agentColor));
  if (detail) ui.name.focus();
}
function inheritedEffortNotice(a: Agent) {
  return a.model_mode === 'inherit' && a.effort !== 'off' && a.resolved?.effort_adjusted === true
    ? `配置 ${a.effort} → 当前模型无推理，实际 off` : '';
}

function syncAgentDraft(latest?: Agent, syncEnabled = false) {
  if (!latest) {
    ui.status.textContent = '此智能体已不存在，草稿仍保留。可复制为新智能体。';
    return;
  }
  editingAgent = latest;
  if (syncEnabled) dirtyFields.delete('enabled');
  const clean = (key: string) => !dirtyFields.has(key);
  if (clean('name')) ui.name.value = latest.name;
  if (clean('enabled')) ui.enabled.checked = latest.enabled;
  if (clean('auto_select')) ui.auto.checked = latest.auto_select;
  if (clean('sandbox')) ui.sandbox.value = latest.sandbox;
  if (clean('no_mcp')) ui.mcp.value = latest.no_mcp == null ? '' : String(latest.no_mcp);
  if (clean('description')) ui.description.value = latest.description;
  if (clean('developer_instructions')) ui.guide.value = latest.developer_instructions;
  if (clean('color')) agentColor = latest.color;
  if (clean('effort')) agentEffort = latest.effort;
  if (clean('model_mode')) pinned = latest.model_mode === 'pinned';
  for (const [key, field] of Object.entries(budgetFields)) {
    if (clean(`budget.${key}`)) field.value = String(latest.budget?.[key] ?? '');
  }
  for (const swatch of ui.colors.children) swatch.setAttribute('aria-pressed', String((swatch as HTMLElement).dataset.color === agentColor));
  ui.reset.hidden = !latest.builtin || !latest.customized_fields?.length;
  renderAgentModels(!clean('model_mode')); renderBoundary(); countDraft();
  byId('agentConflict').hidden = true;
}

for (const [color, name] of Object.entries(roleColors)) {
  const swatch = document.createElement('button'); swatch.dataset.color = color;
  swatch.setAttribute('aria-label', name); swatch.title = name;
  swatch.addEventListener('click', () => {
    trackDraft('color', color !== editingAgent?.color);
    agentColor = color;
    for (const other of ui.colors.children) other.setAttribute('aria-pressed', String(other === swatch));
  });
  ui.colors.appendChild(swatch);
}
function renderBoundary() {
  const hints: Record<string,string> = {'read-only':'仅查看、搜索文件，不提供终端或写入工具。',
    audit:'可用 Bash 查看差异、运行无写入测试；检测到改动即阻断。',
    'workspace-write':'允许使用终端及编辑、写入工具修改工作区。'};
  byId('agentBoundary').textContent = hints[ui.sandbox.value];
  byId('agentReviewHint').hidden = ui.id.value !== 'reviewer' && ui.sandbox.value !== 'audit';
}
function countDraft() {
  const length = [...ui.guide.value].length;
  byId('descCount').textContent = `${[...ui.description.value].length} / 600`;
  byId('guideCount').textContent = `${length} / 16000 · ~${Math.ceil((length + (ui.guide.value.match(/[^\x00-\x7f]/g)?.length || 0) * 2) / 4)} tok`;
}
function expandGuide(on: boolean) {
  ui.guide.classList.toggle('expanded', on); ui.expand.textContent = on ? '收起' : '放大';
  ui.expand.setAttribute('aria-expanded', String(on));
}
function fillOptions(select: HTMLSelectElement, choices: [string,string][], preferred?: string | null) {
  select.replaceChildren();
  if (preferred && !choices.some(([v]) => v === preferred)) choices.unshift([preferred, `已失效 · ${preferred}`]);
  for (const [value, text] of choices) {
    const option = document.createElement('option'); option.value = value; option.textContent = text; select.appendChild(option);
  }
  select.value = preferred || choices[0]?.[0] || '';
}
function renderAgentModels(refresh = false) {
  if (!configSnapshot || !editingAgent) return;
  const provider = refresh ? ui.provider.value : editingAgent.provider || configSnapshot.effective.provider;
  const model = refresh ? ui.model.value : editingAgent.model || configSnapshot.effective.model;
  fillOptions(ui.provider, configSnapshot.providers.map(p => [p.id, `${p.label} · ${p.model_count} 个模型`]), provider);
  renderAgentChoices(model);
}
function renderAgentChoices(preferred?: string | null) {
  const models = configSnapshot?.models.filter(m => m.provider === ui.provider.value) || [];
  fillOptions(ui.model, models.map(m => [m.model, m.name && m.name !== m.model ? `${m.name} (${m.model})` : m.model]), preferred);
  renderAgentEfforts();
}
function selectedAgentModel() {
  return configSnapshot?.models.find(m => m.provider === ui.provider.value && m.model === ui.model.value);
}
function renderAgentEfforts() {
  const model = selectedAgentModel();
  const locked = pinned && model?.thinking === false;
  ui.inherit.setAttribute('aria-pressed', String(!pinned)); ui.pinned.setAttribute('aria-pressed', String(pinned));
  byId('agentSelectors').hidden = !pinned;
  const saved = configSnapshot?.agents?.find(a => a.id === editingAgent?.id);
  const stale = pinned ? !model || (saved?.resolved?.stale_config && saved.provider === ui.provider.value && saved.model === ui.model.value) : configSnapshot?.effective.valid === false;
  ui.warning.textContent = pinned ? '绑定模型已失效。请重新选择账号与模型，或改为继承默认模型。' : '继承的默认模型不可用，请检查默认模型设置。';
  renderCapabilities(byId('agentCaps'), model);
  ui.efforts.replaceChildren();
  for (const [value,label] of [['inherit','继承'], ...CONFIG_EFFORTS]) {
    const item = document.createElement('button'); item.className = 'config-effort'; item.dataset.effort = value;
    item.disabled = locked && value !== 'off';
    item.setAttribute('aria-pressed', String(value === (locked ? 'off' : agentEffort)));
    const code = document.createElement('small'); code.textContent = value; item.append(label, code);
    item.addEventListener('click', () => {
      if (item.disabled) return;
      trackDraft('effort', value !== editingAgent?.effort);
      agentEffort = value;
      for (const other of ui.efforts.children) other.setAttribute('aria-pressed', String(other === item));
    });
    ui.efforts.appendChild(item);
  }
  const effectiveModel = configSnapshot?.models.find(m => m.provider === configSnapshot?.effective.provider && m.model === configSnapshot?.effective.model);
  const adjusted = !pinned && effectiveModel?.thinking === false && agentEffort !== 'off'
    ? `配置 ${agentEffort} → 当前模型无推理，实际 off` : '';
  byId('agentEffortHint').textContent = locked ? '专属模型不支持推理，深度已锁定为关闭（off）。' : adjusted || '继承时使用当前生效配置的推理深度。';
  ui.save.disabled = pinned && !model;
  ui.warning.hidden = !stale;
}
function readAgentDraft(): Agent {
  const budget: Record<string,number> = {};
  for (const [key, field] of Object.entries(budgetFields)) {
    const invalid = (message: string): never => {
      byId<HTMLDetailsElement>('agentAdvanced').open = true;
      field.focus();
      throw new Error(message);
    };
    if (field.validity?.badInput) invalid('请填写有效的预算数值。');
    if (!field.value.trim()) continue;
    const n = Number(field.value);
    if (!Number.isFinite(n) || n < 0 || (key === 'timeout' && !n) || (key === 'max_turns' && !Number.isInteger(n)))
      invalid('总超时须大于 0，轮次须为非负整数，其他预算不得为负。');
    budget[key] = n;
  }
  return {id:ui.id.value.trim(), name:ui.name.value.trim(), color:agentColor, enabled:ui.enabled.checked,
    auto_select:ui.auto.checked, sandbox:ui.sandbox.value, model_mode:pinned ? 'pinned' : 'inherit',
    provider:pinned ? ui.provider.value : null, model:pinned ? ui.model.value : null,
    effort:pinned && selectedAgentModel()?.thinking === false ? 'off' : agentEffort,
    no_mcp:ui.mcp.value === '' ? null : ui.mcp.value === 'true', budget,
    description:ui.description.value.trim(), developer_instructions:ui.guide.value};
}
function saveAgent(copy = false) {
  try {
    const {id, ...payload} = readAgentDraft();
    if (copy) {
      editAgent({...payload, id:'', name:`${[...payload.name].slice(0,37).join('')} 副本`});
      ui.id.value = `${id.slice(0,27)}-copy`; dirtyFields.add('id'); ui.id.focus(); return;
    }
    if (!/^[a-z0-9][a-z0-9_-]{0,31}$/.test(id) || ['all','auto','default','none','inherit'].includes(id)) throw new Error('标识不符合规则或使用了保留字。');
    if (!payload.name || [...payload.name].length > 40) throw new Error('名称须为 1–40 字。');
    if ([...payload.description].length < 10 || [...payload.description].length > 600) throw new Error('说明须为 10–600 字。');
    if ([...payload.developer_instructions].length > 16000) throw new Error('开发指南不能超过 16000 字。');
    if (pinned && !selectedAgentModel()) throw new Error('请选择可用的专属模型。');
    if (!editingAgent?.id) {void manageAgent('create', {id, payload}); return;}
    const patch = Object.fromEntries(Object.entries(payload).filter(([key]) => dirtyFields.has(key)));
    if (dirtyFields.has('model_mode')) {
      Object.assign(patch, {provider: payload.provider, model: payload.model});
      if (pinned && selectedAgentModel()?.thinking === false) patch.effort = 'off';
    }
    if ([...dirtyFields].some(key => key.startsWith('budget.'))) patch.budget = payload.budget;
    if (!Object.keys(patch).length) {ui.status.textContent = '没有需要保存的修改。'; return;}
    void manageAgent('update', {id, payload: patch, expected_updated_at: editingAgent.updated_at ?? null});
  } catch (error) {ui.status.textContent = (error as Error).message;}
}
async function manageAgent(action: string, fields: {id?:string; enabled?:boolean; payload?:object; expected_updated_at?:string | null} = {}) {
  if (configBusy || !configSnapshot) return;
  const request = ++configRequest;
  const repo = configRepo;
  setConfigBusy(true); confirmDelete(); ui.status.textContent = '';
  try {
    const result = await app.callServerTool({name:'manage_pi_agent', arguments:{action, ...fields, ...(repo ? {repo} : {})}});
    if (request !== configRequest || !el.settingsModal.open) return;
    const snapshot = result?.structuredContent as ConfigSnapshot;
    if (snapshot?.conflict === true) {
      byId('agentConflict').hidden = false;
      setConfigBusy(false);
      button('agentLoadLatest').focus();
      return;
    }
    if (result?.isError || !Array.isArray(snapshot?.agents) || snapshot.ok === false) throw new Error(snapshot?.error || '操作失败，请重试。');
    configSnapshot = snapshot; validatedConfig = {repo, effective:snapshot.effective};
    if (repo === currentRepo) {
      renderConfigPill(snapshot.effective);
      if (currentPayload) currentPayload.exec_config = snapshot.effective;
    }
    if (action === 'toggle' || action === 'restore_builtins') {
      if (action === 'toggle' && editingAgent?.id === fields.id)
        syncAgentDraft(snapshot.agents.find(a => a.id === fields.id), true);
      renderAgentList();
      if (!editingAgent?.id && !ui.grid.classList.contains('editing')) editAgent(snapshot.agents[0], false);
    } else {
      const selected = snapshot.agents.find(a => a.id === fields.id);
      editAgent(selected || snapshot.agents[0], !!selected && action !== 'delete');
    }
    showToast(action === 'delete' ? '已删除智能体' : '已更新智能体');
  } catch (error) {
    if (request === configRequest) ui.status.textContent = (error as Error).message || '操作失败，请重试。';
  } finally {if (request === configRequest) setConfigBusy(false);}
}
function cancelAgent() {
  const rows = configSnapshot?.agents || [];
  editAgent(rows.find(a => a.id === editingAgent?.id) || rows[0], false);
  if (!isWide()) ui.create.focus();
}
ui.restore.addEventListener('click', () => void manageAgent('restore_builtins'));
ui.create.addEventListener('click', () => protectDraft(() => editAgent()));
ui.back.addEventListener('click', () => protectDraft(cancelAgent)); ui.cancel.addEventListener('click', () => protectDraft(cancelAgent));
ui.expand.addEventListener('click', () => expandGuide(!ui.guide.classList.contains('expanded')));
function trackModelBinding() {
  trackDraft('model_mode', pinned !== (editingAgent?.model_mode === 'pinned') ||
    (pinned && (ui.provider.value !== editingAgent?.provider || ui.model.value !== editingAgent?.model)));
}
ui.inherit.addEventListener('click', () => {pinned = false; trackModelBinding(); renderAgentEfforts();});
ui.pinned.addEventListener('click', () => {pinned = true; trackModelBinding(); renderAgentEfforts();});
ui.provider.addEventListener('change', () => {renderAgentChoices(); trackModelBinding();});
ui.model.addEventListener('change', () => {trackModelBinding(); renderAgentEfforts();});
for (const [key, field] of Object.entries({id:ui.id, name:ui.name, description:ui.description, developer_instructions:ui.guide,
                                           ...Object.fromEntries(Object.entries(budgetFields).map(([k,v]) => [`budget.${k}`,v]))})) {
  field.addEventListener('input', () => {
    const baseline = key.startsWith('budget.') ? editingAgent?.budget?.[key.slice(7)] : editingAgent?.[key as keyof Agent];
    trackDraft(key, Boolean((field as HTMLInputElement).validity?.badInput) || field.value !== String(baseline ?? ''));
    if (key === 'description' || key === 'developer_instructions') countDraft();
  });
}
for (const [key, field] of Object.entries({enabled:ui.enabled, auto_select:ui.auto, sandbox:ui.sandbox, no_mcp:ui.mcp})) {
  field.addEventListener('change', () => {
    const value = key === 'enabled' || key === 'auto_select' ? (field as HTMLInputElement).checked
      : key === 'no_mcp' ? (field.value === '' ? null : field.value === 'true') : field.value;
    trackDraft(key, value !== (editingAgent?.[key as keyof Agent] ?? null));
    if (key === 'sandbox') renderBoundary();
  });
}
ui.remove.addEventListener('click', () => {
  if (!editingAgent?.id) return;
  if (!confirming) confirmDelete(true); else void manageAgent('delete', {id:editingAgent.id});
});
ui.reset.addEventListener('click', () => {if (editingAgent?.id) void manageAgent('reset', {id:editingAgent.id});});
ui.copy.addEventListener('click', () => saveAgent(true)); ui.save.addEventListener('click', () => saveAgent());

el.settingsBtn.addEventListener('click', openConfigModal);
el.configPillBtn.addEventListener('click', openConfigModal);
el.settingsCloseBtn.addEventListener('click', closeConfigModal);
el.configCancelBtn.addEventListener('click', closeConfigModal);
el.settingsModal.addEventListener('cancel', (event) => {event.preventDefault(); closeConfigModal();});
el.settingsModal.addEventListener('click', (event) => {if (event.target === el.settingsModal) closeConfigModal();});
el.settingsRefreshBtn.addEventListener('click', () => void loadConfig(true));
el.configGlobalTab.addEventListener('click', () => {if (!configBusy) {userPickedScope = true; configScope = 'global'; renderConfigForm();}});
el.configRepoTab.addEventListener('click', () => {if (!configBusy && configRepo) {userPickedScope = true; configScope = 'repo'; renderConfigForm();}});
el.configProvider.addEventListener('change', () => {renderConfigModels();});
el.configModel.addEventListener('change', renderConfigEfforts);
el.configResetBtn.addEventListener('click', () => void saveConfig('reset'));
el.configSaveBtn.addEventListener('click', () => void saveConfig('set'));

// UI events
document.querySelectorAll<HTMLButtonElement>('.seg-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const v = btn.dataset.view as 'chat' | 'files';
    activeView = v;
    document.querySelectorAll('.seg-btn').forEach((b) => {
      const active = b === btn;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    el.viewChat.classList.toggle('active', v === 'chat');
    el.viewFiles.classList.toggle('active', v === 'files');
    if (currentPayload) renderRoundNav(currentPayload);
    updateScrollButton();
  });
});

el.searchToggleBtn.addEventListener('click', () => {
  if (searchOpen) closeSearch();
  else openSearch();
});

el.searchInput.addEventListener('input', () => {
  searchQuery = el.searchInput.value;
  applySearchHighlights(true);
});

el.searchInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    e.preventDefault();
    stepSearch(e.shiftKey ? -1 : 1);
  } else if (e.key === 'Escape') {
    e.preventDefault();
    closeSearch();
  }
});

el.searchPrevBtn.addEventListener('click', () => stepSearch(-1));
el.searchNextBtn.addEventListener('click', () => stepSearch(1));
el.searchCloseBtn.addEventListener('click', () => closeSearch());

document.addEventListener('keydown', (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'f') {
    e.preventDefault();
    openSearch();
  } else if (e.key === 'Escape' && searchOpen) {
    closeSearch();
  }
});

function changeAutoFollow(next: boolean) {
  setAutoFollowUi(next);
  if (next) {
    currentConversationId = null;
    showToast('已开启跨会话自动跟随');
  } else if (boundConversationId) {
    currentConversationId = boundConversationId;
    currentRepo = boundRepo;
    currentSlug = null;
    lastRenderSignature = '';
    showToast('已恢复仅显示当前会话');
  } else if (!isGlobalSurface) {
    currentRepo = null;
    currentSlug = null;
    currentConversationId = null;
    lastRenderSignature = '';
    showToast('已关闭跨会话跟随');
  } else {
    showToast('已锁定当前任务');
  }
  void pollOnce(true);
}
el.autoFollowBtn.addEventListener('click', () => changeAutoFollow(!autoFollow));

el.refreshBtn.addEventListener('click', () => {
  el.refreshBtn.classList.remove('spinning');
  window.setTimeout(() => el.refreshBtn.classList.add('spinning'), 0);
  window.setTimeout(() => el.refreshBtn.classList.remove('spinning'), 500);
  void pollOnce(true, true);
});

function selectTask(chosen: string) {
  if (!chosen) return;
  const conversation = autoFollow ? null : boundConversationId || currentConversationId;
  setAutoFollowUi(false);
  currentConversationId = conversation;
  const separator = chosen.lastIndexOf('::');
  if (separator >= 0) {
    currentRepo = chosen.slice(0, separator);
    currentSlug = chosen.slice(separator + 2);
  } else {
    currentSlug = chosen;
  }
  receivedToolTarget = true;
  cancelInitPoll();
  unreadTasks.delete(taskKey());
  lastRenderSignature = '';
  void pollOnce(true);
}
el.taskSelect.addEventListener('change', () => selectTask(el.taskSelect.value));

document.addEventListener('selectionchange', () => {
  if (document.getSelection?.()?.isCollapsed && currentPayload) renderChat(currentPayload);
});
el.scrollArea.addEventListener('scroll', () => {
  if (renderedTaskKey) taskScroll.set(renderedTaskKey, {top: el.scrollArea.scrollTop, atBottom: isNearBottom()});
  updateScrollButton();
});
el.scrollBottomBtn.addEventListener('click', () => {
  el.scrollArea.scrollTop = el.scrollArea.scrollHeight;
  updateScrollButton();
});

function renderUpdateBanner(): void {
  const info = updateInfo;
  const curVer = info?.current_version || APP_VERSION;
  const targetVer = info?.installed_version || info?.latest_version || '';

  if (updateInstalling) {
    el.versionBtn.textContent = `v${curVer} ↻`;
    el.versionBtn.title = targetVer ? `正在自动升级至 v${targetVer}…` : '正在升级…';
  } else if (info?.has_update) {
    el.versionBtn.textContent = `v${curVer} ↑`;
    el.versionBtn.title = `发现新版本 v${info.latest_version} · 点击更新 · 右键切换自动升级（当前：${autoUpdateEnabled ? '开' : '关'}）`;
  } else if (info?.panel_reload_required && info.installed_version) {
    el.versionBtn.textContent = `v${info.installed_version} ✦`;
    el.versionBtn.title = `已热升级至 v${info.installed_version}，重开此面板加载新界面 · 右键切换自动升级（当前：${autoUpdateEnabled ? '开' : '关'}）`;
  } else {
    el.versionBtn.textContent = `v${curVer}`;
    el.versionBtn.title = `点击检查 GitHub Release 更新 · 右键切换自动升级（当前：${autoUpdateEnabled ? '开' : '关'}）`;
  }
  el.versionBtn.classList.toggle('has-update', Boolean(info?.has_update || info?.panel_reload_required));
  el.versionBtn.classList.toggle('updating', updateInstalling);

  el.updateAutoToggleBtn.textContent = autoUpdateEnabled ? '自动升级: 开' : '自动升级: 关';
  el.updateAutoToggleBtn.classList.toggle('on', autoUpdateEnabled);
  el.updateAutoToggleBtn.setAttribute('aria-pressed', autoUpdateEnabled ? 'true' : 'false');
  el.updateAutoToggleBtn.disabled = autoUpdateToggling || updateInstalling;

  el.updateBanner.className = 'update-banner';
  el.updateBannerTitle.textContent = '发现 Agy Pi Flow 新版本';
  el.updateBannerVersion.textContent = '';
  el.updateBannerVersion.style.display = 'none';
  el.updateNotesBtn.style.display = 'none';
  el.updateApplyBtn.style.display = 'none';
  el.updateApplyBtn.disabled = false;
  el.updateDismissBtn.textContent = '忽略此版本';

  if (!info) return;

  if (targetVer) {
    const fromVer = info.panel_reload_required ? APP_VERSION : curVer;
    el.updateBannerVersion.textContent = fromVer && fromVer !== targetVer ? `v${fromVer} → v${targetVer}` : `v${targetVer}`;
    el.updateBannerVersion.style.display = 'inline-flex';
  }

  if (updateErrorText) {
    el.updateBanner.classList.add('visible', 'err');
    el.updateBannerTitle.textContent = 'Agy Pi Flow 更新失败';
    el.updateBannerText.textContent = updateErrorText;
    el.updateDismissBtn.textContent = '关闭';
    if (info.release_url) {
      el.updateNotesBtn.style.display = 'inline-flex';
      el.updateNotesBtn.textContent = 'Release';
    }
    if (info.has_update && !info.is_git_checkout) {
      el.updateApplyBtn.style.display = 'inline-flex';
      el.updateApplyBtn.textContent = '重试更新';
    }
    return;
  }

  if (info.restart_required && info.installed_version) {
    el.updateBanner.classList.add('visible', 'done');
    el.updateBannerTitle.textContent = 'Agy Pi Flow 更新完成';
    el.updateBannerText.textContent = `已更新至 v${info.installed_version}，请在 MCP Servers 中刷新服务或重启 Antigravity 生效`;
    el.updateDismissBtn.textContent = '知道了';
    if (info.release_url) {
      el.updateNotesBtn.style.display = 'inline-flex';
      el.updateNotesBtn.textContent = 'Release';
    }
    return;
  }

  if (info.panel_reload_required && info.installed_version) {
    el.updateBanner.classList.add('visible', 'done');
    el.updateBannerTitle.textContent = 'Agy Pi Flow 已热升级';
    el.updateBannerText.textContent = `已热升级至 v${info.installed_version}（后端与 /pi-exec 已立即生效），关闭并重开此面板即可加载新界面，无需重启客户端`;
    el.updateDismissBtn.textContent = '知道了';
    if (info.release_url) {
      el.updateNotesBtn.style.display = 'inline-flex';
      el.updateNotesBtn.textContent = 'Release';
    }
    return;
  }

  if (info.has_update && info.latest_version && dismissedUpdateVersion !== info.latest_version) {
    el.updateBanner.classList.add('visible');
    el.updateBannerTitle.textContent = autoInstallingActive ? '正在自动升级 Agy Pi Flow' : '发现 Agy Pi Flow 新版本';
    el.updateBannerText.textContent = info.is_git_checkout
      ? `发现新版本 v${info.latest_version}（当前 v${curVer}，开发仓库请 git pull && ./install.sh）`
      : updateInstalling
        ? `正在下载并热升级至 v${info.latest_version}（完成后自动生效，无需重启客户端）…`
        : `发现新版本 v${info.latest_version}（当前 v${curVer}），点击一键更新即可升级。`;
    el.updateDismissBtn.textContent = '忽略此版本';
    if (info.release_url) {
      el.updateNotesBtn.style.display = 'inline-flex';
      el.updateNotesBtn.textContent = '更新说明';
    }
    if (!info.is_git_checkout) {
      el.updateApplyBtn.style.display = 'inline-flex';
      el.updateApplyBtn.disabled = updateInstalling;
      el.updateApplyBtn.textContent = updateInstalling ? '正在更新…' : '一键更新';
    }
  }
}

async function checkPluginUpdate(force = false): Promise<UpdateCheckResult | null> {
  lastUpdateCheckAt = Date.now();
  try {
    const res = await app.callServerTool({
      name: 'check_plugin_update',
      arguments: {force, client_version: APP_VERSION},
    });
    const data = res?.structuredContent as UpdateCheckResult | undefined;
    if (!data) throw new Error('无版本信息返回');
    if (typeof data.auto_update === 'boolean') autoUpdateEnabled = data.auto_update;
    updateInfo = data;
    updateErrorText = null;
    if (force) dismissedUpdateVersion = null;
    renderUpdateBanner();

    const shouldAutoInstall = Boolean(
      data.ok
      && data.has_update
      && data.latest_version
      && data.auto_update === true
      && !data.is_git_checkout
      && !updateInstalling
      && (force || autoUpdateAttemptedVersion !== data.latest_version),
    );
    if (shouldAutoInstall && data.latest_version) {
      autoUpdateAttemptedVersion = data.latest_version;
      if (force) showToast(`发现新版本 v${data.latest_version}，正在自动热升级…`);
      void installPluginUpdate(true);
      return data;
    }

    if (force) {
      if (!data.ok) showToast(`检查更新失败：${data.error || '网络异常'}`);
      else if (data.restart_required && data.installed_version) showToast(`已更新至 v${data.installed_version}，请刷新 MCP 服务或重启 Antigravity 生效`);
      else if (data.panel_reload_required && data.installed_version) showToast(`已热升级至 v${data.installed_version}，重开此面板即可加载新界面`);
      else if (data.has_update && data.latest_version) showToast(`发现新版本 v${data.latest_version}`);
      else showToast(`当前已是最新版本 v${data.current_version || APP_VERSION}（自动升级：${autoUpdateEnabled ? '开' : '关'}）`);
    }
    return data;
  } catch {
    if (force) showToast('检查更新失败，请稍后重试');
    return null;
  }
}

async function installPluginUpdate(isAuto = false): Promise<UpdateInstallResult | null> {
  if (updateInstalling || !updateInfo?.latest_version) return null;
  updateInstalling = true;
  autoInstallingActive = isAuto;
  updateErrorText = null;
  renderUpdateBanner();
  try {
    const res = await app.callServerTool({
      name: 'install_plugin_update',
      arguments: {version: updateInfo.latest_version, auto: isAuto},
    });
    const data = res?.structuredContent as UpdateInstallResult | undefined;
    if (!data || !data.ok) {
      const rollbackNote = data?.rolled_back ? '（已自动回滚原版本）' : '';
      updateErrorText = `${data?.error || '更新失败'}${rollbackNote}`;
      showToast(isAuto ? '自动升级失败' : '更新失败');
      return data || null;
    }
    const hotReloaded = Boolean(data.hot_reloaded);
    const installedVer = data.installed_version || updateInfo.latest_version;
    const restartReq = typeof data.restart_required === 'boolean' ? data.restart_required : !hotReloaded;
    const panelReloadReq = Boolean(data.panel_reload_required);
    updateInfo = {
      ...updateInfo,
      current_version: hotReloaded ? (data.current_version || installedVer) : updateInfo.current_version,
      has_update: false,
      restart_required: restartReq,
      panel_reload_required: !restartReq && panelReloadReq,
      installed_version: installedVer,
    };
    showToast(
      data.message
      || (hotReloaded && !panelReloadReq && !restartReq
        ? `已热升级至 v${installedVer}，已立即生效`
        : `已更新至 v${installedVer}`),
    );
    return data;
  } catch {
    updateErrorText = '更新请求异常，请稍后重试或前往 Release 手动更新';
    showToast(isAuto ? '自动升级失败' : '更新失败');
    return null;
  } finally {
    updateInstalling = false;
    autoInstallingActive = false;
    renderUpdateBanner();
  }
}

async function toggleAutoUpdate(): Promise<void> {
  if (autoUpdateToggling || updateInstalling) return;
  autoUpdateToggling = true;
  renderUpdateBanner();
  const next = !autoUpdateEnabled;
  try {
    const res = await app.callServerTool({
      name: 'check_plugin_update',
      arguments: {force: false, client_version: APP_VERSION, set_auto_update: next},
    });
    const data = res?.structuredContent as UpdateCheckResult | undefined;
    autoUpdateEnabled = typeof data?.auto_update === 'boolean' ? data.auto_update : next;
    if (data) updateInfo = data;
    showToast(autoUpdateEnabled ? '已开启自动升级（发现新版自动热更新）' : '已关闭自动升级（改为手动提示）');
    if (
      autoUpdateEnabled
      && data?.ok
      && data.has_update
      && data.latest_version
      && !data.is_git_checkout
    ) {
      autoUpdateAttemptedVersion = data.latest_version;
      void installPluginUpdate(true);
    }
  } catch {
    showToast('切换自动升级设置失败');
  } finally {
    autoUpdateToggling = false;
    renderUpdateBanner();
  }
}

el.versionBtn.addEventListener('click', () => {
  void checkPluginUpdate(true);
});

el.versionBtn.addEventListener('contextmenu', e => {
  e.preventDefault();
  void toggleAutoUpdate();
});

el.updateAutoToggleBtn.addEventListener('click', () => {
  void toggleAutoUpdate();
});

el.updateApplyBtn.addEventListener('click', () => {
  void installPluginUpdate(false);
});

el.updateNotesBtn.addEventListener('click', () => {
  const url = sanitizeHref(updateInfo?.release_url || '');
  if (url && /^https?:/i.test(url)) void app.openLink({url});
});

el.updateDismissBtn.addEventListener('click', () => {
  if (updateErrorText) {
    updateErrorText = null;
  } else if (updateInfo?.restart_required) {
    updateInfo = {...updateInfo, restart_required: false};
  } else if (updateInfo?.panel_reload_required) {
    updateInfo = {...updateInfo, panel_reload_required: false};
  } else if (updateInfo?.latest_version) {
    dismissedUpdateVersion = updateInfo.latest_version;
  }
  renderUpdateBanner();
});

el.cleanBtn.addEventListener('click', async () => {
  if (!currentRepo) return;
  try {
    const prev = await app.callServerTool({
      name: 'clean_pi_logs',
      arguments: {repo: currentRepo, keep_days: 7, dry_run: true},
    });
    const pd = (prev?.structuredContent || {}) as Record<string, any>;
    if (!pd.removed_count) {
      showToast('没有超过 7 天的旧 .jsonl 日志');
      return;
    }
    const done = await app.callServerTool({
      name: 'clean_pi_logs',
      arguments: {repo: currentRepo, keep_days: 7, dry_run: false},
    });
    const dd = (done?.structuredContent || {}) as Record<string, any>;
    showToast(`已清理 ${dd.removed_count} 个旧日志（释放 ${((dd.reclaimed_bytes || 0) / 1024).toFixed(1)} KB）`);
  } catch {
    showToast('清理失败');
  }
});

el.sendBtn.addEventListener('click', async () => {
  if (!canMessage || !currentPayload?.state) return;
  const st = currentPayload.state;
  const msg = `请查看 Agy Pi Flow 任务看板当前任务（repo=${currentRepo}, slug=${st.slug}, round=${st.round}, status=${st.status}）的最新进展，并决定下一步操作。`;
  try {
    await app.sendMessage({role: 'user', content: [{type: 'text', text: msg}]});
    showToast('已发送到对话');
  } catch {
    showToast('发送失败');
  }
});

function scheduleNextUpdateCheck(): void {
  if (updateCheckTimer !== null) window.clearTimeout(updateCheckTimer);
  updateCheckTimer = window.setTimeout(() => {
    updateCheckTimer = null;
    if (!document.hidden && !updateInstalling) void checkPluginUpdate(false);
    scheduleNextUpdateCheck();
  }, UPDATE_CHECK_INTERVAL_MS);
}

document.addEventListener('visibilitychange', () => {
  if (!document.hidden) {
    void pollOnce(false);
    if (!updateInstalling && Date.now() - lastUpdateCheckAt >= UPDATE_CHECK_INTERVAL_MS) {
      void checkPluginUpdate(false);
    }
  }
});

// Register MCP Apps handlers BEFORE connect()
function cancelInitPoll(): void {
  if (initTimer !== null) window.clearTimeout(initTimer);
  initTimer = null;
}

app.ontoolinput = (params: any) => {
  const args = params?.arguments ?? params;
  if (!args || ![args.repo, args.slug, args.conversation_id].some(v => typeof v === 'string' && v)) return;
  cancelInitPoll();
  receivedToolTarget = true;
  currentRepo = typeof args.repo === 'string' && args.repo ? args.repo.replace(/\/+$/, '') || '/' : null;
  currentSlug = typeof args.slug === 'string' && args.slug ? args.slug : null;
  currentConversationId = typeof args.conversation_id === 'string' && args.conversation_id ? args.conversation_id : null;
  if (currentConversationId) {
    boundConversationId = currentConversationId;
    if (currentRepo) boundRepo = currentRepo;
  }
  setAutoFollowUi(false);
  void pollOnce(true);
};

app.ontoolresult = (result: any) => {
  cancelInitPoll();
  const payload = result?.structuredContent as MonitorPayload | undefined;
  if (payload) {
    if (payload.pinned_conversation && payload.conversation_id) {
      currentConversationId = payload.conversation_id;
      boundConversationId = payload.conversation_id;
      if (payload.repo) boundRepo = payload.repo;
    } else {
      currentConversationId = null;
    }
    if (payload.unbound && isGlobalSurface && !receivedToolTarget) {
      setAutoFollowUi(true);
      void pollOnce(true);
      return;
    }
    ++pollSeq;
    lastSuccessAt = Date.now();
    applyPayload(payload, true);
    scheduleNextPoll();
  }
};

app.onhostcontextchanged = (ctx: any) => {
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);
};

async function init(): Promise<void> {
  await app.connect();
  const ctx = app.getHostContext();
  if (ctx?.theme) applyDocumentTheme(ctx.theme);
  if (ctx?.styles?.variables) applyHostStyleVariables(ctx.styles.variables);

  const caps = app.getHostCapabilities() as Record<string, any> | undefined;
  canMessage = Boolean(caps?.message);
  isGlobalSurface = !Boolean(caps?.message || caps?.updateModelContext);
  el.sendBtn.style.display = canMessage ? 'inline-flex' : 'none';

  if (!receivedToolTarget && (!currentPayload || currentPayload.unbound)) {
    setAutoFollowUi(isGlobalSurface);
  }

  if (!currentPayload && !receivedToolTarget) {
    initTimer = window.setTimeout(() => {
      initTimer = null;
      if (!currentPayload && !receivedToolTarget) void pollOnce(true);
    }, 120);
  } else if (currentPayload?.unbound && isGlobalSurface && !receivedToolTarget) {
    void pollOnce(true);
  } else if (currentPayload) {
    scheduleNextPoll();
  }
  void checkPluginUpdate(false);
  scheduleNextUpdateCheck();
}

void init();
