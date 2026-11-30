'use strict';
// Visual editor for the gateway's Clash profile. It sends the same draft edits
// as the previous editor; every change stays a draft in the YAML editor until
// 应用 sends it through the server's importer.

const AI_POOL = '🤖 AI', FORMER_AI = '🤖 PROXY', RELAY = '🔗 PROXY-RELAY', AUTO = '⚡ AUTO';
const hiddenGroups = new Set(['GLOBAL', 'AUTO', '订阅下载', 'PROXY-RELAY']);
const automaticTypes = ['url-test', 'fallback', 'load-balance'];
const builtinExits = ['DIRECT', 'REJECT', 'REJECT-DROP'];
const domainTypes = {'DOMAIN-SUFFIX':'域名及子域名', DOMAIN:'完整域名', 'DOMAIN-KEYWORD':'包含关键词', 'DOMAIN-WILDCARD':'通配域名'};
const ruleLabels = {...domainTypes, 'IP-CIDR':'IPv4 网段', 'IP-CIDR6':'IPv6 网段', GEOIP:'IP 地区', GEOSITE:'域名分类',
  'RULE-SET':'规则集', MATCH:'兜底规则'};
const ruleSetTypes = {domain:'域名', ipcidr:'IP 网段', classical:'混合规则'};
const groupTints = ['blue', 'purple', 'pink', 'red', 'orange', 'yellow', 'green', 'teal'];
// Common services and their geosite rule sets. A broader category in `before`
// already contains the service, so its rule has to come after this one.
const presetLink = set => 'https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/meta/geo/geosite/' + set + '.list';
const groupPresets = [
  {emoji:'📌', name:'Pinterest', set:'pinterest'},
  {emoji:'📺', name:'YouTube', set:'youtube', before:['google']},
  {emoji:'🎵', name:'TikTok', set:'tiktok'},
  {emoji:'📷', name:'Instagram', set:'instagram', before:['meta']},
  {emoji:'🐦', name:'Twitter', set:'twitter'},
  {emoji:'👥', name:'Facebook', set:'facebook', before:['meta']},
  {emoji:'🔎', name:'Google', set:'google'},
  {emoji:'✈️', name:'Telegram', set:'telegram'},
  {emoji:'💬', name:'WhatsApp', set:'whatsapp', before:['meta']},
  {emoji:'👽', name:'Reddit', set:'reddit'},
  {emoji:'🎮', name:'Discord', set:'discord'},
  {emoji:'💼', name:'LinkedIn', set:'linkedin'},
  {emoji:'🎬', name:'Netflix', set:'netflix'},
  {emoji:'🏰', name:'Disney', set:'disney'},
  {emoji:'🎧', name:'Spotify', set:'spotify'},
  {emoji:'🟣', name:'Twitch', set:'twitch', before:['amazon']},
  {emoji:'🐙', name:'GitHub', set:'github', before:['microsoft']},
  {emoji:'🪟', name:'Microsoft', set:'microsoft'},
  {emoji:'🍎', name:'Apple', set:'apple'},
  {emoji:'📦', name:'Amazon', set:'amazon'},
  {emoji:'💳', name:'PayPal', set:'paypal'},
];
const linkPresets = [{emoji:'🤖', name:'AI 服务合集', set:'category-ai-!cn', before:['google', 'microsoft']}, {emoji:'🤖', name:'OpenAI', set:'openai'},
  {emoji:'🤖', name:'Claude', set:'anthropic'}, {emoji:'🤖', name:'Gemini', set:'google-gemini', before:['google']}, ...groupPresets];
const emojiHints = [[/openai|chatgpt|claude|gemini|copilot|\bai\b|人工智能/i, '🤖'], [/漏网|其他|其它|默认|final|match/i, '🐟'], [/自动|auto/i, '⚡'],
  [/影视|视频|流媒体|电影|video|stream|media/i, '🎬'], [/音乐|music/i, '🎧'], [/游戏|game|steam|xbox|playstation|nintendo/i, '🎮'],
  [/社交|social/i, '👥'], [/新闻|news/i, '📰'], [/购物|商城|shop|store|ebay|shopify/i, '🛒'], [/支付|银行|bank|pay/i, '💳'],
  [/广告|adblock|\bads?\b/i, '🛑'], [/下载|download|torrent/i, '📥'], [/学习|学术|教育|scholar|edu/i, '🎓'], [/邮件|邮箱|mail/i, '📮'],
  [/开发|代码|docker|\bdev/i, '🧑‍💻'], [/谷歌/, '🔎'], [/推特|^x$/i, '🐦'], [/脸书|\bmeta\b/i, '👥'], [/抖音/, '🎵'], [/油管/, '📺'], [/电报/, '✈️'],
  [/微软|windows|bing/i, '🪟'], [/苹果|icloud/i, '🍎'], [/国内|中国|大陆|china/i, '🇨🇳'], [/国外|海外|global|代理/i, '🌍']];
