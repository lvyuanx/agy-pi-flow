import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import {transformSync} from '../ui/node_modules/esbuild/lib/main.js';

const source = fs.readFileSync(new URL('../ui/src/main.ts', import.meta.url), 'utf8');
const js = transformSync(source.replace(/^import[\s\S]*?from '[^']+';\n/gm, '').replace('void init();', ''), {loader: 'ts', target: 'es2022'}).code;
// A small DOM model with actual node identity, parentage and mutation tracking.
// It intentionally does not emulate layout; scroll metrics are supplied by tests.
class TextNode {
  constructor(text) {this.nodeType = 3; this.nodeName = '#text'; this.nodeValue = text; this.parentNode = null;}
  get textContent() {return this.nodeValue;}
  set textContent(value) {this.nodeValue = value;}
  get nextSibling() {const siblings = this.parentNode?.childNodes || []; return siblings[siblings.indexOf(this) + 1] || null;}
  remove() {this.parentNode?.removeChild(this);}
  cloneNode() {return new TextNode(this.nodeValue);}
}
class Element {
  constructor(tag = 'div') {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.nodeName = this.tagName;
    this.childNodes = []; this.listeners = {}; this.dataset = {}; this.style = {}; this.parentNode = null;
    this._html = ''; this._attributes = new Map(); this.value = ''; this.open = false; this.mutations = 0;
    this.scrollHeight = 0; this.scrollTop = 0; this.clientHeight = 0;
    this.classes = new Set();
    this.classList = {add: (...xs) => xs.forEach(x => this.classes.add(x)), remove: (...xs) => xs.forEach(x => this.classes.delete(x)), contains: x => this.classes.has(x),
      toggle: (x, on = !this.classes.has(x)) => {on ? this.classes.add(x) : this.classes.delete(x); return on;}};
  }
  get className() {return [...this.classes].join(' ');}
  set className(value) {this.classes = new Set(value.split(/\s+/).filter(Boolean));}
  get children() {return this.childNodes.filter(n => n.nodeType === 1);}
  set children(value) {this.replaceChildren(...value);}
  get parentElement() {return this.parentNode;}
  get firstChild() {return this.childNodes[0] || null;}
  get lastChild() {return this.childNodes.at(-1) || null;}
  get firstElementChild() {return this.children[0] || null;}
  get nextSibling() {const siblings = this.parentNode?.childNodes || []; return siblings[siblings.indexOf(this) + 1] || null;}
  get textContent() {return this.childNodes.map(n => n.textContent).join('');}
  set textContent(value) {this.replaceChildren(...(String(value) ? [new TextNode(String(value))] : [])); this._html = '';}
  get innerHTML() {return this._html;}
  set innerHTML(value) {this._html = String(value); this.replaceChildren(); if (value) this.appendChild(new TextNode(String(value)));}
  get attributes() {
    const attrs = new Map(this._attributes);
    if (this.className) attrs.set('class', this.className);
    for (const [key, value] of Object.entries(this.dataset)) attrs.set(`data-${key.replace(/[A-Z]/g, c => `-${c.toLowerCase()}`)}`, String(value));
    return [...attrs].map(([name, value]) => ({name, value}));
  }
  append(...items) {items.forEach(item => this.appendChild(typeof item === 'string' ? new TextNode(item) : item));}
  appendChild(item) {return this.insertBefore(item, null);}
  insertBefore(item, before) {
    if (item === before) return item;
    item.parentNode?.removeChild(item);
    const index = before ? this.childNodes.indexOf(before) : this.childNodes.length;
    assert.ok(index >= 0, 'insertBefore reference belongs to parent');
    this.childNodes.splice(index, 0, item); item.parentNode = this; this.mutations++; return item;
  }
  prepend(item) {this.insertBefore(item, this.firstChild);}
  removeChild(item) {const i = this.childNodes.indexOf(item); assert.ok(i >= 0); this.childNodes.splice(i, 1); item.parentNode = null; this.mutations++; return item;}
  replaceChild(next, old) {this.insertBefore(next, old); this.removeChild(old); return old;}
  replaceChildren(...items) {for (const child of [...this.childNodes]) this.removeChild(child); this.append(...items);}
  replaceWith(next) {this.parentNode?.replaceChild(next, this);}
  remove() {this.parentNode?.removeChild(this);}
  contains(node) {return node === this || this.childNodes.some(child => child === node || child.contains?.(node));}
  addEventListener(type, fn) {this.listeners[type] = fn;}
  dispatchEvent(event) {return this.listeners[event.type]?.(event);}
  matches(selector) {
    if (selector.startsWith('.')) return this.classes.has(selector.slice(1));
    const attr = selector.match(/^\[([^=\]]+)(?:="?([^"\]]+)"?)?\]$/);
    if (attr) return this.hasAttribute(attr[1]) && (attr[2] === undefined || this.getAttribute(attr[1]) === attr[2]);
    return this.tagName.toLowerCase() === selector;
  }
  querySelectorAll(selector) {return this.children.flatMap(child => [...(selector.split(',').some(s => child.matches(s.trim())) ? [child] : []), ...child.querySelectorAll(selector)]);}
  querySelector(selector) {return this.querySelectorAll(selector)[0] || null;}
  closest(selector) {return this.matches(selector) ? this : this.parentNode?.closest(selector) || null;}
  setAttribute(key, value) {
    if (key === 'class') this.className = String(value);
    else if (key.startsWith('data-')) this.dataset[key.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase())] = String(value);
    else this._attributes.set(key, String(value));
  }
  getAttribute(key) {return this.attributes.find(a => a.name === key)?.value ?? null;}
  hasAttribute(key) {return this.getAttribute(key) !== null;}
  removeAttribute(key) {
    if (key === 'class') this.classes.clear();
    else if (key.startsWith('data-')) delete this.dataset[key.slice(5).replace(/-([a-z])/g, (_m, c) => c.toUpperCase())];
    else this._attributes.delete(key);
  }
  focus() {this.focused = true;}
  scrollIntoView() {this.scrolled = true;}
  showModal() {this.open = true;}
  close() {this.open = false; this.listeners.close?.({type: 'close'});}
  getBoundingClientRect() {return {top: 0, bottom: 0, height: 0};}
  cloneNode(deep = false) {
    const next = new Element(this.tagName); for (const attr of this.attributes) next.setAttribute(attr.name, attr.value);
    if (deep) next.append(...this.childNodes.map(n => n.cloneNode(true))); return next;
  }
}
function harness() {
  const elements = new Map(); const requests = []; const links = []; const timers = new Map();
  const document = {hidden: false, body: new Element('body'), activeElement: null, getElementById(id) {if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id);},
    createElement: tag => new Element(tag), createTextNode: text => new TextNode(text), querySelectorAll: () => [], addEventListener() {}, getSelection: () => ({rangeCount: 0})};
  class App {
    async connect() {}
    getHostContext() {return {};}
    getHostCapabilities() {return {};}
    callServerTool(args) {return new Promise((resolve, reject) => requests.push({args, resolve, reject}));}
    openLink(args) {links.push(args.url);}
  }
  let timer = 0;
  const context = vm.createContext({App, document, URL, console, Date, HTMLElement: Element, HTMLDetailsElement: Element, HTMLInputElement: Element, HTMLTextAreaElement: Element, Node: {ELEMENT_NODE: 1, TEXT_NODE: 3}, navigator: {clipboard: {writeText: async () => {}}},
    window: {getSelection: document.getSelection, requestAnimationFrame: fn => fn(), setTimeout(fn) {timers.set(++timer, fn); return timer;}, clearTimeout(id) {timers.delete(id);}}});
  vm.runInContext(js + `\nglobalThis.api = {loadStepDetail, renderFiles, renderMarkdown, renderInlineMarkdown, highlightCodeLine, sanitizeHref, parseFileLinkTarget, encodeFileUri, renderStep, renderChat, renderChrome, renderRoundNav, wireProseInteractions, pollOnce, applySearchHighlights, openSearch, closeSearch, stepSearch, checkPluginUpdate, installPluginUpdate, toggleAutoUpdate, renderUpdateBanner, renderConfigPill, openConfigModal, loadConfig, saveConfig, closeConfigModal, init, applyPayload, app, el,
    select(repo, slug, follow = false) {currentRepo = repo; currentSlug = slug; autoFollow = follow;},
    setSearch(q) {searchQuery = q; el.searchInput.value = q;},
    state() {return {currentRepo, currentSlug, currentConversationId, autoFollow, initTimer, currentPayload, pollSeq, lastSuccessAt, searchOpen, searchQuery, searchHits, searchIndex, unreadTasks: [...unreadTasks], updateInfo, autoUpdateEnabled};}};`, context);
  return {api: context.api, context, requests, links, elements, timers};
}
const configFixture = (source = 'global') => ({ok: true,
  providers: [{id: 'a', label: 'Account A', model_count: 2}, {id: 'b', label: 'Account B', model_count: 1}],
  models: [{provider: 'a', model: 'smart', full_id: 'a/smart', thinking: true, thinking_level_map: {minimal: 'low'}},
    {provider: 'a', model: 'plain', full_id: 'a/plain', thinking: false}, {provider: 'b', model: 'other', full_id: 'b/other', thinking: true}],
  global_config: {provider: 'a', model: 'smart', effort: 'medium'}, repo_config: null,
  pi_default: {provider: 'a', model: 'smart'}, env_override: {},
  effective: {provider: 'a', model: 'smart', full_id: 'a/smart', effort: 'medium', source, valid: true}});
const settle = () => new Promise(resolve => setImmediate(resolve));

