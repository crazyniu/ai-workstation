"""Edit a Clash YAML draft. Applying it is the existing revision-checked importer’s job."""
import hashlib
import ipaddress
import re
from copy import deepcopy
from urllib.parse import urlsplit

import yaml
import clash_live
import legacy
import rule_sets
import state
import routing_groups as routing
import group_domains

from workstation_dns import PRIVATE_RULES

EDITABLE_TYPES = ('http', 'socks5')
BUILTINS = {'DIRECT', 'REJECT', 'REJECT-DROP', 'PASS', 'COMPATIBLE', 'GLOBAL'}
BUILTIN_EXITS = ('DIRECT', 'REJECT', 'REJECT-DROP')
DIRECT_SOURCE = re.compile(r'SRC-IP-CIDR,\s*([^,]+),\s*([^,]+)(?:,\s*no-resolve)?', re.I)
SUB_SOURCE = re.compile(r'SUB-RULE,\s*\(SRC-IP-CIDR,\s*([^,)]+)\),\s*([^,]+)', re.I)


def address_range(value):
    value = value.strip()
    try:
        if '-' in value:
            start, end = (part.strip() for part in value.split('-', 1))
            first = ipaddress.ip_address(start)
            # Allow 192.168.1.240-249 in addition to two complete addresses.
            if first.version == 4 and end.isdecimal():
                end = start.rsplit('.', 1)[0] + '.' + end
            last = ipaddress.ip_address(end)
            if first.version != last.version or first > last:
                raise ValueError
        else:
            network = ipaddress.ip_network(value, strict=False)
            first, last = network.network_address, network.broadcast_address
    except ValueError:
        raise ValueError('请输入有效的单个 IP、CIDR 或起止地址范围') from None
    return first, last


def range_label(first, last):
    return str(first) if first == last else f'{first}-{last}'


def binding_blocks(config):
    rules, subs = config.get('rules') or [], config.get('sub-rules') or {}
    i = 0
    while i < len(rules):
        text = rules[i]
        sub = SUB_SOURCE.fullmatch(text) if isinstance(text, str) else None
        match = sub or (DIRECT_SOURCE.fullmatch(text) if isinstance(text, str) else None)
        if not match:
            i += 1
            continue
        try:
            net = ipaddress.ip_network(match[1].strip(), strict=False)
        except ValueError:
            i += 1
            continue
        target = match[2].strip()
        key = target if sub else None
        end = i + 1
        reject = False
        if sub:
            body = subs.get(key, [])
            target = body[-1][6:].strip() if body and isinstance(body[-1], str) and body[-1].startswith('MATCH,') else None
            fallback = DIRECT_SOURCE.fullmatch(rules[end]) if end < len(rules) and isinstance(rules[end], str) else None
            reject = bool(fallback and fallback[1].strip() == match[1].strip() and fallback[2].strip() == 'REJECT')
            end += int(reject)
        if target and target not in ('REJECT', 'DIRECT', 'REJECT-DROP'):
            yield dict(id=i, first=net.network_address, last=net.broadcast_address, target=target,
                       sub=key, end=end, reject=reject)
        i = end


def bindings(config):
    # One range may occupy several consecutive CIDR dispatch/guard pairs.
    pending = None
    for row in binding_blocks(config):
        if (pending and row['sub'] and row['sub'] == pending['sub'] and row['reject'] == pending['reject']
                and pending['end'] == row['id'] and pending['first'].version == row['first'].version
                and int(pending['last']) + 1 == int(row['first'])):
            pending.update(last=row['last'], end=row['end'])
        else:
            if pending:
                yield dict(pending, ip=range_label(pending['first'], pending['last']))
            pending = row
    if pending:
        yield dict(pending, ip=range_label(pending['first'], pending['last']))


def policy_names(config):
    return [entry['name'] for section in ('proxies', 'proxy-groups') for entry in (config.get(section) or [])
            if isinstance(entry, dict) and isinstance(entry.get('name'), str)]


def ahead_of_bindings(config):
    """Rules that match a bound device's traffic before its own exit does."""
    rules = config.get('rules') or []
    bound = {index for row in binding_blocks(config) for index in range(row['id'], row['end'])}
    return [index for index in range(max(bound, default=0))
            if index not in bound and not re.search(r'(?:^|\()\s*SRC-', rules[index].upper())]


def lift_bindings(config, edit):
    """Device exits come before every other rule, in their present order."""
    rules, ahead = config.get('rules') or [], ahead_of_bindings(config)
    end = max((row['end'] for row in binding_blocks(config)), default=0)
    config['rules'] = [rules[i] for i in range(end) if i not in ahead] + [rules[i] for i in ahead] + rules[end:]


