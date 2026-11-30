"""Exits and rule sets of groups: draft edits, switching the running core and first downloads."""
import json
from pathlib import Path
import urllib.error
from unittest.mock import Mock, patch
from urllib.parse import unquote

import yaml

from test_backend import DataTest
import clash_live
import egress
import legacy
import proxy_editor
import routing_groups as routing
import rule_sets
import state

PINTEREST = 'https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/meta/geo/geosite/pinterest.list'
SNIPPET = f"""
  pinterest:
    type: http
    behavior: domain
    format: text
    url: {PINTEREST}
    path: ./ruleset/pinterest.list
    interval: 86400
"""


class Core:
    """Stands in for the Mihomo controller."""

    def __init__(self, groups=None, sets=None, connections=(), refuses=(), on_reload=None):
        self.groups = {name: {'type': 'Selector', 'now': now, 'all': members} for name, (now, members) in (groups or {}).items()}
        self.sets, self.connections, self.refuses, self.on_reload = sets or {}, list(connections), refuses, on_reload
        self.calls = []

    def __call__(self, path, method='GET', body=None, timeout=5):
        self.calls.append((method, unquote(path)))
        if method == 'PUT' and path.startswith('/proxies/'):
            if body['name'] in self.refuses:
                raise OSError('refused')
            self.groups[unquote(path.removeprefix('/proxies/'))]['now'] = body['name']
        elif path.startswith('/configs'):
            if self.on_reload:
                self.on_reload()
        elif path == '/proxies':
            return json.dumps({'proxies': self.groups}).encode()
        elif path == '/connections':
            return json.dumps({'connections': self.connections}).encode()
        elif path == '/providers/rules':
            return json.dumps({'providers': self.sets}).encode()
        return b'{"proxies": [{"name": "HK 01"}]}'

    def changes(self):
        return [call for call in self.calls if call[0] != 'GET']

    def now(self):
        return {name: group['now'] for name, group in self.groups.items()}


class ProfileTest(DataTest):
    def profile(self):
        """A normalised profile: one subscription, two relay exits, and groups using them."""
        value = {**state.config(), 'mode': 'rule', 'hosts': {'home.arpa': '192.0.2.251'},
                 'proxy-providers': {'sub': {'type': 'http', 'url': 'https://example.com/sub', 'path': routing.provider_cache('sub')}},
                 'proxies': [{'name': 'US', 'type': 'http', 'server': '192.0.2.10', 'port': 8080, 'dialer-proxy': routing.RELAY},
                             {'name': 'JP', 'type': 'socks5', 'server': '192.0.2.20', 'port': 1080}],
                 'proxy-groups': [{'name': routing.AI, 'type': 'select', 'proxies': ['US', 'JP']},
                                  {'name': routing.RELAY, 'type': 'select'},
                                  {'name': '📺 YouTube', 'type': 'select', 'proxies': [routing.AI, 'DIRECT']},
                                  {'name': '🐟 Final', 'type': 'select', 'proxies': [routing.RELAY, 'DIRECT']}],
                 'rules': ['DOMAIN-SUFFIX,openai.com,' + routing.AI, 'DOMAIN-SUFFIX,youtube.com,📺 YouTube',
                           'GEOIP,CN,DIRECT', 'MATCH,🐟 Final']}
        routing.merge_subscription_nodes(value)
        return value

    def install(self, value):
        state.write_config(value)
        for provider in value['proxy-providers'].values():
            state.atomic(self.config.parent / provider['path'], 'proxies: []')
        return value

    def former(self):
        """The same profile as earlier gateway versions wrote it."""
        return yaml.safe_load(yaml.safe_dump(self.profile(), allow_unicode=True).replace(routing.AI, routing.FORMER_AI))

    def draft(self, config, core=None, **request):
        content = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
        with patch.object(legacy, 'controller_request', core or Core()):
            result = proxy_editor.draft({'content': content, **request})
        return yaml.safe_load(result.get('content', content)), result

    def edit(self, config, core=None, **edit):
        return self.draft(config, core, edit=edit)[0]

    def apply(self, config, core, run=Mock(returncode=0), **request):
        content = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
        with patch.object(legacy, 'controller_request', core), patch.object(legacy, 'DOWNLOAD_WAIT', 0), \
                patch.object(legacy.subprocess, 'run', return_value=run):
            return legacy.apply_proxy_config({'content': content, 'revision': legacy.revision(self.config.read_bytes()), **request})

    def group(self, config, name):
        return next(group for group in config['proxy-groups'] if group['name'] == name)