test('config pill renders every source and preserves only matching stale warnings', async () => {
  const {api, requests} = harness(); api.select('/repo', 'task');
  for (const [source, label] of Object.entries({repo: '本仓', global: '全局', pi_settings: 'Pi默认', env: 'Env'})) {
    api.renderConfigPill({...configFixture().effective, source});
    assert.equal(api.el.configPillSource.textContent, label);
    assert.equal(api.el.configPillText.textContent, 'a/smart · medium');
  }
  api.openConfigModal();
  const snap = configFixture(); snap.effective.valid = false; snap.effective.warning = 'Unavailable';
  requests[0].resolve({structuredContent: snap}); await settle();
  api.renderConfigPill({...snap.effective, valid: undefined, warning: undefined});
  assert.ok(api.el.configPillBtn.classList.contains('warn'));
  assert.match(api.el.configPillBtn.title, /Unavailable/);
  api.renderConfigPill({...snap.effective, effort: 'low', valid: undefined, warning: undefined});
  assert.equal(api.el.configPillBtn.classList.contains('warn'), false);
});

test('settings open, provider filtering, off lock, mapping and refresh use real handlers', async () => {
  const {api, requests} = harness(); api.select('/repo', 'task');
  api.el.settingsBtn.listeners.click();
  assert.ok(api.el.settingsModal.open);
  assert.equal(requests[0].args.name, 'get_pi_config');
  assert.equal(requests[0].args.arguments.repo, '/repo');
  requests[0].resolve({structuredContent: configFixture()}); await settle();
  assert.deepEqual(api.el.configModel.children.map(x => x.value), ['smart', 'plain']);
  api.el.configEfforts.children.find(x => x.dataset.effort === 'minimal').listeners.click();
  assert.match(api.el.configEffortHint.textContent, /minimal.*low/);
  api.el.configModel.value = 'plain'; api.el.configModel.listeners.change();
  assert.equal(api.el.configPreview.textContent, 'a/plain:off');
  assert.equal(api.el.configEfforts.children.filter(x => x.disabled).length, 6);
  api.el.configProvider.value = 'b'; api.el.configProvider.listeners.change();
  assert.deepEqual(api.el.configModel.children.map(x => x.value), ['other']);
  assert.equal(api.el.configPreview.textContent, 'b/other:minimal');
  api.el.settingsRefreshBtn.listeners.click();
  assert.equal(requests[1].args.arguments.refresh_models, true);
  requests[1].resolve({structuredContent: configFixture()}); await settle();
  api.el.settingsModal.listeners.cancel({preventDefault() {}});
  assert.equal(api.el.settingsModal.open, false);
});

test('global and repo save/reset update pill and failures remain editable', async () => {
  const {api, requests} = harness(); api.select('/repo', 'task');
  for (const scope of ['global', 'repo']) {
    for (const action of ['set', 'reset']) {
      api.openConfigModal();
      const initial = configFixture();
      if (scope === 'repo') initial.repo_config = {...initial.global_config};
      requests.at(-1).resolve({structuredContent: initial}); await settle();
      api.el.configGlobalTab.listeners.click();
      if (scope === 'repo') api.el.configRepoTab.listeners.click();
      const pending = api.saveConfig(action);
      const request = requests.at(-1);
      assert.equal(request.args.name, 'save_pi_config');
      assert.equal(request.args.arguments.scope, scope);
      assert.equal(request.args.arguments.action, action);
      assert.equal(request.args.arguments.repo, '/repo');
      if (action === 'set') assert.equal(request.args.arguments.model, 'smart');
      else assert.equal(request.args.arguments.model, undefined);
      const snapshot = configFixture(action === 'reset' ? 'pi_settings' : scope);
      request.resolve({structuredContent: snapshot}); await pending;
      assert.equal(api.el.settingsModal.open, false);
      assert.equal(api.el.configPillSource.textContent, action === 'reset' ? 'Pi默认' : scope === 'repo' ? '本仓' : '全局');
    }
  }
  api.openConfigModal(); requests.at(-1).resolve({structuredContent: configFixture()}); await settle();
  const pending = api.saveConfig('set'); requests.at(-1).resolve({isError: true, structuredContent: {ok: false, error: 'Invalid model'}}); await pending;
  assert.ok(api.el.settingsModal.open);
  assert.equal(api.el.configSaveBtn.disabled, false);
  assert.match(api.el.configStatus.textContent, /Invalid model/);
});

test('config scope follows repo overrides once and preserves manual scope on refresh', async () => {
  const {api, requests} = harness(); api.select('/repo', 'task');
  api.applyPayload(payload('task', {exec_config: {...configFixture().effective, has_repo_override: true}}));
  api.openConfigModal();
  assert.equal(api.el.configRepoTab.getAttribute('aria-selected'), 'true');
  const snapshot = configFixture('repo'); snapshot.repo_config = {...snapshot.global_config};
  requests.at(-1).resolve({structuredContent: snapshot}); await settle();
  api.el.configGlobalTab.listeners.click();
  const pending = api.loadConfig(true); requests.at(-1).resolve({structuredContent: snapshot}); await pending;
  assert.equal(api.el.configGlobalTab.getAttribute('aria-selected'), 'true');
  api.closeConfigModal();
  api.applyPayload(payload('task', {exec_config: configFixture().effective}));
  api.openConfigModal();
  assert.equal(api.el.configGlobalTab.getAttribute('aria-selected'), 'true');
  requests.at(-1).resolve({structuredContent: snapshot}); await settle();
  assert.equal(api.el.configRepoTab.getAttribute('aria-selected'), 'true');
});

test('thinking effort restores after forced off but respects deliberately chosen off', async () => {
  const {api, requests} = harness();
  api.openConfigModal(); requests[0].resolve({structuredContent: configFixture()}); await settle();
  api.el.configModel.value = 'plain'; api.el.configModel.listeners.change();
  api.el.configModel.value = 'smart'; api.el.configModel.listeners.change();
  assert.equal(api.el.configPreview.textContent, 'a/smart:medium');
  api.el.configEfforts.children.find(x => x.dataset.effort === 'off').listeners.click();
  assert.equal(api.el.configPreview.textContent, 'a/smart:off');
  api.el.configModel.listeners.change();
  assert.equal(api.el.configPreview.textContent, 'a/smart:off');
});

test('empty scopes disable reset, show inheritance, resolve model provider and expose env details', async () => {
  const {api, requests} = harness(); api.select('/repo', 'task');
  const snapshot = configFixture(); snapshot.global_config = null;
  snapshot.pi_default = {model: 'other'};
  snapshot.env_override = {model: 'b/other', effort: 'high'};
  api.openConfigModal(); requests[0].resolve({structuredContent: snapshot}); await settle();
  assert.equal(api.el.configProvider.value, 'b');
  assert.equal(api.el.configModel.value, 'other');
  assert.equal(api.el.configResetBtn.disabled, true);
  assert.match(api.el.configEnvNotice.textContent, /PI_EXEC_DEFAULT_MODEL=b\/other/);
  assert.match(api.el.configEnvNotice.textContent, /PI_EXEC_DEFAULT_EFFORT=high/);
  api.el.configRepoTab.listeners.click();
  assert.equal(api.el.configResetBtn.disabled, true);
  assert.match(api.el.configStatus.textContent, /继承Pi默认/);
  const count = requests.length; await api.saveConfig('reset'); assert.equal(requests.length, count);
  snapshot.global_config = {provider: 'a', model: 'smart', effort: 'medium'};
  const pending = api.loadConfig(true); requests.at(-1).resolve({structuredContent: snapshot}); await pending;
  assert.match(api.el.configStatus.textContent, /继承全局默认/);
});

test('missing repo disables scope and closed dialog ignores delayed response', async () => {
  const {api, requests} = harness();
  api.openConfigModal();
  assert.equal(api.el.configRepoTab.disabled, true);
  api.closeConfigModal();
  requests[0].resolve({structuredContent: configFixture()}); await settle();
  assert.equal(api.el.settingsModal.open, false);
  assert.equal(api.el.configProvider.children.length, 0);
});

const round = overrides => ({round: 1, status: 'ok', running: false, brief_title: 'Task', brief_summary: '', brief_full: '', model_display: 'PI', steps: [], messages_count: 0,
  turns_total: 1, tool_calls_count: 0, final_markdown: '', usage: {input: 1, output: 2, cacheRead: 3, cacheWrite: 0, cost: 0, totalTokens: 6}, ...overrides});
const payload = (slug, extra = {}) => ({repo: '/repo', slug, state: {status: 'ok'}, rounds: [], ...extra});
function all(node) {return [node, ...(node.children || []).flatMap(all)];}

function agentFixture() {
  const snap = configFixture();
  snap.agents = ['planner','worker','reviewer'].map((id,i) => ({
    id, name:['规划师','执行者','审核者'][i], builtin:true, enabled:i !== 1, auto_select:i !== 1,
    color:['indigo','emerald','amber'][i], sandbox:['read-only','workspace-write','audit'][i],
    model_mode:i === 2 ? 'pinned' : 'inherit', provider:i === 2 ? 'a' : null, model:i === 2 ? 'gone' : null,
    effort:'high', resolved:{full_id:i === 2 ? 'a/gone' : 'a/smart', effort:'high', stale_config:i === 2},
    description:'仅处理经确认的完整工作计划', developer_instructions:'# Rules', budget:{timeout:600},
    customized_fields:i === 0 ? ['name'] : [],
  }));
  snap.deleted_builtins = [];
  snap.effective.agents_summary = {enabled:2, total:3};
  return snap;
}
async function openAgents(snap = agentFixture()) {
  const h = harness(); h.api.select('/repo','task'); h.api.openConfigModal();
  h.requests[0].resolve({structuredContent:snap}); await settle();
  const get = id => h.elements.get(id);
  const click = id => get(id).listeners.click();
  click('agentsTab');
  return {...h, get, click, snap, open(i) {get('agentList').children[i].querySelector('.agent-open').listeners.click();},
    async respond(next) {h.requests.at(-1).resolve({structuredContent:next}); await settle();}};
}