def model(config):
    for section, shape in (('rules', list), ('sub-rules', dict), ('proxies', list),
                           ('proxy-groups', list), ('rule-providers', dict), ('proxy-providers', dict)):
        if config.get(section) is not None and not isinstance(config[section], shape):
            raise ValueError(f'{section} 需要使用' + ('列表' if shape is list else '字段组'))
    lists = [config.get('rules') or [], *(config.get('sub-rules') or {}).values()]
    for provider in (config.get('rule-providers') or {}).values():
        if not isinstance(provider, dict):
            raise ValueError('每个规则集需要使用字段组')
        if 'payload' in provider:
            lists.append(provider['payload'])
    if any(not isinstance(items, list) or not all(isinstance(item, str) for item in items) for items in lists):
        raise ValueError('规则和规则集条目需要使用文本列表')
    nodes = [n for n in config.get('proxies') or [] if isinstance(n, dict) and n.get('name')]
    groups = [g for g in config.get('proxy-groups') or [] if isinstance(g, dict) and g.get('name')]
    installed = state.config()
    changed = routing.changed_exits(config, installed)
    own_host = state.settings()['domain']
    fixed = {key: True for key in legacy.GATEWAY_KEYS}
    fixed.update({k: list(fields) for k, fields in legacy.NETWORK_OWNED.items()}, hosts=[own_host])
    options = {}
    for key, value in config.items():
        locked = fixed.get(key)
        if locked is not True and key not in (routing.NOTES, routing.DISABLED):
            options[key] = ({k: v for k, v in value.items() if k not in locked}
                            if locked and isinstance(value, dict) else value)
    return {
        'providers': [{'name': name, 'url': entry.get('url', '')}
                      for name, entry in (config.get('proxy-providers') or {}).items()
                      if isinstance(entry, dict) and entry.get('type') == 'http'],
        'exits': [{key: node[key] for key in ('name', 'type', 'server', 'port', 'username', 'password',
                                              'dialer-proxy', 'tls') if key in node}
                  for node in nodes if node.get('type') in EDITABLE_TYPES],
        'bindings': [dict(id=r['id'], end=r['end'], sub=r['sub'], ip=r['ip'], target=r['target'], note=(config.get(routing.NOTES) or {}).get(r['ip'], ''))
                     for r in bindings(config)],
        'deviceExits': routing.exits(config), 'defaultPolicy': routing.default_policy(config),
        'disabledGroups': config.get(routing.DISABLED, []),
        'targets': policy_names(config),
        'groups': [{**group_summary(config, group, installed), 'changed': group['name'] in changed} for group in groups],
        'bindingsAhead': len(ahead_of_bindings(config)),
        'relayReady': any(isinstance(entry, dict) and entry.get('type') == 'http'
                          for entry in (config.get('proxy-providers') or {}).values()),
        'options': options, 'fixed': fixed,
    }


def group_summary(config, group, installed):
    name, members = group['name'], group.get('proxies') or []
    counts = {'domains': 0, 'ruleSets': 0, 'otherRules': 0}
    for rule in config.get('rules') or []:
        if rule_target(rule) == name:
            kind = rule.split(',', 1)[0].strip().upper()
            counts['domains' if kind in DOMAIN_TYPES else 'ruleSets' if kind == 'RULE-SET' else 'otherRules'] += 1
    return {'name': name, 'members': members, 'use': group.get('use') or [], 'type': group.get('type', ''),
            'exit': routing.chosen_exit(group) if group.get('type') == 'select' else '',
            'sets': rule_sets.of_group(config, name, installed), **counts}


def edit_provider(config, edit):
    name = edit['name'].strip()
    providers = config.setdefault('proxy-providers', {})
    if edit.get('remove'):
        if name not in providers:
            raise ValueError('请选择已有节点订阅')
        del providers[name]
        routing.merge_subscription_nodes(config, removed=(name,))
        return
    url = edit['url'].strip()
    parsed = urlsplit(url)
    if not name or parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('请填写订阅名称和有效的 HTTP(S) 地址')
    if edit.get('new'):
        if name in providers or name in policy_names(config) or name in BUILTINS:
            raise ValueError('订阅或代理名称已存在')
        providers[name] = {'type': 'http', 'path': routing.provider_cache(name), 'interval': 3600}
    elif providers[name].get('type') != 'http':
        raise ValueError('请选择 HTTP 节点订阅')
    providers[name] = {**providers[name], 'url': url}
    routing.merge_subscription_nodes(config)


def rename_policy(config, old, new):
    # Rule operands can contain commas (AND/OR) or equal the node name. Only the
    # policy before the optional trailing flags is a reference to this proxy.
    for rules in [config.get('rules', []), *config.get('sub-rules', {}).values()]:
        for index, rule in enumerate(rules):
            tokens = rule.split(',')
            if tokens[0].strip().upper() == 'SUB-RULE':
                continue
            pos = len(tokens) - 1
            while pos > 1 and tokens[pos].strip() in ('no-resolve', 'src', 'dst') and tokens[pos].strip() != old:
                pos -= 1
            if pos and tokens[pos].strip() == old:
                tokens[pos] = new
                rules[index] = ','.join(tokens)
    exclusions = config.get(routing.DOMAIN_EXCLUSIONS, {})
    if old in exclusions:
        exclusions[new] = exclusions.pop(old)
    if old in config.get(routing.DISABLED, []):
        config[routing.DISABLED] = [new if n == old else n for n in config[routing.DISABLED]]
    for group in config.get('proxy-groups', []):
        if group.get('default-selected') == old:
            group['default-selected'] = new
        if 'proxies' in group:
            group['proxies'] = [new if name == old else name for name in group['proxies']]
    for entry in [*config.get('proxies', []), *config.get('proxy-groups', []), *config.get('listeners', []),
                  *config.get('proxy-providers', {}).values(), *config.get('rule-providers', {}).values()]:
        for mapping in (entry, entry.get('override') or {}):
            for key in ('dialer-proxy', 'proxy'):
                if mapping.get(key) == old:
                    mapping[key] = new