class RenameTests(ProfileTest):
    def test_opening_an_older_profile_renames_the_ai_group_and_keeps_its_running_exit(self):
        installed = self.install(self.former())
        before = self.config.read_bytes()
        config, result = self.draft(installed, Core({routing.FORMER_AI: ('JP', ['US', 'JP', routing.RELAY])}))
        self.assertEqual(self.group(config, routing.AI)['default-selected'], 'JP')
        self.assertNotIn(routing.FORMER_AI, yaml.safe_dump(config, allow_unicode=True))
        self.assertEqual(config['rules'][0], 'DOMAIN-SUFFIX,openai.com,' + routing.AI)
        self.assertEqual(self.group(config, '📺 YouTube')['proxies'], [routing.AI, 'DIRECT'])
        self.assertEqual(next(g['exit'] for g in result['model']['groups'] if g['name'] == routing.AI), 'JP')
        self.assertEqual(self.config.read_bytes(), before)
        # Once renamed, opening it again changes nothing.
        self.assertNotIn('content', self.draft(config)[1])

    def test_a_running_exit_is_not_saved_when_the_core_is_unavailable_or_the_profile_is_uploaded(self):
        installed = self.install(self.former())
        config, _ = self.draft(installed, Mock(side_effect=OSError('unavailable')))
        self.assertNotIn('default-selected', self.group(config, routing.AI))
        core = Core({routing.FORMER_AI: ('JP', ['US', 'JP'])})
        config, _ = self.draft(installed, core, upload=True)
        self.assertNotIn('default-selected', self.group(config, routing.AI))
        self.assertEqual(core.calls, [])

    def test_an_unrelated_group_under_the_new_name_moves_aside(self):
        value = self.former()
        value['proxy-groups'].append({'name': routing.AI, 'type': 'select', 'proxies': ['DIRECT', 'REJECT']})
        value['rules'].insert(0, 'DOMAIN-SUFFIX,example.com,' + routing.AI)
        self.install(value)
        self.assertEqual(routing.pool(value)['proxies'], ['US', 'JP', routing.RELAY])
        config, _ = self.draft(value, Core({routing.AI: ('REJECT', ['DIRECT', 'REJECT'])}))
        self.assertEqual(self.group(config, routing.AI)['proxies'], ['US', 'JP', routing.RELAY])
        self.assertEqual(self.group(config, routing.AI + ' 2')['default-selected'], 'REJECT')
        self.assertEqual(config['rules'][:2], [f'DOMAIN-SUFFIX,example.com,{routing.AI} 2', 'DOMAIN-SUFFIX,openai.com,' + routing.AI])

    def test_an_imported_profile_keeps_its_main_group_beside_an_ai_group(self):
        value = self.profile()
        value['proxy-groups'].append({'name': 'Proxy', 'type': 'select', 'proxies': ['DIRECT'], 'use': ['sub']})
        value['rules'][-1] = 'MATCH,Proxy'
        config, _ = self.draft(value, upload=True)
        self.assertEqual(self.group(config, 'Proxy')['proxies'], ['DIRECT'])
        self.assertEqual(config['rules'][-1], 'MATCH,Proxy')
        # Without one it becomes the AI group, as before.
        value['proxy-groups'] = [group for group in value['proxy-groups'] if group['name'] != routing.AI]
        value['rules'] = ['MATCH,Proxy']
        config, _ = self.draft(value, upload=True)
        self.assertEqual(config['rules'], ['MATCH,' + routing.AI])
        value['proxy-groups'].append({'name': 'AI-RELAY', 'type': 'select', 'use': ['sub']})
        with self.assertRaisesRegex(ValueError, '名称已被使用'):
            self.draft(value, upload=True)

    def test_an_older_profile_runs_unchanged_until_it_is_applied(self):
        runtime = egress.effective(self.former())
        names = [group['name'] for group in runtime['proxy-groups']]
        self.assertIn(routing.FORMER_AI, names)
        self.assertNotIn(routing.AI, names)
        self.assertEqual(self.group(runtime, routing.FORMER_AI)['proxies'], ['US', 'JP', routing.RELAY])
        self.assertNotIn('use', self.group(runtime, routing.FORMER_AI))

    def test_a_renamed_group_keeps_its_running_exit(self):
        installed = self.install(self.profile())
        core = Core({'📺 YouTube': ('HK 01', [routing.AI, 'DIRECT', 'HK 01'])})
        config = self.edit(installed, core, kind='group', original='📺 YouTube', name='🎬 Video')
        group = self.group(config, '🎬 Video')
        self.assertEqual((group['default-selected'], group['proxies'], group['use']), ('HK 01', [routing.AI, 'DIRECT'], ['sub']))
        self.assertIn('DOMAIN-SUFFIX,youtube.com,🎬 Video', config['rules'])
        with self.assertRaisesRegex(ValueError, '以前的名称'):
            self.edit(installed, kind='group', original='📺 YouTube', name=routing.FORMER_AI)

    def test_a_new_group_comes_before_the_group_of_unmatched_traffic(self):
        config = self.edit(self.profile(), kind='group', name='📌 Pinterest', type='select', proxies=['DIRECT'], use=[])
        self.assertEqual([group['name'] for group in config['proxy-groups']][-2:], ['📌 Pinterest', '🐟 Final'])


class GroupExitTests(ProfileTest):
    def choose(self, target, group='📺 YouTube', config=None):
        return self.edit(config or self.profile(), kind='group-exit', group=group, target=target)

    def test_automatic_selection_is_created_on_first_use(self):
        config = self.choose(routing.AUTO)
        auto = self.group(config, routing.AUTO)
        self.assertEqual((auto['type'], auto['use']), ('url-test', ['sub']))
        self.assertNotIn('proxies', auto)
        group = self.group(config, '📺 YouTube')
        self.assertEqual((group['proxies'], group['default-selected']), ([routing.AI, 'DIRECT', routing.AUTO], routing.AUTO))
        config = self.choose(routing.AUTO, routing.RELAY, config)
        self.assertEqual(self.group(config, routing.RELAY)['default-selected'], routing.AUTO)
        self.assertEqual(sum(group['name'] == routing.AUTO for group in config['proxy-groups']), 1)
        self.assertEqual(self.group(egress.effective(config), routing.AUTO)['type'], 'url-test')
        value = self.profile()
        value['proxy-providers'] = {}
        with self.assertRaisesRegex(ValueError, '订阅'):
            self.choose(routing.AUTO, config=value)

    def test_a_subscription_node_is_chosen_by_name(self):
        config = self.choose('HK 01')
        group = self.group(config, '📺 YouTube')
        self.assertEqual((group['proxies'], group['use'], group['default-selected']), ([routing.AI, 'DIRECT'], ['sub'], 'HK 01'))
        # Mihomo uses the first member when the node is gone, which must not be DIRECT.
        value = self.profile()
        self.group(value, '📺 YouTube')['proxies'] = ['DIRECT']
        self.assertEqual(self.group(self.choose('HK 01', config=value), '📺 YouTube')['proxies'], [routing.RELAY, 'DIRECT'])
        value = self.profile()
        value['proxy-groups'][2] = {'name': '📺 YouTube', 'type': 'select', 'proxies': ['DIRECT']}
        value['proxy-providers'] = {}
        with self.assertRaisesRegex(ValueError, '没有机场节点'):
            self.choose('HK 01', config=value)

    def test_a_relay_exit_connects_through_a_subscription_node(self):
        config = self.choose('US')
        group = self.group(config, '📺 YouTube')
        self.assertEqual((group['proxies'], group['default-selected']), ([routing.AI, 'DIRECT', 'US'], 'US'))
        value = self.profile()
        del value['proxies'][0]['dialer-proxy']
        self.assertEqual(self.choose('US', config=value)['proxies'][0]['dialer-proxy'], routing.RELAY)
        with self.assertRaisesRegex(ValueError, '没有经过机场节点'):
            self.choose('JP')
        value['proxies'][1]['dialer-proxy'] = routing.RELAY
        self.assertEqual(self.group(self.choose('JP', config=value), '📺 YouTube')['default-selected'], 'JP')

    def test_the_relay_only_connects_through_subscription_nodes(self):
        self.assertEqual(self.group(self.choose('HK 01', routing.RELAY), routing.RELAY)['default-selected'], 'HK 01')
        for target in ('US', 'DIRECT', 'REJECT'):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, '只能是机场节点'):
                self.choose(target, routing.RELAY)
        # A group that can select a relay exit would lead back to the relay.
        with self.assertRaisesRegex(ValueError, '绕回'):
            self.choose('📺 YouTube', routing.RELAY)

    def test_groups_cannot_select_each_other_in_a_circle(self):
        config = self.choose('📺 YouTube', '🐟 Final')
        with self.assertRaisesRegex(ValueError, '绕回'):
            self.choose('🐟 Final', '📺 YouTube', config)
        with self.assertRaisesRegex(ValueError, '绕回'):
            self.choose('📺 YouTube', '📺 YouTube')

    def test_the_ai_group_selects_its_own_exits_only(self):
        config = self.choose('US', routing.AI)
        self.assertEqual(routing.pool(config)['default-selected'], 'US')
        with self.assertRaisesRegex(ValueError, 'AI 分组内'):
            self.choose('DIRECT', routing.AI)

    def test_groups_that_select_by_themselves_are_left_alone(self):
        config = self.choose(routing.AUTO)
        with self.assertRaisesRegex(ValueError, '自动选择出口'):
            self.choose('HK 01', routing.AUTO, config)
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.choose('HK 01', 'Missing')

    def test_the_model_marks_exits_that_are_not_applied_yet(self):
        self.install(self.profile())
        _, result = self.draft(self.profile(), edit={'kind': 'group-exit', 'group': '📺 YouTube', 'target': 'HK 01'})
        groups = {group['name']: group for group in result['model']['groups']}
        self.assertEqual((groups['📺 YouTube']['exit'], groups['📺 YouTube']['changed']), ('HK 01', True))
        self.assertFalse(groups[routing.AI]['changed'])