test('settings tabs expose counts, inheritance, stale pins and narrow list navigation', async () => {
  const {get, click, open, api} = await openAgents();
  assert.equal(get('defaultsPanel').hidden, true);
  assert.equal(get('agentCount').textContent,'2');
  assert.ok(get('agentCount').classList.contains('stale'));
  assert.ok(api.el.configPillBtn.classList.contains('warn'));
  assert.equal(api.el.pillAgents.textContent,'2 智能体');
  const cards = get('agentList').children;
  assert.equal(cards.length,3);
  assert.match(cards[0].textContent,/规划师.*@planner.*内置.*已改.*继承默认 · high.*只读/);
  assert.ok(cards[1].classList.contains('disabled'));
  assert.match(cards[1].textContent,/仅 @调用/);
  assert.match(cards[2].textContent,/失效.*a\/gone/);
  assert.equal(get('agentGrid').classList.contains('editing'),false);
  open(2);
  assert.ok(get('agentGrid').classList.contains('editing'));
  assert.equal(get('agentReviewHint').hidden,false);
  assert.equal(get('agentWarning').hidden,false);
  assert.equal(get('agentSave').disabled,true);
  click('agentBack'); assert.equal(get('agentGrid').classList.contains('editing'),false);
  click('defaultsTab'); assert.equal(get('agentsPanel').hidden,true);
  get('defaultsTab').listeners.keydown({key:'ArrowRight',preventDefault(){}});
  assert.equal(get('agentsTab').getAttribute('aria-selected'),'true');
  api.renderConfigPill({agents_summary:{enabled:0}});
  assert.equal(api.el.pillAgents.textContent,'智能体已全禁用');
});

test('toggle uses manage_pi_agent once and applies the returned snapshot immediately', async () => {
  const {get, requests, snap, respond, api} = await openAgents();
  get('agentList').children[2].querySelector('.agent-switch').listeners.click();
  assert.equal(requests[1].args.name,'manage_pi_agent');
  assert.deepEqual({...requests[1].args.arguments},{action:'toggle', id:'reviewer',enabled:false,repo:'/repo'});
  snap.agents[2].enabled = false; snap.effective.agents_summary.enabled = 1;
  await respond(snap);
  assert.equal(requests.length,2);
  assert.equal(get('agentList').children[2].querySelector('.agent-switch').getAttribute('aria-checked'),'false');
  assert.equal(api.el.pillAgents.textContent,'1 智能体');
  assert.equal(api.el.configPillBtn.classList.contains('warn'),false);
});

test('new agent validates fields and saves identity, guides, sandbox and zero budgets', async () => {
  const {get, click, requests, snap, respond} = await openAgents();
  click('agentNew'); click('agentSave'); assert.equal(requests.length,1);
  assert.match(get('agentStatus').textContent,/标识/);
  get('agentName').value = '测试'; get('agentId').value = 'qa';
  get('agentDescription').value = '只负责关键集成测试的独立验收'; get('agentDescription').listeners.input();
  assert.match(get('descCount').textContent,/14 \/ 600/);
  get('agentGuide').value = '中文指南'; get('agentGuide').listeners.input();
  assert.match(get('guideCount').textContent,/4 \/ 16000 · ~\d+ tok/);
  click('agentExpand'); assert.equal(get('agentExpand').textContent,'收起');
  get('agentColors').children[3].listeners.click(); get('agentSandbox').value = 'audit'; get('agentSandbox').listeners.change();
  get('agentTurns').value = '0'; get('agentMcp').value = 'true'; get('agentAuto').checked = false;
  click('agentSave');
  const {action,id,payload:p} = requests[1].args.arguments;
  assert.equal(action,'create'); assert.equal(id,'qa'); assert.equal(p.color,'cyan');
  assert.equal(p.developer_instructions,'中文指南'); assert.equal(p.sandbox,'audit');
  assert.equal(p.auto_select,false); assert.equal(p.no_mcp,true); assert.equal(p.budget.max_turns,0);
  snap.agents.push({...p,id}); await respond(snap);
  assert.equal(get('agentList').children.length,4); assert.equal(get('agentId').readOnly,true);
});

test('agent edit pins non-thinking model to off and preserves draft across refresh and save error', async () => {
  const {open,get,click,requests,snap,respond} = await openAgents(); open(0);
  click('agentPinned'); get('agentModel').value = 'plain'; get('agentModel').listeners.change();
  assert.equal(get('agentEfforts').children.filter(x => x.disabled).length,7);
  assert.match(get('agentEffortHint').textContent,/锁定/);
  get('agentGuide').value = 'unsaved'; get('agentGuide').listeners.input(); click('settingsRefreshBtn'); await respond(snap);
  assert.equal(get('agentGuide').value,'unsaved');
  click('agentSave'); const args = requests.at(-1).args.arguments;
  assert.equal(args.action,'update'); assert.equal(args.id,'planner'); assert.equal('id' in args.payload,false);
  assert.equal(args.payload.model_mode,'pinned'); assert.equal(args.payload.model,'plain'); assert.equal(args.payload.effort,'off');
  await respond({ok:false,error:'绑定不可用'});
  assert.match(get('agentStatus').textContent,/绑定不可用/); assert.equal(get('agentGrid').disabled,false);
  get('agentProvider').value = 'b'; get('agentProvider').listeners.change();
  assert.equal(get('agentModel').value,'other'); assert.match(get('agentCaps').textContent,/支持推理/);
});

test('dirty draft guards role changes, create, tab switching and closing the settings dialog', async () => {
  const {open,get,click,api} = await openAgents(); open(0);
  get('agentName').value = '草稿'; get('agentName').listeners.input();
  for (const attempt of [() => open(1), () => click('agentNew'), () => click('defaultsTab'), () => click('settingsCloseBtn'),
    () => api.el.settingsModal.listeners.cancel({preventDefault(){}})]) {
    attempt();
    assert.equal(get('agentDraftPrompt').hidden, false);
    assert.equal(api.el.settingsModal.open, true);
    assert.equal(get('agentsPanel').hidden, false);
    assert.equal(get('agentId').value, 'planner');
    click('agentKeepEditing');
    assert.equal(get('agentDraftPrompt').hidden, true);
    assert.equal(get('agentName').value, '草稿');
  }
  open(1); click('agentDiscardDraft');
  assert.equal(get('agentId').value, 'worker');
  assert.equal(get('agentName').value, '执行者');
});

test('refresh rebases clean fields, save sends only the draft patch, and conflicts allow explicit reload', async () => {
  const {open,get,click,requests,snap,respond,api} = await openAgents(); open(0);
  get('agentName').value = '本地草稿'; get('agentName').listeners.input();
  const latest = structuredClone(snap);
  Object.assign(latest.agents[0], {enabled:false, updated_at:'rev-1', developer_instructions:'外部已更新的指南'});
  click('settingsRefreshBtn'); await respond(latest);
  assert.equal(get('agentName').value,'本地草稿');
  assert.equal(get('agentEnabled').checked,false);
  assert.equal(get('agentGuide').value,'外部已更新的指南');
  click('agentSave');
  let args = requests.at(-1).args.arguments;
  assert.deepEqual({...args.payload},{name:'本地草稿'});
  assert.equal(args.expected_updated_at,'rev-1');
  requests.at(-1).resolve({isError:true, structuredContent:{ok:false, conflict:true}}); await settle();
  assert.equal(get('agentConflict').hidden,false);
  assert.equal(api.el.settingsModal.open,true);
  assert.equal(get('agentName').value,'本地草稿');
  latest.agents[0].updated_at = 'rev-2'; latest.agents[0].developer_instructions = '再次更新';
  click('agentLoadLatest'); assert.equal(requests.at(-1).args.name, 'get_pi_config'); await respond(latest);
  assert.equal(get('agentConflict').hidden,true);
  assert.equal(get('agentGuide').value,'再次更新');
  click('agentSave'); args = requests.at(-1).args.arguments;
  assert.equal(args.expected_updated_at,'rev-2');
  assert.deepEqual({...args.payload},{name:'本地草稿'});
});

test('toggle rebases the open editor revision, customized styling and reset button without dropping a dirty field', async () => {
  const {open,get,click,snap,requests,respond} = await openAgents(); open(0);
  get('agentName').value = '待保存名称'; get('agentName').listeners.input();
  assert.equal(get('agentReset').hidden,false);
  get('agentList').children[0].querySelector('.agent-switch').listeners.click();
  const next = structuredClone(snap);
  Object.assign(next.agents[0], {enabled:false, customized_fields:[], updated_at:'toggle-rev'});
  await respond(next);
  assert.equal(get('agentEnabled').checked,false);
  assert.equal(get('agentReset').hidden,true);
  assert.doesNotMatch(get('agentList').children[0].textContent,/已改/);
  assert.equal(get('agentName').value,'待保存名称');
  click('agentSave');
  assert.equal(requests.at(-1).args.arguments.expected_updated_at,'toggle-rev');
  assert.deepEqual({...requests.at(-1).args.arguments.payload},{name:'待保存名称'});
});

test('settings expose inherited thinking adjustment, corrupted config and focus invalid budget', async () => {
  const snap = agentFixture();
  snap.effective = {...snap.effective, model:'plain', full_id:'a/plain', effort:'off'};
  snap.agents[0].resolved = {full_id:'a/plain', effort:'off', effort_adjusted:true};
  snap.config_corrupted = true; snap.config_warning = '配置损坏，请先备份';
  const {open,get,click,requests} = await openAgents(snap); open(0);
  assert.equal(get('configWarning').hidden,false);
  assert.match(get('configWarning').textContent,/配置损坏/);
  assert.match(get('agentList').children[0].textContent,/配置 high → 当前模型无推理，实际 off/);
  assert.match(get('agentEffortHint').textContent,/实际 off/);
  get('agentCost').value = '-1'; get('agentCost').listeners.input(); click('agentSave');
  assert.equal(requests.length,1);
  assert.equal(get('agentAdvanced').open,true);
  assert.equal(get('agentCost').focused,true);
  assert.match(get('agentStatus').textContent,/不得为负/);
});