def make_room(config, name, selections):
    """Move a policy someone created under a name the gateway now uses itself."""
    number = 2
    while f'{name} {number}' in policy_names(config):
        number += 1
    moved = f'{name} {number}'
    entry = next(e for section in ('proxy-groups', 'proxies') for e in config.get(section) or [] if e.get('name') == name)
    rename_policy(config, name, moved)
    entry['name'] = moved
    if name in selections and entry.get('type') == 'select':
        entry['default-selected'] = selections[name]
    for group, target in selections.items():
        if target == name:
            selections[group] = moved


def migrate_groups(config, selections=None):
    """Rename legacy managed groups and pin unambiguous group-wide bindings."""
    selections = dict(selections or {})
    names = policy_names(config)
    if routing.FORMER_AI in names and routing.AI in names:
        make_room(config, routing.AI, selections)
    groups = {g['name']: g for g in config.get('proxy-groups', [])}
    selections = {name: routing.ALIASES.get(target, target) if target in groups else target
                  for name, target in selections.items()}
    old_ai_bindings = 'AI' in groups and routing.AI not in policy_names(config)
    for old, new in routing.ALIASES.items():
        if old not in groups:
            continue
        if new in policy_names(config):
            if new == routing.AI:  # Imported beside an AI group, it is an ordinary group.
                continue
            raise ValueError(f'无法将 {old} 改名为 {new}：名称已被使用')
        group = groups.pop(old)
        group['name'] = new
        groups[new] = group
        rename_policy(config, old, new)
        if selections.get(old):
            group['default-selected'] = selections[old]
    exits = routing.exits(config)
    current = selections.get('AI')
    selected = current if current in exits else (exits[0] if len(exits) == 1 else None)
    if old_ai_bindings and selected:
        for row in reversed(list(bindings(config))):
            if row['target'] == routing.AI:
                edit_binding(config, dict(id=row['id'], ip=row['ip'], target=selected))


def running_exits(config, names):
    """Current exits of installed selectors the draft has not given another one.

    Mihomo remembers a selection by group name, so a renamed group needs it saved.
    """
    installed = {g['name']: g for g in state.config().get('proxy-groups') or [] if isinstance(g, dict) and g.get('name')}
    groups = [g for g in config.get('proxy-groups') or []
              if g.get('name') in names and g.get('type') == 'select' and g['name'] in installed
              and g.get('default-selected') == installed[g['name']].get('default-selected')]
    live, known, result = clash_live.groups() if groups else {}, policy_names(config), {}
    for group in groups:
        target = (live.get(group['name']) or {}).get('now')
        if target and target not in known and target in policy_names(state.config()):
            target = routing.ALIASES.get(target)  # Renamed by this draft as well.
        # Subscription nodes are not listed in the profile; any other exit has to be a member still.
        listed = target in (group.get('proxies') or []) or group.get('include-all') or group.get('include-all-proxies')
        if target and (listed or target not in known):
            result[group['name']] = target
    return result


def edit_exit_note(config, edit):
    node = next((n for n in config.get('proxies', []) if n.get('name') == edit['name']), None)
    if node is None:
        raise ValueError('请选择已有出口')
    note = edit['note'].strip()
    if note:
        node[routing.EXIT_NOTE] = note
    else:
        node.pop(routing.EXIT_NOTE, None)


def rule_lists(config):
    """The top-level rules and every sub-rule body, as the lists stored in the config."""
    return [config['rules'] if isinstance(config.get('rules'), list) else [],
            *(rules for rules in (config.get('sub-rules') or {}).values() if isinstance(rules, list))]


def rule_target(rule):
    """The policy a rule sends traffic to, or None for SUB-RULE dispatch entries."""
    fields, index = routing.policy_slot(rule)
    if fields[0].strip().upper() == 'SUB-RULE' or not index:
        return None
    return fields[index].strip()


def transport_users(config, name):
    return [entry.get('name', '') for entry in [*(config.get('proxies') or []), *(config.get('proxy-groups') or []),
                                                *(config.get('listeners') or []),
                                                *(config.get('proxy-providers') or {}).values(),
                                                *(config.get('rule-providers') or {}).values()]
            if isinstance(entry, dict) and any(options.get(key) == name for options in (entry, entry.get('override') or {})
                                               for key in ('dialer-proxy', 'proxy'))]