class BindingOrderTests(ProfileTest):
    def rows(self, config):
        return [(row['ip'], row['target']) for row in proxy_editor.bindings(config)]

    def test_device_exits_come_before_every_other_rule(self):
        config = self.edit(self.profile(), kind='binding', ip='192.0.2.40', target='US')
        self.assertTrue(config['rules'][0].startswith('SUB-RULE,(SRC-IP-CIDR,192.0.2.40/32)'))
        self.assertEqual(config['rules'][1], 'SRC-IP-CIDR,192.0.2.40/32,REJECT')
        # A group's domains are added after them, so a bound device keeps its exit.
        config = self.edit(config, kind='domains', group='📺 YouTube', domains='youtu.be')
        self.assertTrue(config['rules'][0].startswith('SUB-RULE,'))

    def test_a_single_device_comes_before_the_range_that_contains_it(self):
        config = self.edit(self.profile(), kind='binding', ip='192.0.2.40', target='US')
        config = self.edit(config, kind='binding', ip='192.0.2.0/24', target='JP')
        self.assertEqual(self.rows(config), [('192.0.2.40', 'US'), ('192.0.2.0-192.0.2.255', 'JP')])
        config = self.edit(config, kind='binding', ip='192.0.2.50', target='US')
        self.assertEqual(self.rows(config)[0], ('192.0.2.50', 'US'))

    def test_bindings_below_other_rules_can_be_moved_to_the_top(self):
        value = self.profile()
        value['rules'][1:1] = ['SRC-IP-CIDR,192.0.2.40/32,US', 'SRC-IP-CIDR,192.0.2.50/32,JP']
        _, result = self.draft(value)
        self.assertEqual(result['model']['bindingsAhead'], 1)
        config, result = self.draft(value, edit={'kind': 'bindings-first'})
        self.assertEqual(result['model']['bindingsAhead'], 0)
        self.assertEqual(config['rules'][:3], ['SRC-IP-CIDR,192.0.2.40/32,US', 'SRC-IP-CIDR,192.0.2.50/32,JP',
                                               'DOMAIN-SUFFIX,openai.com,' + routing.AI])
        self.assertEqual(sorted(config['rules']), sorted(value['rules']))

    def test_a_device_uses_a_relay_exit(self):
        with self.assertRaisesRegex(ValueError, '中转出口'):
            self.edit(self.profile(), kind='binding', ip='192.0.2.40', target='DIRECT')


class ApplyExitTests(ProfileTest):
    def core(self, **options):
        return Core({routing.AI: ('US', ['US', 'JP', routing.RELAY]),
                     '📺 YouTube': (routing.AI, [routing.AI, 'DIRECT', 'HK 01']),
                     '🐟 Final': (routing.RELAY, [routing.RELAY, 'DIRECT', 'HK 01'])}, **options)

    def test_switching_an_exit_needs_no_reload_and_closes_only_its_connections(self):
        config = self.install(self.profile())
        self.group(config, '📺 YouTube')['default-selected'] = 'HK 01'
        core = self.core(connections=[{'id': 'a', 'chains': ['US', routing.AI, '📺 YouTube']}, {'id': 'b', 'chains': ['DIRECT']}])
        result = self.apply(config, core)
        self.assertEqual(core.changes(), [('PUT', '/proxies/📺 YouTube'), ('DELETE', '/connections/a')])
        self.assertEqual(core.now()['📺 YouTube'], 'HK 01')
        self.assertEqual(state.config(), config)
        self.assertEqual(result['message'], '分组出口已切换。')

    def test_an_exit_picked_again_is_selected_without_changing_the_profile(self):
        config = self.profile()
        self.group(config, '📺 YouTube')['default-selected'] = 'HK 01'
        self.install(config)
        before = self.config.read_bytes()
        # Another exit was chosen in the Clash panel in the meantime.
        core = self.core()
        self.apply(config, core, selections={'📺 YouTube': 'HK 01', 'DIRECT': 'US', routing.AI: ''})
        self.assertEqual(core.changes(), [('PUT', '/proxies/📺 YouTube')])
        self.assertEqual(self.config.read_bytes(), before)

    def test_an_exit_the_core_does_not_have_is_refused_when_it_was_picked(self):
        config = self.install(self.profile())
        before = self.config.read_bytes()
        self.group(config, '🐟 Final')['default-selected'] = 'HK 01'
        self.group(config, '📺 YouTube')['default-selected'] = 'Gone'
        core = self.core()
        with self.assertRaisesRegex(ValueError, 'Gone'):
            self.apply(config, core, selections={'📺 YouTube': 'Gone', '🐟 Final': 'HK 01'})
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(core.now(), self.core().now())
        # Saved in the profile earlier, it is left for Mihomo to resolve.
        self.apply(config, self.core())
        self.assertEqual(state.config(), config)
        for selections in (['📺 YouTube'], {'📺 YouTube': 1}):
            with self.subTest(selections=selections), self.assertRaisesRegex(ValueError, '出口无效'):
                self.apply(config, self.core(), selections=selections)

    def test_a_failed_switch_returns_the_groups_already_switched(self):
        config = self.install(self.profile())
        before = self.config.read_bytes()
        self.group(config, '📺 YouTube')['default-selected'] = 'DIRECT'
        self.group(config, '🐟 Final')['default-selected'] = 'HK 01'
        core = self.core(refuses=['HK 01'])
        with self.assertRaises(OSError):
            self.apply(config, core)
        self.assertEqual(core.now(), self.core().now())
        self.assertEqual(self.config.read_bytes(), before)

    def test_changed_rules_reload_first_and_then_select(self):
        config = self.install(self.profile())
        self.group(config, '📺 YouTube')['default-selected'] = 'HK 01'
        config['rules'].insert(0, 'DOMAIN-SUFFIX,youtu.be,📺 YouTube')
        core = self.core()
        self.apply(config, core)
        self.assertEqual(core.changes(), [('PUT', '/configs?force=true'), ('PUT', '/proxies/📺 YouTube')])
        self.assertEqual(state.config(), config)

    def test_a_refused_exit_after_a_reload_restores_the_previous_profile(self):
        config = self.install(self.profile())
        before = self.config.read_bytes()
        self.group(config, '📺 YouTube')['default-selected'] = 'Gone'
        config['rules'].insert(0, 'DOMAIN-SUFFIX,youtu.be,📺 YouTube')
        core = self.core()
        with self.assertRaisesRegex(ValueError, 'Gone'):
            self.apply(config, core, selections={'📺 YouTube': 'Gone'})
        self.assertEqual(core.changes(), [('PUT', '/configs?force=true')] * 2)
        self.assertEqual(self.config.read_bytes(), before)

    def test_unchanged_exits_do_not_touch_the_selection_made_in_the_clash_panel(self):
        config = self.profile()
        self.group(config, '📺 YouTube')['default-selected'] = 'HK 01'
        self.install(config)
        config['rules'].insert(0, 'DOMAIN-SUFFIX,youtu.be,📺 YouTube')
        core = self.core()
        self.apply(config, core)
        self.assertEqual(core.now()['📺 YouTube'], routing.AI)

    def test_connections_stay_open_when_they_cannot_be_listed(self):
        with patch.object(legacy, 'controller_request', Mock(side_effect=OSError('unavailable'))):
            legacy.close_connections({'📺 YouTube': 'US'})