test('copy as new, reset, delete confirmation cancellation and restore use distinct operations', async () => {
  const {open,get,click,requests,snap,respond} = await openAgents(); open(0);
  click('agentCopy'); assert.equal(get('agentId').value,'planner-copy'); assert.equal(get('agentId').readOnly,false);
  assert.equal(get('agentGuide').value,'# Rules'); assert.equal(get('agentDelete').hidden,true);
  click('agentSave'); assert.equal(requests.at(-1).args.arguments.action,'create'); await respond(snap);
  open(0); assert.equal(get('agentReset').hidden,false); click('agentReset');
  assert.equal(requests.at(-1).args.arguments.action,'reset'); await respond(snap);
  click('agentDelete'); assert.equal(requests.length,3); assert.equal(get('agentDelete').textContent,'确认删除？');
  click('agentCancel'); open(0); click('agentDelete'); assert.equal(requests.length,3);
  click('agentDelete'); assert.equal(requests.at(-1).args.arguments.action,'delete');
  const removed = snap.agents.shift(); snap.deleted_builtins.push(removed); await respond(snap);
  assert.equal(get('agentRestore').textContent,'恢复内置 (1)'); click('agentRestore');
  assert.equal(requests.at(-1).args.arguments.action,'restore_builtins');
  snap.agents.unshift(removed); snap.deleted_builtins = []; await respond(snap);
  assert.equal(get('agentRestore').hidden,true);
});

test('assistant identity tooltip and mutation violation alert distinguish audit failures', () => {
  const {api} = harness(); api.select('/repo','task');
  const agent = {...agentFixture().agents[2], routing_mode:'pipeline', routing_reason:'独立复验'};
  api.applyPayload(payload('task',{rounds:[round({agent,status:'mutation_violation',error_message:'changed a.py'})],state:{status:'mutation_violation'}}));
  const card = api.el.viewChat;
  const badge = card.querySelector('.agent-badge'); assert.equal(badge.textContent,'审核者');
  assert.match(badge.getAttribute('title'),/@reviewer.*审验.*流水线.*独立复验/);
  assert.match(card.textContent,/越权改动.*changed a.py/);
  assert.ok(card.querySelector('.pi-status-pill').classList.contains('err'));
  api.applyPayload(payload('task',{rounds:[round({})]})); assert.equal(card.querySelector('.agent-badge'),null);
});

test('pipeline stages navigate by slug without following and collapse to zero for one stage', async () => {
  const {api,requests} = harness(); api.select('/repo','work',true);
  const stages = ['plan','work','review'].map((stage,i) => ({slug:stage,stage,status:['ok','running','error'][i],running:i===1}));
  api.applyPayload(payload('work',{pipeline_stages:stages}));
  const bar = api.el.pipelineBar; assert.equal(bar.hidden,false); assert.match(bar.textContent,/plan✓work●review✗/);
  assert.equal(bar.children[1].getAttribute('aria-current'),'step'); bar.children[0].listeners.click();
  assert.equal(api.state().currentSlug,'plan'); assert.equal(api.state().autoFollow,false);
  assert.equal(requests[0].args.arguments.slug,'plan'); assert.equal(requests[0].args.arguments.auto_follow_latest,false);
  requests[0].resolve({structuredContent:payload('plan',{pipeline_stages:stages.slice(0,1)})}); await settle();
  assert.equal(bar.hidden,true); assert.equal(bar.children.length,0);
});

test('tool input alone binds normalized repo, slug and conversation without host result', async () => {
  const {api, requests} = harness();
  api.app.ontoolinput({arguments: {repo: '/repo///', slug: 'mine', conversation_id: 'chat'}});
  assert.equal(requests.length, 1);
  assert.equal(requests[0].args.arguments.repo, '/repo');
  assert.equal(requests[0].args.arguments.slug, 'mine');
  assert.equal(requests[0].args.arguments.conversation_id, 'chat');
  assert.equal(requests[0].args.arguments.auto_follow_latest, false);
  assert.equal(api.el.autoFollowBtn.getAttribute('aria-pressed'), 'false');
  requests[0].resolve({structuredContent: payload('mine', {conversation_id: 'chat', pinned_conversation: true})});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(api.state().currentPayload.slug, 'mine');
  api.app.ontoolinput({conversation_id: 'other-chat'});
  assert.equal(requests[1].args.arguments.repo, undefined);
  assert.equal(requests[1].args.arguments.slug, undefined);
  assert.equal(requests[1].args.arguments.conversation_id, 'other-chat');
});

test('init delays empty polling and host input or result cancels fallback', async () => {
  for (const event of ['input', 'result', 'empty']) {
    const {api, requests, timers} = harness();
    await api.init();
    assert.equal(requests.filter(r => r.args.name === 'poll_pi_progress').length, 0);
    const id = api.state().initTimer;
    assert.ok(timers.has(id));
    const fallback = timers.get(id);
    if (event === 'input') api.app.ontoolinput({repo: '/repo', slug: 'mine'});
    else if (event === 'result') api.app.ontoolresult({structuredContent: payload('mine')});
    else {api.app.ontoolinput({arguments: {}}); timers.delete(id); fallback();}
    assert.equal(timers.has(id), false);
    if (event !== 'empty') fallback(); // Even an already queued callback cannot steal the target.
    assert.equal(requests.filter(r => r.args.name === 'poll_pi_progress').length, event === 'result' ? 0 : 1);
  }
  const {api, requests} = harness();
  api.app.ontoolinput({repo: '/repo', slug: 'early'});
  await api.init();
  assert.equal(api.state().initTimer, null);
  assert.equal(requests.filter(r => r.args.name === 'poll_pi_progress').length, 1);
});

test('aux_pane stays strictly session-isolated on empty open while global view auto-follows', async () => {
  // 1. Side pane (has message capability): empty open stays unbound, autoFollow=false, never leaks other sessions
  const aux = harness();
  aux.api.app.getHostCapabilities = () => ({message: {}, updateModelContext: {}});
  await aux.api.init();
  assert.equal(aux.api.state().autoFollow, false);
  assert.equal(aux.api.el.autoFollowBtn.getAttribute('aria-pressed'), 'false');
  aux.api.app.ontoolresult({structuredContent: {unbound: true, has_data: false, repo: null, slug: null, state: null, rounds: [], active_runs: [], tasks_summary: {tasks_count: 0, grand_tokens: 0, grand_cost: 0, tasks: []}}});
  assert.equal(aux.api.state().autoFollow, false);
  assert.match(aux.api.el.viewChat.textContent, /当前会话尚未运行/);
  assert.equal(aux.api.el.taskSelect.children[0].textContent, '当前会话 · 等待任务');
  assert.equal(aux.requests.filter(r => r.args.name === 'poll_pi_progress').length, 0);

  // 2. Side pane receives early conversation binding before pi-exec start
  aux.api.app.ontoolresult({structuredContent: {unbound: false, has_data: false, repo: '/proj/app', slug: 'new_task', conversation_id: 'conv-b', pinned_conversation: true, pinned_repo: true, pinned_slug: true, state: null, rounds: [], active_runs: [], tasks_summary: {tasks_count: 0, grand_tokens: 0, grand_cost: 0, tasks: []}}});
  assert.equal(aux.api.state().currentConversationId, 'conv-b');
  assert.match(aux.api.el.viewChat.textContent, /已绑定当前会话 · 准备任务 new_task/);
  assert.match(aux.api.el.taskSelect.children[0].textContent, /\[app\] new_task · 准备中/);

  // 3. Switching local task inside the same conversation preserves conversation_id
  aux.api.el.taskSelect.value = 'other_local_task';
  aux.api.el.taskSelect.dispatchEvent({type: 'change'});
  const localPoll = aux.requests.find(r => r.args.name === 'poll_pi_progress');
  assert.equal(localPoll.args.arguments.conversation_id, 'conv-b');
  assert.equal(localPoll.args.arguments.slug, 'other_local_task');
  assert.equal(localPoll.args.arguments.auto_follow_latest, false);

  // 4. Turning on manual follow releases conversation, turning off restores boundConversationId
  aux.api.el.autoFollowBtn.dispatchEvent({type: 'click'});
  assert.equal(aux.api.state().autoFollow, true);
  assert.equal(aux.api.state().currentConversationId, null);
  aux.api.el.autoFollowBtn.dispatchEvent({type: 'click'});
  assert.equal(aux.api.state().autoFollow, false);
  assert.equal(aux.api.state().currentConversationId, 'conv-b');
  assert.equal(aux.api.state().currentRepo, '/proj/app');

  // 5. Global view (no message capability): unbound open automatically enables autoFollow and polls globally
  const glob = harness();
  glob.api.app.ontoolresult({structuredContent: {unbound: true, has_data: false, repo: null, slug: null, state: null, rounds: [], active_runs: []}});
  await glob.api.init();
  assert.equal(glob.api.state().autoFollow, true);
  const globPoll = glob.requests.find(r => r.args.name === 'poll_pi_progress');
  assert.ok(globPoll);
  assert.equal(globPoll.args.arguments.auto_follow_latest, true);
});

test('all pin flags disable follow and conversation is released on manual follow', () => {
  for (const pin of ['pinned_repo', 'pinned_slug', 'pinned_conversation']) {
    const {api, requests} = harness();
    api.applyPayload(payload('mine', {[pin]: true, conversation_id: 'chat'}));
    assert.equal(api.state().autoFollow, false);
    assert.equal(api.el.autoFollowBtn.getAttribute('aria-pressed'), 'false');
    assert.equal(api.el.autoFollowBtn.classList.contains('on'), false);
    api.el.autoFollowBtn.dispatchEvent({type: 'click'});
    assert.equal(api.state().currentConversationId, null);
    assert.equal(requests[0].args.arguments.auto_follow_latest, true);
    assert.equal(requests[0].args.arguments.repo, '/repo');
    assert.equal(requests[0].args.arguments.slug, 'mine');
  }
});

test('step detail stays scoped to the selected conversation and rejects a response after unbinding', async () => {
  const {api,requests} = harness();
  api.applyPayload(payload('a',{pinned_conversation:true,conversation_id:'chat'}));
  const done = api.loadStepDetail({id:'step'},'a::r1',1);
  assert.equal(requests[0].args.arguments.conversation_id,'chat');
  api.el.autoFollowBtn.listeners.click();
  assert.equal(requests[1].args.arguments.conversation_id,undefined);
  requests[0].resolve({structuredContent:{step:{id:'step'}}});
  await assert.rejects(done,/任务已切换/);
});