def remove_exit(config, name):
    nodes = config.get('proxies') or []
    node = next((n for n in nodes if isinstance(n, dict) and n.get('name') == name and n.get('type') in EDITABLE_TYPES), None)
    if node is None:
        raise ValueError('出口已变化，请重新打开')
    devices = [row['ip'] for row in bindings(config) if row['target'] == name]
    if devices:
        raise ValueError('这些设备仍在使用该出口，请先修改设备出口：' + '、'.join(devices))
    if any(rule_target(rule) == name for rules in rule_lists(config) for rule in rules):
        raise ValueError('分流规则仍在使用该出口，请先修改相关规则')
    for group in config.get('proxy-groups') or []:
        members = group.get('proxies') or []
        if name not in members:
            continue
        if group['name'] != routing.AI and routing.chosen_exit(group) == name:
            raise ValueError(f'分组「{group["name"]}」的出口是它，请先为分组换一个出口')
        group['proxies'] = [member for member in members if member != name]
        if group.get('default-selected') == name:
            group.pop('default-selected')
    users = [user for user in transport_users(config, name) if user != name]
    if users:
        raise ValueError('以下配置通过该出口连接，请先修改：' + '、'.join(users))
    nodes.remove(node)
    if routing.policy_in_use(config, name):
        raise ValueError('配置中仍有引用该出口的项目，请在 YAML 中检查后再删除')


def edit_exit(config, edit):
    if edit.get('remove'):
        remove_exit(config, edit['original'])
        return
    name = edit['name'].strip()
    old = edit.get('original')
    protocol = edit['type']
    server = edit['server'].strip()
    port = int(edit['port'])
    if not name or re.search(r'[,\r\n]', name) or name in BUILTINS:
        raise ValueError('请使用有效的出口名称，名称中不能包含逗号或换行')
    if protocol not in EDITABLE_TYPES or not server or not 1 <= port <= 65535:
        raise ValueError('请检查协议、服务器和端口')
    if old != name and name in policy_names(config):
        raise ValueError('出口名称已被节点或代理组使用')
    nodes = config.setdefault('proxies', [])
    if old is None:
        node = {}
        nodes.append(node)
    else:
        node = next(n for n in nodes if n['name'] == old and n['type'] in EDITABLE_TYPES)
        if old != name:
            rename_policy(config, old, name)
    node.update(name=name, type=protocol, server=server, port=port)
    if 'note' in edit:
        edit_exit_note(config, edit)
    for key in ('username', 'password', 'dialer-proxy'):
        value = edit.get(key, '')
        if key == 'dialer-proxy' and value and value == name:
            raise ValueError('前置代理不能选择出口自身')
        # HTTP and HTTPS exits saved from the editor always use the relay.
        if key == 'dialer-proxy' and protocol == 'http':
            if value not in ('', routing.RELAY):
                raise ValueError('HTTP 出口必须先经过机场节点，前置代理只能是「' + routing.RELAY + '」')
            value = routing.RELAY
        if value:
            node[key] = value
        elif key in node:
            del node[key]
    if edit.get('tls') or 'tls' in node:
        node['tls'] = bool(edit.get('tls'))
    if edit.get('deviceExit'):
        groups = config.setdefault('proxy-groups', [])
        pool = next((g for g in groups if g['name'] == routing.AI), None)
        if pool is None:
            if routing.AI in policy_names(config):
                raise ValueError('AI 分组的名称已被节点占用')
            pool = {'name': routing.AI, 'type': 'select', 'proxies': []}
            groups.append(pool)
        members = pool.setdefault('proxies', [])
        if name not in members:
            members.append(name)
    if 'groups' in edit:
        for group in config.get('proxy-groups', []):
            members = group.get('proxies', [])
            if group['name'] in edit['groups'] and name not in members:
                group['proxies'] = [*members, name]
            elif group['name'] not in edit['groups'] and name in members:
                group['proxies'] = [member for member in members if member != name]


DOMAIN_TYPES = ('DOMAIN', 'DOMAIN-SUFFIX', 'DOMAIN-KEYWORD', 'DOMAIN-WILDCARD')
# Rules from here on match by address; domain rules belong before them so a
# domain decision never waits on DNS resolution.
ADDRESS_RULES = ('GEOIP', 'IP-CIDR', 'IP-CIDR6', 'IP-SUFFIX', 'IP-ASN', 'SRC-GEOIP', 'MATCH')


def domain_operand(text, kind):
    value = text.strip()
    if kind != 'DOMAIN-KEYWORD':
        value = value.lower()
        if '://' in value:
            value = urlsplit(value).hostname or ''
        value = value.split('/', 1)[0].rsplit(':', 1)[0] if value.count(':') == 1 else value.split('/', 1)[0]
        if kind == 'DOMAIN-SUFFIX':
            value = value.removeprefix('+.').removeprefix('*.').lstrip('.')
        value = value.rstrip('.')
    if not value or re.search(r'[\s,()/]', value):
        raise ValueError(f'请填写有效的域名：{text.strip()}')
    return value


def by_address(config, rule):
    """Whether a rule matches addresses rather than sites."""
    kind, operand, *_ = [field.strip() for field in rule.split(',')] + ['']
    if kind.upper() == 'RULE-SET':
        return ((config.get('rule-providers') or {}).get(operand) or {}).get('behavior') == 'ipcidr'
    return kind.upper() in ADDRESS_RULES


