import {
  App,
  applyDocumentTheme,
  applyHostStyleVariables,
} from '@modelcontextprotocol/ext-apps';
import {z} from 'zod';

interface StepItem {
  kind: 'think' | 'commentary' | 'tool' | 'retry_warn';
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
}

interface DiffFile {
  path: string;
  added: number | null;
  deleted: number | null;
  binary?: boolean;
}

interface ChatRound {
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
  messages_count: number;
  turns_total: number;
  tool_calls_count: number;
  final_markdown: string;
  error_message?: string | null;
  usage: {
    input: number;
    output: number;
    cacheRead: number;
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

interface MonitorPayload {
  has_data?: boolean;
  repo?: string | null;
  slug?: string | null;
  pinned_slug?: boolean;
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
    usage?: {input: number; output: number; cacheRead: number; totalTokens: number; cost: number};
    cache_hit_pct?: number;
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

const app = new App({name: 'pi-exec-monitor', version: '1.1.0'}, {});

const el = {
  statusDot: document.getElementById('statusDot')!,
  taskSelect: document.getElementById('taskSelect') as HTMLSelectElement,
  filesTabBtn: document.getElementById('filesTabBtn') as HTMLButtonElement,
  autoFollowBtn: document.getElementById('autoFollowBtn') as HTMLButtonElement,
  refreshBtn: document.getElementById('refreshBtn') as HTMLButtonElement,
  scrollArea: document.getElementById('scrollArea')!,
  viewChat: document.getElementById('viewChat')!,
  viewFiles: document.getElementById('viewFiles')!,
  scrollBottomBtn: document.getElementById('scrollBottomBtn') as HTMLButtonElement,
  bottomMeta: document.getElementById('bottomMeta')!,
  cleanBtn: document.getElementById('cleanBtn') as HTMLButtonElement,
  sendBtn: document.getElementById('sendBtn') as HTMLButtonElement,
  toast: document.getElementById('toast')!,
};

let currentRepo: string | null = null;
let currentSlug: string | null = null;
let currentPayload: MonitorPayload | null = null;
let activeView: 'chat' | 'files' = 'chat';
let autoFollow = true;
let pollingTimer: number | null = null;
let pollingInFlight = false;
let canMessage = false;
let lastRenderSignature = '';
let toastTimer: number | null = null;

// Preserve user expand/collapse choices across 1s polls
const expandedProcessRounds = new Set<string>();
const collapsedProcessRounds = new Set<string>();
const expandedBriefRounds = new Set<string>();
const expandedToolIds = new Set<string>();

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

function highlightCodeLine(line: string, lang: string): string {
  const escaped = escapeHtml(line);
  if (!escaped) return '&nbsp;';
  const trimmed = line.trim();
  if (trimmed.startsWith('#') || trimmed.startsWith('//')) {
    return `<span class="tok-cmt">${escaped}</span>`;
  }
  let out = escaped.replace(/(&quot;[^&]*?&quot;|'[^']*?')/g, '<span class="tok-str">$1</span>');
  if (/^(bash|sh|zsh|shell)$/i.test(lang)) {
    out = out.replace(/(^|\s)(--?[A-Za-z0-9_-]+)/g, '$1<span class="tok-flag">$2</span>');
    out = out.replace(/(^|\s)(sudo|git|cd|ls|rm|cp|mv|mkdir|cat|echo|python3|npm|npx|pi|pi-exec|curl|pytest|dd|sync|umount)(?=\s|$)/g, '$1<span class="tok-kw">$2</span>');
  } else {
    out = out.replace(/\b(def|class|return|import|from|const|let|var|function|async|await|if|else|for|while|try|except|catch|export|interface|type)\b/g, '<span class="tok-kw">$1</span>');
  }
  return out;
}

function renderInlineMarkdown(text: string): string {
  // Protect inline code spans first
  const codeSlots: string[] = [];
  let s = text.replace(/`([^`]+)`/g, (_m, code) => {
    const idx = codeSlots.length;
    codeSlots.push(`<code class="inline-code">${escapeHtml(code)}</code>`);
    return `\u0000CODE${idx}\u0000`;
  });
  s = escapeHtml(s);
  // Links [label](url)
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label, url) => {
    const safeUrl = url.replace(/"/g, '&quot;');
    return `<a href="${safeUrl}" data-md-link="${safeUrl}">${label}</a>`;
  });
  // Bold & italic
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*]+)\*/g, '$1<em>$2</em>');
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

function renderMarkdown(md: string): string {
  if (!md || !md.trim()) return '';
  const lines = md.replace(/\r\n/g, '\n').split('\n');
  const html: string[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // Fenced code block matching agegr/pi-web .markdown-code-block
    const fence = line.match(/^```(\S*)\s*$/);
    if (fence) {
      const lang = fence[1] || 'text';
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].match(/^```\s*$/)) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      const rawCode = codeLines.join('\n');
      const encodedRaw = encodeURIComponent(rawCode);
      const renderedLines = codeLines
        .map(
          (cl, idx) =>
            `<div class="markdown-code-line"><span class="markdown-code-line-number" data-line-number="${idx + 1}"></span><span class="markdown-code-line-text">${highlightCodeLine(cl, lang)}</span></div>`,
        )
        .join('');
      html.push(
        `<div class="markdown-code-block">` +
          `<div class="markdown-code-header">` +
            `<button class="markdown-code-fold" data-toggle-code="1" aria-expanded="true">${SVG_CHEVRON}<span>${escapeHtml(lang)}</span></button>` +
            `<button class="markdown-code-action" data-copy-code="${encodedRaw}">复制</button>` +
          `</div>` +
          `<div class="markdown-code-body">${renderedLines}</div>` +
        `</div>`,
      );
      continue;
    }

    // Blank line
    if (!line.trim()) {
      i++;
      continue;
    }

    // Headings
    const hm = line.match(/^(#{1,4})\s+(.+)$/);
    if (hm) {
      const lvl = hm[1].length;
      html.push(`<h${lvl}>${renderInlineMarkdown(hm[2].trim())}</h${lvl}>`);
      i++;
      continue;
    }

    // Table
    if (line.includes('|') && i + 1 < lines.length && /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])) {
      const parseRow = (r: string) =>
        r.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map((c) => c.trim());
      const headers = parseRow(line);
      i += 2;
      const bodyRows: string[][] = [];
      while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
        bodyRows.push(parseRow(lines[i]));
        i++;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${renderInlineMarkdown(h)}</th>`).join('')}</tr></thead>`;
      const tbody = `<tbody>${bodyRows.map((row) => `<tr>${row.map((c) => `<td>${renderInlineMarkdown(c)}</td>`).join('')}</tr>`).join('')}</tbody>`;
      html.push(`<table>${thead}${tbody}</table>`);
      continue;
    }

    // Unordered list
    if (/^\s*[-*•]\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*[-*•]\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].replace(/^\s*[-*•]\s+/, ''))}</li>`);
        i++;
      }
      html.push(`<ul>${items.join('')}</ul>`);
      continue;
    }

    // Ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const items: string[] = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMarkdown(lines[i].replace(/^\s*\d+\.\s+/, ''))}</li>`);
        i++;
      }
      html.push(`<ol>${items.join('')}</ol>`);
      continue;
    }

    // Paragraph
    const para: string[] = [];
    while (
      i < lines.length &&
      lines[i].trim() &&
      !lines[i].startsWith('```') &&
      !lines[i].match(/^#{1,4}\s+/) &&
      !/^\s*[-*•]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      para.push(renderInlineMarkdown(lines[i]));
      i++;
    }
    html.push(`<p>${para.join('<br />')}</p>`);
  }

  return html.join('');
}

