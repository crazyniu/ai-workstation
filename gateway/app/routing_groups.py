"""Device exits and optional service groups in the editable Clash profile."""

import hashlib

AI = '🤖 AI'
# The AI selector's previous name. Opening a profile in the editor renames it; until
# that draft is applied, the running profile keeps working under this name.
FORMER_AI = '🤖 PROXY'
RELAY = '🔗 PROXY-RELAY'
AUTO = '⚡ AUTO'
AUTO_TYPES = ('url-test', 'fallback', 'load-balance')
NOTES = 'x-gateway-ip-notes'
DISABLED = 'x-gateway-disabled-groups'
DOMAIN_EXCLUSIONS = 'x-gateway-domain-exclusions'
EXIT_NOTE = 'x-gateway-note'
REQUIRED = (AI, FORMER_AI, RELAY)
SUBSCRIPTION_INFO_FILTER = (
    r'(?i)免费|流量|到期|过期|過期|有效期|套餐|重置|更新订阅|更新訂閱|'
    r'\b(?:expire[sd]?|expiration|traffic[ _-]*(?:left|remaining)|remaining[ _-]*(?:traffic|data))\b'
)
ALIASES = {name: RELAY for name in ('AI-RELAY', '🔗 AI-RELAY', 'Proxy-Reply', 'PROXY-RELAY')}
ALIASES.update({name: AI for name in (FORMER_AI, 'AI', 'Proxy', 'PROXY')})


SECTIONS = {'proxies': list, 'proxy-groups': list, 'rules': list,
            'sub-rules': dict, 'proxy-providers': dict, 'rule-providers': dict}


def fill_empty_sections(config):
    """Mihomo reads a present but empty section key as an empty list or map."""
    for key, kind in SECTIONS.items():
        if key in config and config[key] is None:
            config[key] = kind()
    return config


def policy_slot(rule):
    fields = rule.split(',')
    index = len(fields) - 1
    while index > 1 and fields[index].strip() in ('no-resolve', 'src', 'dst'):
        index -= 1
    return fields, index


def provider_cache(name):
    return './providers/' + hashlib.sha256(name.encode()).hexdigest()[:16] + '.yaml'


def policy_in_use(config, name):
    groups = config.get('proxy-groups') or []
    if any(name in (g.get('proxies') or []) or g.get('default-selected') == name for g in groups):
        return True
    rulesets = [config.get('rules') or [], *(config.get('sub-rules') or {}).values()]
    for rules in rulesets:
        for rule in rules:
            fields, index = policy_slot(rule)
            if fields[0].strip().upper() != 'SUB-RULE' and fields[index].strip() == name:
                return True
    for entry in [*(config.get('proxies') or []), *(config.get('listeners') or []),
                  *(config.get('proxy-providers') or {}).values(), *(config.get('rule-providers') or {}).values()]:
        for options in (entry, entry.get('override') or {}):
            if options.get('proxy') == name or options.get('dialer-proxy') == name:
                return True
    return name in (config.get(DISABLED) or []) or name in (config.get(DOMAIN_EXCLUSIONS) or {})


def restrict_ai_pool(config, providers):
    group = pool(config)
    if not group:
        return
    groups = config['proxy-groups']
    static = {node['name'] for node in (config.get('proxies') or [])}
    has_relay = RELAY in static or any(g['name'] == RELAY for g in groups)
    members = [name for name in (group.get('proxies') or []) if name in static or (name == RELAY and has_relay)]
    if not has_relay:
        relay = {'name': RELAY, 'type': 'select'}
        if not providers:
            relay.update({'proxies': ['REJECT'], 'x-gateway-empty-subscription': True})
        groups.append(relay)
        has_relay = True
    if has_relay and RELAY not in members:
        members.append(RELAY)
    group['proxies'] = members
    for key in ('use', 'include-all', 'include-all-providers', 'include-all-proxies', 'x-gateway-empty-subscription'):
        group.pop(key, None)
    if group.get('default-selected') not in members:
        group.pop('default-selected', None)