def looks_up(config, rule):
    """Whether a rule needs the addresses of public sites, so that it can decide on a site itself."""
    kind, operand, *flags = [field.strip() for field in rule.split(',')] + ['']
    if not by_address(config, rule) or 'no-resolve' in flags:
        return False
    if kind.upper() in ('GEOIP', 'RULE-SET'):
        return not re.match(r'(?:geoip[-_])?(?:private|lan)', operand.lower())
    try:
        network = ipaddress.ip_network(operand, strict=False)
    except ValueError:
        return True
    return network.is_global and not network.is_multicast


def covers(rule, domains):
    """Whether a domain rule decides on one of these domains."""
    kind, operand, *_ = [field.strip().lower() for field in rule.split(',')] + ['']
    if kind == 'domain-suffix':
        return any(('.' + domain).endswith('.' + operand.lstrip('+.')) for domain in domains)
    return kind == 'domain' and operand in domains or kind == 'domain-keyword' and any(operand in domain for domain in domains)


def group_insert_position(config, group, before=(), domains=(), general=False):
    """Rules for a group's sites follow its others, but come before any rule that would decide on them first."""
    rules = config.get('rules') or []
    start = max((row['end'] for row in binding_blocks(config)), default=0)

    def decides(rule):
        name, file = rule_sets.source(config, rule)
        return (name in before or file in before or not general and rule_sets.is_general(file)
                or rule_target(rule) != group and covers(rule, domains))
    limit = next((index for index in range(start, len(rules)) if decides(rules[index])), len(rules))
    own = [index for index in range(start, limit) if rule_target(rules[index]) == group and not by_address(config, rules[index])]
    if own:
        return own[-1] + 1
    return next((index for index in range(start, limit) if looks_up(config, rules[index])), limit)


def add_domains(config, group, texts, kind='DOMAIN-SUFFIX'):
    """Send each listed domain to a group; existing entries for that group are kept once."""
    if kind not in DOMAIN_TYPES:
        raise ValueError('请选择域名匹配方式')
    if group not in {g.get('name') for g in config.get('proxy-groups') or []}:
        raise ValueError('分组已变化，请重新打开')
    if isinstance(texts, str):
        texts = [texts]
    values = [domain_operand(part, kind) for text in texts for part in re.split(r'[\s,，;；]+', str(text)) if part.strip()]
    if not values:
        raise ValueError('请至少填写一个域名')
    rules = config.setdefault('rules', [])
    existing = set()
    for rule in rules:
        fields = rule.split(',')
        if rule_target(rule) == group and len(fields) > 2:
            existing.add((fields[0].strip().upper(), fields[1].strip().lower()))
    added = [f'{kind},{value},{group}' for value in dict.fromkeys(values) if (kind, value.lower()) not in existing]
    position = group_insert_position(config, group, domains=values if kind in ('DOMAIN', 'DOMAIN-SUFFIX') else ())
    rules[position:position] = added
    return len(added)


def remove_group(config, name):
    if name in routing.REQUIRED:
        raise ValueError('内置分组不能删除')
    groups = config.get('proxy-groups') or []
    group = next((g for g in groups if g.get('name') == name), None)
    if group is None:
        raise ValueError('分组已变化，请重新打开')
    users = [g['name'] for g in groups if g is not group and routing.chosen_exit(g) == name]
    if users:
        raise ValueError('这些分组的出口是它，请先修改：' + '、'.join(users))
    users = transport_users(config, name)
    if users:
        raise ValueError('以下配置通过该分组连接，请先修改：' + '、'.join(users))
    used = set()
    for rules in rule_lists(config):
        kept = []
        for rule in rules:
            if rule_target(rule) != name:
                kept.append(rule)
                continue
            kind = rule.split(',', 1)[0].strip().upper()
            if kind == 'MATCH':
                raise ValueError('兜底规则使用了该分组，请先修改兜底出口')
            if kind == 'RULE-SET':
                used.add(rule.split(',')[1].strip())
        rules[:] = kept
    for other in groups:
        if name in (other.get('proxies') or []):
            other['proxies'] = [member for member in other['proxies'] if member != name]
    groups.remove(group)
    disabled = [n for n in config.get(routing.DISABLED, []) if n != name]
    if disabled:
        config[routing.DISABLED] = disabled
    else:
        config.pop(routing.DISABLED, None)
    exclusions = config.get(routing.DOMAIN_EXCLUSIONS)
    if isinstance(exclusions, dict):
        exclusions.pop(name, None)
        if not exclusions:
            config.pop(routing.DOMAIN_EXCLUSIONS)
    # Drop rule sets that only this group used; shared sets stay in place.
    providers = config.get('rule-providers') or {}
    for provider in used:
        if provider in providers and not rule_sets.in_use(config, provider):
            del providers[provider]
    if routing.policy_in_use(config, name):
        raise ValueError('配置中仍有引用该分组的项目，请在 YAML 中检查后再删除')