test('timeout and audit flags render independently on the round card', () => {
  const {api} = harness();
  api.applyPayload(payload('a',{rounds:[round({status:'timeout', error_message:'时间耗尽', mutation_violation:true,
    agent:{id:'reviewer',name:'审核者',color:'amber',sandbox:'audit',mutation_check_skipped:true}})]}));
  const chat = api.el.viewChat;
  assert.match(chat.querySelector('[data-patch-key="error"]').textContent,/TIMEOUT/);
  assert.match(chat.querySelector('[data-patch-key="mutation-warning"]').textContent,/越权.*禁止自动续跑/);
  assert.match(chat.querySelector('[data-patch-key="mutation-skipped"]').textContent,/未能完整执行写入审计/);
});

test('incomplete Git audit remains visible on a failed round without a mutation violation', () => {
  const {api} = harness();
  for (const status of ['timeout', 'error']) {
    api.applyPayload(payload('a', {rounds:[round({status, error_message:'主故障', mutation_check_skipped:true})]}));
    const chat = api.el.viewChat;
    assert.match(chat.querySelector('[data-patch-key="error"]').textContent, new RegExp(status.toUpperCase()));
    assert.match(chat.querySelector('[data-patch-key="mutation-skipped"]').textContent,/未能完整执行写入审计.*前后快照/);
    assert.equal(chat.querySelector('[data-patch-key="mutation-warning"]'), null);
  }
});

test('diff statistics reject non-numeric input without writing it into HTML', () => {
  const {api} = harness();
  const value = '<img src=x onerror=alert(1)>';
  api.renderFiles(payload('a',{state:{diff_stat:{total_added:value,total_deleted:2,
    files:[{path:'a.py',added:value,deleted:2}]}}}));
  const files = api.el.viewFiles;
  assert.match(files.querySelector('.section-head').textContent,/\+0 \/ -2/);
  const diff = files.querySelector('.diff-nums');
  assert.equal(diff.innerHTML,'');
  assert.equal(diff.querySelector('.diff-add').textContent,'+0');
  assert.equal(diff.querySelector('.diff-del').textContent,'-2');
});

test('unbound running count offers an isolated one-click follow action and immediately polls', () => {
  const {api,requests} = harness();
  api.applyPayload({unbound:true,rounds:[],active_runs:[]});
  assert.equal(api.el.viewChat.querySelector('.empty-follow'),null);
  api.applyPayload({unbound:true,unbound_running_count:3,rounds:[],active_runs:[]});
  const hint = api.el.viewChat.querySelector('.empty-follow');
  assert.match(hint.textContent,/检测到后台有 3 个正在运行的任务/);
  const follow = hint.querySelector('button'); assert.equal(follow.textContent,'一键开启跟随查看');
  follow.listeners.click();
  assert.equal(api.state().autoFollow,true);
  assert.equal(requests.at(-1).args.arguments.auto_follow_latest,true);
  assert.equal(requests.at(-1).args.arguments.conversation_id,undefined);
});

test('concurrent tasks group across repositories and switch both repo and slug', () => {
  for (const runs of [
    [{repo: '/other', slug: 'b', running: true, round: 2}],
    [{repo: '/repo', slug: 'a', running: true, round: 1}, {repo: '/repo', slug: 'b', running: true, round: 2}],
  ]) {
    const {api, requests} = harness();
    api.applyPayload(payload('a', {pinned_conversation: true, conversation_id: 'chat', active_runs: runs,
      tasks_summary: {tasks_count: 1, grand_tokens: 0, grand_cost: 0, tasks: [{slug: 'a', rounds_count: 1, last_status: 'running'}]}}));
    const groups = api.el.taskSelect.children;
    assert.equal(groups.length, 2);
    assert.equal(groups[0].tagName, 'OPTGROUP');
    assert.equal(groups[0].label, '正在运行（当前会话）');
    assert.equal(groups[1].label, '当前仓库任务');
    const target = runs.at(-1);
    api.el.taskSelect.value = `${target.repo}::${target.slug}`;
    api.el.taskSelect.dispatchEvent({type: 'change'});
    assert.equal(requests[0].args.arguments.repo, target.repo);
    assert.equal(requests[0].args.arguments.slug, target.slug);
    assert.equal(requests[0].args.arguments.conversation_id, 'chat');
    assert.equal(requests[0].args.arguments.auto_follow_latest, false);
  }
  const {api} = harness();
  api.applyPayload(payload('a', {active_runs: [{repo: '/repo', slug: 'a', running: true, round: 1}]}));
  assert.ok(api.el.taskSelect.children.every(n => n.tagName === 'OPTION'));
});

test('recent completed cross-repo tasks are deduplicated, capped and selectable', () => {
  const {api, requests} = harness();
  const recent = Array.from({length: 10}, (_, i) => ({repo: '/other', slug: `done-${i}`, round: 2, status: 'ok', running: false}));
  api.applyPayload(payload('local', {active_runs: [recent[0], ...recent,
    {repo: '/repo', slug: 'local-done', status: 'ok', running: false}]}));
  const groups = api.el.taskSelect.children;
  assert.equal(groups.length, 2);
  assert.equal(groups[0].label, '近期其他仓库');
  assert.equal(groups[1].label, '当前仓库任务');
  assert.equal(groups[0].children.length, 8);
  assert.equal(new Set(groups[0].children.map(n => n.value)).size, 8);
  assert.match(groups[0].children[0].textContent, /\[other\] done-0 · r2/);
  api.el.taskSelect.value = groups[0].children[0].value;
  api.el.taskSelect.dispatchEvent({type: 'change'});
  assert.equal(requests[0].args.arguments.repo, '/other');
  assert.equal(requests[0].args.arguments.slug, 'done-0');
  assert.equal(requests[0].args.arguments.auto_follow_latest, false);
  api.applyPayload(payload('local', {active_runs: [recent[0], {repo: '/third', slug: 'live', round: 1, running: true}]}));
  assert.deepEqual(api.el.taskSelect.children.map(n => n.label), ['正在运行（全部会话）', '近期其他仓库', '当前仓库任务']);
  api.applyPayload(payload('local', {active_runs: [{repo: '/repo', slug: 'done', running: false}]}));
  assert.ok(api.el.taskSelect.children.every(n => n.tagName === 'OPTION'));
});

test('new host results override manual selection and invalidate outstanding polls', async () => {
  const {api, requests} = harness();
  api.select('/repo', 'old');
  api.el.taskSelect.value = '/other::manual';
  api.el.taskSelect.dispatchEvent({type: 'change'});
  api.app.ontoolresult({structuredContent: {...payload('new', {pinned_repo: true}), repo: '/new'}});
  requests[0].resolve({structuredContent: {...payload('manual'), repo: '/other'}});
  await Promise.resolve();
  assert.equal(api.state().currentRepo, '/new');
  assert.equal(api.state().currentSlug, 'new');
});

test('fences accept attributes, long delimiters, tildes and incomplete streams without hanging', () => {
  const {context} = harness();
  for (const input of ['```ts title=example\nx\n```', '```python linenums="1"\nx', '~~~~js info\nx\n~~~\ny\n~~~~', '````ts\n```\n````', '```bad info\n', '``bad\n# heading', '   ~~~ sh more\necho ok\n   ~~~']) {
    context.input = input;
    const html = vm.runInContext('api.renderMarkdown(input)', context, {timeout: 500});
    assert.ok(html.length > 0);
  }
  context.input = '```ts title=example\nx\n```';
  assert.match(vm.runInContext('api.renderMarkdown(input)', context), /<span>ts<\/span>/);
  context.input = '~~~~js\nx\n~~~\ny\n~~~~';
  assert.match(vm.runInContext('api.renderMarkdown(input)', context), /~~~.*y/s);
});

test('URL allowlist rejects executable, encoded and malformed schemes', () => {
  const {api} = harness();
  for (const url of ['javascript:alert(1)', 'JaVaScRiPt:x', 'data:text/html,x', 'vbscript:x', 'java\tscript:x', 'javascript&#58;x', '&#106;avascript:x', '//evil.test/x', 'file://evil.test/etc/passwd', 'file:///tmp/%00x', '/bad%ZZ', 'ftp://example.com']) {
    assert.equal(api.sanitizeHref(url), null, url);
    assert.doesNotMatch(api.renderInlineMarkdown(`[click](${url})`), /<a /, url);
  }
  for (const url of ['https://example.com', 'HTTP://example.com', 'mailto:a@example.com', '#part', '/tmp/example.ts', 'file:///tmp/example.ts']) assert.ok(api.sanitizeHref(url), url);
  assert.match(api.renderInlineMarkdown('[x](https://example.com/?a=1&b=2)'), /a=1&amp;b=2/);
});

test('shared prose binding routes web/mail/file/anchor and rejects unsafe datasets', async () => {
  const {api, links, elements, context} = harness();
  const opened = []; context.opened = opened;
  vm.runInContext('openFileInSidePane = async p => opened.push(p)', context);
  const anchors = ['HTTPS://example.com', 'mailto:a@example.com', '/tmp/a.ts', '#part', 'javascript:x'].map(href => {
    const a = new Element(); a.dataset.mdLink = href; return a;
  });
  let scrolled = false; api.el.viewChat.scrollIntoView = () => {}; elements.set('part', {scrollIntoView() {scrolled = true;}});
  api.wireProseInteractions({querySelectorAll: selector => selector === '[data-md-link]' ? anchors : []});
  for (const a of anchors) a.listeners.click({preventDefault() {}});
  assert.deepEqual(links, ['https://example.com/', 'mailto:a@example.com']);
  assert.deepEqual(opened, ['/tmp/a.ts']); assert.equal(scrolled, true);
  vm.runInContext('globalThis.wired = []; wireProseInteractions = c => wired.push(c)', context);
  api.renderStep({kind: 'think', text: '```ts info\nx\n```'}, 'r1', 0);
  api.renderStep({kind: 'commentary', text: '[x](https://example.com)'}, 'r1', 1);
  api.renderChat({rounds: [round({brief_summary: 'short', brief_full: 'full '.repeat(20), final_markdown: 'answer'})]});
  assert.equal(context.wired.length, 5);
});