def merge_subscription_nodes(config, removed=()):
    providers = config.get('proxy-providers') or {}
    groups = config.get('proxy-groups') or []
    # The AI selector keeps only exits and its relay. Drop other members first,
    # so a legacy selector listed only there is not mistaken for one in use.
    restrict_ai_pool(config, providers)
    # Recognize the exact selector and cache path created by the previous editor.
    # A selector used by another policy must retain its name and references.
    for group in list(groups):
        name = group['name']
        if (name in providers and name not in REQUIRED and group == {'name': name, 'type': 'select', 'use': [name]}
                and providers[name].get('path') == provider_cache(name) and not policy_in_use(config, name)):
            groups.remove(group)
    if not groups and providers:
        groups = [{'name': AI, 'type': 'select'}]
        config['proxy-groups'] = groups

    restrict_ai_pool(config, providers)
    if not providers and not removed:
        return

    for provider in providers.values():
        current = provider.get('exclude-filter') or ''
        filters = current.split('`') if current else []
        if SUBSCRIPTION_INFO_FILTER not in filters:
            provider['exclude-filter'] = '`'.join([*filters, SUBSCRIPTION_INFO_FILTER])

    sources, ai = list(providers), pool(config)
    for group in groups:
        if group is ai:
            continue
        if group['type'] not in ('select', 'url-test', 'fallback', 'load-balance'):
            if removed and group.get('use'):
                group['use'] = [name for name in group['use'] if name not in removed]
            continue
        if group.pop('include-all', False):
            group['include-all-proxies'] = True
        group.pop('include-all-providers', None)
        if sources:
            group['use'] = sources.copy()
            if group.pop('x-gateway-empty-subscription', False) and group.get('proxies') == ['REJECT']:
                del group['proxies']
        else:
            group.pop('use', None)
            if not group.get('proxies') and not group.get('include-all-proxies'):
                group['proxies'] = ['REJECT']
                group['x-gateway-empty-subscription'] = True


def pool(config):
    groups = {g['name']: g for g in config.get('proxy-groups') or []}
    # A profile from before the rename may hold an unrelated group under the new name.
    return groups.get(FORMER_AI) or groups.get(AI) or {}


def set_default(config, target):
    group = pool(config)
    if group.get('type') != 'select':
        raise ValueError('AI 分组需要使用 select（手动选择）类型')
    if target not in group.get('proxies', []):
        raise ValueError('请选择 AI 分组内的出口')
    group['default-selected'] = target


def chosen_exit(group):
    """What a selector uses unless another exit was picked in the Clash panel."""
    members = group.get('proxies') or []
    return group.get('default-selected') or (members[0] if members else '')


def changed_exits(config, installed):
    """Selectors whose saved exit differs from the installed profile, by group name."""
    def saved(value):
        return {g['name']: g.get('default-selected') for g in value.get('proxy-groups') or []
                if isinstance(g, dict) and g.get('name') and g.get('type') == 'select'}
    before = saved(installed)
    return {name: target for name, target in saved(config).items() if target and target != before.get(name)}


def exits(config):
    group = pool(config)
    nodes = {n['name'] for n in config.get('proxies', []) if n.get('name')}
    return [name for name in group.get('proxies', []) if name in nodes]


def default_policy(config):
    for rule in config.get('rules', []):
        fields, i = policy_slot(rule)
        if i and fields[0].strip().upper() == 'MATCH':
            return fields[i].strip()
    return ''


def toggle(config, name, enabled):
    if name in REQUIRED or name not in {g['name'] for g in config.get('proxy-groups', [])}:
        raise ValueError('请选择可选策略组')
    if not enabled and not default_policy(config):
        raise ValueError('请先添加 MATCH 默认分流规则')
    disabled = [n for n in config.get(DISABLED, []) if n != name]
    if not enabled:
        disabled.append(name)
    if disabled:
        config[DISABLED] = disabled
    else:
        config.pop(DISABLED, None)


def apply_switches(config):
    """Keep definitions for re-enabling and for explicit transport dependencies."""
    config.pop(NOTES, None)
    for node in config.get('proxies', []):
        node.pop(EXIT_NOTE, None)
    excludes = config.pop(DOMAIN_EXCLUSIONS, {})
    if excludes:
        for rules in [config.get('rules', []), *(config.get('sub-rules') or {}).values()]:
            for index, rule in enumerate(rules):
                parts, pos = policy_slot(rule)
                if parts[0].upper() != 'RULE-SET' or pos != 2:
                    continue
                target = parts[pos].strip()
                exceptions = excludes.get(target, {}).get(parts[1].strip(), [])
                if exceptions:
                    original = ','.join(parts[:pos] + parts[pos + 1:])
                    conditions = ','.join([f'({original})', *[f'(NOT,(({r})))' for r in exceptions]])
                    rules[index] = f'AND,({conditions}),{target}'
    disabled = set(config.pop(DISABLED, [])) - set(REQUIRED)
    if not disabled:
        return
    default = default_policy(config)
    if not default:
        raise ValueError('关闭分组需要 MATCH 默认分流规则')
    for group in config.get('proxy-groups', []):
        if group['name'] in disabled:
            group['hidden'] = True
        # Hide switched-off choices in selection menus. A group whose only
        # member is a transport dependency still needs that member to function.
        members = group.get('proxies', [])
        keep = [member for member in members if member not in disabled]
        if keep and len(keep) != len(members):
            group['proxies'] = keep
    for rules in [config.get('rules', []), *(config.get('sub-rules') or {}).values()]:
        for index, rule in enumerate(rules):
            fields, i = policy_slot(rule)
            if i and fields[0].strip().upper() != 'SUB-RULE' and fields[i].strip() in disabled:
                fields[i] = default
                rules[index] = ','.join(fields)