def edit_group(config, edit):
    if edit.get('remove'):
        remove_group(config, edit['original'])
        return
    groups = config.setdefault('proxy-groups', [])
    name, original = edit['name'].strip(), edit.get('original')
    if not name or ',' in name or (name != original and name in set(policy_names(config)) | BUILTINS):
        raise ValueError('请输入唯一的策略组名称')
    if name in routing.ALIASES:
        raise ValueError(f'「{name}」是网关内置分组以前的名称，请换一个名称')
    group = next((g for g in groups if g.get('name') == original), None) if original else {}
    if original in routing.REQUIRED and name != original:
        raise ValueError('固定策略组必须保留原名')
    if group is None:
        raise ValueError('策略组已变化，请重新打开')
    # A rename alone keeps the type and members.
    members = edit['proxies'] if 'proxies' in edit else group.get('proxies') or []
    providers = edit['use'] if 'use' in edit else group.get('use') or []
    if original == routing.AI:
        removed = set(routing.exits(config)) - set(members)
        if any(r['target'] in removed for r in bindings(config)):
            raise ValueError('请先为使用该出口的设备更换绑定')

    if name in members or (original and original in members):
        raise ValueError('策略组不能包含自身')
    if original and name != original:
        running = running_exits(config, [original])
        rename_policy(config, original, name)
        if running:
            group['default-selected'] = running[original]
    if not original:
        # The group of unmatched traffic stays last, as its rule does.
        last = routing.default_policy(config)
        groups.insert(next((i for i, g in enumerate(groups) if g['name'] == last and last not in routing.REQUIRED), len(groups)), group)
    elif members[:1] != (group.get('proxies') or [])[:1]:
        # A request that puts another member first makes it the exit.
        group.pop('default-selected', None)
    group.update(name=name, type=edit.get('type') or group.get('type', 'select'))
    for key, items in [('proxies', members), ('use', providers)]:
        if items:
            group[key] = items
        else:
            group.pop(key, None)


def reachable(config, start):
    """A group and everything it can select through its members."""
    groups = {g['name']: g for g in config['proxy-groups']}
    nodes = [n['name'] for n in config.get('proxies') or [] if n.get('name')]
    found, pending = set(), [start]
    while pending:
        name = pending.pop()
        if name in found:
            continue
        found.add(name)
        group = groups.get(name) or {}
        pending += group.get('proxies') or []
        if group.get('include-all') or group.get('include-all-proxies'):
            pending += nodes
    return found


def require_relay(config, node):
    """A group reaches a relay exit through a subscription node, never directly."""
    if node.get('dialer-proxy') not in (None, '', 'DIRECT'):
        return
    if node['type'] != 'http' or routing.RELAY not in policy_names(config):
        raise ValueError(f'中转出口「{node["name"]}」没有经过机场节点，请先在「中转出口」中把它的前置代理设为机场节点')
    node['dialer-proxy'] = routing.RELAY


def add_auto_group(config):
    if not config.get('proxy-providers'):
        raise ValueError('自动选择需要机场节点，请先添加订阅地址')
    config['proxy-groups'].append({'name': routing.AUTO, 'type': 'url-test', 'use': list(config['proxy-providers']),
                                   'url': 'https://www.gstatic.com/generate_204', 'interval': 300, 'tolerance': 50})


def edit_group_exit(config, edit):
    """Choose a group's exit: an automatic group, a relay exit, a subscription node or another policy."""
    name, target = edit['group'], edit['target'].strip()
    group = next((g for g in config.get('proxy-groups') or [] if g.get('name') == name), None)
    if group is None or not target:
        raise ValueError('分组已变化，请重新打开')
    if group.get('type') != 'select':
        raise ValueError('这个分组由 Clash 自动选择出口，不能手动指定')
    node = next((n for n in config.get('proxies') or [] if n.get('name') == target), None)
    relay_exit = bool(node) and node.get('type') in EDITABLE_TYPES
    if name == routing.RELAY and (relay_exit or target in BUILTIN_EXITS):
        raise ValueError('中转出口先经过的只能是机场节点')
    if relay_exit:
        require_relay(config, node)
    if group is routing.pool(config):
        routing.set_default(config, target)
        return
    if target == routing.AUTO and target not in policy_names(config):
        add_auto_group(config)
    groups = {g['name']: g for g in config['proxy-groups']}
    # Relay exits connect through the relay, so it cannot use a group that holds one.
    loops = {name} | ({n['name'] for n in config.get('proxies') or [] if n.get('type') in EDITABLE_TYPES}
                      if name == routing.RELAY else set())
    if target in groups and loops & reachable(config, target):
        raise ValueError(f'「{target}」会绕回「{name}」，请选择其他出口')
    members = list(group.get('proxies') or [])
    if group.pop('x-gateway-empty-subscription', False) and members == ['REJECT']:
        members = []
    if node or target in groups or target in BUILTIN_EXITS:
        listed = node and (group.get('include-all') or group.get('include-all-proxies'))
        if target not in members and not listed:
            members.append(target)
    elif not any(group.get(key) for key in ('use', 'include-all', 'include-all-providers')):
        raise ValueError('这个分组没有机场节点，请先添加订阅地址')
    elif members[:1] == ['DIRECT']:
        # Mihomo falls back to the first member when a node leaves the subscription.
        spare = next((n for n in [g['name'] for g in config['proxy-groups'] if g.get('type') in routing.AUTO_TYPES] + [routing.RELAY]
                      if n in groups and name not in reachable(config, n)), None)
        members = [spare, *[member for member in members if member != spare]] if spare else members
    if members:
        group['proxies'] = members
    else:
        group.pop('proxies', None)
    group['default-selected'] = target


