"""What the running Mihomo core reports: selections, subscription nodes and rule sets."""
import json

import legacy


def read(path):
    try:
        value = json.loads(legacy.controller_request(path))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def groups():
    """Selections of the running groups, or nothing while the core is unavailable."""
    try:
        return legacy.live_groups()
    except (OSError, ValueError):
        return {}


def delay(proxy):
    """Latest measured latency in milliseconds: 0 after a failed test, None when never tested."""
    tests = [*(proxy.get('history') or [])]
    for extra in (proxy.get('extra') or {}).values():
        tests += extra.get('history') or []
    latest = max(tests, key=lambda test: test.get('time', ''), default=None)
    return latest.get('delay') if latest else None


def rule_sets():
    try:
        return legacy.live_rule_sets()
    except (OSError, ValueError):
        return {}


def snapshot():
    proxies = read('/proxies').get('proxies')
    proxies = proxies if isinstance(proxies, dict) else {}
    # A "Compatible" provider only wraps the members already listed in a group.
    sources = {name: source for name, source in (read('/providers/proxies').get('providers') or {}).items()
               if source.get('vehicleType') != 'Compatible'}
    nodes = {}
    for source, info in sources.items():
        for node in info.get('proxies') or []:
            nodes.setdefault(node['name'], {'name': node['name'], 'provider': source, 'delay': delay(node)})
    return {
        'available': bool(proxies),
        'groups': legacy.selections(proxies),
        'delays': {name: delay(proxy) for name, proxy in proxies.items() if 'all' not in proxy},
        'nodes': list(nodes.values()),
        'ruleSets': rule_sets(),
    }
