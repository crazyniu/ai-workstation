"""Rule sets downloaded from links: recognise their contents and keep them in the Clash profile."""
from collections import Counter
import http.client
import ipaddress
from pathlib import PurePosixPath
import re
import subprocess
import tempfile
import textwrap
import urllib.request
from urllib.parse import quote, unquote, urlsplit

import yaml
import clash_live
import legacy
import routing_groups as routing
import state

BEHAVIORS = ('domain', 'ipcidr', 'classical')
LABELS = {'domain': '域名规则集', 'ipcidr': ' IP 网段规则集', 'classical': '混合规则集'}
SUFFIXES = {'.list': 'text', '.txt': 'text', '.conf': 'text', '.yaml': 'yaml', '.yml': 'yaml', '.mrs': 'mrs'}
EXTENSIONS = {'text': '.list', 'yaml': '.yaml', 'mrs': '.mrs'}
INTERVAL = 86400
MAX_LINKS = 20
MAX_BYTES = 16 * 1024 * 1024
SAMPLE = 2000
# Files of rule sets that sort all traffic, such as sites inside and outside China.
GENERAL = frozenset('cn !cn geolocation-cn geolocation-!cn tld-cn tld-!cn tld-not-cn china chinamax chinalist chinadomain chinaip '
                    'chinacompanyip cncidr cnip domestic direct gfw gfwlist greatfire proxy proxylite proxygfwlist global'.split())
DOMAIN = re.compile(r'(?:\+\.|\*\.|\.)?[\w*?-]+(?:\.[\w*?-]+)*\.?')
CLASSICAL = re.compile(r'[A-Z][A-Z0-9-]*,\s*\S')


def link(text):
    url = text.strip()
    try:
        parsed = urlsplit(url)
    except ValueError:
        parsed = urlsplit('')
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or re.search(r'\s', url):
        raise ValueError(f'请填写有效的 HTTP(S) 链接：{url}')
    # A file page on GitHub is HTML; its contents are served from the raw host.
    page = re.fullmatch(r'/([^/]+)/([^/]+)/blob/(.+)', parsed.path)
    if parsed.hostname in ('github.com', 'www.github.com') and page:
        return 'https://raw.githubusercontent.com/' + '/'.join(page.groups())
    return url