class RuleSetTests(ProfileTest):
    def add(self, links, bodies=None, config=None, **edit):
        def fetch(url):
            body = (bodies or {}).get(url, ConnectionError('暂时无法下载'))
            if isinstance(body, Exception):
                raise body
            return body
        with patch.object(rule_sets, 'fetch', side_effect=fetch):
            config, result = self.draft(config or self.profile(),
                                        edit={'kind': 'rule-set', 'group': '📺 YouTube', 'links': links, **edit})
        self.assertNotIn(None, config['rules'])
        return config, result.get('notice', '')

    def test_a_link_is_recognised_and_routed_to_the_group(self):
        config, notice = self.add(PINTEREST, {PINTEREST: b'+.pinterest.com\npinimg.com\n'})
        self.assertEqual(config['rule-providers'], {'pinterest': {
            'type': 'http', 'behavior': 'domain', 'format': 'text', 'url': PINTEREST, 'path': './ruleset/pinterest.list', 'interval': 86400}})
        self.assertEqual(config['rules'][2:4], ['RULE-SET,pinterest,📺 YouTube', 'GEOIP,CN,DIRECT'])
        self.assertEqual(notice, 'pinterest：已识别为域名规则集，共 2 条')
        # The same link is not added twice.
        again, notice = self.add(PINTEREST, {}, config)
        self.assertEqual(again, config)
        self.assertIn('已经有它', notice)
        # Another group shares the downloaded file.
        shared, _ = self.add(PINTEREST, {}, config, group='🐟 Final')
        self.assertEqual(list(shared['rule-providers']), ['pinterest'])
        self.assertIn('RULE-SET,pinterest,🐟 Final', shared['rules'])

    def test_a_pasted_clash_snippet_needs_no_download(self):
        expected = yaml.safe_load(SNIPPET)
        for text in (SNIPPET, 'rule-providers:' + SNIPPET, '  ' + yaml.safe_dump(expected['pinterest']).replace('\n', '\n  ')):
            with self.subTest(text=text):
                config, _ = self.add(text)
                self.assertEqual(config['rule-providers'], expected)
                self.assertEqual([rule for rule in config['rules'] if 'RULE-SET' in rule], ['RULE-SET,pinterest,📺 YouTube'])

    def test_several_links_are_added_in_order_and_addresses_follow_sites(self):
        links = ['https://example.com/a.yaml', 'https://example.com/b.txt', 'https://github.com/o/r/blob/main/c.list']
        config, _ = self.add('\n'.join(links), {
            links[0]: b'payload:\n  - DOMAIN-SUFFIX,a.example\n  - IP-CIDR,192.0.2.0/24,no-resolve\n',
            links[1]: b'192.0.2.0/24\n2001:db8::/32\n',
            'https://raw.githubusercontent.com/o/r/main/c.list': b'# comment\n.c.example\n*.d.example\n'})
        self.assertEqual({name: (p['behavior'], p['format']) for name, p in config['rule-providers'].items()},
                         {'a': ('classical', 'yaml'), 'b': ('ipcidr', 'text'), 'c': ('domain', 'text')})
        self.assertEqual([rule for rule in config['rules'] if 'RULE-SET' in rule],
                         ['RULE-SET,a,📺 YouTube', 'RULE-SET,c,📺 YouTube', 'RULE-SET,b,📺 YouTube,no-resolve'])

    def test_contents_are_recognised(self):
        for body, expected in ((b'payload:\n  - "+.a.example"\n  - \'b.example\'  # note\n', ('domain', 'yaml', 2)),
                               (b'payload: ["+.a.example", b.example]\n', ('domain', 'yaml', 2)),
                               (b'\xef\xbb\xbf# note\n// note\n; note\nDOMAIN,a.example\nDOMAIN-KEYWORD,b\n', ('classical', 'text', 2)),
                               (b'192.0.2.1\n198.51.100.0/24\n', ('ipcidr', 'text', 2))):
            with self.subTest(body=body):
                self.assertEqual(rule_sets.inspect(body), expected)
        for body in (b'', b'# only a comment\n', b'payload: []\n', b'<!DOCTYPE html><title>404</title>', b'{"error": "not found"}',
                     b'hello world, this is text\nthat no one\ncould match on\n'):
            with self.subTest(body=body), self.assertRaises(ValueError):
                rule_sets.inspect(body)

    def test_compiled_sets_are_read_by_the_core(self):
        body, calls = b'\x28\xb5\x2f\xfd....', []

        def run(args, **options):
            calls.append(args[2])
            return Mock(returncode=0 if args[2] == 'ipcidr' else 1, stdout=b'192.0.2.0/24\n198.51.100.0/24\n')
        with patch.object(rule_sets.subprocess, 'run', side_effect=run):
            self.assertEqual(rule_sets.inspect(body), ('ipcidr', 'mrs', 2))
        self.assertEqual(calls, ['domain', 'ipcidr'])
        with patch.object(rule_sets.subprocess, 'run', side_effect=OSError), self.assertRaisesRegex(ValueError, '手动选择类型'):
            rule_sets.inspect(body)

    def test_links_that_cannot_be_downloaded_now_are_recognised_by_their_address(self):
        config, notice = self.add(PINTEREST)
        self.assertEqual(config['rule-providers']['pinterest']['behavior'], 'domain')
        self.assertIn('应用后 Clash 会自动下载', notice)
        self.assertEqual(rule_sets.guess('https://example.com/geo/geoip/cn.mrs'), 'ipcidr')
        self.assertEqual(rule_sets.guess('https://example.com/rules_classical.yaml'), 'classical')
        with self.assertRaisesRegex(ValueError, '手动选择类型'):
            self.add('https://example.com/rules.txt')
        config, notice = self.add('https://example.com/rules.txt', behavior='classical')
        self.assertEqual((config['rule-providers']['rules']['behavior'], notice), ('classical', 'rules：已添加'))
        missing = ValueError('链接不存在（404）')
        with self.assertRaisesRegex(ValueError, '404.*pinterest'):
            self.add(PINTEREST, {PINTEREST: missing})

    def test_unusable_requests_are_refused(self):
        for links in ('', 'ftp://example.com/a.list', 'https://', 'not a link', 'https://example.com/a.list\nnot a link',
                      'a: {type: http}', 'https://example.com/a b.list', '\n'.join(f'https://example.com/{i}.list' for i in range(21))):
            with self.subTest(links=links), self.assertRaises(ValueError):
                self.add(links, behavior='domain')
        with self.assertRaisesRegex(ValueError, '类型'):
            self.add(PINTEREST, behavior='other')
        with self.assertRaisesRegex(ValueError, 'mrs'):
            self.add('https://example.com/a.mrs', behavior='classical')
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.add(PINTEREST, group='Missing')

    def test_names_and_cache_files_stay_unique(self):
        value = self.profile()
        value['rule-providers'] = {'a': {'type': 'http', 'behavior': 'domain', 'url': 'https://example.com/x/a.list'},
                                   'old': {'type': 'http', 'behavior': 'domain', 'url': 'https://example.com/y', 'path': './ruleset/a-2.list'}}
        config, _ = self.add('https://example.com/z/a.list', config=value, behavior='domain')
        self.assertEqual(config['rule-providers']['a-3']['path'], './ruleset/a-3.list')
        for url in ('https://example.com/%E8%A7%84%E5%88%99/..%2F..%2Fetc.list', 'https://example.com/..', 'https://example.com/'):
            with self.subTest(url=url):
                config, _ = self.add(url, behavior='domain', bodies={url: b'a.example\n'})
                self.assertRegex(next(iter(config['rule-providers'].values()))['path'], r'^\./ruleset/\w+\.list$')
                legacy.validate_providers(config)

    def test_a_rule_set_comes_before_the_category_that_contains_it(self):
        value = self.profile()
        value['rule-providers'] = {'Google': {'type': 'http', 'behavior': 'domain', 'url': 'https://example.com/geosite/google.list'}}
        value['rules'].insert(0, 'RULE-SET,Google,🐟 Final')
        config, _ = self.add('https://example.com/geosite/youtube.list', config=value, before=['google'])
        self.assertEqual(config['rules'][:2], ['RULE-SET,youtube,📺 YouTube', 'RULE-SET,Google,🐟 Final'])
        config, _ = self.add('https://example.com/geosite/youtube.list', config=value)
        self.assertEqual(config['rules'].index('RULE-SET,youtube,📺 YouTube'), 3)

    def sample(self):
        """The order the Mihomo documentation recommends: private, services, general, addresses."""
        value = self.profile()
        names = {'private_ip': ('ipcidr', 'geoip/private'), 'github_domain': ('domain', 'geosite/github'),
                 'google_domain': ('domain', 'geosite/google'), 'cn_domain': ('domain', 'geosite/cn'),
                 'abroad': ('domain', 'geosite/geolocation-!cn'), 'google_ip': ('ipcidr', 'geoip/google'), 'cn_ip': ('ipcidr', 'geoip/cn')}
        value['rule-providers'] = {name: {'type': 'http', 'behavior': behavior, 'format': 'mrs', 'url': f'https://example.com/{path}.mrs'}
                                   for name, (behavior, path) in names.items()}
        value['proxy-groups'] += [{'name': name, 'type': 'select', 'proxies': ['DIRECT']} for name in ('Google', 'New')]
        value['rules'] = ['RULE-SET,private_ip,DIRECT,no-resolve', 'RULE-SET,github_domain,📺 YouTube', 'RULE-SET,google_domain,Google',
                          'RULE-SET,cn_domain,DIRECT', 'RULE-SET,abroad,🐟 Final', 'RULE-SET,google_ip,Google', 'RULE-SET,cn_ip,DIRECT',
                          'MATCH,🐟 Final']
        return value

    def neighbours(self, config, rule):
        index = config['rules'].index(rule)
        return [rules[0].split(',')[1] if rules else '' for rules in (config['rules'][max(index - 1, 0):index], config['rules'][index + 1:index + 2])]

    def test_rules_of_a_service_come_before_general_ones(self):
        config, _ = self.add(PINTEREST, config=self.sample(), group='New')
        self.assertEqual(self.neighbours(config, 'RULE-SET,pinterest,New'), ['google_domain', 'cn_domain'])
        for group, place in (('New', ['google_domain', 'cn_domain']), ('Google', ['google_domain', 'cn_domain']),
                             ('🐟 Final', ['google_domain', 'cn_domain']), ('📺 YouTube', ['github_domain', 'google_domain'])):
            with self.subTest(group=group):
                config = self.edit(self.sample(), kind='domains', group=group, domains='example.com')
                self.assertEqual(self.neighbours(config, 'DOMAIN-SUFFIX,example.com,' + group), place)
        # A general set itself follows the others, ahead of the addresses.
        config, _ = self.add('https://example.com/gfw.list', config=self.sample(), group='New', behavior='domain')
        self.assertEqual(self.neighbours(config, 'RULE-SET,gfw,New'), ['abroad', 'google_ip'])
        for name in ('geosite-cn', 'cn_domain', 'china-list', 'ChinaMax_Domain', 'Global_Classical', 'proxy', 'tld-not-cn', 'cncidr'):
            self.assertTrue(rule_sets.is_general(name.lower()), name)
        for name in ('', 'google-cn', 'private', 'category-ads-all', 'globalmedia', 'pinterest'):
            self.assertFalse(rule_sets.is_general(name), name)

    def test_address_rules_that_never_decide_on_a_site_are_passed(self):
        value = self.profile()
        value['rules'] = ['IP-CIDR,192.168.0.0/16,DIRECT', 'GEOIP,LAN,DIRECT', 'IP-CIDR,91.108.4.0/22,🐟 Final,no-resolve',
                          'DOMAIN-SUFFIX,youtube.com,📺 YouTube', 'IP-CIDR,91.108.8.0/22,🐟 Final', 'MATCH,🐟 Final']
        config = self.edit(value, kind='domains', group=routing.AI, domains='example.com')
        self.assertEqual(config['rules'].index('DOMAIN-SUFFIX,example.com,' + routing.AI), 4)
        value['rules'] = ['RULE-SET', 'GEOIP', 'DOMAIN-SUFFIX', 'MATCH,🐟 Final']
        self.assertTrue(proxy_editor.group_insert_position(value, routing.AI, domains=['example.com']) < 4)

    def test_a_domain_comes_before_the_rule_that_already_covers_it(self):
        value = self.profile()
        value['rules'][:0] = ['DOMAIN-KEYWORD,tube,🐟 Final', 'DOMAIN-SUFFIX,google.com,🐟 Final', 'DOMAIN,api.example.com,🐟 Final']
        for domain, place in (('gemini.google.com', 1), ('google.com', 1), ('notgoogle.com', 4), ('api.example.com', 2), ('mytube.example', 0)):
            with self.subTest(domain=domain):
                config = self.edit(value, kind='domains', group=routing.AI, domains=domain)
                self.assertEqual(config['rules'].index(f'DOMAIN-SUFFIX,{domain},{routing.AI}'), place)
        # Other domains of the group do not have to move.
        config = self.edit(value, kind='domains', group='🐟 Final', domains='drive.google.com')
        self.assertEqual(config['rules'].index('DOMAIN-SUFFIX,drive.google.com,🐟 Final'), 3)

    def test_device_exits_stay_ahead_of_rule_sets(self):
        value = self.edit(self.profile(), kind='binding', ip='192.0.2.40', target='US')
        value['rules'] = [rule for rule in value['rules'] if '📺' not in rule]
        config, _ = self.add(PINTEREST, config=value)
        self.assertEqual([rule.split(',')[0] for rule in config['rules'][:4]], ['SUB-RULE', 'SRC-IP-CIDR', 'DOMAIN-SUFFIX', 'RULE-SET'])

    def test_the_link_type_and_interval_can_be_changed(self):
        config, _ = self.add(PINTEREST)
        self.install(config)
        edit = {'kind': 'rule-set-edit', 'name': 'pinterest', 'url': PINTEREST}
        changed = self.edit(config, **edit, behavior='ipcidr', hours='12')
        self.assertEqual((changed['rule-providers']['pinterest']['behavior'], changed['rule-providers']['pinterest']['interval']), ('ipcidr', 43200))
        self.assertIn('RULE-SET,pinterest,📺 YouTube,no-resolve', changed['rules'])
        self.assertEqual(self.edit(changed, **edit, behavior='domain', hours='24'), config)
        with patch.object(rule_sets, 'fetch', return_value=b'payload:\n  - 192.0.2.0/24\n'):
            changed, result = self.draft(config, edit={**edit, 'url': 'https://example.com/ip.yaml'})
        provider = changed['rule-providers']['pinterest']
        self.assertEqual((provider['url'], provider['behavior'], provider['format'], provider['path']),
                         ('https://example.com/ip.yaml', 'ipcidr', 'yaml', './ruleset/pinterest.list'))
        self.assertIn('IP 网段规则集', result['notice'])
        self.assertTrue(next(g for g in result['model']['groups'] if g['name'] == '📺 YouTube')['sets'][0]['pending'])
        for hours in ('0', '1.5', '-1', '99999'):
            with self.subTest(hours=hours), self.assertRaisesRegex(ValueError, '小时'):
                self.edit(config, **edit, behavior='domain', hours=hours)
        config['rule-providers']['other'] = {'type': 'http', 'behavior': 'domain', 'url': 'https://example.com/ip.yaml'}
        with self.assertRaisesRegex(ValueError, '已有'):
            self.edit(config, **{**edit, 'url': 'https://example.com/ip.yaml'})
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.edit(config, **{**edit, 'name': 'missing'})

    def test_the_model_tells_which_sets_are_not_applied_yet(self):
        config, _ = self.add(PINTEREST)
        sets = {group['name']: group['sets'] for group in self.draft(config)[1]['model']['groups']}
        self.assertEqual([(entry['name'], entry['url'], entry['pending']) for entry in sets['📺 YouTube']], [('pinterest', PINTEREST, True)])
        self.assertEqual(sets[routing.AI], [])
        self.install(config)
        sets = {group['name']: group['sets'] for group in self.draft(config)[1]['model']['groups']}
        self.assertFalse(sets['📺 YouTube'][0]['pending'])

    def test_a_removed_set_stays_while_something_else_uses_it(self):
        original = self.profile()
        config, _ = self.add(PINTEREST, config=original)
        config[routing.DOMAIN_EXCLUSIONS] = {'📺 YouTube': {'pinterest': ['DOMAIN-SUFFIX,pinterest.com']}}
        removal = {'kind': 'rule-set-remove', 'group': '📺 YouTube', 'name': 'pinterest'}
        self.assertEqual({**self.edit(config, **removal), 'rule-providers': None}, {**original, 'rule-providers': None})
        for key, value in (('dns', {'nameserver-policy': {'rule-set:ads,pinterest': '1.1.1.1'}}),
                           ('tun', {'route-address-set': ['pinterest']}),
                           ('rules', [*config['rules'], 'AND,((RULE-SET,pinterest),(NETWORK,UDP)),REJECT'])):
            with self.subTest(key=key):
                changed = self.edit({**config, key: value}, **removal)
                self.assertIn('pinterest', changed['rule-providers'])
                self.assertNotIn('RULE-SET,pinterest,📺 YouTube', changed['rules'])
        with self.assertRaisesRegex(ValueError, '已变化'):
            self.edit(config, **{**removal, 'group': '🐟 Final'})

    def test_removing_a_group_drops_the_sets_only_it_used(self):
        config, _ = self.add(PINTEREST)
        self.assertNotIn('pinterest', self.edit(config, kind='group', original='📺 YouTube', remove=True)['rule-providers'])
        config['dns'] = {'nameserver-policy': {'RULE-SET:pinterest': '1.1.1.1'}}
        self.assertIn('pinterest', self.edit(config, kind='group', original='📺 YouTube', remove=True)['rule-providers'])

    def test_downloads_go_through_the_core_first_and_directly_if_that_fails(self):
        config = {**state.config(), 'mixed-port': 7890, 'authentication': ['user:p@ss']}
        state.write_config(config)
        proxies = [next(h.proxies for h in opener.handlers if hasattr(h, 'proxies')) if any(hasattr(h, 'proxies') for h in opener.handlers) else {}
                   for opener in rule_sets.openers()]
        self.assertEqual(proxies, [dict.fromkeys(('http', 'https'), 'http://user:p%40ss@127.0.0.1:7890'), {}])
        state.write_config({**config, 'bind-address': '192.0.2.251', 'allow-lan': True, 'authentication': None})
        first = next(rule_sets.openers())
        self.assertEqual(next(h.proxies for h in first.handlers if hasattr(h, 'proxies'))['http'], 'http://192.0.2.251:7890')

        def opener(outcome):
            response = Mock(__enter__=lambda self: self, __exit__=lambda *args: None)
            response.read = lambda size: outcome[:size]
            return Mock(open=Mock(side_effect=outcome) if isinstance(outcome, Exception) else Mock(return_value=response))
        not_found = urllib.error.HTTPError(PINTEREST, 404, 'Not Found', None, None)
        with patch.object(rule_sets, 'openers', return_value=[opener(OSError('refused')), opener(b'pinterest.com')]):
            self.assertEqual(rule_sets.fetch(PINTEREST), b'pinterest.com')
        with patch.object(rule_sets, 'openers', return_value=[opener(not_found), opener(not_found)]), self.assertRaisesRegex(ValueError, '404'):
            rule_sets.fetch(PINTEREST)
        with patch.object(rule_sets, 'openers', return_value=[opener(TimeoutError()), opener(TimeoutError())]), self.assertRaises(ConnectionError):
            rule_sets.fetch(PINTEREST)
        with patch.object(rule_sets, 'openers', return_value=[opener(b'x' * 9)]), patch.object(rule_sets, 'MAX_BYTES', 8), \
                self.assertRaisesRegex(ValueError, '超过'):
            rule_sets.fetch(PINTEREST)

    def test_an_installed_set_is_updated_through_the_core(self):
        config, _ = self.add(PINTEREST)
        core = Core(sets={'pinterest': {'ruleCount': 52, 'updatedAt': '2026-11-30T00:00:00Z'}})
        with patch.object(legacy, 'controller_request', core):
            with self.assertRaisesRegex(ValueError, '还没有应用'):
                rule_sets.refresh('pinterest')
            self.install(config)
            self.assertEqual(rule_sets.refresh('pinterest'), {'count': 52, 'updated': '2026-11-30T00:00:00Z'})
        self.assertEqual(core.changes(), [('PUT', '/providers/rules/pinterest')])
        with patch.object(legacy, 'controller_request', Mock(side_effect=OSError)), self.assertRaisesRegex(ValueError, '更新失败'):
            rule_sets.refresh('pinterest')