async function openFileInSidePane(relOrAbs: string): Promise<void> {
  if (!currentRepo && !relOrAbs.startsWith('/')) return;
  const fullPath = relOrAbs.startsWith('/') ? relOrAbs : `${currentRepo!.replace(/\/+$/, '')}/${relOrAbs}`;
  const uri = `file://${encodeURI(fullPath)}`;
  try {
    const res = await app.request(
      {method: 'com.google.antigravity/toggle-aux-pane', params: {tabType: 'fileView', uri}},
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
      const text = decodeURIComponent(btn.dataset.copyCode || '');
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
      const box = btn.closest('.markdown-code-block');
      if (!box) return;
      const collapsed = box.classList.toggle('collapsed');
      btn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    });
  });

  container.querySelectorAll<HTMLAnchorElement>('[data-md-link]').forEach((a) => {
    a.addEventListener('click', (e) => {
      e.preventDefault();
      const href = a.dataset.mdLink || '';
      if (href.startsWith('http://') || href.startsWith('https://')) {
        void app.openLink({url: href});
      } else if (href.startsWith('file://')) {
        void openFileInSidePane(decodeURI(href.replace(/^file:\/\//, '')));
      } else if (href.startsWith('/')) {
        void openFileInSidePane(href);
      }
    });
  });
}

const SVG_THINK = '<svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="7" r="4.5"/><path d="M6.5 13h3M7 11.2v1.8M9 11.2v1.8"/></svg>';

function renderStep(step: StepItem, roundKey: string, idx: number): HTMLElement {
  if (step.kind === 'think') {
    const d = document.createElement('div');
    d.className = 'step-think';
    const ic = document.createElement('span');
    ic.className = 'step-think-icon';
    ic.innerHTML = SVG_THINK;
    const body = document.createElement('span');
    body.innerHTML = renderInlineMarkdown(step.text || '');
    d.append(ic, body);
    return d;
  }
  if (step.kind === 'retry_warn') {
    const d = document.createElement('div');
    d.className = 'step-retry-warn';
    d.textContent = `⚠ 瞬断重试：${step.text || ''}`;
    return d;
  }
  if (step.kind === 'commentary') {
    const d = document.createElement('div');
    d.className = 'step-commentary';
    d.innerHTML = (step.text || '').split(/\n+/).map((ln) => renderInlineMarkdown(ln)).join('<br />');
    return d;
  }
  // Tool card
  const toolKey = `${roundKey}:${step.id || idx}`;
  const det = document.createElement('details');
  det.className = 'tool-card';
  det.open = expandedToolIds.has(toolKey) || Boolean(step.running);
  det.addEventListener('toggle', () => {
    if (det.open) expandedToolIds.add(toolKey);
    else expandedToolIds.delete(toolKey);
  });

  const sum = document.createElement('summary');
  sum.className = 'tool-card-head';

  const left = document.createElement('div');
  left.className = 'tool-head-left';
  const name = document.createElement('span');
  name.className = 'tool-name';
  name.textContent = step.name || 'tool';
  const arg = document.createElement('span');
  arg.className = 'tool-arg-preview';
  arg.textContent = step.args_summary || '';
  left.append(name, arg);

  const meta = document.createElement('div');
  meta.className = 'tool-meta';
  if (step.running) {
    meta.innerHTML = '<span class="tag-run">运行中…</span>';
  } else {
    const stateCls = step.is_error ? 'tag-err' : 'tag-ok';
    const stateTxt = step.is_error ? 'ERR' : 'ok';
    const dur = typeof step.duration_ms === 'number' ? ` ${step.duration_ms}ms` : '';
    meta.innerHTML = `<span class="${stateCls}">${stateTxt}${dur}</span>`;
  }
  sum.append(left, meta);
  det.appendChild(sum);

  const body = document.createElement('div');
  body.className = 'tool-card-body';
  if (step.args_full) {
    const l1 = document.createElement('div');
    l1.className = 'tool-body-label';
    l1.textContent = 'Arguments';
    const c1 = document.createElement('div');
    c1.textContent = step.args_full;
    body.append(l1, c1);
  }
  if (step.output_preview) {
    const l2 = document.createElement('div');
    l2.className = 'tool-body-label';
    l2.textContent = 'Output';
    const c2 = document.createElement('div');
    c2.textContent = step.output_preview;
    body.append(l2, c2);
  }
  if (!step.args_full && !step.output_preview) {
    body.textContent = '(无输出)';
  }
  det.appendChild(body);
  return det;
}

function renderChat(payload: MonitorPayload): void {
  const rounds = payload.rounds || [];
  const wasAtBottom = isNearBottom();
  el.viewChat.innerHTML = '';

  if (rounds.length === 0) {
    el.viewChat.innerHTML =
      '<div class="empty-state"><h3>等待 /pi-exec 任务</h3><p>在 Antigravity 对话中发送 <code>/pi-exec &lt;计划&gt;</code>，这里将以 Pi Web 对话形式实时展示执行过程与结果。</p></div>';
    return;
  }

  for (const r of rounds) {
    const roundKey = `${currentSlug || 'default'}:r${r.round}`;
    const block = document.createElement('div');
    block.className = 'round-block';

    // 1. User Bubble (right-aligned)
    const userWrap = document.createElement('div');
    userWrap.className = 'user-wrap';
    const bubble = document.createElement('div');
    bubble.className = 'user-bubble';
    const bTitle = document.createElement('div');
    bTitle.className = 'user-bubble-title';
    bTitle.textContent = r.brief_title || `Round ${r.round}`;
    bubble.appendChild(bTitle);

    if (r.brief_summary && r.brief_summary !== r.brief_title) {
      const bSub = document.createElement('div');
      bSub.className = 'user-bubble-sub';
      bSub.innerHTML = renderMarkdown(r.brief_summary);
      wireProseInteractions(bSub);
      bubble.appendChild(bSub);
    }

    if (r.brief_full && r.brief_full.length > (r.brief_summary?.length || 0) + 40) {
      const isExp = expandedBriefRounds.has(roundKey);
      const toggle = document.createElement('button');
      toggle.className = 'brief-toggle';
      toggle.textContent = isExp ? '收起完整简报 ▴' : '查看完整简报 ▾';
      const fullDiv = document.createElement('div');
      fullDiv.className = 'brief-full';
      fullDiv.style.display = isExp ? 'block' : 'none';
      fullDiv.textContent = r.brief_full;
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
      });
      bubble.append(toggle, fullDiv);
    }

    userWrap.appendChild(bubble);
    const tsStart = fmtCnTime(r.started_at);
    if (tsStart) {
      const ts = document.createElement('div');
      ts.className = 'ts-label';
      ts.textContent = tsStart;
      userWrap.appendChild(ts);
    }
    block.appendChild(userWrap);

    // 2. Pi Web Collapsible Process Summary Line (> N 条消息 · M 次工具调用 · 耗时 Xs · $0.XXXX)
    const hasSteps = (r.steps && r.steps.length > 0) || r.running || r.tool_calls_count > 0;
    if (hasSteps) {
      const det = document.createElement('details');
      det.className = 'process-details';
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
      const elapsedSec = r.running && typeof r.started_epoch === 'number'
        ? Math.max(0, Date.now() / 1000 - r.started_epoch)
        : r.duration_sec;
      const msgCount = Math.max(1, r.messages_count || r.turns_total || 1);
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
        pill.textContent = r.active_tool?.name ? `执行 ${r.active_tool.name}…` : '思考中…';
        sum.appendChild(pill);
      }
      det.appendChild(sum);

      const stepsWrap = document.createElement('div');
      stepsWrap.className = 'process-steps';
      if (r.steps.length === 0 && r.running) {
        const waitEl = document.createElement('div');
        waitEl.className = 'step-think';
        waitEl.textContent = 'Pi 正在初始化并分析任务简报…';
        stepsWrap.appendChild(waitEl);
      } else {
        r.steps.forEach((st, idx) => stepsWrap.appendChild(renderStep(st, roundKey, idx)));
      }
      det.appendChild(stepsWrap);
      block.appendChild(det);
    }

    // 3. Model Eyebrow (GPT 6 ASTRA)
    const eyebrow = document.createElement('div');
    eyebrow.className = 'assistant-eyebrow';
    eyebrow.appendChild(document.createTextNode(r.model_display || 'PI AGENT'));
    if (r.effort) {
      const ef = document.createElement('span');
      ef.className = 'effort-tag';
      ef.textContent = r.effort;
      eyebrow.appendChild(ef);
    }
    if (r.model_confirmed === true) {
      const ok = document.createElement('span');
      ok.className = 'confirm-ok';
      ok.textContent = '✓';
      ok.title = '模型与思考强度已核验一致';
      eyebrow.appendChild(ok);
    } else if (r.model_confirmed === false) {
      const er = document.createElement('span');
      er.className = 'confirm-err';
      er.textContent = '✗ 漂移';
      eyebrow.appendChild(er);
    }
    block.appendChild(eyebrow);

    // 4. Assistant Final / Streaming Markdown Reply
    if (r.final_markdown) {
      const prose = document.createElement('div');
      prose.className = 'prose';
      prose.innerHTML = renderMarkdown(r.final_markdown);
      wireProseInteractions(prose);
      block.appendChild(prose);
    } else if (r.running) {
      const typing = document.createElement('div');
      typing.className = 'typing-row';
      const label = r.active_tool?.name ? `Pi 正在执行 ${r.active_tool.name}…` : 'Pi 正在思考与执行中…';
      typing.innerHTML = `<span class="status-dot running"></span><span>${escapeHtml(label)}</span>`;
      block.appendChild(typing);
    }

    if (r.error_message) {
      const errBox = document.createElement('div');
      errBox.className = 'inline-alert err';
      errBox.textContent = `${r.status.toUpperCase()}：${r.error_message}`;
      block.appendChild(errBox);
    }

    if (r.head_changed) {
      const warnBox = document.createElement('div');
      warnBox.className = 'inline-alert warn';
      warnBox.textContent = `⚠ 检测到新增 Git Commit：${(r.commits_created || []).join(' · ')}`;
      block.appendChild(warnBox);
    }

    // 4b. Pi Web TurnWrittenFiles inline split chips (click to open in side pane, right icon copies path)
    const writtenPaths = (r.tool_touched_paths && r.tool_touched_paths.length > 0)
      ? r.tool_touched_paths
      : (r.files_changed || []).filter((p) => !p.includes('__pycache__'));
    if (writtenPaths.length > 0) {
      const bar = document.createElement('div');
      bar.className = 'written-files-bar';
      for (const fp of writtenPaths) {
        const chip = document.createElement('span');
        chip.className = 'written-file-chip';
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
      block.appendChild(bar);
    }

    // 5. Pi Web Bottom Telemetry Row with crisp 9px SVG arrows
    const foot = document.createElement('div');
    foot.className = 'assistant-footer';
    const items = document.createElement('div');
    items.className = 'telemetry-items';
    const u = r.usage || {input: 0, output: 0, cacheRead: 0, cost: 0};
    items.innerHTML =
      `<span class="stat-part">${SVG_UP}<span>${fmtCompactNum(u.input)}</span></span>` +
      `<span class="stat-part">${SVG_DOWN}<span>${fmtCompactNum(u.output)}</span></span>` +
      `<span class="stat-part">R${fmtCompactNum(u.cacheRead)}</span>` +
      `<span class="stat-part">$${(u.cost || 0).toFixed(4)}</span>`;
    const tsEnd = document.createElement('span');
    tsEnd.className = 'telemetry-ts';
    tsEnd.textContent = r.running ? '运行中…' : fmtCnTime(r.finished_at || r.started_at);
    foot.append(items, tsEnd);
    block.appendChild(foot);

    el.viewChat.appendChild(block);
  }

  if (wasAtBottom && activeView === 'chat') {
    el.scrollArea.scrollTop = el.scrollArea.scrollHeight;
  }
  updateScrollButton();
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
  h1.textContent = `Git 改动文件 (${diffFiles.length} · +${st.diff_stat?.total_added || 0} / -${st.diff_stat?.total_deleted || 0})`;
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
        dSpan.innerHTML = `<span class="diff-add">+${f.added ?? 0}</span><span class="diff-del">-${f.deleted ?? 0}</span>`;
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

function renderChrome(payload: MonitorPayload): void {
  const st = payload.state;
  const s = (st?.status || 'idle').toLowerCase();
  el.statusDot.className = 'status-dot';
  if (s === 'running') el.statusDot.classList.add('running');
  else if (s === 'ok') el.statusDot.classList.add('ok');
  else if (s === 'timeout' || s === 'fallback' || s === 'budget_exceeded' || s === 'interrupted') el.statusDot.classList.add('warn');
  else if (s === 'error' || s === 'model_mismatch') el.statusDot.classList.add('err');

  const fCount = st?.files_changed?.length || st?.tool_touched_paths?.length || 0;
  el.filesTabBtn.textContent = fCount > 0 ? `改动 (${fCount})` : '改动';

  // Populate task selector
  const tasks = payload.tasks_summary?.tasks || [];
  el.taskSelect.innerHTML = '';
  if (tasks.length === 0) {
    const opt = document.createElement('option');
    opt.value = currentSlug || '';
    opt.textContent = currentSlug || 'Pi Exec Monitor';
    el.taskSelect.appendChild(opt);
  } else {
    let found = false;
    for (const t of tasks) {
      const opt = document.createElement('option');
      opt.value = t.slug;
      opt.textContent = `${t.slug} · r${t.rounds_count}`;
      if (t.slug === currentSlug) {
        opt.selected = true;
        found = true;
      }
      el.taskSelect.appendChild(opt);
    }
    if (!found && currentSlug) {
      const opt = document.createElement('option');
      opt.value = currentSlug;
      opt.textContent = `${currentSlug} · live`;
      opt.selected = true;
      el.taskSelect.prepend(opt);
    }
  }

  // Bottom minimal telemetry bar
  if (currentRepo) {
    const totalCost = payload.tasks_summary ? `$${payload.tasks_summary.grand_cost.toFixed(4)}` : '';
    const sid = st?.session_id ? ` · ${st.session_id.slice(0, 8)}` : '';
    el.bottomMeta.textContent = `${repoBasename(currentRepo)}${sid}${totalCost ? ' · 累计 ' + totalCost : ''}`;
    el.bottomMeta.title = currentRepo;
  } else {
    el.bottomMeta.textContent = '等待 /pi-exec 任务…';
  }
}

function applyPayload(payload: MonitorPayload | undefined, force = false): void {
  if (!payload) return;
  currentPayload = payload;
  if (payload.repo !== undefined) currentRepo = payload.repo || null;
  if (payload.slug !== undefined) currentSlug = payload.slug || null;
  if (payload.pinned_slug) {
    autoFollow = false;
    el.autoFollowBtn.classList.remove('on');
  }

  // Cheap signature check to avoid unnecessary DOM rebuilds when idle
  const sig = JSON.stringify({
    repo: currentRepo,
    slug: currentSlug,
    status: payload.state?.status,
    rounds: (payload.rounds || []).map((r) => [
      r.round,
      r.status,
      r.running,
      r.turns_total,
      r.tool_calls_count,
      r.steps.length,
      r.steps.length > 0 ? r.steps[r.steps.length - 1].running : null,
      r.final_markdown.length,
      r.usage.totalTokens,
      r.files_changed?.length || 0,
    ]),
    tasks: payload.tasks_summary?.tasks_count,
  });

  renderChrome(payload);
  if (force || sig !== lastRenderSignature || payload.state?.running) {
    lastRenderSignature = sig;
    renderChat(payload);
    renderFiles(payload);
  }
}

async function pollOnce(force = false): Promise<void> {
  if (pollingInFlight || document.hidden) return;
  pollingInFlight = true;
  try {
    const res = await app.callServerTool({
      name: 'poll_pi_progress',
      arguments: {
        repo: currentRepo || undefined,
        slug: currentSlug || undefined,
        auto_follow_latest: autoFollow,
      },
    });
    const payload = res?.structuredContent as MonitorPayload | undefined;
    if (payload?.switched_repo && payload.repo) {
      showToast(`已切换仓库：${repoBasename(payload.repo)}`);
    }
    applyPayload(payload, force);
  } catch {
    // Ignore transient/aborted calls
  } finally {
    pollingInFlight = false;
    scheduleNextPoll();
  }
}

function scheduleNextPoll(): void {
  if (pollingTimer !== null) window.clearTimeout(pollingTimer);
  const delay = currentPayload?.state?.running ? 1000 : 3500;
  pollingTimer = window.setTimeout(() => void pollOnce(false), delay);
}

// UI events
document.querySelectorAll<HTMLButtonElement>('.seg-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    const v = btn.dataset.view as 'chat' | 'files';
    activeView = v;
    document.querySelectorAll('.seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
    el.viewChat.classList.toggle('active', v === 'chat');
    el.viewFiles.classList.toggle('active', v === 'files');
    updateScrollButton();
  });
});