test('stream wins over old final; tool interruption and event labels stay distinct', () => {
  const {api} = harness();
  api.renderChat({rounds: [round({running: true, final_markdown: 'OLD', streaming_markdown: 'NEW'})]});
  const nodes = all(api.el.viewChat);
  assert.equal(nodes.find(n => n.className === 'prose').innerHTML, '<p>NEW</p>');
  const tool = api.renderStep({kind: 'tool', running: false, status: 'interrupted'}, 'r', 0);
  assert.match(all(tool).find(n => n.className === 'tool-meta').innerHTML, /已中断/);
  assert.match(api.renderStep({kind: 'error', text: 'oops'}, 'r', 0).textContent, /^错误/);
  assert.match(api.renderStep({kind: 'retry_warn', text: 'again'}, 'r', 0).textContent, /^重试/);
  assert.match(api.renderStep({kind: 'compaction', text: 'done'}, 'r', 0).textContent, /^上下文压缩/);
});

test('tool-only rounds show zero messages; cacheWrite telemetry and both theme aliases', () => {
  const {api} = harness();
  api.renderChat({rounds: [round({tool_calls_count: 2, usage: {cacheWrite: 1200, cost: 0}})]});
  const nodes = all(api.el.viewChat);
  assert.ok(nodes.some(n => n.textContent?.startsWith('0 条消息 · 2 次工具调用')));
  assert.match(nodes.find(n => n.className === 'telemetry-items').innerHTML, /W1.2k/);
  api.el.viewChat.children = [];
  api.renderChat({rounds: [round({})]});
  assert.doesNotMatch(all(api.el.viewChat).find(n => n.className === 'telemetry-items').innerHTML, />W/);
  const html = fs.readFileSync(new URL('../ui/src/template.html', import.meta.url), 'utf8');
  assert.equal((html.match(/--fg-3:\s*var\(--text-dim\)/g) || []).length, 2);
});

test('switching tasks immediately issues latest request and drops late success/error', async () => {
  const {api, requests} = harness(); api.select('/repo', 'a');
  const old = api.pollOnce(); api.select('/repo', 'b'); const latest = api.pollOnce(true);
  assert.equal(requests.length, 2);
  requests[1].resolve({structuredContent: payload('b')}); await latest;
  requests[0].resolve({structuredContent: payload('a')}); await old;
  assert.equal(api.state().currentSlug, 'b');
  const obsolete = api.pollOnce(); api.select('/repo', 'c'); const current = api.pollOnce(true);
  requests[3].resolve({structuredContent: payload('c')}); await current;
  requests[2].reject(new Error('late')); await obsolete;
  assert.equal(api.state().currentSlug, 'c'); assert.doesNotMatch(api.el.bottomMeta.textContent, /过期/);
});

test('manual refresh awaits actual result; failures expose stale data and last update', async () => {
  const {api, requests} = harness(); api.select('/repo', 'a');
  const old = api.pollOnce(); const refresh = api.pollOnce(true, true);
  assert.notEqual(api.el.toast.textContent, '已刷新');
  requests[1].resolve({structuredContent: payload('a')}); await refresh;
  assert.equal(api.el.toast.textContent, '已刷新');
  requests[0].resolve({structuredContent: payload('old')}); await old;
  const failed = api.pollOnce(true, true); requests[2].reject(new Error('offline')); await failed;
  assert.match(api.el.toast.textContent, /刷新失败/); assert.match(api.el.bottomMeta.textContent, /数据可能已过期.*最后成功更新/);
  assert.equal(api.state().currentPayload.slug, 'a');
  const mismatch = api.pollOnce(true); requests[3].resolve({structuredContent: payload('wrong')}); await mismatch;
  assert.equal(api.state().currentSlug, 'a');
});

test('hidden automatic polls pause but explicit refresh runs and initial failures are visible', async () => {
  const {api, context, requests} = harness(); context.document.hidden = true;
  await api.pollOnce(); assert.equal(requests.length, 0);
  const refresh = api.pollOnce(true, true); assert.equal(requests.length, 1);
  requests[0].resolve({isError: true}); await refresh;
  assert.match(api.el.bottomMeta.textContent, /尚未成功更新/);
  assert.match(api.el.toast.textContent, /刷新失败/);
});

test('automatic follow may change repo and host results invalidate pending polls', async () => {
  const {api, requests} = harness(); api.select('/repo', 'a', true);
  const follow = api.pollOnce(); requests[0].resolve({structuredContent: {...payload('b'), repo: '/new', switched_repo: true}}); await follow;
  assert.equal(api.state().currentRepo, '/new');
  const old = api.pollOnce(); api.app.ontoolresult({structuredContent: payload('host')});
  requests[1].resolve({structuredContent: {...payload('b'), repo: '/new'}}); await old;
  assert.equal(api.state().currentSlug, 'host');
});

test('single-pass highlighter never corrupts emitted span attributes and supports diff fences', () => {
  const {api} = harness();
  const tsLine = api.highlightCodeLine('const x = "class return import"; // comment with class', 'ts');
  assert.doesNotMatch(tsLine, /<span[^>]*<span/, 'nested or broken span attribute');
  assert.match(tsLine, /<span class="tok-kw">const<\/span>/);
  assert.match(tsLine, /<span class="tok-str">&quot;class return import&quot;<\/span>/);
  assert.match(tsLine, /<span class="tok-cmt">\/\/ comment with class<\/span>/);
  const diffHtml = api.renderMarkdown('```diff\n@@ -1,2 +1,2 @@\n-old line\n+new line\n```');
  assert.match(diffHtml, /tok-diff-hunk/);
  assert.match(diffHtml, /tok-diff-del/);
  assert.match(diffHtml, /tok-diff-add/);
});

test('extended Markdown supports H5/H6, blockquote, hr, strikethrough, task & nested lists, ordered start, scrollable table, and long code auto-collapse', () => {
  const {api} = harness();
  const longCode = Array.from({length: 30}, (_, i) => `const v${i} = ${i};`).join('\n');
  const md = [
    '##### Heading 5',
    '###### Heading 6',
    '---',
    '> Quoted ~~old~~ **new**',
    '- [x] Done task',
    '- [ ] Open task',
    '  - Nested bullet',
    '3. Third item',
    '4. Fourth item',
    '| Col A | Col B |',
    '| --- | --- |',
    '| a\\|b | ok |',
    '```ts',
    longCode,
    '```',
  ].join('\n');
  const html = api.renderMarkdown(md, 'r1::reply');
  assert.match(html, /<h5>Heading 5<\/h5>/);
  assert.match(html, /<h6>Heading 6<\/h6>/);
  assert.match(html, /<hr \/>/);
  assert.match(html, /<blockquote>.*<del>old<\/del>.*<strong>new<\/strong>.*<\/blockquote>/s);
  assert.match(html, /class="task-item".*checked/);
  assert.match(html, /<ul>.*Nested bullet.*<\/ul>/s);
  assert.match(html, /<ol start="3">/);
  assert.match(html, /<div class="table-wrap"><table>.*<td>a\|b<\/td>/s);
  assert.match(html, /markdown-code-block collapsed/);
  assert.match(html, /展开全部 30 行/);
});

test('relative file links with line numbers and special chars encode safely without allowing unsafe schemes', () => {
  const {api} = harness();
  assert.equal(api.sanitizeHref('ui/src/main.ts:42'), 'ui/src/main.ts:42');
  assert.equal(api.sanitizeHref('./server.py#L120'), 'server.py:120');
  assert.equal(api.sanitizeHref('../etc/passwd'), null);
  assert.equal(api.sanitizeHref('javascript:123'), null);
  assert.equal(api.encodeFileUri('/repo/docs/a#b?c d.md'), 'file:///repo/docs/a%23b%3Fc%20d.md');
});