class FirstDownloadTests(ProfileTest):
    """New rule sets start from a stand-in file, so a reload never waits for their links."""

    def with_set(self, **changes):
        value = self.profile()
        value['rule-providers'] = {'a': {'type': 'http', 'behavior': 'domain', 'format': 'text', 'url': 'https://example.com/a.list',
                                         'path': './ruleset/a.list', 'interval': 86400, **changes}}
        value['rules'].insert(0, 'RULE-SET,a,📺 YouTube')
        return value

    def setUp(self):
        super().setUp()
        self.file = self.config.parent / 'ruleset/a.list'

    def seen(self):
        return (self.file.read_bytes(), self.file.stat().st_mtime) if self.file.exists() else None

    def reload(self, value, sets=None, before=None, run=Mock(returncode=0)):
        """Apply a profile; returns what the core found in the file, and the message."""
        found = []
        if before is not None:
            state.atomic(self.file, before)
        core = Core(sets=sets or {}, on_reload=lambda: found.append(self.seen()))
        message = self.apply(value, core, run)['message']
        self.assertEqual(len(found), 1)
        return found[0], message

    def test_a_new_set_starts_empty_and_outdated(self):
        self.install(self.profile())
        found, message = self.reload(self.with_set())
        self.assertEqual(found, (b'', 0))
        self.assertIn('以下规则集还没有下载成功', message)
        self.assertTrue(message.endswith('：a'))
        # The core replaces it; nothing is reported once the download arrived.
        state.write_config(self.install(self.profile()))
        self.file.unlink()
        _, message = self.reload(self.with_set(), {'a': {'ruleCount': 2, 'updatedAt': '2026-11-30T00:00:00Z'}})
        self.assertNotIn('以下规则集', message)

    def test_a_stand_in_is_reported_as_missing(self):
        value = self.install(self.with_set())
        state.atomic(self.file, b'')
        request = {'group': '📺 YouTube'}
        self.assertEqual(self.draft(value, domainPage=request)[1]['missing'], [])
        legacy.os.utime(self.file, (0, 0))
        self.assertEqual(self.draft(value, domainPage=request)[1]['missing'], ['a'])
        core = Core(sets={'a': {'ruleCount': 0, 'updatedAt': '1970-01-01T00:00:00Z'}, 'b': {'ruleCount': 3, 'updatedAt': '2026-11-30T00:00:00Z'}})
        with patch.object(legacy, 'controller_request', core):
            self.assertEqual(clash_live.rule_sets(), {'a': {'count': 0, 'updated': ''}, 'b': {'count': 3, 'updated': '2026-11-30T00:00:00Z'}})

    def test_a_new_link_keeps_the_previous_rules_until_its_own_arrive(self):
        self.install(self.with_set())
        found, _ = self.reload(self.with_set(url='https://example.com/b.list'), before=b'old.example\n')
        self.assertEqual(found, (b'old.example\n', 0))

    def test_rules_of_another_type_are_not_kept(self):
        self.install(self.with_set())
        found, _ = self.reload(self.with_set(url='https://example.com/b.list', behavior='classical'), before=b'old.example\n')
        self.assertEqual(found, (b'', 0))

    def test_a_set_without_an_interval_waits_for_its_download(self):
        self.install(self.with_set())
        found, _ = self.reload(self.with_set(url='https://example.com/b.list', interval=0), before=b'old.example\n')
        self.assertIsNone(found)

    def test_a_compiled_set_starts_from_a_converted_file(self):
        provider = {'type': 'http', 'behavior': 'ipcidr', 'format': 'mrs', 'interval': 86400}

        def convert(args, **options):
            self.assertEqual(args[1:4], ['convert-ruleset', 'ipcidr', 'text'])
            Path(args[5]).write_bytes(b'mrs:' + Path(args[4]).read_bytes())
        with patch.object(legacy.subprocess, 'run', side_effect=convert):
            self.assertEqual(legacy.first_contents(provider, {}, None), b'mrs:192.0.2.0/32\n')
        with patch.object(legacy.subprocess, 'run', side_effect=OSError):
            self.assertIsNone(legacy.first_contents(provider, {}, None))
        self.assertIsNone(legacy.first_contents({**provider, 'behavior': 'classical'}, {}, None))

    def test_a_set_whose_file_is_gone_is_downloaded_in_the_background(self):
        value = self.install(self.with_set())
        value['rules'].insert(0, 'DOMAIN-SUFFIX,youtu.be,📺 YouTube')
        found, _ = self.reload(value)
        self.assertEqual(found, (b'', 0))

    def test_a_downloaded_set_is_left_alone(self):
        value = self.install(self.with_set())
        value['rules'].insert(0, 'DOMAIN-SUFFIX,youtu.be,📺 YouTube')
        state.atomic(self.file, b'a.example\n')
        legacy.os.utime(self.file, (1000000000, 1000000000))
        found, message = self.reload(value)
        self.assertEqual(found, (b'a.example\n', 1000000000))
        self.assertNotIn('以下规则集', message)

    def test_two_sets_sharing_a_file_do_not_lose_it(self):
        value = self.install(self.with_set())
        value['rule-providers']['b'] = {**value['rule-providers']['a'], 'url': 'https://example.com/b.list'}
        found, _ = self.reload(value, before=b'a.example\n')
        self.assertEqual(found[0], b'a.example\n')
        self.assertNotEqual(found[1], 0)

    def test_a_failed_reload_restores_the_previous_file(self):
        self.install(self.with_set())
        state.atomic(self.file, b'old.example\n')
        reloads = []

        def fail_once():
            reloads.append(self.seen())
            if len(reloads) == 1:
                raise OSError('timed out')
        with self.assertRaisesRegex(ValueError, '已恢复'):
            self.apply(self.with_set(url='https://example.com/b.list', behavior='classical'), Core(on_reload=fail_once))
        self.assertEqual([found[0] for found in reloads], [b'', b'old.example\n'])
        self.assertEqual(state.config()['rule-providers']['a']['url'], 'https://example.com/a.list')
        # A file that did not exist before is removed again.
        self.file.unlink()
        self.install(self.profile())
        reloads.clear()
        with self.assertRaises(ValueError):
            self.apply(self.with_set(), Core(on_reload=fail_once))
        self.assertEqual(reloads, [(b'', 0), None])

    def test_a_rejected_profile_leaves_the_files_alone(self):
        self.install(self.with_set())
        state.atomic(self.file, b'old.example\n')
        core = Core()
        with self.assertRaisesRegex(ValueError, '拒绝'):
            self.apply(self.with_set(url='https://example.com/b.list'), core, Mock(returncode=1))
        self.assertEqual(self.file.read_bytes(), b'old.example\n')
        self.assertEqual(core.calls, [])

    def test_waiting_for_downloads_ends_when_all_arrived(self):
        arriving = [{'a': {'updatedAt': '1970-01-01T00:00:00Z'}}, {'a': {'updatedAt': '2026-11-30T00:00:00Z', 'ruleCount': 1}}]
        core = Core()
        core.sets = arriving[0]

        def wait(seconds):
            core.sets = arriving[1]
        with patch.object(legacy, 'controller_request', core), patch.object(legacy.time, 'sleep', side_effect=wait) as sleep:
            self.assertEqual(legacy.await_downloads(['a']), [])
            self.assertEqual(legacy.await_downloads([]), [])
        sleep.assert_called_once()
        with patch.object(legacy, 'controller_request', Mock(side_effect=OSError)):
            self.assertEqual(legacy.await_downloads(['a']), [])


