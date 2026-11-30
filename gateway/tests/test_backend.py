"""Hermetic backend regressions: no Docker, production hosts, or live services."""
import base64
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import egress
import legacy
import proxy_editor
import releases
import routing_groups as routing
import server
import state
import updates
import yaml

PNG_PIXEL = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII='


class DataTest(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.root = Path(self.scratch.name).resolve()
        self.dash = self.root / 'dashboard'
        self.config = self.root / 'mihomo/config.yaml'
        self.patches = [
            patch.object(state, 'ROOT', self.root), patch.object(state, 'DASH', self.dash),
            patch.object(state, 'CONFIG', self.config), patch.object(server, 'ROOT', self.root),
            patch.object(server, 'DASH', self.dash), patch.object(server, 'CONFIG', self.config),
            patch.object(updates, 'ROOT', self.root), patch.object(legacy, 'DATA', self.dash),
            patch.object(legacy, 'CARDS', self.dash / 'cards.json'),
            patch.object(legacy, 'MIHOMO_DIR', self.config.parent),
            patch.object(legacy, 'MIHOMO_CONFIG', self.config),
            patch.dict(os.environ, {'GATEWAY_LAN_ADDRESS': '192.0.2.251/24'}),
        ]
        for p in self.patches:
            p.start()
        self.addCleanup(self.scratch.cleanup)
        self.addCleanup(lambda: [p.stop() for p in reversed(self.patches)])
        state.write_config({'secret': 'local-controller-key', 'external-controller': '127.0.0.1:9090',
                            'redir-port': 7892, 'tproxy-port': 7893, 'ipv6': False,
                            'dns': {'fake-ip-filter': []}, 'proxies': [], 'rules': ['MATCH,DIRECT']})
        state.atomic(self.root / 'adguard/AdGuardHome.yaml', yaml.safe_dump({
            'http': {'address': '127.0.0.1:3000'}, 'dns': {'port': 5353},
            'filtering': {'rewrites': [{'domain': 'home.arpa', 'answer': '192.0.2.251'}]}}))
        state.save(self.dash / 'settings.json', state.settings())
        state.atomic(self.dash / 'session-key', 'a' * 64)
        self.original_config = self.config.read_bytes()

    def archive(self, entries):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as archive:
            for name, body in entries.items():
                body = body.encode() if isinstance(body, str) else body
                member = tarfile.TarInfo(name)
                member.size = len(body)
                archive.addfile(member, io.BytesIO(body))
        return stream.getvalue()

    def restore_package(self, **overrides):
        settings = state.settings()
        settings['domain'] = 'gateway.home.arpa'
        entries = {'mihomo/config.yaml': yaml.safe_dump({'secret': 'foreign', 'dns': {'listen': ':9'},
                                                        'redir-port': 999, 'proxies': [], 'rules': ['MATCH,DIRECT']}),
                   'dashboard/settings.json': json.dumps(settings)}
        entries.update(overrides)
        return self.archive(entries)


class FilterSeedTests(DataTest):
    def setUp(self):
        super().setUp()
        self.seed=self.root/'seed';(self.seed/'filters').mkdir(parents=True)
        self.content=b'! official fixture\n||doubleclick.net^\n'
        self.url='https://adguardteam.github.io/AdGuardSDNSFilter/Filters/filter.txt'
        (self.seed/'filters/adguard-dns.txt').write_bytes(self.content)
        state.save(self.seed/'filters/manifest.json',{'sha256':hashlib.sha256(self.content).hexdigest(),'update_url':self.url})
        self.settings={'filters':[{'id':1,'enabled':True,'url':self.url}]}
        self.target=self.root/'adguard/work/data/filters/1.txt'

    def test_default_filter_is_seeded_once_and_existing_cache_is_preserved(self):
        self.assertTrue(state.seed_adguard_filter(self.seed,self.settings))
        self.assertEqual(self.target.read_bytes(),self.content)
        self.target.write_bytes(b'newer user filter cache')
        self.assertFalse(state.seed_adguard_filter(self.seed,self.settings))
        self.assertEqual(self.target.read_bytes(),b'newer user filter cache')

    def test_disabled_or_custom_filter_is_not_replaced(self):
        for entry in ({'id':1,'enabled':False,'url':self.url},
                      {'id':1,'enabled':True,'url':'https://example.invalid/custom'},
                      {'id':2,'enabled':True,'url':self.url}):
            self.assertFalse(state.seed_adguard_filter(self.seed,{'filters':[entry]}))
            self.assertFalse(self.target.exists())

    def test_corrupt_snapshot_is_rejected_before_creating_cache(self):
        (self.seed/'filters/adguard-dns.txt').write_bytes(b'corrupt')
        with self.assertRaises(ValueError):state.seed_adguard_filter(self.seed,self.settings)
        self.assertFalse(self.target.exists())


class AuthTests(DataTest):
    def setUp(self):
        super().setUp()
        server.FAILURES.clear()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.worker = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.worker.start()
        self.url = 'http://127.0.0.1:' + str(self.http.server_port)
        self.addCleanup(self.close)

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self.worker.join()

    def request(self, path, data=None, cookie=None, origin=None):
        headers = {'Content-Type': 'application/json'}
        if cookie:
            headers['Cookie'] = cookie
        if origin:
            headers['Origin'] = origin
        req = urllib.request.Request(self.url + path, data=None if data is None else json.dumps(data).encode(), headers=headers)
        try:
            return urllib.request.urlopen(req)
        except urllib.error.HTTPError as response:
            return response

    def test_setup_login_and_private_configuration(self):
        with self.request('/api/proxy/config') as response:
            self.assertEqual(response.status, 401)
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            self.assertEqual(response.status, 200)
            cookie = response.headers['Set-Cookie'].split(';')[0]
            self.assertIn('HttpOnly', response.headers['Set-Cookie'])
            self.assertIn('SameSite=Strict', response.headers['Set-Cookie'])
        with self.request('/api/proxy/config', cookie=cookie) as response:
            self.assertEqual(response.status, 200)
            self.assertIn('revision', json.load(response))
        with self.request('/api/auth/setup', {'password': 'another-password-123'}) as response:
            self.assertEqual(response.status, 400)
        with self.request('/api/auth/login', {'password': 'wrong'}) as response:
            self.assertEqual(response.status, 401)
        with self.request('/api/auth/login', {'password': 'strong-password-123'}) as response:
            self.assertEqual(response.status, 200)

    def test_running_exits_and_rule_set_updates_require_login(self):
        for path, data in (('/api/proxy/live', None), ('/api/proxy/rule-set', {'name': 'a'})):
            with self.request(path, data) as response:
                self.assertEqual(response.status, 401)
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        with patch.object(legacy, 'controller_request', side_effect=OSError('unavailable')):
            with self.request('/api/proxy/live', cookie=cookie) as response:
                self.assertEqual(response.status, 200)
                self.assertFalse(json.load(response)['available'])
            with self.request('/api/proxy/rule-set', {'name': 'a'}, cookie=cookie) as response:
                self.assertEqual(response.status, 400)
                self.assertIn('还没有应用', json.load(response)['error'])

    def test_cross_origin_setup_is_rejected_without_mutation(self):
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}, origin='https://elsewhere.invalid') as response:
            self.assertEqual(response.status, 403)
        self.assertFalse((self.dash / 'admin.json').exists())

    def test_favicon_requires_login_and_returns_only_safe_image_headers(self):
        url='/api/favicon?url=http%3A%2F%2F192.168.1.249%3A9999%2F'
        png=base64.b64decode(PNG_PIXEL.split(',')[1])
        with patch.object(server.favicon,'get_icon',return_value=(png,'image/png')) as fetch:
            with self.request(url) as response:self.assertEqual(response.status,401)
            fetch.assert_not_called()
            with self.request('/api/auth/setup',{'password':'a'}) as response:
                cookie=response.headers['Set-Cookie'].split(';')[0]
            with self.request(url,cookie=cookie) as response:
                self.assertEqual(response.status,200)
                self.assertEqual(response.headers['Content-Type'],'image/png')
                self.assertEqual(response.headers['X-Content-Type-Options'],'nosniff')
                self.assertIn('sandbox',response.headers['Content-Security-Policy'])
                self.assertEqual(response.read(),png)
            fetch.assert_called_once_with('http://192.168.1.249:9999/')
        with patch.object(server.favicon,'get_icon',return_value=None):
            with self.request(url,cookie=cookie) as response:self.assertEqual(response.status,404)

    def test_frame_check_requires_login_and_reports_the_blocking_header(self):
        url='/api/frame-check?url=http%3A%2F%2F192.168.1.239%3A9999%2F&origin=http%3A%2F%2F192.168.1.250'
        with patch.object(server.favicon,'frame_check',return_value=(False,'x-frame-options')) as check:
            with self.request(url) as response:self.assertEqual(response.status,401)
            check.assert_not_called()
            with self.request('/api/auth/setup',{'password':'a'}) as response:
                cookie=response.headers['Set-Cookie'].split(';')[0]
            with self.request(url,cookie=cookie) as response:
                self.assertEqual(json.load(response),{'framable':False,'reason':'x-frame-options'})
            check.assert_called_once_with('http://192.168.1.239:9999/','http://192.168.1.250')
        with self.request('/api/frame-check?url=ftp%3A%2F%2Fx&origin=http%3A%2F%2F192.168.1.250',cookie=cookie) as response:
            self.assertEqual(response.status,400)

    def test_auto_icon_saves_without_fetching_and_preserves_existing_manual_card(self):
        with self.request('/api/auth/setup',{'password':'a'}) as response:
            cookie=response.headers['Set-Cookie'].split(';')[0]
        with patch.object(server.favicon,'get_icon') as fetch:
            for name,icon in [('Existing','server'),('NAS','auto')]:
                with self.request('/api/cards',{'name':name,'url':'http://192.168.1.249:9999/','icon':icon},cookie=cookie) as response:
                    self.assertEqual(response.status,201)
            fetch.assert_not_called()
        with self.request('/api/cards',cookie=cookie) as response:
            cards=json.load(response)['cards']
        saved={card['name']:card for card in cards}
        self.assertEqual(saved['Existing']['icon'],'server')
        self.assertEqual(saved['NAS']['icon'],'auto')

    def test_default_admin_login_and_password_change_preserves_new_session(self):
        with patch.dict(os.environ, {}, clear=True):state.initialize_admin()
        with self.request('/api/auth/login', {'password': 'root'}) as response:
            self.assertEqual(response.status, 200)
            old_cookie = response.headers['Set-Cookie'].split(';')[0]
        before = (self.dash / 'admin.json').read_bytes()
        for data, cookie, origin, status in (
            ({'current_password': 'root', 'password': 'x'}, None, None, 401),
            ({'current_password': 'root', 'password': 'x'}, old_cookie, 'https://elsewhere.invalid', 403),
            ({'current_password': 'wrong', 'password': 'x'}, old_cookie, None, 400),
            ({'current_password': 'root', 'password': ''}, old_cookie, None, 400),
            ({'current_password': 'root', 'password': 'x' * 257}, old_cookie, None, 400)):
            with self.request('/api/password', data, cookie=cookie, origin=origin) as response:
                self.assertEqual(response.status, status)
            self.assertEqual((self.dash / 'admin.json').read_bytes(), before)
        with self.request('/api/password', {'current_password': 'root', 'password': 'x'}, cookie=old_cookie) as response:
            self.assertEqual(response.status, 200)
            new_cookie = response.headers['Set-Cookie'].split(';')[0]
        with self.request('/api/settings', cookie=old_cookie) as response:self.assertEqual(response.status, 401)
        with self.request('/api/settings', cookie=new_cookie) as response:self.assertEqual(response.status, 200)
        with self.request('/api/auth/login', {'password': 'root'}) as response:self.assertEqual(response.status, 401)
        with self.request('/api/auth/login', {'password': 'x'}) as response:self.assertEqual(response.status, 200)
        with patch.dict(os.environ, {'GATEWAY_ADMIN_PASSWORD': 'replacement'}):state.initialize_admin()
        self.assertTrue(state.password_valid('x', state.read(self.dash / 'admin.json')['password']))

    def test_old_appearance_read_is_normalized_without_rewriting_file(self):
        with self.request('/api/auth/setup', {'password': 'a'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        old = {'fit': 'contain', 'image': ''}
        state.save(self.dash / 'appearance.json', old)
        with self.request('/api/appearance', cookie=cookie) as response:
            self.assertEqual(json.load(response), dict(old, theme='auto', wallpaper='coast'))
        self.assertEqual(state.read(self.dash / 'appearance.json'), old)

    def test_login_required_defaults_on_and_only_explicit_false_disables_it(self):
        state.initialize_admin()
        admin=state.read(self.dash/'admin.json')
        for value in (None,True,0,'false'):
            state.save(self.dash/'admin.json',{**admin,'login_required':value})
            with self.request('/api/auth') as response:
                auth=json.load(response)
                self.assertTrue(auth['login_required'])
                self.assertFalse(auth['authenticated'])
            with self.request('/api/auth/check') as response:self.assertEqual(response.status,401)
        state.save(self.dash/'admin.json',admin)
        with self.request('/api/settings') as response:self.assertEqual(response.status,401)

    def test_password_login_can_be_disabled_and_reenabled_without_losing_password(self):
        with self.request('/api/auth/setup',{'password':'original'}) as response:
            old_cookie=response.headers['Set-Cookie'].split(';')[0]
        password_hash=state.read(self.dash/'admin.json')['password']
        with self.request('/api/auth/settings',{'login_required':False,'current_password':'original'},cookie=old_cookie) as response:
            self.assertEqual(response.status,200)
            disabled_cookie=response.headers['Set-Cookie'].split(';')[0]
        self.assertEqual(state.read(self.dash/'admin.json')['password'],password_hash)
        state.initialize_admin()
        with self.request('/api/auth') as response:
            self.assertEqual(json.load(response),{'initialized':True,'authenticated':True,'login_required':False})
        for path,status in (('/api/auth/check',204),('/api/settings',200),('/api/proxy/config',200),('/api/cards',200)):
            with self.request(path) as response:self.assertEqual(response.status,status)
        with self.request('/api/cards',{'name':'Blocked','url':'https://example.com','icon':'link'},origin='https://elsewhere.invalid') as response:
            self.assertEqual(response.status,403)
        with self.request('/api/password',{'current_password':'original','password':'replacement'}) as response:
            self.assertEqual(response.status,200)
        self.assertFalse(state.read(self.dash/'admin.json')['login_required'])
        with self.request('/api/backup') as response:
            backup=base64.b64decode(json.load(response)['data'])
        with tarfile.open(fileobj=io.BytesIO(backup),mode='r:gz') as archive:
            self.assertNotIn('dashboard/admin.json',archive.getnames())
        with self.request('/api/auth/settings',{'login_required':True,'current_password':'replacement'}) as response:
            self.assertEqual(response.status,200)
            enabled_cookie=response.headers['Set-Cookie'].split(';')[0]
        for cookie in (None,old_cookie,disabled_cookie):
            with self.request('/api/settings',cookie=cookie) as response:self.assertEqual(response.status,401)
        with self.request('/api/auth/check',cookie=enabled_cookie) as response:self.assertEqual(response.status,204)
        with self.request('/api/auth/login',{'password':'replacement'}) as response:self.assertEqual(response.status,200)

    def test_login_settings_require_current_password_boolean_and_same_origin(self):
        with self.request('/api/auth/setup',{'password':'original'}) as response:
            cookie=response.headers['Set-Cookie'].split(';')[0]
        before=(self.dash/'admin.json').read_bytes()
        for data,auth,origin,status in (
            ({'login_required':False,'current_password':'original'},None,None,401),
            ({'login_required':False,'current_password':'original'},cookie,'https://elsewhere.invalid',403),
            ({'login_required':'false','current_password':'original'},cookie,None,400),
            ({'login_required':0,'current_password':'original'},cookie,None,400),
            ({'login_required':False,'current_password':'wrong'},cookie,None,400),
            ({'login_required':False},cookie,None,400),
            ({'login_required':False,'current_password':'x'*9000},cookie,None,400)):
            with self.request('/api/auth/settings',data,cookie=auth,origin=origin) as response:self.assertEqual(response.status,status)
            self.assertEqual((self.dash/'admin.json').read_bytes(),before)

    def test_disabled_login_still_limits_password_attempts(self):
        state.save(self.dash/'admin.json',{'password':state.password_hash('original'),'login_required':False})
        before=(self.dash/'admin.json').read_bytes()
        for _ in range(10):
            with self.request('/api/auth/settings',{'login_required':True,'current_password':'wrong'}) as response:self.assertEqual(response.status,400)
        with self.request('/api/auth/settings',{'login_required':True,'current_password':'original'}) as response:self.assertEqual(response.status,429)
        self.assertEqual((self.dash/'admin.json').read_bytes(),before)

    def test_invalid_and_expired_sessions_rejected(self):
        for cookie in ('gateway_session=broken', 'gateway_session=1.invalid', 'gateway_session=1.é',
                       'gateway_session=²9999999999.0'):
            with self.request('/api/settings', cookie=cookie) as response:
                self.assertEqual(response.status, 401)

    def test_session_survives_other_cookies_on_the_same_host(self):
        # Browsers send cookies from every service on this host, whatever the port.
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            session = response.headers['Set-Cookie'].split(';')[0]
        expired = 'gateway_session=1.' + 'a' * 64
        for cookie in ('prefs={"theme":"dark"}; ' + session, session + '; label=hello world',
                       'other="unterminated; ' + session, expired + '; ' + session):
            with self.request('/api/settings', cookie=cookie) as response:
                self.assertEqual(response.status, 200, cookie)
            with self.request('/api/auth/check', cookie=cookie) as response:
                self.assertEqual(response.status, 204, cookie)

    def test_reordering_desktop_keeps_derived_workstation_link(self):
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        ids = list(reversed(server.DESKTOP_BUILTINS))
        with self.request('/api/cards/order', {'ids': ids}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(state.read(self.dash / 'desktop.json'), {'order': ids})
        # The link still follows the deployment's scheme and port after a reorder.
        with patch.dict(os.environ, {'NOVNC_TLS': '0'}):
            with self.request('/api/cards', cookie=cookie) as response:
                self.assertEqual(json.load(response)['desktop'],
                                 {'workstation_url': 'http://192.168.1.251:6080/', 'order': ids,
                                  'dock': list(server.SYSTEM_APPS), 'positions': {}})
        # A link the administrator saved stays saved through later reorders.
        url = 'http://192.0.2.20:6080/'
        with self.request('/api/settings/workstation', {'url': url}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        with self.request('/api/cards/order', {'ids': ids[::-1]}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(state.read(self.dash / 'desktop.json'), {'workstation_url': url, 'order': ids[::-1]})

    def test_cards_are_persistent_and_order_requires_complete_set(self):
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        for name in ('NAS', 'Router'):
            with self.request('/api/cards', {'name': name, 'url': 'http://192.0.2.249:9999', 'icon': 'server'}, cookie=cookie) as response:
                self.assertEqual(response.status, 201)
        cards = legacy.read_cards()
        with self.request('/api/cards/order', {'ids': [cards[1]['id'], cards[0]['id']]}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(legacy.read_cards()[0]['name'], 'Router')
        with self.request('/api/cards/order', {'ids': []}, cookie=cookie) as response:
            self.assertEqual(response.status, 400)

    def test_desktop_mixes_fixed_and_custom_icons_and_preserves_order(self):
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        for name in ('NAS', 'Router'):
            with self.request('/api/cards', {'name': name, 'url': 'http://192.0.2.249/', 'icon': 'server'}, cookie=cookie) as response:
                self.assertEqual(response.status, 201)
        cards = legacy.read_cards()
        ids = [cards[1]['id'], 'builtin:workstation', cards[0]['id'], 'builtin:settings', 'builtin:clash', 'builtin:adguard', 'builtin:files', 'builtin:tailscale', 'builtin:proxy', 'builtin:terminal']
        with self.request('/api/cards/order', {'ids': ids}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        with self.request('/api/cards', cookie=cookie) as response:
            value = json.load(response)
        self.assertEqual(value['desktop']['order'], ids)
        self.assertEqual([c['name'] for c in value['cards']], ['Router', 'NAS'])
        self.assertEqual(state.read(self.dash / 'desktop.json')['order'], ids)
        for invalid in (ids[:-1], ids + [ids[0]], [*ids[:-1], 'missing'], [[], *ids[1:]]):
            with self.request('/api/cards/order', {'ids': invalid}, cookie=cookie) as response:
                self.assertEqual(response.status, 400)
        self.assertEqual(state.read(self.dash / 'desktop.json')['order'], ids)
        # The existing custom-link order API leaves the fixed icons in place.
        with self.request('/api/cards/order', {'ids': [c['id'] for c in cards]}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        reordered = server.desktop_settings(legacy.read_cards())['order']
        self.assertEqual(reordered, [cards[0]['id'], ids[1], cards[1]['id'], *ids[3:]])
        # Deleted cards disappear, new cards append without resetting fixed positions.
        legacy.write_cards([cards[0], dict(cards[1], id='new-card')])
        refreshed = server.desktop_settings(legacy.read_cards())['order']
        self.assertNotIn(cards[1]['id'], refreshed)
        self.assertEqual(refreshed[-1], 'new-card')
        self.assertEqual(len(refreshed), len(ids))

    def test_desktop_layout_moves_icons_between_dock_and_desktop(self):
        with self.request('/api/desktop/layout', {'dock': [], 'positions': {}}) as response:
            self.assertEqual(response.status, 401)
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        with self.request('/api/cards', {'name': 'NAS', 'url': 'http://192.0.2.249/', 'icon': 'nas'}, cookie=cookie) as response:
            self.assertEqual(response.status, 201)
        card = legacy.read_cards()[0]['id']
        with self.request('/api/cards', cookie=cookie) as response:
            desktop = json.load(response)['desktop']
        self.assertEqual((desktop['dock'], desktop['positions']), (list(server.SYSTEM_APPS), {}))
        # A link joins the Dock; gateway apps leave it for cells on the desktop.
        dock = ['builtin:proxy', card, 'builtin:settings']
        positions = {'builtin:clash': [3, 1], 'builtin:files': [0, 0], 'builtin:workstation': [99, 99]}
        with self.request('/api/desktop/layout', {'dock': dock, 'positions': positions}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
            value = json.load(response)
        self.assertEqual((value['dock'], value['positions']), (dock, positions))
        saved = state.read(self.dash / 'desktop.json')
        self.assertEqual((saved['dock'], saved['positions']), (dock, positions))
        self.assertNotIn('workstation_url', saved)
        invalid = [{'positions': {}}, {'dock': dock + ['missing'], 'positions': {}}, {'dock': dock + [dock[0]], 'positions': {}},
                   {'dock': dock, 'positions': {'builtin:clash': [1, 1], 'builtin:files': [1, 1]}},
                   {'dock': dock, 'positions': {card: [0, 1]}}, {'dock': dock, 'positions': {'builtin:clash': [100, 0]}},
                   {'dock': dock, 'positions': {'builtin:clash': [True, 0]}}, {'dock': dock, 'positions': {'builtin:clash': [1]}},
                   {'dock': dock, 'positions': []}, {'dock': 'builtin:proxy', 'positions': {}}]
        for layout in invalid:
            with self.request('/api/desktop/layout', layout, cookie=cookie) as response:
                self.assertEqual(response.status, 400, layout)
        self.assertEqual(state.read(self.dash / 'desktop.json')['dock'], dock)
        # Reordering links keeps the layout; a deleted link leaves the Dock.
        with self.request('/api/cards/order', {'ids': [card]}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(state.read(self.dash / 'desktop.json')['positions'], positions)
        legacy.write_cards([])
        self.assertEqual(server.desktop_settings([])['dock'], ['builtin:proxy', 'builtin:settings'])
        # The default layout is not stored, so later gateway apps still join the Dock.
        with self.request('/api/desktop/layout', {'dock': list(server.SYSTEM_APPS), 'positions': {}}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        saved = state.read(self.dash / 'desktop.json')
        self.assertNotIn('dock', saved)
        self.assertNotIn('positions', saved)
        with self.assertRaises(ValueError):
            server.validate_desktop({'positions': {'a': [0, 0], 'b': [0, 0]}})

    def test_workstation_entry_requires_login_and_persists_in_backup(self):
        with self.request('/api/settings/workstation', {'url': 'http://192.0.2.20:6080/'}) as response:
            self.assertEqual(response.status, 401)
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        with self.request('/api/cards', cookie=cookie) as response:
            self.assertEqual(json.load(response)['desktop']['workstation_url'], 'https://192.168.1.251:6080/')
        ids = list(reversed(server.DESKTOP_BUILTINS))
        with self.request('/api/cards/order', {'ids': ids}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        url = 'http://192.0.2.20:6080/'
        with self.request('/api/settings/workstation', {'url': url}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
        with self.request('/api/cards', cookie=cookie) as response:
            self.assertEqual(json.load(response)['desktop'], {'workstation_url': url, 'order': ids,
                                                              'dock': list(server.SYSTEM_APPS), 'positions': {}})
        for invalid in ('javascript:alert(1)', 'file:///etc/passwd', 'http://a:99999/', 'http://user:secret@host/', 'http://host/\n', None):
            with self.request('/api/settings/workstation', {'url': invalid}, cookie=cookie) as response:
                self.assertEqual(response.status, 400)
        with self.request('/api/backup', cookie=cookie) as response:
            backup = base64.b64decode(json.load(response)['data'])
        with tarfile.open(fileobj=io.BytesIO(backup), mode='r:gz') as archive:
            self.assertEqual(json.load(archive.extractfile('dashboard/desktop.json')), {'workstation_url': url, 'order': ids})

    def test_appearance_requires_login_for_read_and_write(self):
        for data in (None, {'fit': 'cover', 'image': PNG_PIXEL}):
            with self.request('/api/appearance', data) as response:
                self.assertEqual(response.status, 401)
        self.assertFalse((self.dash / 'appearance.json').exists())

    def test_appearance_persists_and_is_in_backup(self):
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        with self.request('/api/appearance', cookie=cookie) as response:
            self.assertEqual(json.load(response), {'fit': 'cover', 'image': '', 'theme': 'auto', 'wallpaper': 'coast'})
        value = {'fit': 'contain', 'image': PNG_PIXEL, 'theme': 'dark', 'wallpaper': 'forest'}
        with self.request('/api/appearance', value, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.load(response), value)
        self.assertEqual(state.read(self.dash / 'appearance.json'), value)
        with self.request('/api/appearance', cookie=cookie) as response:
            self.assertEqual(json.load(response), value)
        with self.request('/api/backup', cookie=cookie) as response:
            backup = base64.b64decode(json.load(response)['data'])
        with tarfile.open(fileobj=io.BytesIO(backup), mode='r:gz') as archive:
            self.assertEqual(json.load(archive.extractfile('dashboard/appearance.json')), value)

    def test_appearance_rejects_svg_and_preserves_saved_wallpaper(self):
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        original = {'fit': 'cover', 'image': PNG_PIXEL}
        state.save(self.dash / 'appearance.json', original)
        svg = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>').decode()
        for mime in ('svg+xml', 'png'):
            with self.subTest(mime=mime):
                with self.request('/api/appearance', {'image': 'data:image/' + mime + ';base64,' + svg}, cookie=cookie) as response:
                    self.assertEqual(response.status, 400)
                self.assertEqual(state.read(self.dash / 'appearance.json'), original)
        with self.request('/api/appearance', {'fit': 'tile', 'image': ''}, cookie=cookie,
                          origin='https://elsewhere.invalid') as response:
            self.assertEqual(response.status, 403)
        self.assertEqual(state.read(self.dash / 'appearance.json'), original)

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request', return_value=b'{}')
    @patch.object(server, 'fetch_subscription', return_value='proxies: []\nrules: [MATCH,DIRECT]\n')
    def test_subscription_import_and_refresh_use_authenticated_transaction(self, fetch, controller, run):
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        with self.request('/api/subscription', {'url': 'https://example.invalid/sub', 'interval_hours': 6}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
            self.assertTrue(json.load(response)['ok'])
        self.assertEqual(state.settings()['subscription']['interval_hours'], 6)
        self.assertTrue(state.read(self.dash / 'proxy-state.json')['configured'])
        with self.request('/api/subscription/refresh', {}, cookie=cookie) as response:
            self.assertEqual(response.status, 200)
            self.assertTrue(json.load(response)['ok'])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(state.config()['secret'], 'local-controller-key')

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=1))
    @patch.object(server, 'fetch_subscription', return_value='proxies: []\n')
    def test_rejected_subscription_keeps_previous_subscription_settings(self, fetch, run):
        with self.request('/api/auth/setup', {'password': 'strong-password-123'}) as response:
            cookie = response.headers['Set-Cookie'].split(';')[0]
        with self.request('/api/subscription', {'url': 'https://example.invalid/sub', 'interval_hours': 6}, cookie=cookie) as response:
            self.assertEqual(response.status, 400)
        self.assertEqual(self.config.read_bytes(), self.original_config)
        self.assertEqual(state.settings()['subscription']['url'], '')
        self.assertFalse((self.dash / 'proxy-state.json').exists())


class GatewayToolTests(DataTest):
    """The Tailscale device list and the terminal's access rules."""
    def setUp(self):
        super().setUp()
        server.FAILURES.clear()
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.worker = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.worker.start()
        self.host = '127.0.0.1:' + str(self.http.server_port)
        self.addCleanup(self.close)
        state.save(self.dash / 'admin.json', {'password': state.password_hash('strong-password-123')})
        state.atomic(self.dash / 'session-key', 'b' * 64)
        expires = str(int(time.time() + 600))
        self.cookie = 'gateway_session=' + expires + '.' + hmac.new(b'b' * 64, expires.encode(), hashlib.sha256).hexdigest()

    def close(self):
        self.http.shutdown()
        self.http.server_close()
        self.worker.join()

    def request(self, path, data=None, cookie=None, origin=None):
        headers = {'Content-Type': 'application/json'}
        if cookie:
            headers['Cookie'] = cookie
        if origin:
            headers['Origin'] = origin
        req = urllib.request.Request('http://' + self.host + path, data=None if data is None else json.dumps(data).encode(), headers=headers)
        try:
            return urllib.request.urlopen(req)
        except urllib.error.HTTPError as response:
            return response

    def test_device_list_reports_each_connection_path(self):
        status = {'User': {'7': {'LoginName': 'owner@example.com'}},
                  'Self': {'ID': 'self', 'HostName': 'gateway', 'OS': 'linux', 'UserID': 7, 'Online': True, 'TailscaleIPs': ['100.64.0.1'],
                           'PrimaryRoutes': ['192.0.2.0/24', '0.0.0.0/0'], 'LastSeen': '0001-01-01T00:00:00Z'},
                  'Peer': {
                      'a': {'HostName': 'phone', 'OS': 'iOS', 'UserID': 7, 'Online': True, 'Active': True, 'Relay': 'tok', 'CurAddr': ''},
                      'b': {'HostName': 'laptop', 'OS': 'macOS', 'Online': True, 'Active': True, 'Relay': 'tok', 'CurAddr': '198.51.100.2:41641'},
                      'c': {'HostName': 'tablet', 'OS': 'android', 'Online': True, 'Active': True, 'Relay': 'hkg', 'PeerRelay': '198.51.100.9:40000:vni:3'},
                      'd': {'HostName': 'server', 'OS': 'linux', 'Tags': ['tag:server'], 'Online': True, 'Active': False, 'Relay': 'sin'},
                      'e': {'HostName': 'old', 'OS': 'windows', 'Online': False, 'LastSeen': '2026-01-02T03:04:05Z'},
                      'f': {'HostName': 'se-got-wg-001.mullvad.ts.net', 'Online': True, 'Location': {'Country': 'Sweden'}}}}
        # A tailnet's own DERP server appears under its configured region name.
        derp = json.dumps({'Regions': {'901': {'RegionID': 901, 'RegionCode': 'tok', 'RegionName': 'My DERP'}}}).encode()
        with patch.object(server, 'tailscale_local_api', return_value=derp) as local:
            devices = server.tailscale_devices(status)
        local.assert_called_once_with('derpmap', method='GET')
        self.assertEqual([d['name'] for d in devices], ['gateway', 'laptop', 'phone', 'server', 'tablet', 'old'])
        paths = {d['name']: d['path'] for d in devices}
        self.assertEqual(paths['gateway'], {'kind': 'self'})
        self.assertEqual(paths['laptop'], {'kind': 'direct', 'address': '198.51.100.2:41641'})
        self.assertEqual(paths['phone'], {'kind': 'derp', 'region': 'tok', 'name': 'My DERP'})
        with patch.object(server, 'tailscale_local_api', side_effect=OSError):
            self.assertEqual(server.tailscale_devices(status)[2]['path'], {'kind': 'derp', 'region': 'tok', 'name': ''})
        self.assertEqual(paths['tablet'], {'kind': 'peer-relay', 'address': '198.51.100.9:40000'})
        self.assertEqual(paths['server'], {'kind': 'idle'})
        self.assertEqual(devices[0]['routes'], ['192.0.2.0/24'])
        self.assertEqual(devices[0]['last_seen'], '')
        self.assertEqual(devices[0]['owner'], 'owner@example.com')
        self.assertEqual(devices[3]['owner'], 'tag:server')
        self.assertEqual(devices[-1]['last_seen'], '2026-01-02T03:04:05Z')

    def test_terminal_follows_the_login_setting_and_needs_the_same_origin(self):
        ttyd = self.root / 'ttyd'
        ttyd.write_text('#!/bin/sh\n')
        ttyd.chmod(0o755)
        with patch.object(server, 'TTYD', ttyd):
            with self.request('/api/auth/terminal') as response:
                self.assertEqual(response.status, 401)
            with self.request('/api/auth/terminal', cookie=self.cookie) as response:
                self.assertEqual(response.status, 204)
            with self.request('/api/auth/terminal', cookie=self.cookie, origin='http://' + self.host) as response:
                self.assertEqual(response.status, 204)
            with self.request('/api/auth/terminal', cookie=self.cookie, origin='https://elsewhere.invalid') as response:
                self.assertEqual(response.status, 403)
            with self.request('/api/terminal', cookie=self.cookie) as response:
                self.assertEqual(json.load(response), {'available': True, 'reason': ''})
            # With password login off, the terminal opens like the rest of the desktop, but still only from this page.
            admin = state.read(self.dash / 'admin.json')
            state.save(self.dash / 'admin.json', {**admin, 'login_required': False})
            with self.request('/api/auth/terminal', origin='http://' + self.host) as response:
                self.assertEqual(response.status, 204)
            with self.request('/api/auth/terminal', origin='https://elsewhere.invalid') as response:
                self.assertEqual(response.status, 403)
            with self.request('/api/terminal') as response:
                self.assertEqual(json.load(response), {'available': True, 'reason': ''})
            with patch.dict(os.environ, {'GATEWAY_INSTALL_MODE': 'native'}), self.request('/api/terminal') as response:
                self.assertEqual(json.load(response)['reason'], 'native')
        with patch.object(server, 'TTYD', self.root / 'missing'), self.request('/api/terminal', cookie=self.cookie) as response:
            self.assertEqual(json.load(response), {'available': False, 'reason': 'image'})


class AppearanceTests(DataTest):
    def test_allowed_fits_and_default_wallpaper(self):
        for fit in ('cover', 'contain', 'stretch', 'center', 'tile'):
            with self.subTest(fit=fit):
                self.assertEqual(server.validate_appearance({'fit': fit, 'image': PNG_PIXEL, 'theme': 'auto', 'wallpaper': 'coast'}),
                                 {'fit': fit, 'image': PNG_PIXEL, 'theme': 'auto', 'wallpaper': 'coast'})
        self.assertEqual(server.validate_appearance({}), {'fit': 'cover', 'image': '', 'theme': 'auto', 'wallpaper': 'coast'})

    def test_theme_wallpaper_selections_and_injection(self):
        for theme in ('light', 'dark', 'auto'):
            for wallpaper in ('coast', 'mountain', 'dusk', 'forest'):
                self.assertEqual(server.validate_appearance({'theme': theme, 'wallpaper': wallpaper}),
                                 {'fit': 'cover', 'image': '', 'theme': theme, 'wallpaper': wallpaper})
        for value in ({'theme': 'system'}, {'wallpaper': '../secret'}, {'wallpaper': 'url(javascript:alert(1))'},
                      {'theme': None}, {'wallpaper': ['coast']}):
            with self.subTest(value=value), self.assertRaises(ValueError):server.validate_appearance(value)

    def test_icon_catalog_allows_only_bundled_svg_ids(self):
        icons = self.root / 'web/icons'
        icons.mkdir(parents=True)
        (icons / 'docker.svg').write_text('<svg/>')
        state.save(icons / 'catalog.json', [{'id': 'docker'}, {'id': 'missing'}, {'id': '../secret'}])
        fake_source = self.root / 'app/server.py'
        with patch.object(server, '__file__', str(fake_source)), patch.object(server.Path, 'is_dir', return_value=False):
            self.assertTrue(server.valid_card_icon('docker'))
            for icon in ('missing', '../secret', '/tmp/icon', 'docker.svg', 'Docker', 'unknown'):
                self.assertFalse(server.valid_card_icon(icon), icon)

    def test_bad_image_formats_and_sizes_are_rejected(self):
        bad_images = [None, 7, 'https://example.invalid/wallpaper.png',
                      'data:image/png;base64,not-base64!', 'data:image/png;base64,a',
                      'data:image/jpeg;base64,' + PNG_PIXEL.split(',', 1)[1],
                      'data:image/gif;base64,R0lGODlh',
                      'data:image/png;base64,' + 'A' * (4 * 1024 * 1024)]
        for image in bad_images:
            with self.subTest(image_type=type(image).__name__, prefix=str(image)[:40]):
                with self.assertRaises(ValueError):
                    server.validate_appearance({'image': image})
        with self.assertRaises(ValueError):
            server.validate_appearance({'fit': 'url(javascript:alert(1))'})

    def test_restore_rejects_malicious_wallpaper_before_mutating_services(self):
        malicious = {'fit': 'cover', 'image': 'data:image/svg+xml;base64,PHN2Zy8+'}
        package = self.restore_package(**{'dashboard/appearance.json': json.dumps(malicious)})
        with patch.object(updates, 'control') as control:
            with self.assertRaises(ValueError):
                server.restore(package)
            control.assert_not_called()
        self.assertEqual(self.config.read_bytes(), self.original_config)
        self.assertFalse((self.dash / 'appearance.json').exists())


class ImportTests(DataTest):
    def existing_providers(self):
        value = state.config()
        value['hosts'] = {'home.arpa': '192.0.2.251'}
        value['proxy-providers'] = {
            name: {'type': 'http', 'url': 'https://example.invalid/' + name,
                   'path': 'providers/' + name + '.yaml'} for name in ('A', 'B')}
        state.write_config(value)
        for name in ('A', 'B'):
            state.atomic(self.config.parent / ('providers/' + name + '.yaml'), 'cache-' + name)
        return value

    @patch.object(legacy.subprocess, 'run')
    @patch.object(legacy, 'controller_request', return_value=b'{"version":"test"}')
    def test_identical_save_checks_live_service_without_reload_or_download(self, controller, run):
        value = self.existing_providers()
        before = self.config.read_bytes()
        h = self.handler(yaml.safe_dump(value))
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 200)
        self.assertTrue(h.reply.call_args.args[1]['unchanged'])
        self.assertEqual(self.config.read_bytes(), before)
        controller.assert_called_once_with('/version')
        run.assert_not_called()
        self.assertFalse((self.config.parent / 'backups').exists())

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request')
    def test_rule_edit_reuses_unchanged_provider_caches_without_network_refresh(self, controller, run):
        value = self.existing_providers()
        value['rules'] = ['DOMAIN,example.test,DIRECT', 'MATCH,DIRECT']
        def reload(*args, **kwargs):
            for name in ('A', 'B'):
                self.assertEqual((self.config.parent / ('providers/' + name + '.yaml')).read_text(), 'cache-' + name)
            return b'{}'
        controller.side_effect = reload
        h = self.handler(yaml.safe_dump(value))
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 200)
        self.assertEqual(controller.call_count, 1)
        self.assertEqual(controller.call_args.args[0], '/configs?force=true')
        self.assertEqual(state.config()['rules'], value['rules'])
        self.assertEqual(h.reply.call_args.args[1]['refreshed_providers'], [])

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request')
    def test_changed_subscription_refreshes_only_changed_provider(self, controller, run):
        value = self.existing_providers()
        value['proxy-providers']['A']['url'] = 'https://example.invalid/new'
        def reload(path, **kwargs):
            self.assertEqual((self.config.parent / 'providers/B.yaml').read_text(), 'cache-B')
            self.assertFalse((self.config.parent / 'providers/A.yaml').exists())
            return b'{"proxies":[{"name":"new"}]}'
        controller.side_effect = reload
        h = self.handler(yaml.safe_dump(value))
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 200)
        self.assertEqual([c.args[0] for c in controller.call_args_list],
                         ['/configs?force=true', '/providers/proxies/A', '/providers/proxies/A'])
        self.assertEqual(h.reply.call_args.args[1]['refreshed_providers'], [{'name': 'A', 'nodes': 1}])

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request', return_value=b'{"proxies":[{"name":"fresh"}]}')
    def test_explicit_subscription_refresh_still_fetches_unchanged_providers(self, controller, run):
        value = self.existing_providers()
        with patch.object(server, 'fetch_subscription', return_value=yaml.safe_dump(value)):
            result = server.refresh_subscription('https://example.invalid/sub', 0)
        self.assertEqual([p['name'] for p in result['refreshed_providers']], ['A', 'B'])
        self.assertEqual(sum(c.kwargs.get('method') == 'PUT' for c in controller.call_args_list), 3)

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request', return_value=b'{"proxies":[{"name":"fresh"}]}')
    def test_missing_cache_is_refetched_even_when_configuration_is_unchanged(self, controller, run):
        value = self.existing_providers()
        (self.config.parent / 'providers/A.yaml').unlink()
        h = self.handler(yaml.safe_dump(value))
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 200)
        self.assertEqual(h.reply.call_args.args[1]['refreshed_providers'], [{'name': 'A', 'nodes': 1}])

    @patch.object(legacy.subprocess, 'run')
    @patch.object(legacy, 'controller_request', side_effect=OSError('unavailable'))
    def test_identical_save_does_not_report_success_when_service_is_unavailable(self, controller, run):
        value = self.existing_providers()
        before = self.config.read_bytes()
        h = self.handler(yaml.safe_dump(value))
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 400)
        self.assertEqual(self.config.read_bytes(), before)
        run.assert_not_called()

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request')
    def test_changed_subscription_failure_restores_both_provider_caches(self, controller, run):
        value = self.existing_providers()
        before = self.config.read_bytes()
        value['proxy-providers']['A']['url'] = 'https://example.invalid/new'
        controller.side_effect = [b'{}', ValueError('download failed'), b'{}']
        h = self.handler(yaml.safe_dump(value))
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 400)
        self.assertEqual(self.config.read_bytes(), before)
        for name in ('A', 'B'):
            self.assertEqual((self.config.parent / ('providers/' + name + '.yaml')).read_text(), 'cache-' + name)

    def handler(self, content, revision=None):
        h = server.Handler.__new__(server.Handler)
        h.headers = {}
        h.body = lambda *args: {'content': content, 'filename': 'import.yaml',
                                'revision': revision or legacy.revision(self.config.read_bytes())}
        h.reply = Mock()
        return h

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request', return_value=b'{}')
    def test_import_preserves_gateway_identity_and_listeners(self, controller, run):
        h = self.handler('proxies: []\nrules: [MATCH,DIRECT]\nsecret: foreign\nredir-port: 99\ndns: {listen: ":9"}\nproxy-providers: null\n')
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 200)
        result = state.config()
        self.assertEqual(result['secret'], 'local-controller-key')
        self.assertEqual(result['redir-port'], 7892)
        self.assertEqual(result['dns']['fake-ip-filter'], [])
        self.assertEqual(result['proxy-providers'], {})
        self.assertEqual(result['hosts']['home.arpa'],'192.0.2.251')
        self.assertEqual(run.call_args.kwargs['env']['SAFE_PATHS'],str(self.root))

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request', return_value=b'{}')
    def test_import_keeps_custom_hosts_and_restores_configured_local_domain(self, controller, run):
        settings=state.settings();settings['domain']='gateway.home.arpa'
        state.save(self.dash/'settings.json',settings)
        h=self.handler('proxies: []\nhosts:\n  gateway.home.arpa: 203.0.113.1\n  nas.home.arpa: 192.0.2.249\n')
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0],200)
        self.assertEqual(state.config()['hosts'],{'gateway.home.arpa':'192.0.2.251','nas.home.arpa':'192.0.2.249'})

    @patch.object(legacy.subprocess, 'run', return_value=Mock(returncode=0))
    @patch.object(legacy, 'controller_request')
    def test_failed_provider_refresh_restores_config_and_cache(self, controller, run):
        cache = self.config.parent / 'providers/nodes.yaml'
        state.atomic(cache, 'old node cache')
        controller.side_effect = [b'{}', ValueError('download failed'), b'{}']
        h = self.handler('proxies: []\nproxy-providers:\n  Nodes:\n    type: http\n    path: providers/nodes.yaml\n    url: https://example.invalid/nodes\n')
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 400)
        self.assertEqual(self.config.read_bytes(), self.original_config)
        self.assertEqual(cache.read_text(), 'old node cache')
        self.assertEqual(controller.call_count, 3)

    def test_stale_revision_cannot_apply(self):
        h = self.handler('proxies: []', 'stale')
        legacy.Handler.apply_config(h)
        self.assertEqual(h.reply.call_args.args[0], 409)
        self.assertEqual(self.config.read_bytes(), self.original_config)

    def test_provider_paths_cannot_escape_or_overwrite_config(self):
        outside = self.root / 'private'
        outside.mkdir()
        (self.config.parent / 'escape').symlink_to(outside)
        for path in ('../private/secret', '/etc/passwd', 'config.yaml', 'escape/secret'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                legacy.validate_providers({'rule-providers': {'a': {'path': path}}})


class RestoreTests(DataTest):
    @patch.object(updates, 'wait_health')
    @patch.object(updates, 'control')
    @patch.object(server, 'command')
    def test_restore_keeps_local_network_identity_and_rewrites_domain(self, command, control, health):
        server.restore(self.restore_package())
        result = state.config()
        self.assertEqual(result['secret'], 'local-controller-key')
        self.assertEqual(result['redir-port'], 7892)
        self.assertEqual(result['tproxy-port'], 7893)
        self.assertFalse(result['ipv6'])
        self.assertEqual(result['hosts']['gateway.home.arpa'], '192.0.2.251')
        agh = yaml.safe_load((self.root / 'adguard/AdGuardHome.yaml').read_text())
        self.assertEqual(agh['filtering']['rewrites'], [{'domain': 'gateway.home.arpa', 'answer': '192.0.2.251'}])

    @patch.object(updates, 'wait_health', side_effect=[ValueError('new failed'), None, None, None])
    @patch.object(updates, 'control')
    @patch.object(server, 'command')
    def test_health_failure_restores_adguard_even_if_missing_from_archive(self, command, control, health):
        before = {p: p.read_bytes() for p in (self.config, self.dash / 'settings.json', self.root / 'adguard/AdGuardHome.yaml')}
        with self.assertRaisesRegex(ValueError, '已回退'):
            server.restore(self.restore_package())
        for path, original in before.items():
            self.assertEqual(path.read_bytes(), original)

    @patch.object(updates, 'control')
    def test_rejects_archive_traversal_and_invalid_settings_before_stopping(self, control):
        for payload in (self.archive({'../bad': 'x'}), self.restore_package(**{'dashboard/settings.json': '{}'})):
            with self.assertRaises(ValueError):
                server.restore(payload)
        control.assert_not_called()

    @patch.object(updates, 'wait_health')
    @patch.object(updates, 'control')
    @patch.object(server, 'command')
    def test_snapshot_copy_failure_preserves_live_files(self, command, control, health):
        before = self.config.read_bytes()
        with patch.object(server.shutil, 'copy2', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(ValueError, '已回退'):
                server.restore(self.restore_package())
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(state.settings()['domain'], 'home.arpa')

    @patch.object(updates, 'control')
    @patch.object(server, 'command')
    def test_restore_failure_recovers_provider_cache_modified_during_start(self, command, control):
        cache=self.root/'mihomo/providers/nodes.yaml'
        state.atomic(cache,'old nodes')
        def fail_new_health(component):
            if cache.read_text()=='old nodes' and state.settings()['domain']=='gateway.home.arpa':
                state.atomic(cache,'corrupt new cache')
                raise ValueError('failed new configuration')
        with patch.object(updates,'wait_health',side_effect=fail_new_health):
            with self.assertRaisesRegex(ValueError,'已回退'):
                server.restore(self.restore_package())
        self.assertEqual(cache.read_text(),'old nodes')


class UpgradeTests(DataTest):
    def setUp(self):
        super().setUp()
        self.prior = self.root / 'components/versions/panel/old'
        self.prior.mkdir(parents=True)
        (self.prior / 'index.html').write_text('old')
        self.link = self.root / 'components/current/panel'
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to(self.prior)
        self.manifest = {'component': 'panel', 'version': 'v2'}

    def test_all_components_are_discovered_and_accepted_by_update_api(self):
        components = ('mihomo', 'adguard', 'tailscale', 'panel')
        with patch.object(updates, 'discover', side_effect=lambda c: {'version':'v2'}):
            self.assertEqual(set(updates.check()), set(components))
        for component in components:
            handler = server.Handler.__new__(server.Handler)
            handler.path = '/api/updates/install'
            handler.same_origin = lambda: True
            handler.authorized = lambda: True
            handler.body = lambda: {'component':component}
            handler.reply = Mock()
            with patch.object(server, 'submit', return_value={'id':'fixture'}) as submit, patch.object(updates, 'upgrade') as upgrade:
                handler.post()
                submit.call_args.args[1]()
                upgrade.assert_called_once_with(component)
                handler.reply.assert_called_once_with(202, {'id':'fixture'})

    def install(self, manifest, dest):
        dest.mkdir(parents=True)
        (dest / 'index.html').write_text('new')

    @patch.object(updates, 'control')
    def test_download_failure_does_not_stop_service(self, control):
        with patch.object(updates, 'install_asset', side_effect=ValueError('bad digest')):
            with self.assertRaises(ValueError):
                updates.upgrade('panel', self.manifest)
        control.assert_not_called()
        self.assertEqual(self.link.resolve(), self.prior)

    @patch.object(updates, 'command')
    @patch.object(updates, 'control')
    @patch.object(updates, 'wait_health')
    def test_partial_snapshot_never_overwrites_working_data(self, health, control, command):
        before = self.config.read_bytes()
        def incomplete(source, dest, **kwargs):
            dest.mkdir(parents=True)
            (dest / 'partial').write_text('incomplete')
            raise OSError('disk full')
        with patch.object(updates, 'install_asset', side_effect=self.install), patch.object(updates.shutil, 'copytree', side_effect=incomplete):
            with self.assertRaisesRegex(ValueError, '已恢复'):
                updates.upgrade('panel', self.manifest)
        self.assertEqual(self.config.read_bytes(), before)
        self.assertEqual(self.link.resolve(), self.prior)

    @patch.object(updates, 'command')
    @patch.object(updates, 'control')
    @patch.object(updates, 'wait_health', side_effect=[ValueError('failed'), None])
    def test_health_failure_restores_old_binary_and_data(self, health, control, command):
        before = self.config.read_bytes()
        with patch.object(updates, 'install_asset', side_effect=self.install):
            with self.assertRaisesRegex(ValueError, '已恢复'):
                updates.upgrade('panel', self.manifest)
        self.assertEqual(self.link.resolve(), self.prior)
        self.assertEqual(self.config.read_bytes(), before)

    @patch.object(updates, 'command')
    @patch.object(updates, 'control')
    @patch.object(updates, 'wait_health', side_effect=ValueError('still broken'))
    def test_failed_rollback_is_reported_accurately(self, health, control, command):
        with patch.object(updates, 'install_asset', side_effect=self.install):
            with self.assertRaisesRegex(ValueError, '自动恢复未通过'):
                updates.upgrade('panel', self.manifest)

    @patch.object(updates, 'control')
    @patch.object(updates, 'wait_health')
    def test_successful_upgrade_persists_new_target_and_backup(self, health, control):
        with patch.object(updates, 'install_asset', side_effect=self.install):
            result = updates.upgrade('panel', self.manifest)
        self.assertNotEqual(self.link.resolve(), self.prior)
        self.assertTrue((self.root / 'backups' / result['backup'] / 'mihomo/config.yaml').is_file())

    @patch.object(updates, 'tailscale_identity', return_value={'BackendState': 'Running', 'Self': {'ID': 'different'}, 'TailscaleIPs': ['100.64.0.2']})
    def test_tailscale_identity_change_fails_acceptance(self, status):
        with self.assertRaisesRegex(ValueError, '身份'):
            updates.verify_tailscale_identity({'BackendState': 'Running', 'Self': {'ID': 'original'}, 'TailscaleIPs': ['100.64.0.1']})

    @patch.object(updates.time,'sleep')
    @patch.object(updates,'health')
    def test_tailscale_restart_waits_until_original_identity_reconnects(self, health, sleep):
        baseline={'BackendState':'Running','Self':{'ID':'original'},'TailscaleIPs':['100.64.0.1']}
        with patch.object(updates,'tailscale_identity',side_effect=[{'BackendState':'Starting'},baseline]):
            updates.wait_health('tailscale',baseline)
        self.assertEqual(health.call_count,2)
        sleep.assert_called_once_with(1)


class ProxyDraftTests(DataTest):
    def draft(self, config, **request):
        content = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
        result = proxy_editor.draft({'content': content, **request})
        return result.get('content', content), result['model']

    def test_empty_sections_open_in_editor_and_compile(self):
        exit_node = {'name': 'HK', 'type': 'http', 'server': '192.0.2.10', 'port': 8080}
        for key in ('proxies', 'proxy-groups', 'rules', 'sub-rules', 'proxy-providers', 'rule-providers'):
            config = {'mode': 'rule', 'proxies': [exit_node], 'proxy-groups': [{'name': routing.AI, 'type': 'select'}],
                      'rules': ['MATCH,DIRECT'], key: None}
            with self.subTest(key=key):
                content, model = self.draft(config)
                self.assertIsInstance(model['groups'], list)
                compiled = egress.effective(yaml.safe_load(content))
                self.assertIsInstance(compiled.get('proxy-groups', []), list)

    def test_legacy_provider_selector_is_retired_in_one_pass(self):
        provider = {'type': 'http', 'url': 'https://example.com/sub', 'path': routing.provider_cache('sub1')}
        config = {'mode': 'rule', 'proxy-providers': {'sub1': provider},
                  'proxies': [{'name': 'HK', 'type': 'http', 'server': '192.0.2.10', 'port': 8080}],
                  'proxy-groups': [{'name': 'AI', 'type': 'select', 'proxies': ['HK', 'sub1'], 'default-selected': 'sub1'},
                                   {'name': 'sub1', 'type': 'select', 'use': ['sub1']}],
                  'rules': ['MATCH,DIRECT']}
        content, model = self.draft(config)
        self.assertNotIn('sub1', [group['name'] for group in model['groups']])
        self.assertEqual(self.draft(yaml.safe_load(content))[0], content)
        pool = routing.pool(yaml.safe_load(content))
        self.assertEqual(pool['proxies'], ['HK', routing.RELAY])
        self.assertNotIn('default-selected', pool)



class ProxyEditorEditTests(DataTest):
    """The visual editor's draft edits: the previous requests, plus removing exits and groups and adding domains."""

    def base(self):
        provider = {'type': 'http', 'url': 'https://example.com/sub', 'path': routing.provider_cache('sub')}
        return {'mode': 'rule', 'proxy-providers': {'sub': provider},
                'proxies': [{'name': 'US', 'type': 'http', 'server': '192.0.2.10', 'port': 8080, 'dialer-proxy': routing.RELAY},
                            {'name': 'JP', 'type': 'socks5', 'server': '192.0.2.20', 'port': 1080}],
                'proxy-groups': [{'name': routing.AI, 'type': 'select', 'proxies': ['US', 'JP'], 'default-selected': 'JP'},
                                 {'name': 'Google', 'type': 'select', 'proxies': [routing.AI, 'DIRECT']}],
                'rule-providers': {'google': {'type': 'inline', 'behavior': 'domain', 'payload': ['+.google.com']},
                                   'shared': {'type': 'inline', 'behavior': 'domain', 'payload': ['+.example.org']}},
                'rules': ['DOMAIN-SUFFIX,openai.com,' + routing.AI, 'RULE-SET,google,Google', 'RULE-SET,shared,Google',
                          'RULE-SET,shared,' + routing.AI, 'GEOIP,CN,DIRECT', 'MATCH,DIRECT']}

    def edit(self, config, **edit):
        content = yaml.safe_dump(config, allow_unicode=True, sort_keys=False)
        result = proxy_editor.draft({'content': content, 'edit': edit})
        return yaml.safe_load(result['content']), result['model']

    def node(self, config, name):
        return next(n for n in config['proxies'] if n['name'] == name)

    def test_http_exits_always_dial_through_the_relay(self):
        config, model = self.edit(self.base(), kind='exit', name='SG', type='http', server='192.0.2.30', port='3128',
                                  deviceExit=True, **{'dialer-proxy': routing.RELAY})
        self.assertEqual(self.node(config, 'SG')['dialer-proxy'], routing.RELAY)
        self.assertIn('SG', model['deviceExits'])
        self.assertTrue(model['relayReady'])
        # An empty choice from an older client still gets the relay, HTTPS included.
        config, _ = self.edit(config, kind='exit', original='US', name='US', type='http', server='192.0.2.10',
                              port='8080', tls=True, deviceExit=True, **{'dialer-proxy': ''})
        self.assertEqual(self.node(config, 'US')['dialer-proxy'], routing.RELAY)
        with self.assertRaisesRegex(ValueError, 'HTTP 出口必须先经过机场节点'):
            self.edit(self.base(), kind='exit', original='US', name='US', type='http', server='192.0.2.10',
                      port='8080', deviceExit=True, **{'dialer-proxy': 'JP'})
        # SOCKS5 exits keep the optional choice.
        config, _ = self.edit(self.base(), kind='exit', original='JP', name='JP', type='socks5', server='192.0.2.20',
                              port='1080', deviceExit=True, **{'dialer-proxy': ''})
        self.assertNotIn('dialer-proxy', self.node(config, 'JP'))
        with self.assertRaisesRegex(ValueError, '自身'):
            self.edit(self.base(), kind='exit', original='JP', name='JP', type='socks5', server='192.0.2.20',
                      port='1080', deviceExit=True, **{'dialer-proxy': 'JP'})

    def test_exit_removal_keeps_devices_and_groups_working(self):
        config = self.base()
        proxy_editor.edit_binding(config, {'ip': '192.0.2.40-49', 'target': 'US'})
        with self.assertRaisesRegex(ValueError, '192.0.2.40-192.0.2.49'):
            self.edit(config, kind='exit', original='US', remove=True)
        config = self.base()
        config['proxy-groups'][1]['proxies'] = ['US', 'DIRECT']
        with self.assertRaisesRegex(ValueError, 'Google'):
            self.edit(config, kind='exit', original='US', remove=True)
        config, model = self.edit(self.base(), kind='exit', original='JP', remove=True)
        self.assertNotIn('JP', [n['name'] for n in config['proxies']])
        pool = routing.pool(config)
        self.assertEqual(pool['proxies'], ['US', routing.RELAY])
        self.assertNotIn('default-selected', pool)
        self.assertEqual(model['deviceExits'], ['US'])

    def test_group_lifecycle_routes_domains_to_its_exit(self):
        create = {'kind': 'group', 'name': 'YouTube', 'type': 'select', 'proxies': ['US'], 'use': []}
        config, model = self.edit(self.base(), **create)
        config, model = self.edit(config, kind='domains', group='YouTube', type='DOMAIN-SUFFIX',
                                  domains='https://www.youtube.com/watch?v=1\n+.googlevideo.com, ytimg.com  youtube.com')
        rules = config['rules']
        added = ['DOMAIN-SUFFIX,www.youtube.com,YouTube', 'DOMAIN-SUFFIX,googlevideo.com,YouTube',
                 'DOMAIN-SUFFIX,ytimg.com,YouTube', 'DOMAIN-SUFFIX,youtube.com,YouTube']
        self.assertEqual(rules[rules.index('GEOIP,CN,DIRECT') - 4:rules.index('GEOIP,CN,DIRECT')], added)
        group = next(g for g in model['groups'] if g['name'] == 'YouTube')
        self.assertEqual((group['exit'], group['domains'], group['use']), ('US', 4, ['sub']))
        config, _ = self.edit(config, kind='domains', group='YouTube', domains=['youtube.com', 'youtu.be'])
        self.assertEqual(config['rules'].count('DOMAIN-SUFFIX,youtube.com,YouTube'), 1)
        self.assertEqual(config['rules'].index('DOMAIN-SUFFIX,youtu.be,YouTube'),
                         config['rules'].index('DOMAIN-SUFFIX,youtube.com,YouTube') + 1)
        config, model = self.edit(config, kind='group', original='YouTube', name='Video', type='select',
                                  proxies=['DIRECT', 'US'], use=group['use'])
        video = next(g for g in config['proxy-groups'] if g['name'] == 'Video')
        self.assertEqual((video['proxies'], video['use']), (['DIRECT', 'US'], ['sub']))
        self.assertIn('DOMAIN-SUFFIX,youtu.be,Video', config['rules'])
        config, model = self.edit(config, kind='group', original='Video', remove=True)
        self.assertFalse([rule for rule in config['rules'] if rule.endswith(',Video')])
        self.assertNotIn('Video', [g['name'] for g in model['groups']])
        config, _ = self.edit(config, kind='group', original='Google', remove=True)
        self.assertNotIn('google', config['rule-providers'])
        self.assertIn('shared', config['rule-providers'])

    def test_group_changes_that_would_break_routing_are_refused(self):
        config = self.base()
        config['rules'][-1] = 'MATCH,Google'
        with self.assertRaisesRegex(ValueError, '兜底'):
            self.edit(config, kind='group', original='Google', remove=True)
        with self.assertRaisesRegex(ValueError, '内置'):
            self.edit(self.base(), kind='group', original=routing.AI, remove=True)
        with self.assertRaisesRegex(ValueError, '自身'):
            self.edit(self.base(), kind='group', original='Google', name='Google', type='select',
                      proxies=['Google', 'DIRECT'], use=[])
        with self.assertRaisesRegex(ValueError, '域名'):
            self.edit(self.base(), kind='domains', group='Google', domains='exa(mple).com')
        config, model = self.edit(self.base(), kind='default-exit', target='US')
        self.assertEqual(routing.pool(config)['default-selected'], 'US')
        self.assertEqual(next(g for g in model['groups'] if g['name'] == routing.AI)['exit'], 'US')


class StateTests(DataTest):
    def test_portable_desktop_link_tracks_scheme_port_and_preserves_saved_target(self):
        with patch.dict(os.environ, {'GATEWAY_MODE':'false', 'NOVNC_TLS':'0', 'GATEWAY_WORKSTATION_PORT':'16080'},clear=True):
            self.assertEqual(server.validate_desktop({})['workstation_url'],'http://127.0.0.1:16080/')
            saved={'workstation_url':'https://workstation.example:6080/','order':[]}
            self.assertEqual(server.validate_desktop(saved),saved)
        with patch.dict(os.environ, {'GATEWAY_WORKSTATION_URL':'https://private.example/'},clear=True):
            self.assertEqual(server.validate_desktop({})['workstation_url'],'https://private.example/')

    def test_adguard_health_uses_persisted_native_dns_port(self):
        path=self.root/'adguard/AdGuardHome.yaml'
        config=yaml.safe_load(path.read_text());config['dns']['port']=1053
        state.atomic(path,yaml.safe_dump(config))
        with patch('urllib.request.urlopen',return_value=io.BytesIO(b'{"running":true}')), \
             patch.object(updates,'command',return_value=Mock(stdout='192.0.2.251\n')) as probe:
            updates.health('adguard')
        self.assertEqual(probe.call_args.args[0][2:4],['-p','1053'])

    def test_initial_admin_env_default_and_existing_password_preservation(self):
        with patch.dict(os.environ, {'GATEWAY_ADMIN_PASSWORD': 'a'}):state.initialize_admin()
        original = (self.dash / 'admin.json').read_bytes()
        self.assertTrue(state.password_valid('a', state.read(self.dash / 'admin.json')['password']))
        with patch.dict(os.environ, {'GATEWAY_ADMIN_PASSWORD': 'another'}):state.initialize_admin()
        self.assertEqual((self.dash / 'admin.json').read_bytes(), original)
        (self.dash / 'admin.json').unlink()
        with patch.dict(os.environ, {}, clear=True):state.initialize_admin()
        self.assertTrue(state.password_valid('root', state.read(self.dash / 'admin.json')['password']))
        (self.dash / 'admin.json').unlink()
        with patch.dict(os.environ, {'GATEWAY_ADMIN_PASSWORD': ''}), self.assertRaises(ValueError):state.initialize_admin()
        self.assertFalse((self.dash / 'admin.json').exists())

    def test_password_scrypt_rejects_wrong_password(self):
        stored = state.password_hash('a secure password')
        self.assertTrue(state.password_valid('a secure password', stored))
        self.assertFalse(state.password_valid('different password', stored))

    def test_domain_rewrite_is_idempotent_and_avoids_fake_ip(self):
        state.domain_config('HOME.ARPA.')
        state.domain_config('home.arpa')
        c = state.config()
        self.assertEqual(c['hosts']['home.arpa'], '192.0.2.251')
        self.assertEqual(c['dns']['fake-ip-filter'].count('home.arpa'), 1)
        self.assertTrue(c['dns']['use-hosts'])

    def test_https_only_tlds_and_invalid_domains_rejected(self):
        for domain in ('home.dev', 'no spaces.arpa', '-bad.arpa', 'single'):
            with self.assertRaises(ValueError):
                state.local_domain(domain)

    @patch.object(updates, 'wait_health')
    @patch.object(updates, 'control')
    @patch.object(legacy, 'controller_request')
    def test_domain_change_stops_adguard_before_editing_and_validates(self, controller, control, health):
        server.update_domain('gateway.home.arpa')
        self.assertEqual(control.call_args_list[0].args, ('stop', 'adguard'))
        self.assertEqual(control.call_args_list[-1].args, ('start', 'adguard'))
        self.assertEqual(state.settings()['domain'], 'gateway.home.arpa')
        health.assert_called_once_with('adguard')

    @patch.object(server, 'command')
    @patch.object(updates, 'wait_health', side_effect=[ValueError('failed DNS'), None])
    @patch.object(updates, 'control')
    @patch.object(legacy, 'controller_request')
    def test_domain_health_failure_restores_both_yaml_and_settings(self, controller, control, health, command):
        paths=(self.config,self.root/'adguard/AdGuardHome.yaml',self.dash/'settings.json')
        before={p:p.read_bytes() for p in paths}
        with self.assertRaisesRegex(ValueError, '已恢复'):
            server.update_domain('gateway.home.arpa')
        for p,body in before.items():
            self.assertEqual(p.read_bytes(),body)


class AssetTests(DataTest):
    def test_wrong_digest_never_creates_component_directory(self):
        destination=self.root/'new-version'
        with patch.object(releases,'download',return_value=b'corrupt'):
            with self.assertRaisesRegex(ValueError,'SHA256'):
                releases.install_asset({'component':'panel','url':'https://example.invalid','sha256':'0'*64},destination)
        self.assertFalse(destination.exists())

    def test_unsafe_archive_paths_are_rejected(self):
        body=self.archive({'../secret':'malicious'})
        with patch.object(releases,'download',return_value=body):
            with self.assertRaisesRegex(ValueError,'不安全'):
                releases.install_asset({'component':'panel','url':'https://example.invalid','sha256':hashlib.sha256(body).hexdigest()},self.root/'new-version')
        self.assertFalse((self.root/'secret').exists())

    def test_valid_official_digest_extracts_panel_with_version_manifest(self):
        body=self.archive({'dist/index.html':'<html>dashboard</html>'})
        destination=self.root/'new-version'
        manifest={'component':'panel','version':'v2','url':'https://example.invalid','sha256':hashlib.sha256(body).hexdigest()}
        with patch.object(releases,'download',return_value=body):
            releases.install_asset(manifest,destination)
        self.assertEqual((destination/'index.html').read_text(),'<html>dashboard</html>')
        self.assertEqual(json.loads((destination/'version.json').read_text()),manifest)


if __name__ == '__main__':
    unittest.main()