def requested(text):
    """Links, one per line, or a pasted rule-providers YAML snippet."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError('请填写规则集链接')
    if all(re.match(r'https?://', line, re.I) for line in lines):
        entries = [('', {'url': line}) for line in lines]
    else:
        try:
            value = yaml.safe_load(textwrap.dedent(text))
        except yaml.YAMLError:
            value = None
        if isinstance(value, dict) and isinstance(value.get('rule-providers'), dict):
            value = value['rule-providers']
        if isinstance(value, dict) and isinstance(value.get('url'), str):
            entries = [('', value)]
        elif isinstance(value, dict) and value and all(isinstance(v, dict) and isinstance(v.get('url'), str) for v in value.values()):
            entries = [(str(name), provider) for name, provider in value.items()]
        else:
            raise ValueError('请填写 HTTP(S) 链接，每行一个，或粘贴 rule-providers 的 YAML')
    if len(entries) > MAX_LINKS:
        raise ValueError(f'一次最多添加 {MAX_LINKS} 个规则集')
    return entries


def openers():
    """Download as Mihomo would, through its own rules, and directly if that fails."""
    config = state.config()
    port = config.get('mixed-port') or config.get('port')
    if port:
        host = str(config.get('bind-address') or '*')
        host = '127.0.0.1' if host in ('*', '0.0.0.0', '::', '[::]') or config.get('allow-lan') is False else host
        host = f'[{host}]' if ':' in host and not host.startswith('[') else host
        users = [user for user in config.get('authentication') or [] if isinstance(user, str) and ':' in user]
        login = ':'.join(quote(part, safe='') for part in users[0].split(':', 1)) + '@' if users else ''
        proxy = f'http://{login}{host}:{port}'
        yield urllib.request.build_opener(urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
    yield urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'clash.meta'})
    error = None
    for opener in openers():
        try:
            with opener.open(request, timeout=10) as response:
                body = response.read(MAX_BYTES + 1)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            error = exc
            continue
        if len(body) > MAX_BYTES:
            raise ValueError(f'规则集超过 {MAX_BYTES // 1024 // 1024} MB：{url}')
        return body
    status = getattr(error, 'code', None)
    if status in (404, 410):
        raise ValueError(f'链接不存在（{status}）')
    raise ConnectionError(f'链接返回 {status}' if status else '暂时无法下载')


def contents(body):
    """The entries of a text or YAML rule set."""
    text = body.decode('utf-8-sig', 'replace')
    if re.match(r'\s*<(?:!doctype|html|\?xml)', text, re.I):
        raise ValueError('链接返回的是网页，请使用规则文件本身的链接')
    if re.search(r'^payload\s*:', text, re.M):
        lines = re.findall(r'^\s*-\s+(.*?)\s*$', text, re.M)
        if not lines and len(text) < 1024 * 1024:
            try:
                lines = [str(line) for line in yaml.safe_load(text)['payload'] or []]
            except (yaml.YAMLError, KeyError, TypeError):
                lines = []
        return 'yaml', [line.split(' #', 1)[0].strip().strip('\'"') for line in lines if not line.startswith('#')]
    return 'text', [line for line in (line.strip() for line in text.splitlines()) if line and not line.startswith(('#', '//', ';'))]


def kind(entry):
    if CLASSICAL.match(entry):
        return 'classical'
    try:
        ipaddress.ip_network(entry, strict=False)
        return 'ipcidr'
    except ValueError:
        return 'domain' if DOMAIN.fullmatch(entry) else ''


def compiled(body):
    # Only the core can read its compiled format; a set converts as its own behavior.
    with tempfile.TemporaryDirectory() as folder:
        source = PurePosixPath(folder, 'set.mrs')
        with open(source, 'wb') as file:
            file.write(body)
        for behavior in ('domain', 'ipcidr'):
            try:
                result = subprocess.run([legacy.MIHOMO, 'convert-ruleset', behavior, 'mrs', str(source), '/dev/stdout'],
                                        capture_output=True, timeout=20)
            except (OSError, subprocess.SubprocessError):
                break
            if result.returncode == 0 and result.stdout.strip():
                return behavior, len(result.stdout.splitlines())
    raise ValueError('无法读取这个 .mrs 规则集，请手动选择类型')


def inspect(body):
    """Behavior, format and number of entries of a downloaded rule set."""
    if body.startswith(b'\x28\xb5\x2f\xfd'):
        behavior, count = compiled(body)
        return behavior, 'mrs', count
    form, entries = contents(body)
    if not entries:
        raise ValueError('链接里没有规则')
    sample = entries[:SAMPLE]
    behavior, hits = Counter(kind(entry) for entry in sample).most_common(1)[0]
    if not behavior or hits < len(sample) * .9:
        raise ValueError('内容不是 Clash 规则集，或混用了多种写法；请检查链接，或手动选择类型')
    return behavior, form, len(entries)


def guess(url):
    """What a link most likely holds, for when it cannot be downloaded right now."""
    path = urlsplit(url).path.lower()
    if re.search(r'/classical/|[_-]classical\.', path):
        return 'classical'
    if '/geosite/' in path:
        return 'domain'
    if '/geoip/' in path:
        return 'ipcidr'
    return ''


def describe(url, behavior='', form=''):
    """Complete what was not given about a link; returns behavior, format and a note for the user."""
    path = urlsplit(url).path.lower()
    by_name = SUFFIXES.get(PurePosixPath(path).suffix, '')
    if behavior and (form or by_name):
        return behavior, form or by_name, ''
    try:
        found, found_form, count = inspect(fetch(url))
    except ConnectionError as exc:
        behavior = behavior or guess(url)
        if not behavior:
            raise ValueError(f'{exc}，无法自动识别类型：{url}。请检查链接，或手动选择类型后再添加') from exc
        return behavior, form or by_name or 'text', f'{exc}，已按链接识别为{LABELS[behavior]}，应用后 Clash 会自动下载'
    except ValueError as exc:
        raise ValueError(f'{exc}：{url}') from exc
    return behavior or found, form or found_form, f'已识别为{LABELS[behavior or found]}，共 {count} 条'


def unique(config, url, preferred, form):
    """A name and cache file no other rule set uses."""
    providers = config.get('rule-providers') or {}
    stem = preferred or unquote(PurePosixPath(urlsplit(url).path).stem)
    stem = re.sub(r'[^\w.!@-]+', '-', stem).strip('-.') or 'rules'
    files = {PurePosixPath(str(p.get('path') or '')).as_posix().lower() for p in providers.values() if isinstance(p, dict)}
    number, name = 1, stem
    while name in providers or f'ruleset/{name}{EXTENSIONS[form]}'.lower() in files:
        number += 1
        name = f'{stem}-{number}'
    return name, f'./ruleset/{name}{EXTENSIONS[form]}'


def references(config, group, provider):
    """Rules sending a rule set to a group, as (rule list, index)."""
    lists = [config.get('rules') or [], *(config.get('sub-rules') or {}).values()]
    for rules in lists:
        for index, rule in enumerate(rules):
            fields, end = routing.policy_slot(rule)
            if fields[0].strip().upper() == 'RULE-SET' and end == 2 and (provider, group) == (fields[1].strip(), fields[2].strip()):
                yield rules, index


def in_use(config, provider):
    """Whether any rule, or the DNS and TUN settings, still refer to a rule set."""
    name = re.escape(provider)
    lists = [config.get('rules') or [], *(config.get('sub-rules') or {}).values()]
    if any(re.search(rf'(?:^|[,(])\s*RULE-SET\s*,\s*{name}\s*(?:[,)]|$)', rule, re.I) for rules in lists for rule in rules):
        return True

    def mentioned(value):
        if isinstance(value, dict):
            return any(mentioned(item) for pair in value.items() for item in pair)
        if isinstance(value, list):
            return any(mentioned(item) for item in value)
        return isinstance(value, str) and (value == provider or bool(re.search(rf'rule-set:(?:[^,]*,)*{name}(?:,|$)', value, re.I)))
    return any(mentioned(config.get(key)) for key in ('dns', 'tun', 'sniffer', 'listeners'))


def of_group(config, group, installed):
    """The rule sets whose matches go to a group, in matching order."""
    providers, running, names = config.get('rule-providers') or {}, installed.get('rule-providers') or {}, []
    for rules in [config.get('rules') or [], *(config.get('sub-rules') or {}).values()]:
        for rule in rules:
            fields, end = routing.policy_slot(rule)
            if fields[0].strip().upper() == 'RULE-SET' and end == 2 and fields[2].strip() == group:
                names.append(fields[1].strip())
    result = []
    for name in dict.fromkeys(names):
        provider, current = providers.get(name) or {}, running.get(name) or {}
        result.append({'name': name, **{key: provider.get(key, '') for key in ('type', 'url', 'behavior', 'format', 'interval')},
                       'pending': any(provider.get(key) != current.get(key) for key in ('type', 'url', 'path', 'behavior', 'format'))})
    return result


def file_name(provider):
    """What the file of a rule set is called, such as google or geolocation-!cn."""
    place = re.split(r'[?#]', str(provider.get('url') or provider.get('path') or ''), maxsplit=1)[0]
    return unquote(place.rsplit('/', 1)[-1]).rsplit('.', 1)[0].lower()


def source(config, rule):
    """The names of the rule set behind a rule: in this profile, and of its file or category."""
    fields = [field.strip() for field in rule.split(',')]
    kind = fields[0].upper()
    if len(fields) < 3 or kind not in ('RULE-SET', 'GEOSITE'):
        return '', ''
    name = fields[1].lower()
    return name, name if kind == 'GEOSITE' else file_name((config.get('rule-providers') or {}).get(fields[1]) or {})


def is_general(file):
    return re.sub(r'^geo(?:site|ip)[-_]|[-_](?:domains?|site|ip|cidr|ipcidr|classical|list)$', '', file) in GENERAL


def add(config, group, text, behavior='', before=(), position=None):
    """Route the rule sets behind links to a group; returns what was recognised about each one."""
    if behavior and behavior not in BEHAVIORS:
        raise ValueError('请选择规则集类型')
    if group not in {g.get('name') for g in config.get('proxy-groups') or []}:
        raise ValueError('分组已变化，请重新打开')
    providers, notes = config.setdefault('rule-providers', {}), []
    for preferred, given in requested(text):
        url = link(given['url'])
        name = next((n for n, p in providers.items() if isinstance(p, dict) and p.get('url') == url), None)
        note = ''
        if name is None:
            wanted, form = behavior or str(given.get('behavior') or ''), str(given.get('format') or '')
            if wanted and wanted not in BEHAVIORS or form and form not in EXTENSIONS:
                raise ValueError(f'规则集类型或格式无效：{url}')
            wanted, form, note = describe(url, wanted, form)
            if form == 'mrs' and wanted == 'classical':
                raise ValueError('.mrs 规则集只支持域名或 IP 网段类型')
            interval = given.get('interval')
            name, path = unique(config, url, preferred, form)
            providers[name] = {'type': 'http', 'behavior': wanted, 'format': form, 'url': url, 'path': path,
                               'interval': interval if type(interval) is int and interval > 0 else INTERVAL}
        if any(references(config, group, name)):
            notes.append(f'{name}：这个分组已经有它')
            continue
        flags = ',no-resolve' if providers[name].get('behavior') == 'ipcidr' else ''
        rules = config.setdefault('rules', [])
        index = position(config, group, before=[item.lower() for item in before if item], general=is_general(file_name(providers[name])))
        rules.insert(index, f'RULE-SET,{name},{group}{flags}')
        notes.append(f'{name}：{note or "已添加"}')
    return '；'.join(notes)


def resolve_flag(config, name, behavior):
    """IP rules wait for DNS unless they say otherwise; domain rules have no use for the flag."""
    for rules in [config.get('rules') or [], *(config.get('sub-rules') or {}).values()]:
        for index, rule in enumerate(rules):
            fields, end = routing.policy_slot(rule)
            if fields[0].strip().upper() != 'RULE-SET' or end != 2 or fields[1].strip() != name:
                continue
            flags = [flag for flag in fields[3:] if flag.strip() != 'no-resolve']
            rules[index] = ','.join([*fields[:3], *flags, *(['no-resolve'] if behavior == 'ipcidr' else [])])


def edit(config, name, data):
    provider = (config.get('rule-providers') or {}).get(name)
    if not isinstance(provider, dict) or provider.get('type') != 'http':
        raise ValueError('规则集已变化，请重新打开')
    url, behavior = link(data['url']), data.get('behavior') or ''
    if behavior and behavior not in BEHAVIORS:
        raise ValueError('请选择规则集类型')
    if any(other != name and isinstance(p, dict) and p.get('url') == url for other, p in config['rule-providers'].items()):
        raise ValueError('已有使用这个链接的规则集')
    hours = data.get('hours')
    changed = {'url': url}
    note = ''
    if url != provider.get('url') or not behavior:
        # The old format only holds for the old link.
        changed['behavior'], changed['format'], note = describe(url, behavior)
    else:
        changed['behavior'] = behavior
    if changed.get('format', provider.get('format')) == 'mrs' and changed['behavior'] == 'classical':
        raise ValueError('.mrs 规则集只支持域名或 IP 网段类型')
    if hours not in (None, ''):
        if not re.fullmatch(r'[1-9]\d{0,3}', str(hours)):
            raise ValueError('更新间隔需要是 1 到 9999 之间的整数小时')
        changed['interval'] = int(hours) * 3600
    if changed['behavior'] not in (provider.get('behavior'), 'classical'):
        resolve_flag(config, name, changed['behavior'])
    provider.update(changed)
    return f'{name}：{note}' if note else ''


def remove(config, group, name):
    found = list(references(config, group, name))
    if not found:
        raise ValueError('规则集已变化，请重新打开')
    for rules, index in reversed(found):
        del rules[index]
    exclusions = config.get(routing.DOMAIN_EXCLUSIONS)
    if isinstance(exclusions, dict) and isinstance(exclusions.get(group), dict):
        exclusions[group].pop(name, None)
        if not exclusions[group]:
            exclusions.pop(group)
        if not exclusions:
            config.pop(routing.DOMAIN_EXCLUSIONS)
    if not in_use(config, name):
        (config.get('rule-providers') or {}).pop(name, None)


def refresh(name):
    """Download an installed rule set again, through the running core."""
    if name not in (state.config().get('rule-providers') or {}):
        raise ValueError('规则集还没有应用，请先点击「应用」')
    try:
        legacy.controller_request('/providers/rules/' + quote(name, safe=''), method='PUT', timeout=60)
    except OSError as exc:
        raise ValueError('规则集更新失败，请检查链接和网络后重试') from exc
    return clash_live.rule_sets().get(name, {'count': 0, 'updated': ''})