def edit_binding(config, edit):
    rows = list(bindings(config))
    previous = next((r for r in rows if r['id'] == edit.get('id')), None)
    if edit.get('id') is not None and previous is None:
        raise ValueError('该网段绑定已变化，请重新选择')
    rules = config.setdefault('rules', [])
    notes = config.get(routing.NOTES, {})
    old_note = notes.pop(previous['ip'], '') if previous else ''
    subs = config.get('sub-rules') or {}
    old_key = previous['sub'] if previous else None
    if edit.get('remove'):
        if previous is None:
            raise ValueError('请选择要移除的网段绑定')
        del rules[previous['id']:previous['end']]
    else:
        first, last = address_range(edit['ip'])
        label = range_label(first, last)
        target = edit['target']
        if config.get('mode', 'rule').lower() != 'rule':
            raise ValueError('请先在配置项中将运行模式设为 rule')
        if target not in routing.exits(config):
            raise ValueError('请选择「中转出口」中的出口')
        if any(row['ip'] == label and row != previous for row in rows):
            raise ValueError('这个网段已有绑定，请编辑原绑定')
        note = str(edit.get('note', old_note)).strip()
        if note:
            notes[label] = note
        if not previous or (previous['ip'], previous['target']) != (label, target):
            body = subs[old_key][:-1] if old_key else ([] if previous else PRIVATE_RULES)
            guarded = previous['reject'] if previous else True
            # Keep shared legacy sub-rules and their original exceptions intact.
            key = 'Gateway-Range-' + hashlib.sha256(f'{label} {target}'.encode()).hexdigest()[:16]
            desired = [*body, f'MATCH,{target}']
            while key in subs and subs[key] != desired:
                key += '_'
            subs[key] = desired
            config['sub-rules'] = subs
            new_rules = []
            for net in ipaddress.summarize_address_range(first, last):
                new_rules.append(f'SUB-RULE,(SRC-IP-CIDR,{net}),{key}')
                if guarded:
                    new_rules.append(f'SRC-IP-CIDR,{net},REJECT')
            # Device exits take priority over every other rule, and a single
            # device over a range that contains it.
            inside = [row['end'] for row in rows if row['first'].version == first.version
                      and first <= row['first'] and row['last'] <= last]
            start = previous['id'] if previous else max(inside, default=0)
            stop = previous['end'] if previous else start
            rules[start:stop] = new_rules
    if notes:
        config[routing.NOTES] = notes
    else:
        config.pop(routing.NOTES, None)
    if old_key and old_key.startswith('Gateway-Range-'):
        references = [*rules, *(r for group in subs.values() for r in group)]
        if not any(r.startswith('SUB-RULE,') and r.rsplit(',', 1)[-1].strip() == old_key for r in references):
            del subs[old_key]


def edit_option(config, edit):
    path = edit['path']
    root = path[0]
    fixed = legacy.NETWORK_OWNED.get(root)
    if root == 'hosts':
        fixed = (state.settings()['domain'],)
    protected = root in legacy.GATEWAY_KEYS and fixed is None
    if fixed:
        protected = (root in config or edit.get('value') != {}) if len(path) == 1 else path[1] in fixed
    if protected:
        raise ValueError('此配置由网关管理')
    parent = config
    for part in path[:-1]:
        # An imported YAML document can alias the same map/list in multiple places.
        # Copy only this branch so that an edit stays local to the selected path.
        child = parent[part].copy()
        parent[part] = child
        parent = child
    key, action = path[-1], edit['action']
    if action == 'remove':
        del parent[key]
    elif isinstance(parent, list):
        if action == 'add':
            parent.insert(key, edit['value'])
        else:
            previous = parent.pop(key)
            parent.insert(edit.get('position', key), previous if action == 'move' else edit['value'])
    else:
        if action == 'add' and key in parent:
            raise ValueError('这个配置项已存在')
        value = edit['value']
        if len(path) == 3 and root in ('proxies', 'proxy-groups') and key == 'name':
            old = parent.get(key)
            if not isinstance(value, str) or not value.strip() or ',' in value:
                raise ValueError('请输入有效的代理名称')
            if old != value:
                if value in policy_names(config) or value in BUILTINS:
                    raise ValueError('代理名称已被使用')
                if old:
                    rename_policy(config, old, value)
        parent[key] = value