test('Batch 2 UI renders thinking block, edit diff, omitted steps, written_files chips, detail load, incremental DOM patch, and task status/unread/search', async () => {
  const {api, requests} = harness();
  api.select('/repo', 'alpha');
  const makePayload = (status, extraRound = {}, tasks = []) => ({
    repo: '/repo',
    slug: 'alpha',
    state: {status, running: status === 'running', slug: 'alpha', round: 1},
    task_usage: {input: 100, output: 50, cacheRead: 200, cacheWrite: 20, cost: 0.0123},
    repo_usage: {input: 500, output: 200, cacheRead: 1000, cacheWrite: 40, cost: 0.05},
    context: {used: 40000, capacity: 200000, percent: 20.0},
    tasks_summary: {repo: '/repo', tasks_count: tasks.length, grand_tokens: 1700, grand_cost: 0.05, tasks},
    rounds: [
      round({
        round: 1,
        status,
        running: status === 'running',
        steps_total: 125,
        steps_omitted: 5,
        written_files: ['src/app.ts'],
        final_markdown: 'Implemented feature Alpha successfully.',
        steps: [
          {kind: 'think', id: 'th-1', text: 'Thinking about alpha', running: false},
          {
            kind: 'tool', id: 'call-1', name: 'edit', args_summary: 'src/app.ts', running: false, output_truncated: true,
            tool_meta: {path: 'src/app.ts', added: 1, deleted: 1, diff: [{kind: 'remove', text: 'old'}, {kind: 'add', text: 'new'}]},
          },
        ],
        ...extraRound,
      }),
      round({round: 2, status: 'ok', final_markdown: 'Second round verification passed.'}),
    ],
  });

  const p1 = makePayload('ok', {}, [
    {slug: 'alpha', rounds_count: 2, last_status: 'ok'},
    {slug: 'beta', rounds_count: 1, last_status: 'running'},
  ]);
  api.renderChrome(p1);
  api.renderChat(p1);

  const chatNodes = all(api.el.viewChat);
  assert.ok(chatNodes.some(n => n.className === 'steps-omitted' && n.textContent.includes('已省略较早 5 步')));
  assert.ok(chatNodes.some(n => n.className === 'thinking-block'));
  assert.ok(chatNodes.some(n => n.className === 'diff-line diff-add'));
  assert.ok(chatNodes.some(n => n.className === 'written-file-chip'));
  assert.ok(chatNodes.some(n => n.className === 'msg-copy-btn'));
  assert.match(api.el.bottomMeta.textContent, /Ctx 20%/);
  assert.ok(api.el.roundNav.classList.contains('visible'));

  // Incremental DOM patch preserves existing round-block element identity
  const roundElBefore = api.el.viewChat.querySelector('[data-patch-key="/repo::alpha::r1"]');
  const p2 = makePayload('ok', {}, [
    {slug: 'alpha', rounds_count: 2, last_status: 'ok'},
    {slug: 'beta', rounds_count: 1, last_status: 'ok'},
  ]);
  api.renderChrome(p2);
  api.renderChat(p2);
  const roundElAfter = api.el.viewChat.querySelector('[data-patch-key="/repo::alpha::r1"]');
  assert.equal(roundElAfter, roundElBefore, 'incremental patch must reuse existing round node');

  // Background task transition running -> ok sets unread badge
  assert.ok(api.state().unreadTasks.includes('/repo::beta'));
  assert.ok(api.el.unreadBadge.classList.contains('visible'));
  assert.match(api.el.taskSelect.children[1].textContent, /\[完成\] · 新/);

  // Clicking "展开全文" calls App-Only get_tool_detail
  const loadBtn = all(api.el.viewChat).find(n => n.className === 'detail-load');
  assert.ok(loadBtn);
  const clickPromise = loadBtn.listeners.click();
  assert.equal(requests.at(-1).args.name, 'get_tool_detail');
  requests.at(-1).resolve({structuredContent: {step: {kind: 'tool', id: 'call-1', name: 'edit', output_preview: 'FULL OUTPUT'}}});
  await clickPromise;
  assert.equal(loadBtn.textContent, '全文已加载');

  // In-session search finds text across DOM nodes & cleans up on close
  api.openSearch();
  api.setSearch('Alpha');
  api.applySearchHighlights(false);
  assert.ok(api.state().searchHits.length >= 1);
  api.stepSearch(1);
  api.closeSearch();
  assert.equal(api.state().searchHits.length, 0);
});

test('GitHub Release update banner displays available update, handles one-click install and restart prompt, and surfaces rollback errors', async () => {
  const {api, requests} = harness();
  const checkPromise = api.checkPluginUpdate(false);
  assert.equal(requests.at(-1).args.name, 'check_plugin_update');
  requests.at(-1).resolve({
    structuredContent: {
      ok: true,
      current_version: '1.3.0',
      latest_version: '1.4.0',
      has_update: true,
      release_url: 'https://github.com/lvyuanx/agy-pi-flow/releases/tag/v1.4.0',
    },
  });
  await checkPromise;
  assert.ok(api.el.updateBanner.classList.contains('visible'));
  assert.equal(api.el.updateBannerTitle.textContent, '发现 Agy Pi Flow 新版本');
  assert.equal(api.el.updateBannerVersion.textContent, 'v1.3.0 → v1.4.0');
  assert.match(api.el.updateBannerText.textContent, /发现新版本 v1\.4\.0/);
  assert.equal(api.el.updateDismissBtn.textContent, '忽略此版本');
  assert.equal(api.el.versionBtn.textContent, 'v1.3.0 ↑');
  assert.equal(api.el.updateApplyBtn.textContent, '一键更新');

  // Failed install shows rollback error and allows retry
  const failInstall = api.installPluginUpdate();
  assert.equal(requests.at(-1).args.name, 'install_plugin_update');
  requests.at(-1).resolve({structuredContent: {ok: false, error: 'SHA256 校验失败', rolled_back: true}});
  await failInstall;
  assert.ok(api.el.updateBanner.classList.contains('err'));
  assert.equal(api.el.updateBannerTitle.textContent, 'Agy Pi Flow 更新失败');
  assert.match(api.el.updateBannerText.textContent, /SHA256 校验失败.*已自动回滚/);

  // Retry succeeds -> shows green restart-required card
  const okInstall = api.installPluginUpdate();
  requests.at(-1).resolve({
    structuredContent: {ok: true, installed_version: '1.4.0', restart_required: true, message: '已更新至 v1.4.0'},
  });
  await okInstall;
  assert.ok(api.el.updateBanner.classList.contains('done'));
  assert.equal(api.el.updateBannerTitle.textContent, 'Agy Pi Flow 更新完成');
  assert.equal(api.el.updateDismissBtn.textContent, '知道了');
  assert.match(api.el.updateBannerText.textContent, /已更新至 v1\.4\.0.*重启 Antigravity 生效/);
  const tpl = fs.readFileSync(new URL('../ui/src/template.html', import.meta.url), 'utf8');
  assert.match(tpl, /\.update-banner\s*\{[^}]*position:\s*fixed;[^}]*right:\s*14px;[^}]*bottom:\s*56px;/s);
});

test('Auto-update triggers live hot-reload seamlessly, distinguishes panel reload from client restart, and persists toggle', async () => {
  const {api, requests} = harness();

  // 1. Default auto_update=true automatically invokes install_plugin_update({auto: true})
  const checkPromise = api.checkPluginUpdate(false);
  assert.equal(requests.at(-1).args.name, 'check_plugin_update');
  requests.at(-1).resolve({
    structuredContent: {
      ok: true,
      current_version: '1.6.2',
      latest_version: '1.6.3',
      has_update: true,
      auto_update: true,
      release_url: 'https://github.com/lvyuanx/agy-pi-flow/releases/tag/v1.6.3',
    },
  });
  await checkPromise;
  assert.equal(requests.at(-1).args.name, 'install_plugin_update');
  assert.equal(requests.at(-1).args.arguments.version, '1.6.3');
  assert.equal(requests.at(-1).args.arguments.auto, true);

  // 2. Backend-only hot-reload completes silently with no restart banner
  requests.at(-1).resolve({
    structuredContent: {
      ok: true,
      installed_version: '1.6.3',
      current_version: '1.6.3',
      hot_reloaded: true,
      restart_required: false,
      panel_reload_required: false,
      reload_scope: 'none',
      message: '已自动热升级至 v1.6.3，无需重启，已立即生效。',
    },
  });
  await new Promise(r => setTimeout(r, 0));
  assert.equal(api.el.versionBtn.textContent, 'v1.6.3');
  assert.ok(!api.el.updateBanner.classList.contains('visible'));

  // 3. UI-changed hot-reload shows green panel-reload card (no client restart)
  const check2 = api.checkPluginUpdate(false);
  requests.at(-1).resolve({
    structuredContent: {
      ok: true,
      current_version: '1.6.3',
      latest_version: '1.7.0',
      has_update: true,
      auto_update: true,
      release_url: 'https://github.com/lvyuanx/agy-pi-flow/releases/tag/v1.7.0',
    },
  });
  await check2;
  assert.equal(requests.at(-1).args.name, 'install_plugin_update');
  requests.at(-1).resolve({
    structuredContent: {
      ok: true,
      installed_version: '1.7.0',
      current_version: '1.7.0',
      hot_reloaded: true,
      restart_required: false,
      panel_reload_required: true,
      reload_scope: 'panel',
    },
  });
  await new Promise(r => setTimeout(r, 0));
  assert.ok(api.el.updateBanner.classList.contains('visible'));
  assert.ok(api.el.updateBanner.classList.contains('done'));
  assert.equal(api.el.updateBannerTitle.textContent, 'Agy Pi Flow 已热升级');
  assert.match(api.el.updateBannerText.textContent, /重开此面板.*无需重启客户端/);

  // 4. Toggling auto-update sends set_auto_update=false and updates chip label
  const toggleP = api.toggleAutoUpdate();
  assert.equal(requests.at(-1).args.name, 'check_plugin_update');
  assert.equal(requests.at(-1).args.arguments.set_auto_update, false);
  requests.at(-1).resolve({
    structuredContent: {
      ok: true,
      current_version: '1.7.0',
      latest_version: '1.7.0',
      has_update: false,
      auto_update: false,
    },
  });
  await toggleP;
  assert.equal(api.state().autoUpdateEnabled, false);
  assert.equal(api.el.updateAutoToggleBtn.textContent, '自动升级: 关');
});