class LiveTests(ProfileTest):
    def test_the_running_core_is_summarised(self):
        answers = {
            '/proxies': {'proxies': {'📺 YouTube': {'type': 'Selector', 'now': 'HK 01', 'all': ['DIRECT', 'HK 01']},
                                     'US': {'type': 'Http', 'history': [{'time': '1', 'delay': 90}, {'time': '2', 'delay': 80}]},
                                     'JP': {'type': 'Socks5', 'history': [], 'extra': {'https://example.com': {'history': [{'time': '3', 'delay': 0}]}}},
                                     'DIRECT': {'type': 'Direct', 'history': []}}},
            '/providers/proxies': {'providers': {
                'sub': {'vehicleType': 'HTTP', 'proxies': [{'name': 'HK 01', 'history': [{'time': '1', 'delay': 30}]}]},
                '📺 YouTube': {'vehicleType': 'Compatible', 'proxies': [{'name': 'US'}]}}},
            '/providers/rules': {'providers': {'a': {'ruleCount': 2, 'updatedAt': '2026-11-30T00:00:00Z'}}}}
        with patch.object(legacy, 'controller_request', side_effect=lambda path, **options: json.dumps(answers[path]).encode()):
            self.assertEqual(clash_live.snapshot(), {
                'available': True, 'groups': {'📺 YouTube': {'type': 'Selector', 'now': 'HK 01', 'all': ['DIRECT', 'HK 01']}},
                'delays': {'US': 80, 'JP': 0, 'DIRECT': None}, 'nodes': [{'name': 'HK 01', 'provider': 'sub', 'delay': 30}],
                'ruleSets': {'a': {'count': 2, 'updated': '2026-11-30T00:00:00Z'}}})

    def test_an_unavailable_core_leaves_everything_empty(self):
        for answer in (Mock(side_effect=OSError), Mock(return_value=b'not json')):
            with patch.object(legacy, 'controller_request', answer):
                self.assertEqual(clash_live.groups(), {})
                self.assertEqual(clash_live.snapshot(), {'available': False, 'groups': {}, 'delays': {}, 'nodes': [], 'ruleSets': {}})