def edit_rule(config, edit):
    path = edit['path']
    parent = config
    for part in path[:-1]:
        parent = parent[part]
    rules = parent.setdefault(path[-1], [])
    index = edit.get('index')
    if edit.get('remove'):
        edit_option(config, {'path': [*path, index], 'action': 'remove'})
        return
    kind = edit['type'].strip().upper()
    operand = edit['operand'].strip()
    payload = path[0] == 'rule-providers'
    behavior = config['rule-providers'][path[1]].get('behavior', 'classical') if payload else None
    if not kind or kind != 'MATCH' and not operand:
        raise ValueError('请填写匹配条件')
    if kind in ('DOMAIN', 'DOMAIN-SUFFIX', 'DOMAIN-WILDCARD') and re.search(r'[/\s,]', operand):
        raise ValueError('请填写域名，去掉协议、路径和空格')
    if kind in ('IP-CIDR', 'IP-CIDR6') or behavior == 'ipcidr':
        try:
            net = ipaddress.ip_network(operand, strict=False)
        except ValueError:
            raise ValueError('请输入有效的 IP 地址或 CIDR 网段') from None
        if kind == 'IP-CIDR6' and net.version != 6:
            raise ValueError('请输入 IPv6 地址或网段')
        operand = str(net)
    if behavior in ('domain', 'ipcidr'):
        value = operand
    else:
        parts = [kind]
        if kind != 'MATCH':
            parts.append(operand)
        if not payload:
            target = edit['target'].strip()
            if not target or ',' in target:
                raise ValueError('请选择规则策略')
            parts.append(target)
        parts.extend(edit.get('flags', []))
        value = ','.join(parts)
    position = int(edit['position']) - 1
    if not 0 <= position < len(rules) + (index is None):
        raise ValueError('规则顺序超出范围')
    edit_option(config, {'path': [*path, position if index is None else index],
                         'action': 'add' if index is None else 'set', 'value': value, 'position': position})


def edit_subscribed_domain(config, edit):
    group, provider = edit['target'], edit['provider']
    scope = config
    for part in edit['path']:
        scope = scope[part]
    parts, pos = routing.policy_slot(scope[edit['index']])
    if pos != 2 or [p.strip() for p in parts[:3]] != ['RULE-SET', provider, group]:
        raise ValueError('规则集引用已变化，请重新打开')
    if not edit.get('remove') and (edit['type'], edit['operand'].strip()) == (edit['originalType'], edit['originalDomain']):
        return
    group_domains.exclude(config, group, provider, edit['originalType'], edit['originalDomain'])
    if edit.get('remove'):
        return
    # A shared provider may be used in multiple scopes. Apply the local replacement at
    # each reference for this group, without changing the provider or other policies.
    scopes = [(['rules'], config.get('rules', []))]
    scopes += [(['sub-rules', key], rules) for key, rules in (config.get('sub-rules') or {}).items()]
    for path, rules in scopes:
        for index in reversed(range(len(rules))):
            parts, pos = routing.policy_slot(rules[index])
            if pos == 2 and [p.strip() for p in parts[:3]] == ['RULE-SET', provider, group]:
                edit_rule(config, dict(edit, path=path, index=None, position=index + 1))


def draft(data):
    text = data['content']
    if len(text.encode()) > 2 * 1024 * 1024:
        raise ValueError('配置文件超过 2 MB')
    try:
        config = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, 'problem_mark', None)
        where = f'（第 {mark.line + 1} 行）' if mark else ''
        raise ValueError(f'YAML 格式有误{where}') from None
    if not isinstance(config, dict):
        raise ValueError('请填写 Clash YAML 配置')
    routing.fill_empty_sections(config)
    original = deepcopy(config)
    former = set(routing.ALIASES).intersection(policy_names(config))
    migrate_groups(config, None if data.get('upload') else running_exits(config, former | {routing.AI} if former else ()))
    routing.merge_subscription_nodes(config)
    if data.get('upload'):
        legacy.preserve_gateway_settings(config, state.config())
        return {'content': yaml.safe_dump(config, allow_unicode=True, sort_keys=False), 'model': model(config)}
    if 'domainPage' in data:
        return group_domains.domain_page(config, data['domainPage'])
    edit = data.get('edit')
    if not edit:
        result = {'model': model(config)}
        if config != original:
            result['content'] = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
        return result
    if edit['kind'] == 'default-exit':
        routing.set_default(config, edit['target'])
        return {'model': model(config), 'content': yaml.safe_dump(config, allow_unicode=True, sort_keys=False)}
    change = {'provider': edit_provider, 'exit': edit_exit, 'note': edit_exit_note, 'binding': edit_binding,
              'option': edit_option, 'rule': edit_rule, 'subscription-domain': edit_subscribed_domain, 'group': edit_group, 'toggle-group': lambda cfg, e: routing.toggle(cfg, e['name'], e['enabled']),
              'group-exit': edit_group_exit, 'bindings-first': lift_bindings,
              'domains': lambda cfg, e: add_domains(cfg, e['group'], e['domains'], e.get('type') or 'DOMAIN-SUFFIX'),
              'rule-set': lambda cfg, e: rule_sets.add(cfg, e['group'], e['links'], e.get('behavior') or '',
                                                       e.get('before') or (), group_insert_position),
              'rule-set-edit': lambda cfg, e: rule_sets.edit(cfg, e['name'], e),
              'rule-set-remove': lambda cfg, e: rule_sets.remove(cfg, e['group'], e['name'])}[edit['kind']]
    note = change(config, edit)
    if edit['kind'] in ('group', 'exit', 'group-exit'):
        routing.merge_subscription_nodes(config)
    if config != original:
        text = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
    return {'model': model(config), 'content': text, **({'notice': note} if note and isinstance(note, str) else {})}