const leadingEmoji = /^(\p{Regional_Indicator}{2}|[0-9#*]\uFE0F?\u20E3|\p{Extended_Pictographic}(?:\uFE0F|\p{Emoji_Modifier})?(?:\u200D\p{Extended_Pictographic}(?:\uFE0F|\p{Emoji_Modifier})?)*)\s*(\S.*)$/u;

// The running core's selections, nodes and rule sets, and the groups whose exit was chosen in this draft.
const noLive = {available:false, groups:{}, delays:{}, nodes:[], ruleSets:{}};
let live = noLive, liveLoaded = 0, picked = new Set();
let proxyModel = null, proxyTab = 'bindings', proxyGroup = '', pendingUpload = false;
let proxyGeneration = 0, proxyWindow = null, resultPage = 0, domainRequest = 0, searchTimer = null;
let ruleFilter = '', listSearch = '', listSize = 20;
try { listSize = [10, 20, 50, 100].includes(Number(localStorage.getItem('gateway-page-size'))) ? Number(localStorage.getItem('gateway-page-size')) : 20; } catch {}

const policyLabel = name => ({DIRECT:'直连', REJECT:'拦截', 'REJECT-DROP':'静默丢弃', [RELAY]:'🔗 机场节点'})[name] || name;
const visibleGroup = name => !hiddenGroups.has(name.replace(/^[^\p{L}\p{N}]+/u, '').trim().toUpperCase());
const tintFor = name => groupTints[[...name].reduce((sum, c) => sum + c.codePointAt(0), 0) % groupTints.length];

function splitName(name) {
  const match = name.match(leadingEmoji);
  return match ? {emoji:match[1], bare:match[2]} : {emoji:'', bare:name};
}
function suggestEmoji(name) {
  return groupPresets.find(preset => preset.name.toLowerCase() === name.trim().toLowerCase())?.emoji
    || emojiHints.find(([pattern]) => pattern.test(name))?.[1] || '🌐';
}

function setStateDisabled(control, disabled) {
  control.dataset.stateDisabled = String(disabled);
  if (!busy) control.disabled = disabled;
}

// ---------- Window lifecycle ----------

async function openProxyWindow(force = false, ranges = false) {
  const dialog = $('#proxy-window'), workspace = $('#proxy-workspace');
  if (dialog.open && !force) {
    focusGatewayWindow(proxyWindow);
    if (ranges) navigateProxy('bindings');
    return;
  }
  if (!dialog.open) {
    proxyTab = 'bindings';
    proxyGroup = '';
    resultPage = 0;
    $('.proxy-layout').dataset.view = 'page';
    proxyWindow = createGatewayWindow(dialog, '代理配置', '/icons/apps/proxy.webp', closeProxyWindow,
      {toolbar:$('#proxy-toolbar'), app:'proxy', onCompact:syncProxyBack});
  }
  const request = ++proxyGeneration;
  workspace.inert = true;
  const done = beginLoading(workspace);
  try {
    picked.clear();
    const [config] = await Promise.all([api('/proxy/config'), loadLive()]);
    if (request !== proxyGeneration) return;
    pendingUpload = false;
    revision = config.revision;
    savedConfig = config.content;
    editor.setValue(config.content);
    await openProxyVisual();
    if (request !== proxyGeneration) return;
    workspace.inert = false;
  } catch (error) {
    if (request === proxyGeneration) { destroyProxyWindow(); toast(error.message, true); }
  } finally { done(); }
}

async function closeProxyWindow() {
  if (busy || !await discardChanges()) return;
  destroyProxyWindow();
}

function destroyProxyWindow() {
  ++proxyGeneration;
  ++domainRequest;
  savedConfig = null;
  proxyModel = null;
  picked.clear();
  live = noLive;
  $('#proxy-entry').close();
  if (proxyWindow) {
    const win = proxyWindow;
    proxyWindow = null;
    releaseGatewayWindow(win);
  }
  $('#proxy-window').close();
}

function compactProxy() { return Boolean(proxyWindow?.window.classList.contains('is-compact')); }
function syncProxyBack() {
  const layout = $('.proxy-layout');
  if (!compactProxy()) layout.dataset.view = 'page';
  $('#proxy-back').hidden = !(proxyTab === 'group' || (compactProxy() && layout.dataset.view === 'page'));
}

function navigateProxy(tab, group = '') {
  const layout = $('.proxy-layout'), fromYaml = proxyTab === 'yaml' && tab !== 'yaml';
  if (tab !== proxyTab || group !== proxyGroup) {
    proxyTab = tab;
    proxyGroup = group;
    resultPage = 0;
    ruleFilter = '';
    listSearch = '';
  }
  layout.dataset.view = 'page';
  $('.proxy-canvas').scrollTop = 0;
  if (fromYaml) guard(openProxyVisual);
  else renderProxy();
  (tab === 'yaml' ? $('#config-title') : $('#proxy-page-title'))?.focus({preventScroll:true});
  refreshLive();
}

function backProxy() {
  if (busy) return;
  if (proxyTab === 'group') { navigateProxy('groups'); return; }
  const layout = $('.proxy-layout');
  if (compactProxy() && layout.dataset.view === 'page') {
    layout.dataset.view = 'menu';
    syncProxyBack();
    layout.querySelector('[data-proxy-tab].active')?.focus({preventScroll:true});
    return;
  }
  closeProxyWindow();
}

// ---------- Draft state ----------

async function openProxyVisual() {
  const request = proxyGeneration, content = editor.getValue();
  try {
    const result = await post('/proxy/draft', {content, upload: pendingUpload});
    if (request !== proxyGeneration || content !== editor.getValue()) return;
    if (result.content !== undefined) { editor.setValue(result.content); pendingUpload = false; }
    proxyModel = result.model;
    updateConfigState();
    renderProxy();
  } catch (error) {
    if (request !== proxyGeneration || content !== editor.getValue()) return;
    proxyTab = 'yaml';
    renderProxy();
    toast(error.message, true);
  }
}

async function updateProxyDraft(edits) {
  const request = proxyGeneration, content = editor.getValue(), list = [].concat(edits), notices = [];
  let result = {content};
  if (!list.length) return {notice:''};
  for (const edit of list) {
    result = await post('/proxy/draft', {content:result.content, edit});
    if (result.notice) notices.push(result.notice);
  }
  if (request !== proxyGeneration || content !== editor.getValue()) return null;
  for (const edit of list) {
    if (edit.kind === 'group-exit') picked.add(edit.group);
    if (edit.kind === 'group' && edit.original && (edit.remove || edit.name !== edit.original) && picked.delete(edit.original) && !edit.remove) picked.add(edit.name);
  }
  editor.setValue(result.content);
  proxyModel = result.model;
  updateConfigState();
  renderProxy();
  return {notice:notices.join('；')};
}

// Chosen exits take effect together with the rest of the draft. One that is
// already running needs nothing from Clash.
function exitsPending() {
  return Boolean(proxyModel) && proxyModel.groups.some(group => picked.has(group.name) && group.exit && group.exit !== runningExit(group.name));
}

async function loadLive() {
  const request = proxyGeneration;
  try {
    const value = await api('/proxy/live');
    if (request !== proxyGeneration) return false;
    const changed = JSON.stringify(value) !== JSON.stringify(live);
    live = value;
    liveLoaded = Date.now();
    return changed;
  } catch { return false; }
}

// Selections can also be made in the Clash panel: show what is running now.
async function refreshLive() {
  if (!proxyModel || Date.now() - liveLoaded < 3000 || !['groups', 'group', 'exits'].includes(proxyTab)) return;
  const sets = JSON.stringify(live.ruleSets), changed = await loadLive();
  if (!changed || !proxyModel || busy || $('#proxy-entry').open) return;
  updateConfigState();
  if (proxyTab === 'group') {
    drawGroupDetails();
    if (sets !== JSON.stringify(live.ruleSets)) drawDomains();
  } else if (proxyTab !== 'yaml') renderProxy();
}

function updateConfigState() {
  if (!$('#proxy-window').open || savedConfig === null) return;
  const dirty = configDirty() || pendingUpload;
  $('#proxy-change-state').textContent = dirty ? '有未应用的更改' : '';
  $('#config-filename').textContent = dirty ? 'config.yaml · 有未应用的更改' : 'config.yaml · 正在使用';
  setStateDisabled($('#save-config'), !dirty);
  setStateDisabled($('#discard-config'), !dirty);
  $('#config-code').classList.toggle('is-dirty', dirty);
}

async function applyProxyConfig() {
  const request = proxyGeneration;
  const draft = await post('/proxy/draft', {content: editor.getValue(), upload: pendingUpload});
  if (request !== proxyGeneration) return;
  if (draft.content !== undefined) editor.setValue(draft.content);
  pendingUpload = false;
  const selections = Object.fromEntries(draft.model.groups.filter(group => picked.has(group.name) && group.exit).map(group => [group.name, group.exit]));
  const result = await post('/proxy/config', {filename:'config.yaml', content:editor.getValue(), revision, edit_network:true, selections});
  const [saved] = await Promise.all([api('/proxy/config'), loadLive()]);
  if (request !== proxyGeneration) return;
  picked.clear();
  revision = saved.revision;
  savedConfig = saved.content;
  editor.setValue(saved.content);
  await openProxyVisual();
  toast(result.message || '配置已应用。');
  await loadStatus();
}

async function discardProxyChanges() {
  if (!await askConfirm('放弃所有尚未应用的更改，恢复为网关正在使用的配置？', '放弃更改', {accept:'放弃', danger:true})) return;
  pendingUpload = false;
  picked.clear();
  editor.setValue(savedConfig);
  await openProxyVisual();
  toast('已恢复为正在使用的配置。');
}

// ---------- Building blocks ----------

function selectInput(options, value = '') {
  const select = element('select');
  const add = (parent, [key, label]) => parent.append(new Option(label, key));
  for (const item of options) {
    if (item.options) {
      const group = element('optgroup');
      group.label = item.label;
      item.options.forEach(option => add(group, option));
      select.append(group);
    } else add(select, item);
  }
  if (value && ![...select.options].some(option => option.value === value)) add(select, [value, policyLabel(value)]);
  select.value = value;
  return select;
}

function labeledButton(symbol, text, handler, className = '') {
  const control = button('', handler, className);
  control.append(glyph(symbol), element('span', text));
  return control;
}

function routeKind(name) {
  return name === 'DIRECT' ? 'direct' : name.startsWith('REJECT') ? 'reject' : relayExits().includes(name) ? 'exit' : 'policy';
}

function routeChip(name) {
  const chip = element('span', undefined, 'route-chip');
  chip.dataset.kind = routeKind(name || '');
  chip.append(glyph('arrow-right'), element('span', policyLabel(name) || '未设置'));
  chip.title = '出口：' + (policyLabel(name) || '未设置');
  return chip;
}

// Opens the exit picker; drawn like the pop-up buttons of other pages.
function exitButton(group) {
  const name = groupExit(group), label = policyLabel(name) || (group.type === 'select' ? '选择出口' : '自动选择');
  const control = button('', () => chooseExit(group), 'exit-button');
  control.dataset.kind = routeKind(name);
  control.append(element('span', label));
  control.title = routeHint(name);
  control.setAttribute('aria-label', '选择「' + group.name + '」的出口，当前：' + label);
  setStateDisabled(control, group.type !== 'select');
  return control;
}

function emojiMark(emoji) {
  const mark = element('span', emoji, 'row-emoji');
  mark.setAttribute('aria-hidden', 'true');
  return mark;
}

function statusPill(label, tone) {
  const pill = element('span', label, 'status-pill');
  pill.dataset.tone = tone;
  return pill;
}

function listRow({symbol = '', tint = 'gray', title, subtitle = '', mono = false, lead = null, trailing = [], actions = [], open = null, label = ''}) {
  const row = element('div', undefined, 'list-row');
  if (lead) row.append(lead);
  else if (symbol) {
    const mark = element('span', undefined, 'row-symbol');
    mark.dataset.tint = tint;
    mark.append(glyph(symbol));
    row.append(mark);
  }
  const copy = element('div', undefined, 'row-copy');
  copy.append(element('strong', title, mono ? 'mono' : undefined));
  if (subtitle) copy.append(element('span', subtitle));
  row.append(copy, ...trailing.filter(Boolean));
  if (actions.length) {
    const tools = element('div', undefined, 'row-actions');
    tools.append(...actions);
    row.append(tools);
  }
  if (open) {
    const link = button('', open, 'row-open');
    link.setAttribute('aria-label', label || '打开 ' + title);
    link.append(glyph('chevron-right'));
    row.append(link);
    row.classList.add('is-link');
    row.addEventListener('click', event => {
      if (!event.target.closest('button, a, input, select, label, textarea')) link.click();
    });
  }
  return row;
}

function emptyState(title, detail) {
  const empty = element('div', undefined, 'empty-state');
  empty.append(element('strong', title), element('span', detail));
  return empty;
}

function listCard(rows, empty) {
  const card = element('div', undefined, 'card list-card');
  card.append(...(rows.length ? rows : [empty]));
  return card;
}

function callout(text, tone = '', action = null) {
  const box = element('div', undefined, 'callout' + (tone ? ' ' + tone : ''));
  box.append(element('span', text));
  if (action) box.append(button(action[0], action[1], 'text-button'));
  return box;
}

function pane(title, intro, actions = []) {
  const page = $('#proxy-page');
  page.replaceChildren();
  const header = element('header', undefined, 'pane-header'), copy = element('div'), heading = element('h2', title);
  heading.id = 'proxy-page-title';
  heading.tabIndex = -1;
  copy.append(heading);
  if (intro) copy.append(element('p', intro));
  header.append(copy);
  if (actions.length) {
    const box = element('div', undefined, 'pane-actions');
    box.append(...actions);
    header.append(box);
  }
  page.append(header);
  return page;
}

function groupTitle(text) { return element('h3', text, 'group-title'); }

function pager(total, redraw) {
  const pages = Math.max(1, Math.ceil(total / listSize));
  resultPage = Math.min(resultPage, pages - 1);
  if (total <= 10) return null;
  const bar = element('div', undefined, 'pager');
  const size = selectInput([10, 20, 50, 100].map(n => [String(n), n + ' 条/页']), String(listSize));
  size.setAttribute('aria-label', '每页显示数量');
  size.onchange = () => {
    listSize = Number(size.value);
    try { localStorage.setItem('gateway-page-size', size.value); } catch {}
    resultPage = 0;
    redraw();
  };
  const turn = step => () => { resultPage += step; redraw(); $('.proxy-canvas').scrollTop = 0; };
  const prev = iconButton('chevron-left', '上一页', turn(-1)), next = iconButton('chevron-right', '下一页', turn(1));
  setStateDisabled(prev, resultPage === 0);
  setStateDisabled(next, resultPage >= pages - 1);
  bar.append(size, element('span', undefined, 'toolbar-spacer'), prev, element('span', (resultPage + 1) + ' / ' + pages, 'pager-label'), next);
  return bar;
}

function pagedList(container, rows, empty, redraw) {
  const start = resultPage * listSize;
  const bar = pager(rows.length, redraw);
  container.append(listCard(rows.slice(resultPage * listSize, resultPage * listSize + listSize), empty));
  if (bar) container.append(bar);
  return start;
}

function searchField(placeholder, onSearch) {
  const label = element('label', undefined, 'search-field');
  const input = element('input');
  input.type = 'search';
  input.placeholder = placeholder;
  input.autocomplete = 'off';
  input.spellcheck = false;
  input.value = listSearch;
  input.setAttribute('aria-label', placeholder);
  input.oninput = () => {
    listSearch = input.value;
    resultPage = 0;
    clearTimeout(searchTimer);
    ++domainRequest;
    searchTimer = setTimeout(onSearch, 160);
  };
  label.append(glyph('search'), input);
  return label;
}

// ---------- Routing choices ----------

function findGroup(name) { return proxyModel.groups.find(group => group.name === name); }
function relayExits() { return [...new Set([...proxyModel.deviceExits, ...proxyModel.exits.map(node => node.name)])]; }
function frontProxy(name) { return (proxyModel.options.proxies || []).find(node => node.name === name)?.['dialer-proxy'] || ''; }
function isAutomatic(group) { return automaticTypes.includes(group.type) || splitName(group.name).bare.toUpperCase() === 'AUTO'; }
function automaticGroups() { return proxyModel.groups.filter(isAutomatic).map(group => group.name); }
function siteGroups() {
  // Automatic groups are exits to choose from; list one here only when rules use it directly.
  const groups = proxyModel.groups.filter(group => group.name !== AI_POOL && visibleGroup(group.name)
    && (!automaticTypes.includes(group.type) || group.domains + group.ruleSets + group.otherRules));
  const ai = findGroup(AI_POOL);
  return ai ? [ai, ...groups] : groups;
}

// Until a draft with the new name is applied, the core runs the AI group under its former one.
function liveGroup(name) { return (name === AI_POOL && live.groups[FORMER_AI]) || live.groups[name]; }
function isNode(name) { return live.nodes.some(node => node.name === name); }
function runningExit(name) {
  const now = liveGroup(name)?.now || '';
  if (now === FORMER_AI) return AI_POOL;
  // A policy this draft has renamed or removed is no longer a choice.
  const gone = (now in live.delays || now in live.groups) && !isNode(now) && !proxyModel.targets.includes(now) && !builtinExits.includes(now);
  return gone ? '' : now;
}
function groupExit(group) {
  if (group.type === 'select' && (picked.has(group.name) || group.changed)) return group.exit;
  return runningExit(group.name) || group.exit;
}
// Follows groups to the node that carries the traffic.
function finalExit(name) {
  for (let depth = 0; depth < 8; depth++) {
    const group = findGroup(name), next = group && groupExit(group);
    if (!next) break;
    name = next;
  }
  return name;
}
function usesRelay(name) {
  return name === RELAY || frontProxy(name) === RELAY || proxyModel.exits.some(node => node.name === name && node.type === 'http');
}
// Groups reach a relay exit through a subscription node, never directly.
function skipsAirport(name) { return relayExits().includes(name) && !frontProxy(name) && !usesRelay(name); }
function delayOf(name) { return live.nodes.find(node => node.name === name)?.delay ?? live.delays[name] ?? null; }
function delayText(name) {
  const delay = delayOf(name);
  return delay === null ? '' : delay ? delay + ' ms' : '超时';
}

function subscriptionNodes(group) {
  const running = liveGroup(group.name);
  if (!running) return live.nodes.filter(node => group.use.includes(node.provider)).map(node => node.name);
  return group.use.length ? running.all.filter(isNode) : [];
}

// Every exit Clash offers a group: automatic choices, relay exits, subscription nodes and the rest.
function exitSections(group) {
  const exits = relayExits(), has = name => Boolean(findGroup(name));
  if (group.name === AI_POOL) return [
    {label:'中转出口（机场 + 中转）', options:group.members.filter(name => name !== RELAY)},
    {label:'机场节点', options:group.members.filter(name => name === RELAY)}];
  const relay = group.name === RELAY, holdsExit = name => findGroup(name).members.some(member => exits.includes(member));
  const automatic = automaticGroups().filter(name => name !== group.name && !(relay && holdsExit(name)));
  // The group that tests subscription nodes is created when it is first chosen.
  if (!automatic.length && !has(AUTO) && proxyModel.relayReady) automatic.push(AUTO);
  const own = (proxyModel.options.proxies || []).map(node => node.name).filter(name => !exits.includes(name));
  const sections = [
    {label:'自动选择', options:automatic},
    {label:'中转出口（机场 + 中转）', options:relay ? [] : exits},
    {label:'机场节点', options:[...subscriptionNodes(group), ...own]},
    {label:'其他', options:relay ? [] : [...[RELAY, AI_POOL].filter(has), 'DIRECT']}];
  const current = groupExit(group);
  if (current && !sections.some(section => section.options.includes(current))) sections.push({label:'当前', options:[current]});
  return sections.filter(section => section.options.length);
}
function exitOptions(group) {
  return exitSections(group).map(section => ({label:section.label, options:section.options.filter(name => !skipsAirport(name))
    .map(name => [name, policyLabel(name) + (delayText(name) && ' · ' + delayText(name))])})).filter(section => section.options.length);
}

function routeOptions() {
  const has = name => proxyModel.targets.includes(name);
  return [
    {label:'常用', options:['DIRECT', ...[RELAY, AI_POOL].filter(has)]},
    {label:'中转出口', options:relayExits()},
    {label:'分组', options:proxyModel.groups.map(g => g.name).filter(name => ![AI_POOL, RELAY].includes(name))},
    {label:'其他', options:['REJECT']},
  ].filter(group => group.options.length).map(group => ({...group, options:group.options.map(name => [name, policyLabel(name)])}));
}

function routeHint(name) {
  if (!name) return '尚未选择出口';
  if (name === 'DIRECT') return '不经过代理，直接访问';
  if (name.startsWith('REJECT')) return '阻止访问';
  const last = finalExit(name), now = last !== name ? ' · 现在 ' + policyLabel(last) : '';
  if (relayExits().includes(name)) {
    const front = frontProxy(name) || (usesRelay(name) ? RELAY : '');
    return front ? '机场节点 ' + policyLabel(finalExit(front)) + ' → ' + name : '由网关直接连接，没有经过机场节点';
  }
  if (name === RELAY) return '与中转出口使用同一个机场节点' + now;
  if (name === AI_POOL) return '跟随 🤖 AI 分组的出口' + now;
  const group = findGroup(name);
  if (group ? isAutomatic(group) : name === AUTO) return '自动测速，使用最快的机场节点' + now;
  return group ? '跟随分组「' + name + '」的出口' + now : '直接使用这个机场节点';
}

// ---------- Pages ----------

function renderProxy() {
  if (!proxyModel) return;
  ++domainRequest;
  const yaml = proxyTab === 'yaml', active = proxyTab === 'group' ? 'groups' : proxyTab;
  $('#proxy-page').hidden = yaml;
  $('#proxy-config-page').hidden = !yaml;
  $('#config-editor').hidden = !yaml;
  for (const tab of $$('[data-proxy-tab]')) {
    const on = tab.dataset.proxyTab === active;
    tab.classList.toggle('active', on);
    if (on) tab.setAttribute('aria-current', 'page');
    else tab.removeAttribute('aria-current');
  }
  syncProxyBack();
  ({bindings:drawBindings, groups:drawGroups, group:drawGroup, exits:drawExits, providers:drawProviders, rules:drawRules})[proxyTab]?.();
}

function noteRename(page) {
  if (live.groups[FORMER_AI] && findGroup(AI_POOL)) page.append(callout('「' + FORMER_AI + '」已改名为「' + AI_POOL + '」，出口保持不变；点击「应用」后生效。'));
}

function drawBindings() {
  const page = pane('设备出口', '为单个 IP 或 IP 段指定中转出口，优先级最高：这些设备访问互联网的全部流量都从所选出口发出，不再按分组分流；访问局域网不受影响。',
    [labeledButton('plus', '添加设备', () => editBinding(), 'primary')]);
  if (!proxyModel.deviceExits.length) page.append(callout('还没有中转出口。先添加一个 HTTP 或 SOCKS5 出口，再为设备选择它。', 'warn', ['添加中转出口', () => navigateProxy('exits')]));
  else if (!proxyModel.relayReady) page.append(callout('还没有订阅地址，中转出口暂时无法连通。', 'warn', ['添加订阅地址', () => navigateProxy('providers')]));
  noteRename(page);
  if (proxyModel.bindingsAhead) page.append(callout('有 ' + proxyModel.bindingsAhead + ' 条规则排在设备出口前面，会先于设备出口生效。', 'warn',
    ['设备出口优先', () => guard(() => updateProxyDraft({kind:'bindings-first'}))]));
  const rows = proxyModel.bindings.map(b => listRow({symbol:'devices', tint:'blue', title:b.ip, mono:true, subtitle:b.note || '未备注',
    trailing:[routeChip(b.target)],
    actions:[iconButton('edit', '编辑 ' + b.ip, () => editBinding(b)),
      iconButton('trash', '删除 ' + b.ip, () => guard(() => updateProxyDraft({kind:'binding', id:b.id, remove:true})), 'danger')]}));
  pagedList(page, rows, emptyState('还没有指定出口的设备', '添加 IP 或 IP 段后，这些设备会从所选出口访问互联网。'), renderProxy);
  const other = element('p', undefined, 'pane-note');
  other.append('其他设备按「分组规则」访问网站，未匹配任何分组的流量使用「其他网站」的设置。 ', button('查看分组', () => navigateProxy('groups'), 'text-button'));
  page.append(other);
}

function drawGroups() {
  const page = pane('分组规则', '把网站按用途分组，为每个分组选择出口：自动选择、机场节点，或先经过机场节点的中转出口。未在「设备出口」中列出的设备按分组访问网站。',
    [labeledButton('plus', '添加分组', () => editGroup(), 'primary')]);
  if (!proxyModel.relayReady) page.append(callout('还没有订阅地址，机场节点和中转出口暂时无法使用。', 'warn', ['添加订阅地址', () => navigateProxy('providers')]));
  noteRename(page);
  const groups = siteGroups(), plain = groups.filter(g => !splitName(g.name).emoji);
  if (plain.length) page.append(callout(plain.length + ' 个分组的名称还没有 emoji：' + plain.map(g => g.name).join('、'), '',
    ['补上 emoji', () => guard(() => updateProxyDraft(plain.map(g => ({kind:'group', original:g.name, name:suggestEmoji(g.name) + ' ' + g.name}))))]));
  const rows = groups.map(g => {
    const {emoji, bare} = splitName(g.name), enabled = !proxyModel.disabledGroups.includes(g.name);
    const counts = [g.domains && g.domains + ' 个域名', g.ruleSets && g.ruleSets + ' 个规则集', g.otherRules && g.otherRules + ' 条其他规则']
      .filter(Boolean).join(' · ') || '还没有域名';
    return listRow({lead:emoji ? emojiMark(emoji) : null, symbol:'globe', tint:tintFor(g.name), title:bare,
      subtitle:(enabled ? '' : '已关闭 · ') + counts, trailing:[exitButton(g), g.name === AI_POOL ? null : groupSwitch(g, enabled)],
      open:() => navigateProxy('group', g.name), label:'查看分组 ' + g.name});
  });
  page.append(listCard(rows, emptyState('还没有分组', '添加分组后，为它填写域名并选择出口。')));
  page.append(groupTitle('其他网站'), listCard([fallbackRow()]));
  const names = new Set(proxyModel.groups.map(g => splitName(g.name).bare.toLowerCase()));
  const used = new Set(proxyModel.groups.flatMap(g => g.sets.map(set => set.url)));
  const missing = groupPresets.filter(preset => !names.has(preset.name.toLowerCase()) && !used.has(presetLink(preset.set)));
  if (!missing.length) return;
  const presets = element('div', undefined, 'card preset-list');
  presets.append(...missing.map(preset => {
    const add = button('', () => addPreset(preset));
    add.append(element('span', preset.emoji), element('span', preset.name));
    add.setAttribute('aria-label', '添加分组 ' + preset.name);
    return add;
  }));
  page.append(groupTitle('常用分组'), presets, element('p', '点一下即可添加分组和它的规则集链接；域名由 Clash 下载并每天自动更新。', 'pane-note'));
}

function fallbackRow() {
  const rules = proxyModel.options.rules || [], index = rules.findIndex(rule => readRule(rule).type === 'MATCH');
  const current = index < 0 ? '' : readRule(rules[index]).target;
  const select = selectInput(routeOptions(), current);
  select.setAttribute('aria-label', '其他网站的出口');
  if (!current) select.prepend(new Option('未设置', '', true, true));
  select.onchange = () => guard(async () => {
    try {
      await updateProxyDraft({kind:'rule', path:['rules'], index:index < 0 ? null : index, type:'MATCH', operand:'', target:select.value,
        flags:[], position:index < 0 ? rules.length + 1 : index + 1});
    } finally { renderProxy(); }
  });
  return listRow({symbol:'globe', tint:'gray', title:'未匹配任何分组的流量', subtitle:routeHint(current), trailing:[select]});
}

function groupSwitch(group, enabled) {
  const label = element('label', undefined, 'switch'), input = element('input'), track = element('span', undefined, 'switch-track');
  input.type = 'checkbox';
  input.setAttribute('role', 'switch');
  input.checked = enabled;
  input.setAttribute('aria-label', '启用分组 ' + group.name);
  track.setAttribute('aria-hidden', 'true');
  input.onchange = () => {
    const next = input.checked;
    input.checked = enabled;
    guard(() => updateProxyDraft({kind:'toggle-group', name:group.name, enabled:next}));
  };
  label.append(input, track);
  return label;
}

function drawGroup() {
  const group = findGroup(proxyGroup);
  if (!group) { proxyTab = 'groups'; drawGroups(); return; }
  const ai = group.name === AI_POOL;
  const page = pane(group.name, ai ? 'OpenAI、Claude 等 AI 服务的域名使用这里选择的出口。' : '访问下列域名时，使用这个分组的出口。',
    ai ? [] : [labeledButton('edit', '重命名', () => renameGroup(group)), labeledButton('trash', '删除分组', () => deleteGroup(group), 'danger')]);
  const exit = element('div'), sets = element('div'), tools = element('div', undefined, 'list-toolbar'), results = element('div');
  exit.id = 'group-exit';
  sets.id = 'group-sets';
  results.id = 'group-domains';
  tools.append(searchField('搜索域名', drawDomains), labeledButton('plus', '添加域名', () => addDomains(group.name)),
    labeledButton('feed', '从链接添加', () => addRuleSets(group.name)));
  page.append(exit, groupTitle('来自链接的规则集'), sets, groupTitle('域名'), tools, results);
  drawGroupDetails();
  drawDomains();
}

// The parts of a group page that follow the running core.
function drawGroupDetails() {
  const group = findGroup(proxyGroup), exit = $('#group-exit'), sets = $('#group-sets');
  if (!group || !exit) return;
  const ai = group.name === AI_POOL, enabled = !proxyModel.disabledGroups.includes(group.name);
  const route = groupExit(group), relay = findGroup(RELAY);
  const rows = [listRow({symbol:'arrow-right', tint:'green', title:'出口', subtitle:group.type === 'select' ? routeHint(route)
    : '由 Clash 自动选择' + (route ? ' · 现在 ' + policyLabel(finalExit(route)) : ''), trailing:[exitButton(group)]})];
  if (relay && group !== relay && usesRelay(route)) rows.push(listRow({symbol:'relay', tint:'orange', title:'机场节点',
    subtitle:(route === RELAY ? '' : '先连接机场节点，再从中转出口访问互联网。') + '所有中转出口共用这个选择', trailing:[exitButton(relay)]}));
  if (!ai) rows.push(listRow({symbol:'layers', tint:'gray', title:'启用分组', subtitle:'关闭后，这些域名改用「其他网站」的设置', trailing:[groupSwitch(group, enabled)]}));
  exit.replaceChildren(listCard(rows));
  sets.replaceChildren(listCard(group.sets.map(set => ruleSetRow(group, set)),
    emptyState('还没有规则集', '从链接添加后，Clash 会下载其中的域名并定期更新。')));
}

function ruleSetRow(group, set) {
  const state = set.pending ? null : live.ruleSets[set.name], updated = new Date(state?.updated || 0);
  let place = set.url;
  try { const url = new URL(set.url); place = url.host + url.pathname; } catch {}
  const when = updated.getFullYear() > 2000 ? updated.toLocaleString('zh-CN', {month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit'}) + ' 更新' : '';
  const size = state?.updated ? state.count + ' 条' : state ? '正在下载' : set.url ? '应用后下载' : '';
  const detail = [ruleSetTypes[set.behavior], size, when].filter(Boolean).join(' · ');
  const refresh = iconButton('refresh', '更新 ' + set.name, () => refreshRuleSet(set)), link = set.type === 'http';
  setStateDisabled(refresh, !state);
  const row = listRow({symbol:'feed', tint:'orange', title:set.name, subtitle:detail,
    actions:[link ? refresh : null, link ? iconButton('edit', '编辑 ' + set.name, () => editRuleSet(set)) : null,
      iconButton('trash', '移除 ' + set.name, () => removeRuleSet(group, set), 'danger')].filter(Boolean)});
  if (place) row.querySelector('.row-copy').append(element('span', place, 'mono row-link'));
  return row;
}

async function drawDomains() {
  const request = ++domainRequest, model = proxyModel, group = proxyGroup, results = $('#group-domains');
  if (!results) return;
  results.setAttribute('aria-busy', 'true');
  try {
    const data = await post('/proxy/draft', {content:editor.getValue(), domainPage:{group, search:listSearch.trim().toLowerCase(), page:resultPage, limit:listSize}});
    if (request !== domainRequest || model !== proxyModel || proxyTab !== 'group' || group !== proxyGroup) return;
    const pages = Math.max(1, Math.ceil(data.total / listSize));
    if (resultPage > pages - 1) { resultPage = pages - 1; drawDomains(); return; }
    const rows = data.rows.map(item => listRow({title:item.domain, mono:true,
      subtitle:domainTypes[item.type] + (item.provider ? ' · 来自规则集 ' + item.provider : ''),
      actions:[iconButton('edit', '编辑 ' + item.domain, () => editMatch(item, group)),
        iconButton('trash', (item.provider ? '排除 ' : '移除 ') + item.domain, () => removeMatch(item, group), 'danger')]}));
    const waiting = data.missing.length ? '规则集 ' + data.missing.join('、') + ' 下载后，会在这里列出其中的域名。' : '';
    results.replaceChildren(listCard(rows, listSearch ? emptyState('没有匹配的域名', '换个关键词试试。') : waiting ? emptyState('域名还没有下载', waiting)
      : emptyState('还没有域名', '手动添加域名，或从链接添加规则集；访问这些网站会使用这个分组的出口。')));
    const bar = pager(data.total, drawDomains);
    if (bar) results.append(bar);
    if (waiting && (rows.length || listSearch)) results.append(callout(waiting));
  } catch (error) {
    if (request === domainRequest) results.replaceChildren(callout(error.message, 'error'));
  } finally {
    if (request === domainRequest) results.removeAttribute('aria-busy');
  }
}

function drawExits() {
  const page = pane('中转出口', '中转出口是固定 IP 的 HTTP 或 SOCKS5 代理（例如住宅 IP）。分组使用中转出口时必须先经过机场节点。',
    [labeledButton('plus', '添加中转出口', () => editExit(), 'primary')]);
  page.append(routeDiagram());
  if (!proxyModel.relayReady) page.append(callout('还没有订阅地址，经过机场节点的中转出口暂时无法连通。', 'warn', ['添加订阅地址', () => navigateProxy('providers')]));
  const relay = findGroup(RELAY);
  if (relay) page.append(listCard([listRow({symbol:'relay', tint:'orange', title:'机场节点',
    subtitle:'所有中转出口都先连接这个节点' + (groupExit(relay) && finalExit(RELAY) !== groupExit(relay) ? ' · 现在 ' + policyLabel(finalExit(RELAY)) : ''), trailing:[exitButton(relay)]})]));
  const nodes = new Map((proxyModel.options.proxies || []).map(node => [node.name, node]));
  const rows = proxyModel.deviceExits.map(name => nodes.get(name)).filter(Boolean).map(node => {
    const editable = ['http', 'socks5'].includes(node.type), dialer = node['dialer-proxy'] || '';
    const devices = proxyModel.bindings.filter(b => b.target === node.name).length;
    const detail = [node.type?.toUpperCase(), node.server && node.server + ':' + node.port, node['x-gateway-note']].filter(Boolean).join(' · ');
    return listRow({symbol:'server', tint:'green', title:node.name, subtitle:detail,
      trailing:[devices ? element('span', devices + ' 台设备', 'row-meta') : null, dialer ? statusPill(dialer === RELAY ? '经机场节点' : '经 ' + policyLabel(dialer), 'ok') : statusPill('未经机场', 'warn')],
      actions:[iconButton('edit', '编辑 ' + node.name, () => editable ? editExit(node) : editExitNote(node)),
        editable ? iconButton('trash', '删除 ' + node.name, () => deleteExit(node), 'danger') : null].filter(Boolean)});
  });
  page.append(listCard(rows, emptyState('还没有中转出口', '添加住宅 IP 等固定出口后，就可以把它指定给设备或分组。')));
  if (rows.some(row => row.querySelector('[data-tone=warn]'))) page.append(element('p', '「未经机场」的出口由网关直接连接，分组不能使用。编辑并保存 HTTP 出口后会改为先经过机场节点；SOCKS5 出口可在「前置代理」中选择机场节点。', 'pane-note'));
}

function routeDiagram() {
  const chain = element('div', undefined, 'route-diagram');
  chain.setAttribute('aria-label', '连接路径：设备，机场节点，中转出口，互联网');
  [['devices', '设备', 'blue'], ['relay', '机场节点', 'orange'], ['server', '中转出口', 'green'], ['globe', '互联网', 'gray']].forEach(([symbol, text, tint], index) => {
    if (index) chain.append(glyph('arrow-right'));
    const step = element('span', undefined, 'route-step'), mark = element('span', undefined, 'row-symbol');
    mark.dataset.tint = tint;
    mark.append(glyph(symbol));
    step.append(mark, element('span', text));
    chain.append(step);
  });
  return chain;
}

function drawProviders() {
  const page = pane('订阅地址', '机场节点来自这里的订阅：分组可以直接选择某个节点或自动选择，中转出口也经由这些节点连接。测速和查看连接可以使用 Clash 面板。',
    [labeledButton('window', 'Clash 面板', () => openFrameApp('panel')), labeledButton('plus', '添加订阅地址', () => editProvider(), 'primary')]);
  const rows = Object.entries(proxyModel.options['proxy-providers'] || {}).map(([name, provider]) => {
    let source = provider.type;
    try { source = new URL(provider.url).host; } catch {}
    return listRow({symbol:'relay', tint:'orange', title:name, subtitle:source,
      actions:[provider.type === 'http' ? iconButton('edit', '编辑 ' + name, () => editProvider({...provider, name})) : null,
        iconButton('trash', '删除 ' + name, () => guard(async () => {
          if (!await askConfirm('删除订阅地址「' + name + '」？分组和中转出口将无法使用这个订阅里的节点。', '删除订阅地址', {accept:'删除', danger:true})) return;
          await updateProxyDraft({kind:'provider', name, remove:true});
        }), 'danger')].filter(Boolean)});
  });
  page.append(listCard(rows, emptyState('还没有订阅地址', '添加机场订阅地址后，分组和中转出口就能使用订阅中的节点。')));
}

function readRule(text) {
  const parts = text.split(','), type = parts.shift().trim(), flags = [];
  while (parts.length > (type === 'MATCH' ? 1 : 2) && ['no-resolve', 'dst', 'src'].includes(parts.at(-1).trim())) flags.unshift(parts.pop().trim());
  return {type, target:parts.pop()?.trim(), domain:parts.join(',').trim(), flags};
}

function boundRules() {
  const bound = new Set();
  for (const b of proxyModel.bindings) for (let i = b.id; i < b.end; i++) bound.add(i);
  return bound;
}

// Device exits come first: the earliest place for any other rule is after them.
function firstPosition() {
  const bound = boundRules();
  let position = 0;
  while (bound.has(position)) position++;
  return position + 1;
}

function ruleEntries() {
  const bound = boundRules();
  return (proxyModel.options.rules || []).map((text, index) => ({...readRule(text), index, path:['rules']}))
    .filter(rule => !bound.has(rule.index) && Object.hasOwn(ruleLabels, rule.type));
}

function drawRules() {
  const page = pane('全部规则', '规则从上到下依次匹配，命中第一条即停止。设备出口的规则由「设备出口」管理，不在此列出。',
    [labeledButton('plus', '添加规则', () => editMatch(null), 'primary')]);
  const entries = ruleEntries();
  const targets = [...new Set(entries.map(rule => rule.target).filter(Boolean))];
  const filter = selectInput([['', '全部出口'], ...targets.map(name => [name, policyLabel(name)])], ruleFilter);
  filter.setAttribute('aria-label', '按出口筛选');
  filter.onchange = () => { ruleFilter = filter.value; resultPage = 0; renderProxy(); };
  const tools = element('div', undefined, 'list-toolbar');
  tools.append(searchField('搜索规则', renderProxy), filter);
  page.append(tools);
  const query = listSearch.trim().toLowerCase();
  const shown = entries.filter(rule => (!ruleFilter || rule.target === ruleFilter) && (!query || (rule.domain + ' ' + rule.type).toLowerCase().includes(query)));
  const rows = shown.map(rule => {
    const position = entries.indexOf(rule), prev = entries[position - 1], next = entries[position + 1];
    const up = iconButton('up', '上移第 ' + (rule.index + 1) + ' 条', () => moveRule(rule, prev)), down = iconButton('down', '下移第 ' + (rule.index + 1) + ' 条', () => moveRule(rule, next));
    setStateDisabled(up, !prev || rule.type === 'MATCH');
    setStateDisabled(down, !next || rule.type === 'MATCH' || next.type === 'MATCH');
    const order = element('span', String(rule.index + 1), 'rule-order');
    return listRow({lead:order, title:rule.type === 'MATCH' ? '其余所有流量' : rule.domain, mono:rule.type !== 'MATCH',
      subtitle:ruleLabels[rule.type] + (rule.flags.length ? ' · ' + rule.flags.join(' ') : ''), trailing:[routeChip(rule.target)],
      actions:[up, down, iconButton('edit', '编辑第 ' + (rule.index + 1) + ' 条规则', () => editMatch(rule)),
        iconButton('trash', '删除第 ' + (rule.index + 1) + ' 条规则', () => removeMatch(rule), 'danger')]});
  });
  pagedList(page, rows, emptyState(query || ruleFilter ? '没有匹配的规则' : '还没有规则', query || ruleFilter ? '换个条件试试。' : '添加规则以决定流量的出口。'), renderProxy);
}

function moveRule(rule, neighbor) {
  if (!neighbor) return;
  // The same request as changing 匹配顺序 in the rule dialog.
  return guard(() => updateProxyDraft({kind:'rule', path:rule.path, index:rule.index, type:rule.type, operand:rule.domain,
    target:rule.target, flags:rule.flags, position:neighbor.index + 1, originalType:rule.type, originalDomain:rule.domain}));
}

// ---------- Dialogs ----------

function proxyDialog({title, intro = '', submit = '完成', build, done = null}) {
  const dialog = $('#proxy-entry'), form = $('#proxy-entry-form'), fields = $('#proxy-entry-fields');
  $('#proxy-entry-title').textContent = title;
  $('#proxy-entry-submit').textContent = submit;
  $('#proxy-entry-intro').textContent = intro;
  $('#proxy-entry-intro').hidden = !intro;
  fields.replaceChildren();
  function field(name, caption, value, {type = 'text', options = null, placeholder = '', hint = '', required = false, wide = false, rows = 5} = {}) {
    const wrap = element('label', undefined, type === 'checkbox' ? 'check' : 'field');
    let input;
    if (options) input = selectInput(options, value ?? '');
    else if (type === 'textarea') { input = element('textarea'); input.rows = rows; }
    else { input = element('input'); input.type = type; }
    input.name = name;
    input.id = 'proxy-entry-' + name;
    input.required = required;
    input.setAttribute('aria-label', caption);
    if (!options) { input.spellcheck = false; input.autocapitalize = 'none'; input.autocomplete = 'off'; }
    if (placeholder) input.placeholder = placeholder;
    if (type === 'checkbox') { input.checked = Boolean(value); wrap.append(input, element('span', caption)); }
    else {
      if (!options) input.value = value ?? '';
      wrap.append(element('span', caption), input);
      if (hint) wrap.append(element('small', hint, 'field-hint'));
    }
    if (wide || type === 'textarea') wrap.classList.add('wide');
    fields.append(wrap);
    return input;
  }
  const note = (text, tone = '') => { const item = element('p', text, 'field-note wide' + (tone ? ' ' + tone : '')); fields.append(item); return item; };
  const getEdit = build(field, note, fields);
  form.onsubmit = event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    guard(async () => {
      const edit = getEdit(data), result = edit && await updateProxyDraft(edit);
      if (edit && !result) return;
      dialog.close();
      if (edit) done?.([].concat(edit)[0], result.notice);
    }, '#proxy-entry-fields');
  };
  dialog.showModal();
  (fields.querySelector('[data-first-focus]') || fields.querySelector('input:not([readonly]), select, textarea'))?.focus();
}

// A searchable list of exits as radio buttons, grouped like the Clash panel.
function exitList(sections, current, changed) {
  const box = element('div', undefined, 'choice-box wide'), list = element('div', undefined, 'choice-list');
  const search = element('input'), searchLabel = element('label', undefined, 'search-field'), empty = element('p', '没有匹配的出口', 'choice-empty');
  list.setAttribute('role', 'radiogroup');
  list.setAttribute('aria-label', '出口');
  empty.hidden = true;
  const parts = sections.map(section => {
    const part = element('div', undefined, 'choice-section'), title = element('p', section.label, 'choice-title');
    part.append(title, ...section.options.map(name => {
      const row = element('label', undefined, 'choice-row'), input = element('input'), copy = element('span', undefined, 'choice-copy');
      const blocked = skipsAirport(name);
      input.type = 'radio';
      input.name = 'target';
      input.value = name;
      input.checked = name === current;
      input.disabled = blocked;
      // Focusing the search field would open the on-screen keyboard over the list.
      if (input.checked && matchMedia('(pointer: coarse)').matches) input.dataset.firstFocus = '';
      input.onchange = () => changed(name);
      copy.append(element('strong', policyLabel(name)));
      const hint = blocked ? '没有经过机场节点：先在「中转出口」中把前置代理设为机场节点'
        : name === AUTO && !findGroup(AUTO) ? '自动测速，使用最快的机场节点（选择后新建这个分组）' : routeHint(name);
      if (hint !== '直接使用这个机场节点') copy.append(element('span', hint));
      row.append(input, copy);
      const delay = delayText(name);
      if (delay) row.append(element('span', delay, 'choice-delay'));
      row.dataset.search = (policyLabel(name) + ' ' + name).toLowerCase();
      return row;
    }));
    list.append(part);
    return part;
  });
  list.append(empty);
  if (sections.reduce((total, section) => total + section.options.length, 0) > 8) {
    search.type = 'search';
    search.placeholder = '搜索出口';
    search.autocomplete = 'off';
    search.spellcheck = false;
    search.setAttribute('aria-label', '搜索出口');
    search.oninput = () => {
      const query = search.value.trim().toLowerCase();
      list.style.minHeight ||= list.offsetHeight + 'px';
      for (const part of parts) {
        const rows = [...part.querySelectorAll('.choice-row')];
        rows.forEach(row => { row.hidden = !row.dataset.search.includes(query); });
        part.hidden = rows.every(row => row.hidden);
      }
      empty.hidden = parts.some(part => !part.hidden);
    };
    search.onkeydown = event => {
      if (event.key !== 'Enter') return;
      event.preventDefault();
      const first = [...list.querySelectorAll('.choice-row:not([hidden]) input:not(:disabled)')][0];
      if (first) { first.checked = true; changed(first.value); first.focus(); }
    };
    searchLabel.append(glyph('search'), search);
    box.append(searchLabel);
  }
  box.append(list);
  return box;
}

function chooseExit(group) {
  const current = groupExit(group), relay = group.name === RELAY ? null : findGroup(RELAY), relayNow = relay ? groupExit(relay) : '';
  proxyDialog({title:group.name === RELAY ? '选择机场节点' : '「' + group.name + '」的出口', submit:'选择',
    intro:group.name === RELAY ? '所有中转出口都先连接这个节点，再从中转出口访问互联网。' : '选择后点击工具栏的「应用」生效。',
    build:(field, note, fields) => {
      let target = current, relayField = null;
      const sync = () => { if (relayField) relayField.parentElement.hidden = !usesRelay(target); };
      const waiting = live.available ? group.use.filter(name => !live.nodes.some(node => node.provider === name)) : [];
      fields.append(exitList(exitSections(group), current, name => { target = name; sync(); }));
      if (!live.available && group.use.length) note('Clash 没有响应，暂时无法列出机场节点。', 'warn');
      else if (waiting.length) note('订阅「' + waiting.join('、') + '」的节点还没有下载，应用后会显示在这里。');
      if (relay) {
        relayField = field('relay', '机场节点', relayNow, {options:exitOptions(relay), wide:true, hint:'先连接这个节点，再从中转出口访问互联网；所有中转出口共用这个选择。'});
        sync();
      }
      requestAnimationFrame(() => fields.querySelector('.choice-row input:checked')?.scrollIntoView({block:'center'}));
      return data => {
        const edits = [];
        if (!target) throw Error('请选择一个出口');
        if (target !== current) edits.push({kind:'group-exit', group:group.name, target});
        if (relay && usesRelay(target) && data.relay && data.relay !== relayNow) edits.push({kind:'group-exit', group:RELAY, target:data.relay});
        return edits.length ? edits : null;
      };
    }});
}

function editBinding(item = null) {
  if (!proxyModel.deviceExits.length) { toast('请先在「中转出口」中添加出口。', true); return; }
  proxyDialog({title:item ? '编辑设备出口' : '添加设备', submit:item ? '保存' : '添加',
    intro:'这些设备访问互联网的全部流量都从所选出口发出。',
    build:field => {
      field('ip', 'IP 或 IP 段', item?.ip, {required:true, wide:true, placeholder:'192.168.1.20', hint:'支持单个 IP、起止范围（192.168.1.20-29）和网段（192.168.1.0/24）。'});
      field('target', '出口', item?.target || proxyModel.deviceExits[0], {required:true, options:proxyModel.deviceExits.map(name => [name, name])});
      field('note', '备注', item?.note, {placeholder:'例如：书房电脑'});
      return data => ({kind:'binding', ip:data.ip, target:data.target, note:data.note, ...(item ? {id:item.id} : {})});
    }});
}

function editExit(item = null) {
  proxyDialog({title:item ? '编辑中转出口' : '添加中转出口', submit:item ? '保存' : '添加',
    intro:'填写出口代理的连接信息。',
    build:field => {
      field('name', '名称', item?.name, {required:true, placeholder:'例如：美国住宅 01'});
      field('note', '备注', item?.['x-gateway-note'] || '', {placeholder:'可选'});
      const protocol = field('type', '协议', item?.type || 'http', {options:[['http', 'HTTP'], ['socks5', 'SOCKS5']]});
      const port = field('port', '端口', item?.port, {type:'number', required:true, placeholder:'8080'});
      port.min = 1;
      port.max = 65535;
      field('server', '服务器', item?.server, {required:true, wide:true, placeholder:'IP 地址或域名'});
      field('username', '用户名', item?.username, {placeholder:'可选'});
      field('password', '密码', item?.password, {type:'password', placeholder:'可选'});
      // HTTP exits always connect through the relay; SOCKS5 exits may skip it.
      const dialers = new Set([RELAY, item?.['dialer-proxy']].filter(Boolean));
      const chosen = item?.type === 'socks5' ? item['dialer-proxy'] || '' : RELAY;
      const dialer = field('dialer-proxy', '前置代理', chosen,
        {options:[['', '无（直接连接）'], ...[...dialers].map(name => [name, policyLabel(name)])], hint:' '});
      const hint = dialer.parentElement.querySelector('.field-hint');
      const syncDialer = () => {
        const http = protocol.value === 'http';
        if (http) dialer.value = RELAY;
        setStateDisabled(dialer, http);
        hint.textContent = http ? 'HTTP 出口必须先经过机场节点：设备 → 机场节点 → 该出口 → 互联网。'
          : '选择机场节点时：设备 → 机场节点 → 该出口 → 互联网。';
      };
      protocol.addEventListener('change', syncDialer);
      syncDialer();
      field('tls', '使用 TLS 加密连接出口', item?.tls, {type:'checkbox'});
      return data => ({kind:'exit', ...data, ...(data.type === 'http' ? {'dialer-proxy':RELAY} : {}),
        tls:data.tls === 'on', deviceExit:true, ...(item ? {original:item.name} : {})});
    }});
}

function editExitNote(item) {
  proxyDialog({title:'编辑备注', submit:'保存', build:field => {
    field('note', '出口备注', item['x-gateway-note'] || '', {wide:true});
    return data => ({kind:'note', name:item.name, note:data.note});
  }});
}

function deleteExit(item) {
  return guard(async () => {
    const devices = proxyModel.bindings.filter(b => b.target === item.name).length;
    if (devices) { toast('「' + item.name + '」仍被 ' + devices + ' 台设备使用。请先在「设备出口」中为它们改用其他出口。', true); return; }
    if (!await askConfirm('删除中转出口「' + item.name + '」？', '删除中转出口', {accept:'删除', danger:true})) return;
    await updateProxyDraft({kind:'exit', original:item.name, remove:true});
  });
}

function editProvider(item = null) {
  proxyDialog({title:item ? '编辑订阅地址' : '添加订阅地址', submit:item ? '保存' : '添加',
    intro:'填写机场提供的 Clash / Mihomo 订阅地址。分组可以使用其中的节点，中转出口也先经过它们。',
    build:field => {
      const name = field('name', '名称', item?.name, {required:true, placeholder:'例如：机场 A'});
      name.readOnly = Boolean(item);
      field('url', '订阅地址', item?.url, {type:'url', required:true, wide:true, placeholder:'https://'});
      return data => ({kind:'provider', name:data.name, url:data.url, new:!item});
    }});
}

function domainFields(field, rows = 5) {
  field('domains', '域名', '', {type:'textarea', rows, placeholder:'google.com\nyoutube.com', hint:'每行一个，也可以用空格或逗号分隔；可以直接粘贴网址。'});
  field('match', '匹配方式', 'DOMAIN-SUFFIX', {options:Object.entries(domainTypes), hint:'「域名及子域名」会同时匹配 www.google.com 等子域名。'});
}

function nameFields(field, name = '') {
  const {emoji, bare} = splitName(name);
  const label = field('name', '分组名称', bare, {required:true, placeholder:'例如：YouTube'});
  const mark = field('emoji', '图标（emoji）', emoji || (bare ? suggestEmoji(bare) : ''), {placeholder:'🌐', hint:'按名称自动填写，也可以换成别的 emoji。'});
  mark.maxLength = 16;
  let automatic = !mark.value;
  mark.addEventListener('input', () => { automatic = !mark.value; });
  label.addEventListener('input', () => {
    if (automatic) mark.value = label.value.trim() ? splitName(label.value.trim()).emoji || suggestEmoji(label.value) : '';
  });
  return data => {
    const given = splitName(data.name.trim());
    return (data.emoji.trim() || given.emoji || suggestEmoji(given.bare)) + ' ' + given.bare;
  };
}

function defaultExit() { return automaticGroups()[0] || (findGroup(RELAY) ? RELAY : 'DIRECT'); }

// A new group starts with the same choices as the others; subscription nodes are added by the server.
function newGroup(name, target) {
  const automatic = automaticGroups(), members = [...automatic, ...relayExits().filter(exit => frontProxy(exit))];
  if (!automatic.length && findGroup(RELAY)) members.push(RELAY);
  return [{kind:'group', name, type:'select', proxies:members, use:[]}, {kind:'group-exit', group:name, target}];
}

function addPreset(preset) {
  const name = preset.emoji + ' ' + preset.name;
  return guard(async () => {
    const added = await updateProxyDraft([...newGroup(name, defaultExit()),
      {kind:'rule-set', group:name, links:presetLink(preset.set), behavior:'domain', before:preset.before || []}]);
    if (!added) return;
    navigateProxy('group', name);
    toast('已添加「' + name + '」，选好出口后点击「应用」生效。');
  });
}

function editGroup() {
  proxyDialog({title:'添加分组', submit:'添加', intro:'例如「YouTube」。域名可以手动填写，也可以从规则集链接自动获取；添加后随时可以修改。',
    build:field => {
      const fullName = nameFields(field), blank = {name:'', type:'select', members:[], use:Object.keys(proxyModel.options['proxy-providers'] || {}), exit:''};
      field('route', '出口', defaultExit(), {options:exitOptions(blank), wide:true});
      linkFields(field, 2);
      domainFields(field, 3);
      return data => {
        const name = fullName(data);
        return [...newGroup(name, data.route), ...ruleSetEdits(name, data),
          ...(data.domains.trim() ? [{kind:'domains', group:name, domains:data.domains, type:data.match}] : [])];
      };
    },
    done:(edit, notice) => { navigateProxy('group', edit.name); toast(['分组已添加，应用后生效。', notice].filter(Boolean).join('')); }});
}

function renameGroup(group) {
  proxyDialog({title:'重命名分组', submit:'保存', build:field => {
    const fullName = nameFields(field, group.name);
    return data => ({kind:'group', original:group.name, name:fullName(data)});
  }, done:edit => navigateProxy('group', edit.name)});
}

// ---------- Rule sets from links ----------

function linkFields(field, rows = 4) {
  const links = field('links', '规则集链接', '', {type:'textarea', rows, placeholder:presetLink('pinterest'),
    hint:'每行一个链接，也可以粘贴 rule-providers 的 YAML。支持 .list、.txt、.yaml 和 .mrs。'});
  const preset = field('preset', '常用规则集', '', {options:[['', '选择后填入链接'], ...linkPresets.map(item => [item.set, item.emoji + ' ' + item.name])]});
  preset.addEventListener('change', () => {
    if (!preset.value) return;
    const url = presetLink(preset.value);
    if (!links.value.split('\n').includes(url)) links.value = [links.value.trim(), url].filter(Boolean).join('\n');
    preset.value = '';
  });
  field('behavior', '规则类型', '', {options:[['', '自动识别'], ...Object.entries(ruleSetTypes)]});
  return links;
}

function ruleSetEdits(group, data) {
  if (!data.links.trim()) return [];
  const before = linkPresets.filter(preset => data.links.includes(presetLink(preset.set))).flatMap(preset => preset.before || []);
  return [{kind:'rule-set', group, links:data.links, behavior:data.behavior, before}];
}

function addRuleSets(group) {
  proxyDialog({title:'从链接添加', submit:'添加', intro:'Clash 会从链接下载规则并定期更新，这些域名使用「' + group + '」的出口。',
    build:field => {
      linkFields(field).required = true;
      return data => {
        if (!data.links.trim()) throw Error('请填写规则集链接');
        return ruleSetEdits(group, data);
      };
    },
    done:(edit, notice) => toast((notice ? notice + '。' : '规则集已添加。') + '应用后生效。')});
}

function editRuleSet(set) {
  proxyDialog({title:'编辑规则集 ' + set.name, submit:'保存', build:(field, note) => {
    field('url', '链接', set.url, {type:'url', required:true, wide:true, placeholder:'https://'});
    field('behavior', '规则类型', set.behavior || 'classical', {options:[['', '自动识别'], ...Object.entries(ruleSetTypes)]});
    const hours = field('hours', '更新间隔（小时）', Math.max(1, Math.round((set.interval || 86400) / 3600)), {type:'number', required:true});
    hours.min = 1;
    hours.max = 9999;
    const others = proxyModel.groups.filter(g => g.name !== proxyGroup && g.sets.some(item => item.name === set.name)).map(g => g.name);
    if (others.length) note('这个规则集也用于：' + others.join('、'));
    return data => ({kind:'rule-set-edit', name:set.name, url:data.url, behavior:data.behavior, hours:data.hours});
  }, done:(edit, notice) => toast((notice ? notice + '。' : '规则集已修改。') + '应用后生效。')});
}

function removeRuleSet(group, set) {
  return guard(async () => {
    if (!await askConfirm('从「' + group.name + '」移除规则集「' + set.name + '」？其中的域名不再使用这个分组的出口。', '移除规则集', {accept:'移除', danger:true})) return;
    await updateProxyDraft({kind:'rule-set-remove', group:group.name, name:set.name});
  });
}

function refreshRuleSet(set) {
  return guard(async () => {
    const result = await post('/proxy/rule-set', {name:set.name});
    await loadLive();
    if (proxyTab === 'group') { drawGroupDetails(); drawDomains(); }
    toast('规则集「' + set.name + '」已更新，共 ' + result.count + ' 条。');
  });
}

function deleteGroup(group) {
  return guard(async () => {
    const total = group.domains + group.ruleSets + group.otherRules;
    if (!await askConfirm('删除分组「' + group.name + '」' + (total ? '，同时移除它的 ' + total + ' 条规则' : '') + '？', '删除分组', {accept:'删除', danger:true})) return;
    if (await updateProxyDraft({kind:'group', original:group.name, remove:true})) navigateProxy('groups');
  });
}

function addDomains(group) {
  proxyDialog({title:'添加域名', submit:'添加', build:field => {
    domainFields(field);
    return data => ({kind:'domains', group, domains:data.domains, type:data.match});
  }});
}

function insertPosition(target) {
  const rules = proxyModel.options.rules || [];
  const last = rules.findLastIndex(text => readRule(text).target === target);
  if (last >= 0) return last + 2;
  const fallback = rules.findIndex(text => text.startsWith('MATCH,'));
  return fallback < 0 ? rules.length + 1 : fallback + 1;
}

function editMatch(item, group = '') {
  const existing = Boolean(item), entry = item || {type:'DOMAIN-SUFFIX', domain:'', target:group || ruleFilter};
  proxyDialog({title:(existing ? '编辑' : '添加') + (group ? '域名' : '规则'), submit:existing ? '保存' : '添加', build:(field, note) => {
    const type = field('type', '匹配方式', entry.type, {options:Object.entries(group ? domainTypes : ruleLabels)});
    const value = field('domain', group ? '域名' : '匹配内容', entry.domain, {wide:true});
    let policy, position, noResolve;
    if (!group) {
      policy = field('target', '出口', entry.target || '', {required:true, options:[['', '选择出口'], ...routeOptions()]});
      position = field('position', '匹配顺序', existing ? entry.index + 1 : insertPosition(entry.target), {type:'number', hint:'数字越小越先匹配；设备出口始终排在最前。'});
      position.min = Math.min(firstPosition(), Number(position.value));
      position.max = (proxyModel.options.rules || []).length + (existing ? 0 : 1);
      noResolve = field('no-resolve', '匹配时不解析域名（no-resolve）', entry.flags?.includes('no-resolve'), {type:'checkbox'});
    } else if (entry.provider) note('这个域名来自规则集「' + entry.provider + '」。修改后会在规则集之外单独添加，并在本分组中排除原条目。');
    function sync() {
      value.parentElement.hidden = type.value === 'MATCH';
      value.required = !value.parentElement.hidden;
      value.placeholder = type.value.startsWith('DOMAIN') ? 'example.com' : type.value.startsWith('IP-CIDR') ? '192.0.2.0/24' : '';
      if (noResolve) noResolve.parentElement.hidden = !['IP-CIDR', 'IP-CIDR6', 'GEOIP', 'RULE-SET'].includes(type.value);
    }
    type.onchange = sync;
    sync();
    return () => {
      const target = group || policy.value, flags = (entry.flags || []).filter(flag => flag !== 'no-resolve');
      if (noResolve?.checked && !noResolve.parentElement.hidden) flags.push('no-resolve');
      return {kind:entry.provider ? 'subscription-domain' : 'rule', path:entry.path || ['rules'], index:entry.index ?? null,
        type:type.value, operand:value.value, target, flags,
        position:position ? Number(position.value) : existing ? entry.index + 1 : insertPosition(target),
        provider:entry.provider, originalType:entry.type, originalDomain:entry.domain};
    };
  }});
}

function removeMatch(entry, group = '') {
  return guard(() => updateProxyDraft({kind:entry.provider ? 'subscription-domain' : 'rule',
    path:entry.path, index:entry.index, remove:true, provider:entry.provider, target:group,
    originalType:entry.type, originalDomain:entry.domain}));
}

// ---------- Setup ----------

function setupProxyEditor() {
  for (const tab of $$('[data-proxy-tab]')) tab.onclick = () => navigateProxy(tab.dataset.proxyTab);
  $('#proxy-back').onclick = backProxy;
  $('#back-proxy-entry').onclick = () => $('#proxy-entry').close();
  $('#proxy-entry-cancel').onclick = () => $('#proxy-entry').close();
  $('#proxy-window').oncancel = event => { event.preventDefault(); backProxy(); };
  $('#proxy-workspace').addEventListener('pointerenter', refreshLive);
  $('#save-config').onclick = () => guard(applyProxyConfig, '#proxy-workspace');
  $('#discard-config').onclick = () => guard(discardProxyChanges, '#proxy-workspace');
  $('#config-content').addEventListener('input', updateConfigState);
  $('#upload-config').onclick = () => $('#config-file').click();
  $('#config-file').onchange = async () => {
    const input = $('#config-file'), file = input.files[0];
    if (!file) return;
    await guard(async () => {
      if (!file.size || file.size > 2 * 1024 * 1024 || !/\.ya?ml$/i.test(file.name)) throw Error('请选择 2 MB 以内的 YAML 文件。');
      if (!await discardChanges()) return;
      const request = proxyGeneration, draft = await file.text();
      if (request !== proxyGeneration || !$('#proxy-window').open) return;
      editor.setValue(draft);
      pendingUpload = true;
      await openProxyVisual();
      $('#config-filename').textContent = file.name + ' · 有未应用的更改';
    });
    input.value = '';
  };
  $('#download-config').onclick = () => {
    const link = element('a'), url = URL.createObjectURL(new Blob([editor.getValue()], {type:'application/yaml;charset=utf-8'}));
    link.href = url;
    link.download = 'config.yaml';
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
}