el.autoFollowBtn.addEventListener('click', () => {
  autoFollow = !autoFollow;
  el.autoFollowBtn.classList.toggle('on', autoFollow);
  showToast(autoFollow ? '已开启跨仓库自动跟随' : '已锁定当前任务');
  if (autoFollow) void pollOnce(true);
});

el.refreshBtn.addEventListener('click', () => {
  void pollOnce(true);
  showToast('已刷新');
});

el.taskSelect.addEventListener('change', () => {
  const chosen = el.taskSelect.value;
  if (!chosen) return;
  autoFollow = false;
  el.autoFollowBtn.classList.remove('on');
  currentSlug = chosen;
  lastRenderSignature = '';
  void pollOnce(true);
});

el.scrollArea.addEventListener('scroll', updateScrollButton);
el.scrollBottomBtn.addEventListener('click', () => {
  el.scrollArea.scrollTop = el.scrollArea.scrollHeight;
  updateScrollButton();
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
  const msg = `请查看 Pi Exec Monitor 当前任务（repo=${currentRepo}, slug=${st.slug}, round=${st.round}, status=${st.status}）的最新进展，并决定下一步操作。`;
  try {
    await app.sendMessage({role: 'user', content: [{type: 'text', text: msg}]});
    showToast('已发送到对话');
  } catch {
    showToast('发送失败');
  }
});

document.addEventListener('visibilitychange', () => {
  if (!document.hidden) void pollOnce(false);
});

// Register MCP Apps handlers BEFORE connect()
app.ontoolinput = () => {};

app.ontoolresult = (result: any) => {
  const payload = result?.structuredContent as MonitorPayload | undefined;
  if (payload) {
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
  el.sendBtn.style.display = canMessage ? 'inline-flex' : 'none';

  if (!currentPayload) {
    await pollOnce(true);
  } else {
    scheduleNextPoll();
  }
}

void init();