test('Scheme C footer renders 13px dual SVG rings for context and cache hit plus live/avg tok/s speed and glow bar', () => {
  const {api} = harness();
  api.select('/workspace/agy-pi-flow', 'feat-footer');
  api.renderChrome({
    repo: '/workspace/agy-pi-flow',
    slug: 'feat-footer',
    state: {status: 'running', running: true, session_id: '01a2c576abcdef', cache_hit_pct: 93.2},
    task_usage: {input: 11100, output: 1800, cacheRead: 153400, cacheWrite: 0, cost: 0.3523},
    repo_usage: {input: 50000, output: 12000, cacheRead: 900000, cacheWrite: 0, cost: 11.9211},
    context: {used: 16000, capacity: 200000, percent: 8.0},
    speed: {tokens_per_sec: 30.5, mode: 'live', gen_duration_sec: 2.1},
    rounds: [],
    tasks_summary: {repo: '/workspace/agy-pi-flow', tasks_count: 1, grand_tokens: 166300, grand_cost: 11.9211, tasks: []},
  });

  const html = api.el.bottomMeta.innerHTML;
  assert.equal((html.match(/class="ft-ring-svg" width="13" height="13"/g) || []).length, 2);
  assert.match(html, /Ctx 8%/);
  assert.match(html, /缓存 93%/);
  assert.match(html, /ft-speed-pill live/);
  assert.match(html, /30\.5tok\/s/);
  assert.match(html, /\$0\.3523/);
  assert.match(html, /\$11\.9211/);
  assert.match(html, /01a2c576/);
  assert.doesNotMatch(html, /ft-tok-write/);
  assert.match(api.el.bottomMeta.title, /上游自动前缀缓存未单独上报写入量/);
  assert.equal(api.el.bottomGlow.className, 'bottom-glow-fill ok');
  assert.equal(api.el.bottomGlow.style.width, '8%');

  // High context (>=80%) switches glow strip & ring to danger; completed round renders steady avg speed
  api.renderChrome({
    repo: '/workspace/agy-pi-flow',
    slug: 'feat-footer',
    state: {status: 'ok', running: false, session_id: '01a2c576abcdef'},
    task_usage: {input: 80000, output: 5000, cacheRead: 20000, cacheWrite: 500, cost: 1.25},
    repo_usage: {input: 80000, output: 5000, cacheRead: 20000, cacheWrite: 500, cost: 1.25},
    context: {used: 170000, capacity: 200000, percent: 85.0},
    speed: {tokens_per_sec: 28.4, mode: 'avg', gen_duration_sec: 12.0},
    rounds: [],
    tasks_summary: {repo: '/workspace/agy-pi-flow', tasks_count: 1, grand_tokens: 105500, grand_cost: 1.25, tasks: []},
  });
  const htmlDone = api.el.bottomMeta.innerHTML;
  assert.match(htmlDone, /ft-ring-item ft-tone-danger/);
  assert.match(htmlDone, /Ctx 85%/);
  assert.match(htmlDone, /ft-ring-item ft-tone-warn/);
  assert.match(htmlDone, /缓存 20%/);
  assert.doesNotMatch(htmlDone, /ft-speed-pill live/);
  assert.match(htmlDone, /28\.4tok\/s/);
  assert.match(htmlDone, /ft-tok-write.*W500/);
  assert.equal(api.el.bottomGlow.className, 'bottom-glow-fill danger');
  assert.equal(api.el.bottomGlow.style.width, '85%');
});

test('Scheme 2 topbar syncs taskPill status tone, roundBadge, filesCountBadge, and colored roundNav pills', () => {
  const {api} = harness();
  api.select('/workspace/agy-pi-flow', 'topbar-v2');
  api.renderChrome({
    repo: '/workspace/agy-pi-flow',
    slug: 'topbar-v2',
    state: {status: 'running', running: true, round: 2, files_changed: ['a.ts', 'b.ts', 'c.ts']},
    rounds: [
      round({round: 1, status: 'ok', running: false}),
      round({round: 2, status: 'running', running: true}),
    ],
    tasks_summary: {repo: '/workspace/agy-pi-flow', tasks_count: 1, grand_tokens: 100, grand_cost: 0.01, tasks: []},
  });

  assert.equal(api.el.taskPill.className, 'task-pill running');
  assert.equal(api.el.statusDot.className, 'status-dot running');
  assert.ok(api.el.roundBadge.classList.contains('visible'));
  assert.equal(api.el.roundBadge.textContent, 'r2');
  assert.ok(api.el.filesCountBadge.classList.contains('visible'));
  assert.equal(api.el.filesCountBadge.textContent, '3');
  const pills = api.el.roundNav.querySelectorAll('.round-pill');
  assert.equal(pills.length, 2);
  assert.ok(pills[0].classList.contains('ok'));
  assert.ok(pills[1].classList.contains('running'));

  // Error status updates pill border tone and hides empty file badge
  api.renderChrome({
    repo: '/workspace/agy-pi-flow',
    slug: 'topbar-v2',
    state: {status: 'error', running: false, round: 1, files_changed: []},
    rounds: [round({round: 1, status: 'error', running: false})],
    tasks_summary: {repo: '/workspace/agy-pi-flow', tasks_count: 1, grand_tokens: 100, grand_cost: 0.01, tasks: []},
  });
  assert.equal(api.el.taskPill.className, 'task-pill err');
  assert.equal(api.el.filesCountBadge.classList.contains('visible'), false);
  assert.equal(api.el.filesCountBadge.textContent, '');
});

test('方案 B 柔和工作台卡片：分区、状态、语义图标、diff 与遥测', () => {
  const {api} = harness();
  api.select('/workspace/agy-pi-flow', 'chat-b');
  api.renderChat({
    rounds: [
      round({
        round: 1,
        effort: 'low',
        model_confirmed: true,
        final_markdown: 'Done.',
        brief_summary: 'Summary',
        brief_full: 'Full brief '.repeat(20),
        started_at: '2025-12-30T16:18:00',
        duration_sec: 38,
        usage: {input: 12, output: 34, cacheRead: 56, cacheWrite: 78, cost: 0.0312},
        steps: [
          {kind: 'think', id: 't1', text: 'plan', running: false},
          {kind: 'tool', id: 'c1', name: 'read', args_summary: 'a.ts', status: 'ok', duration_ms: 18, running: false},
          {kind: 'tool', id: 'c2', name: 'edit', args_summary: 'b.ts', status: 'ok', duration_ms: 42, running: false, tool_meta: {path: 'b.ts', added: 24, deleted: 8}},
          {kind: 'tool', id: 'c3', name: 'bash', args_summary: 'npm test', status: 'ok', duration_ms: 680, running: false},
          {kind: 'tool', id: 'c4', name: 'bash', args_summary: 'sleep 1', status: 'running', running: true},
        ],
      }),
    ],
  });

  const nodes = all(api.el.viewChat);
  assert.ok(nodes.some(n => n.className === 'user-meta' && n.textContent.includes('任务简报 ·')));
  assert.ok(nodes.some(n => n.className === 'user-rbadge' && n.textContent === 'R1'));
  assert.ok(nodes.some(n => n.className === 'pi-orb' && n.textContent === 'π'));
  assert.ok(nodes.some(n => n.className === 'pi-name' && n.textContent === 'PI'));
  assert.ok(nodes.some(n => n.className === 'effort-tag' && n.textContent === '· low'));
  const card = nodes.find(n => n.className === 'pi-card');
  assert.deepEqual(card.children.map(n => n.className), ['pi-card-head', 'drawer-wrap', 'pi-card-body', 'assistant-footer']);
  assert.ok(card.querySelector('.pi-status-pill').textContent.startsWith('✓ 已核验 · 38'));
  assert.equal(card.querySelector('.pi-status-pill').title, '模型与思考强度已核验一致');
  for (const kind of ['think', 'read', 'edit', 'exec', 'live']) {
    assert.ok(nodes.some(n => n.className === `act-ico ${kind}` && n.innerHTML.includes('<svg')));
  }
  assert.equal(card.querySelector('.pi-card-body').querySelector('.prose').innerHTML, '<p>Done.</p>');
  const briefFoot = nodes.find(n => n.className === 'user-bubble-foot');
  assert.deepEqual(briefFoot.children.map(n => n.className), ['brief-toggle', 'msg-copy-btn']);
  const toggle = briefFoot.querySelector('.brief-toggle');
  toggle.listeners.click();
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  assert.equal(nodes.find(n => n.className === 'brief-full').style.display, 'block');
  const metrics = card.querySelector('.telemetry-items').innerHTML;
  for (const kind of ['in', 'out', 'read', 'write', 'cost']) assert.match(metrics, new RegExp(`stat-${kind}`));
  const editMeta = nodes.find(n => n.className === 'tool-meta' && n.innerHTML.includes('+24'));
  assert.ok(editMeta && editMeta.innerHTML.includes('-8'), 'edit tool header must display inline +added/-deleted diff stats');

  for (const [overrides, tone, label] of [
    [{running: true, active_tool: {name: 'bash'}}, 'live', '执行 bash…'],
    [{running: true}, 'live', '思考中…'],
    [{model_confirmed: false}, 'err', '✗ 漂移'],
    [{status: 'error'}, 'err', '报错'],
    [{status: 'timeout'}, 'warn', '超时'],
    [{status: 'interrupted'}, 'warn', '中断'],
    [{status: 'fallback'}, 'warn', '限流'],
    [{status: 'budget_exceeded'}, 'warn', '熔断'],
    [{head_changed: true}, 'warn', 'HEAD 变更'],
    [{}, 'ok', '已完成'],
  ]) {
    api.renderChat({rounds: [round({...overrides, brief_summary: 'Summary', brief_full: 'Full brief '.repeat(20)})]});
    const updated = api.el.viewChat.querySelector('.pi-card');
    assert.equal(updated, card, 'round card remains stable across polling and status changes');
    assert.equal(updated.classList.contains('live'), Boolean(overrides.running));
    assert.equal(updated.querySelector('.pi-status-pill').className, `pi-status-pill ${tone}`);
    assert.ok(updated.querySelector('.pi-status-pill').textContent.includes(label));
    if (overrides.running) {
      assert.equal(updated.querySelector('.process-summary').querySelector('.live-pill').textContent, '实时更新');
      assert.doesNotMatch(updated.querySelector('.process-summary').textContent, /执行 bash|思考中/);
    }
    assert.equal(api.el.viewChat.querySelector('.brief-full').style.display, 'block', 'brief expansion survives patches');
  }
  for (const [extra, visible] of [[0, false], [40, false], [41, true]]) {
    api.renderChat({rounds: [round({brief_summary: '短追问', brief_full: '短追问' + '补'.repeat(extra)})]});
    assert.equal(Boolean(api.el.viewChat.querySelector('.brief-toggle')), visible, `brief threshold: ${extra} additional characters`);
    assert.equal(Boolean(api.el.viewChat.querySelector('.brief-full')), visible);
    assert.ok(api.el.viewChat.querySelector('.user-bubble-foot').querySelector('.msg-copy-btn'));
  }
  const css = fs.readFileSync(new URL('../ui/src/template.html', import.meta.url), 'utf8');
  for (const kind of ['in', 'out', 'read', 'write', 'cost']) {
    assert.match(css, new RegExp(`\\.stat-${kind}\\s*\\{[^}]*color:\\s*var\\(--ft-${kind}\\)`));
  }
  assert.match(css, /@keyframes shimmerFlow/);
  assert.match(css, /@media\s*\(max-width:\s*420px\)/);
  assert.match(css, /prefers-reduced-motion:\s*reduce/);
});
