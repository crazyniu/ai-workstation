#!/usr/bin/env python3
import base64,hashlib,hmac,http.client,io,ipaddress,json,os,re,secrets,shutil,socket,subprocess,tarfile,tempfile,threading,time,urllib.parse,urllib.request,uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
import yaml
import legacy
from state import ROOT,DASH,CONFIG,LOCK,read,save,atomic,settings,command,config,write_config,password_hash,password_valid,validate_password,domain_config,local_domain,lan_ip,lan_networks
import updates
import web_release
import favicon
import lan_transfer
import clash_live
import proxy_editor
import rule_sets
MAX_BODY=36*1024*1024
JOBS={}
FAILURES={}
JOB_LOCK=threading.Lock()
DESKTOP_BUILTINS=('builtin:clash','builtin:adguard','builtin:tailscale','builtin:workstation','builtin:files','builtin:settings','builtin:proxy','builtin:terminal')
# Gateway apps, in their default Dock order. Each one and every link sits either
# in the Dock or at a cell of the desktop grid.
SYSTEM_APPS=('builtin:settings','builtin:proxy','builtin:files','builtin:workstation','builtin:terminal','builtin:clash','builtin:adguard')
GRID_LIMIT=100

def default_workstation_url():
    configured=os.environ.get('GATEWAY_WORKSTATION_URL')
    if configured:return configured
    portable=os.environ.get('GATEWAY_MODE','true')=='false'
    host='127.0.0.1' if portable else os.environ.get('GATEWAY_WORKSTATION_ADDRESS','192.168.1.251')
    scheme='http' if os.environ.get('NOVNC_TLS','1')=='0' else 'https'
    port=int(os.environ.get('GATEWAY_WORKSTATION_PORT','6080'))
    return f'{scheme}://{host}:{port}/'

def validate_desktop(value):
    if not isinstance(value,dict):raise ValueError('桌面设置必须为对象')
    url=value.get('workstation_url',default_workstation_url())
    if not isinstance(url,str) or not 1<=len(url)<=500 or any(c.isspace() or ord(c)<32 for c in url):
        raise ValueError('请输入有效的工作站 HTTP(S) 地址')
    try:
        parsed=urllib.parse.urlsplit(url)
        valid=parsed.scheme in ('http','https') and parsed.hostname and not parsed.username and not parsed.password
        port=parsed.port
    except ValueError:valid=False;port=None
    if not valid or port is not None and not 1<=port<=65535:raise ValueError('请输入有效的工作站 HTTP(S) 地址')
    order=value.get('order',[])
    if not isinstance(order,list) or len(order)>1000+len(DESKTOP_BUILTINS) or any(not isinstance(i,str) or not i or len(i)>100 for i in order) or len(set(order))!=len(order):
        raise ValueError('桌面排序无效')
    result={'workstation_url':url,'order':order}
    limit=1000+len(DESKTOP_BUILTINS)
    if 'dock' in value:
        dock=value['dock']
        if not isinstance(dock,list) or len(dock)>limit or any(not isinstance(i,str) or not i or len(i)>100 for i in dock) or len(set(dock))!=len(dock):
            raise ValueError('程序坞设置无效')
        result['dock']=dock
    if 'positions' not in value:return result
    positions=value['positions']
    # A desktop cell is [column from the right edge, row from the top].
    cell=lambda p:isinstance(p,list) and len(p)==2 and all(type(n) is int and 0<=n<GRID_LIMIT for n in p)
    if not isinstance(positions,dict) or len(positions)>limit or any(not isinstance(k,str) or not k or len(k)>100 or not cell(p) for k,p in positions.items()):
        raise ValueError('桌面图标位置无效')
    if len({tuple(p) for p in positions.values()})!=len(positions) or set(positions)&set(result.get('dock',[])):
        raise ValueError('桌面图标位置重复')
    result['positions']=positions
    return result

def desktop_settings(cards):
    value=validate_desktop(read(DASH/'desktop.json',{}))
    ids=[*DESKTOP_BUILTINS,*(c['id'] for c in cards)]
    value['order']=[i for i in value['order'] if i in ids]
    if 'builtin:workstation' in value['order'] and 'builtin:files' not in value['order']:
        value['order'].insert(value['order'].index('builtin:workstation')+1, 'builtin:files')
    value['order'] += [i for i in ids if i not in value['order']]
    known={*SYSTEM_APPS,*(c['id'] for c in cards)}
    value['dock']=[i for i in value.get('dock',SYSTEM_APPS) if i in known]
    value['positions']={i:p for i,p in value.get('positions',{}).items() if i in known and i not in value['dock']}
    return value

def save_desktop(value,keep_url=False):
    # Saving a layout keeps an unsaved workstation link derived from the deployment.
    value=dict(value)
    if not keep_url and 'workstation_url' not in read(DASH/'desktop.json',{}):del value['workstation_url']
    # The default Dock is not stored, so apps added in later versions still join it.
    if value.get('dock')==list(SYSTEM_APPS):del value['dock']
    if not value.get('positions',True):del value['positions']
    save(DASH/'desktop.json',value)

def ts(args,timeout=15):
    return command([str(ROOT/'components/current/tailscale/tailscale'),'--socket=/run/tailscale/tailscaled.sock']+args,timeout=timeout,check=False)

def tailscale_local_api(path,payload=None,method='POST'):
    # Use the same private Unix socket as the CLI; never expose identity preferences in argv.
    connection=http.client.HTTPConnection('local-tailscaled.sock',timeout=8)
    connection.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    try:
        connection.sock.settimeout(8);connection.sock.connect('/run/tailscale/tailscaled.sock')
        if method=='GET':connection.request('GET','/localapi/v0/'+path)
        else:connection.request(method,'/localapi/v0/'+path,json.dumps(payload),{'Content-Type':'application/json'})
        response=connection.getresponse();body=response.read()
        if response.status not in (200,204):raise ValueError('Tailscale 连接请求失败，请检查服务后重试')
        return body
    finally:connection.close()

def tailscale_raw_status():
    try:
        value=json.loads(ts(['status','--json']).stdout)
        return value if isinstance(value,dict) else {}
    except (ValueError,OSError,subprocess.SubprocessError):return {}

def tailscale_status():
    s=tailscale_raw_status();me=s.get('Self') or {};error=''
    try:networks=lan_networks()
    except (ValueError,OSError,subprocess.SubprocessError):networks=[];error='未检测到局域网子网，请检查网关网络连接'
    applied=settings().get('tailscale',{})
    configured=bool(networks) and applied.get('auto_routes') is True and applied.get('accept_routes') is True and applied.get('routes')==','.join(networks)
    primary=me.get('PrimaryRoutes') or []
    if error:route_state='error';note=error
    elif s.get('BackendState')!='Running':route_state='waiting';note='连接后自动配置内网访问，无需填写网段。'
    elif not me.get('Online'):route_state='waiting';note='正在重新连接 Tailscale，恢复后自动配置内网访问。'
    elif not configured:route_state='configuring';note='正在自动配置内网访问…'
    elif set(networks)<=set(primary):route_state='active';note='子网路由已生效，可从已授权的 Tailscale 设备访问内网。'
    else:route_state='pending';note='子网已自动发布，正在等待 Tailscale 路由批准或启用。'
    if not error and s.get('BackendState')=='Running':error=read(DASH/'tailscale-error.json',{}).get('error','')
    if error:route_state='error';note=error
    return {'state':s.get('BackendState','Unavailable'),'ips':s.get('TailscaleIPs',[]),'online':me.get('Online',False),
            'name':me.get('HostName',''),'login_url':s.get('AuthURL',''),'has_identity':bool(s.get('HaveNodeKey') or s.get('TailscaleIPs')),
            'routes':{'routes':','.join(networks),'accept_routes':True,'auto_routes':True},'route_state':route_state,
            'peers':sum(bool(p.get('Online')) for p in (s.get('Peer') or {}).values()),
            'primary_routes':primary,'approval_note':note,'health':s.get('Health') or [],
            'devices':tailscale_devices(s) if s.get('BackendState')=='Running' else []}

def tailscale_regions():
    # Region names from the DERP map in use, including a tailnet's own DERP servers.
    try:value=json.loads(tailscale_local_api('derpmap',method='GET'))
    except (ValueError,OSError,AttributeError,http.client.HTTPException):return {}
    regions=value.get('Regions') if isinstance(value,dict) else None
    return {r['RegionCode']:r.get('RegionName') or r['RegionCode'] for r in (regions or {}).values()
            if isinstance(r,dict) and isinstance(r.get('RegionCode'),str)}

def tailscale_path(peer,regions):
    """How traffic to a peer travels right now, as `tailscale status` reports it."""
    if not peer.get('Active'):return {'kind':'idle'}
    if peer.get('CurAddr'):return {'kind':'direct','address':peer['CurAddr']}
    if peer.get('PeerRelay'):return {'kind':'peer-relay','address':peer['PeerRelay'].split(':vni:')[0]}
    if peer.get('Relay'):return {'kind':'derp','region':peer['Relay'],'name':regions.get(peer['Relay'],'')}
    return {'kind':'idle'}

def tailscale_devices(s,regions=None):
    users=s.get('User') or {}
    def device(node,path):
        user=users.get(str(node.get('UserID')),{}) if not node.get('Tags') else {}
        seen=node.get('LastSeen') or ''
        return {'id':str(node.get('ID','')),'name':node.get('HostName') or (node.get('DNSName') or '').split('.')[0] or '—',
                'dns':(node.get('DNSName') or '').rstrip('.'),'os':node.get('OS',''),'ips':node.get('TailscaleIPs') or [],
                'online':bool(node.get('Online')),'last_seen':'' if seen.startswith('0001-') else seen,
                'owner':', '.join(node.get('Tags') or []) or user.get('LoginName') or user.get('DisplayName') or '',
                'routes':[r for r in node.get('PrimaryRoutes') or [] if r not in ('0.0.0.0/0','::/0')],
                'exit_node':bool(node.get('ExitNode')),'rx':node.get('RxBytes',0),'tx':node.get('TxBytes',0),'path':path}
    me=s.get('Self')
    devices=[device(me,{'kind':'self'})] if me else []
    # Mullvad exit locations are listed as peers too; they are not devices of this tailnet.
    peers=[p for p in (s.get('Peer') or {}).values() if isinstance(p,dict) and not p.get('Location')]
    peers.sort(key=lambda p:(not p.get('Online'),(p.get('HostName') or p.get('DNSName') or '').lower()))
    regions=tailscale_regions() if regions is None and any(p.get('Active') and p.get('Relay') for p in peers) else regions or {}
    return devices+[device(p,tailscale_path(p,regions)) for p in peers[:500]]

TTYD=Path('/usr/local/bin/ttyd')

def terminal_state():
    # The terminal ships with the gateway image: an online Web upgrade cannot add it.
    if os.environ.get('GATEWAY_INSTALL_MODE')=='native':return {'available':False,'reason':'native'}
    if not os.access(TTYD,os.X_OK):return {'available':False,'reason':'image'}
    return {'available':True,'reason':''}

def configure_tailscale_routes():
    # Serialize with upgrades/restore; always verify against daemon preferences after a restart.
    with LOCK:
        routes=','.join(lan_networks())
        result=ts(['debug','prefs'])
        try:current=json.loads(result.stdout);current=current if isinstance(current,dict) else {}
        except ValueError:current={}
        advertised=set(current.get('AdvertiseRoutes') or [])-{'0.0.0.0/0','::/0'}
        if (result.returncode or advertised!=set(routes.split(','))
                or current.get('RouteAll') is not True or current.get('CorpDNS') is not False or current.get('NoSNAT') is not False):
            result=ts(['set','--accept-dns=false','--accept-routes=true','--snat-subnet-routes=true','--advertise-routes='+routes])
            if result.returncode:raise ValueError('自动配置内网访问失败，系统会重试；请检查 Tailscale 服务')
        prefs={'routes':routes,'accept_routes':True,'auto_routes':True}
        value=settings()
        if value.get('tailscale')!=prefs:value['tailscale']=prefs;save(DASH/'settings.json',value)
        (DASH/'tailscale-error.json').unlink(missing_ok=True)
    return prefs

def connect_tailscale():
    before=tailscale_raw_status()
    if not before.get('BackendState'):
        updates.control('start','tailscale')
        updates.wait_health('tailscale')
        before=tailscale_raw_status()
    configure_tailscale_routes()
    # Start with the current full profile, avoiding CLI up's accidental-setting-revert rules.
    current=ts(['debug','prefs'])
    try:prefs=json.loads(current.stdout)
    except ValueError:prefs=None
    if current.returncode or not isinstance(prefs,dict):raise ValueError('无法读取 Tailscale 配置，请检查服务后重试')
    prefs.update(WantRunning=True,LoggedOut=False)
    prefs['ControlURL']=prefs.get('ControlURL') or 'https://controlplane.tailscale.com'
    tailscale_local_api('start',{'UpdatePrefs':prefs})
    if before.get('BackendState') in ('NeedsLogin','NoState') or not (before.get('HaveNodeKey') or before.get('TailscaleIPs')):
        tailscale_local_api('login-interactive',{})
    deadline=time.monotonic()+8
    while True:
        status=tailscale_status()
        if status['login_url'] or status['state'] in ('Running','NeedsMachineAuth'):return status
        if time.monotonic()>=deadline:raise ValueError('无法连接 Tailscale，请检查网络或服务后重试')
        time.sleep(.3)

def maintain_tailscale_routes():
    with LOCK:
        with JOB_LOCK:
            if any(j['status']=='running' for j in JOBS.values()):return
        if tailscale_raw_status().get('BackendState')!='Running':return
        try:configure_tailscale_routes()
        except Exception as exc:
            message=str(exc) if isinstance(exc,ValueError) else '自动配置内网访问失败，系统会重试'
            save(DASH/'tailscale-error.json',{'error':message})

def tailscale_scheduler():
    while True:
        try:maintain_tailscale_routes()
        except Exception:pass  # Daemon starting/unavailable; retry independently of subscription refresh.
        time.sleep(30)

def submit(kind,work):
    with JOB_LOCK:
        if web_release.running() or any(j['status']=='running' for j in JOBS.values()):raise ValueError('有任务正在执行，请等待完成')
        ident=uuid.uuid4().hex;JOBS[ident]={'id':ident,'kind':kind,'status':'running','started':time.time()}
        if len(JOBS)>64:
            del JOBS[next(iter(JOBS))]
        submitted=JOBS[ident].copy()
    def run():
        try:done={'status':'success','result':work()}
        except Exception as exc:
            done={'status':'error','error':str(exc) if isinstance(exc,ValueError) else '操作失败，请检查服务状态'}
        with JOB_LOCK:
            JOBS[ident].update(done,finished=time.time())
            save(DASH/'last-job.json',JOBS[ident])
    threading.Thread(target=run,daemon=True).start()
    return submitted

def fetch_subscription(url):
    parsed=urllib.parse.urlparse(url)
    if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('请输入有效的 HTTP(S) 配置订阅链接')
    request=urllib.request.Request(url,headers={'User-Agent':'clash.meta'})
    with urllib.request.urlopen(request,timeout=30) as r:data=r.read(2*1024*1024+1)
    if len(data)>2*1024*1024:raise ValueError('订阅超过 2 MB')
    content=data.decode('utf-8-sig');value=yaml.safe_load(content)
    if not isinstance(value,dict) or not any(k in value for k in ('proxies','proxy-providers','proxy-groups')):
        raise ValueError('订阅必须返回 Clash/Mihomo YAML 配置')
    return content


def validate_appearance(value):
    if not isinstance(value,dict):raise ValueError('个性化设置必须为对象')
    fit=value.get('fit','cover');image=value.get('image','')
    theme=value.get('theme','auto');wallpaper=value.get('wallpaper','coast')
    if theme not in ('light','dark','auto'):raise ValueError('请选择有效的显示模式')
    if wallpaper not in ('coast','mountain','dusk','forest'):raise ValueError('请选择内置壁纸')
    if fit not in ('cover','contain','stretch','center','tile'):raise ValueError('请选择有效的壁纸显示方式')
    if not isinstance(image,str) or len(image)>4*1024*1024:raise ValueError('壁纸需要小于 3 MB')
    if image:
        match=re.fullmatch(r'data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)',image)
        if not match:raise ValueError('请选择 PNG、JPEG 或 WebP 图片')
        try:raw=base64.b64decode(match[2],validate=True)
        except ValueError:raise ValueError('图片数据无效')
        signatures={'png':raw.startswith(b'\x89PNG\r\n\x1a\n'),'jpeg':raw.startswith(b'\xff\xd8\xff'),'webp':raw.startswith(b'RIFF') and raw[8:12]==b'WEBP'}
        if not signatures[match[1]]:raise ValueError('图片格式与内容不一致')
    return {'fit':fit,'image':image,'theme':theme,'wallpaper':wallpaper}

def valid_card_icon(icon):
    if icon=='auto':return True
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,63}',icon):return False
    web=web_release.ACTIVE/'web'
    catalog=read(web/'icons/catalog.json',[])
    if isinstance(catalog,dict):catalog=catalog.get('icons',[])
    allowed={'link','clash','adguard','tailscale','server','folder','globe'}
    if isinstance(catalog,list):allowed.update(item.get('id') for item in catalog if isinstance(item,dict))
    return icon in allowed and (web/'icons'/f'{icon}.svg').is_file()

def session_tokens(header):
    # Cookies are shared by every service on this host regardless of port.
    # SimpleCookie drops the whole header when any of them uses a value it
    # rejects (JSON, spaces), so read only the gateway's own cookie here.
    for item in header.split(';'):
        name,separator,value=item.strip().partition('=')
        if separator and name=='gateway_session':yield value.strip()

class Handler(legacy.Handler):
    def reply(self,status,payload):
        body=json.dumps(payload,ensure_ascii=False).encode();self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(body)))
        self.end_headers();self.wfile.write(body)
    def body(self,limit=MAX_BODY):
        try:size=int(self.headers.get('Content-Length','0'))
        except ValueError:raise ValueError('无效请求')
        if not 0<=size<=limit:raise ValueError('请求超过限制')
        try:value=json.loads(self.rfile.read(size) or '{}')
        except (ValueError,UnicodeError):raise ValueError('无效 JSON')
        if not isinstance(value,dict):raise ValueError('请求必须为对象')
        return value
    def session(self):
        try:
            with LOCK:key=(DASH/'session-key').read_text().encode()
        except FileNotFoundError:return False
        for token in session_tokens(self.headers.get('Cookie','')):
            expires,_,signature=token.partition('.')
            if (re.fullmatch(r'[0-9]{1,20}',expires) and int(expires)>time.time()
                    and hmac.compare_digest(signature.encode(),hmac.new(key,expires.encode(),hashlib.sha256).hexdigest().encode())):
                return True
        return False
    def login_reply(self):
        expires=str(int(time.time()+43200));signature=hmac.new((DASH/'session-key').read_text().encode(),expires.encode(),hashlib.sha256).hexdigest()
        self.send_response(200);self.send_header('Set-Cookie',f'gateway_session={expires}.{signature}; Path=/; HttpOnly; SameSite=Strict; Max-Age=43200');self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(b'{"ok":true}')
    def same_origin(self):
        origin=self.headers.get('Origin')
        return not origin or urllib.parse.urlparse(origin).netloc==self.headers.get('Host')
    def login_required(self):
        return read(DASH/'admin.json',{}).get('login_required') is not False
    def access_allowed(self):
        with LOCK:return not self.login_required() or self.session()
    def authorized(self):
        if not self.access_allowed():self.reply(401,{'error':'请先登录'});return False
        return True
    def do_GET(self):
        if self.path.startswith(lan_transfer.PREFIX):return lan_transfer.handle(self)
        try:self.get()
        except Exception as exc:self.reply(400,{'error':str(exc) if isinstance(exc,ValueError) else '暂时无法读取，请检查服务状态'})
    def get(self):
        path=urllib.parse.urlparse(self.path).path
        if path=='/api/web-version':self.reply(200,{'tag':web_release.installed()});return
        if path=='/api/auth':
            with LOCK:value={'initialized':(DASH/'admin.json').exists(),'authenticated':self.access_allowed(),'login_required':self.login_required()}
            self.reply(200,value);return
        if path=='/api/auth/check':
            self.send_response(204 if self.access_allowed() else 401);self.end_headers();return
        if path=='/api/auth/terminal':
            # The terminal follows the gateway's own login setting; its WebSocket must come from this page.
            self.send_response(401 if not self.access_allowed() else 204 if self.same_origin() else 403);self.end_headers();return
        if not self.authorized():return
        if path=='/api/frame-check':
            query=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:framable,reason=favicon.frame_check(query.get('url',[''])[0],query.get('origin',[''])[0])
            except ValueError:self.reply(400,{'error':'链接地址无效'});return
            self.reply(200,{'framable':framable,'reason':reason});return
        if path=='/api/favicon':
            query=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:result=favicon.get_icon(query.get('url',[''])[0])
            except (ValueError,OSError,http.client.HTTPException):result=None
            if not result:self.reply(404,{'error':'网站图标暂不可用'});return
            body,mime=result
            self.send_response(200);self.send_header('Content-Type',mime)
            self.send_header('Content-Length',str(len(body)))
            self.send_header('Cache-Control','private, max-age=3600')
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'none'; sandbox")
            self.end_headers();self.wfile.write(body);return
        if path=='/api/appearance':self.reply(200,validate_appearance(read(DASH/'appearance.json',{})));return
        if path=='/api/cards':
            with LOCK:
                cards=legacy.read_cards();value={'cards':cards,'desktop':desktop_settings(cards)}
            self.reply(200,value);return
        if path=='/api/proxy/config':
            content=CONFIG.read_bytes();self.reply(200,{'filename':'config.yaml','content':content.decode(),'revision':legacy.revision(content)});return
        if path=='/api/proxy/live':self.reply(200,clash_live.snapshot());return
        if path=='/api/status':
            r=command(updates.SUPERVISOR+['status'],check=False)
            self.reply(200,{'services':r.stdout,'configured':read(DASH/'proxy-state.json',{}).get('configured',False),'domain':settings()['domain'],'address':lan_ip()});return
        if path=='/api/settings':self.reply(200,settings());return
        if path=='/api/tailscale':self.reply(200,tailscale_status());return
        if path=='/api/terminal':self.reply(200,terminal_state());return
        if path=='/api/web-release':self.reply(200,web_release.info());return
        if path=='/api/web-release/job':self.reply(200,web_release.progress());return
        if path=='/api/updates':
            with JOB_LOCK:
                job=next((j.copy() for j in JOBS.values() if j['status']=='running'),None) or read(DASH/'last-job.json')
            self.reply(200,{'components':updates.manifests(),'checked':read(DASH/'releases.json',{}),'job':job});return
        if path.startswith('/api/jobs/'):
            with JOB_LOCK:job=dict(JOBS.get(path.split('/')[-1]) or read(DASH/'last-job.json',{}))
            if job.get('id')!=path.split('/')[-1]:self.reply(404,{'error':'任务不存在'});return
            self.reply(200,job);return
        if path=='/api/backup':
            stream=io.BytesIO()
            with LOCK, tarfile.open(fileobj=stream,mode='w:gz') as archive:
                for name in backup_paths():
                    p=ROOT/name
                    if p.is_file():archive.add(p,arcname=name,recursive=False)
            self.reply(200,{'filename':'gateway-backup-'+time.strftime('%Y%m%d')+'.tgz','data':base64.b64encode(stream.getvalue()).decode()});return
        self.reply(404,{'error':'接口不存在'})
    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path==lan_transfer.PREFIX+'mcp':return lan_transfer.handle(self)
        try:self.post()
        except legacy.ConfigConflict as exc:self.reply(409,{'error':str(exc)})
        except Exception as exc:self.reply(400,{'error':str(exc) if isinstance(exc,ValueError) else '操作失败，请检查输入及服务状态'})
    def post(self):
        path=urllib.parse.urlparse(self.path).path
        if not self.same_origin():self.reply(403,{'error':'请从本网关页面操作'});return
        if path in ('/api/auth/setup','/api/auth/login'):
            data=self.body(8192);password=validate_password(data.get('password',''));address=self.headers.get('X-Real-IP',self.client_address[0])
            with LOCK:
                attempts=[t for t in FAILURES.get(address,[]) if t>time.time()-300]
                if len(attempts)>=10:self.reply(429,{'error':'尝试过多，请五分钟后重试'});return
                admin=read(DASH/'admin.json')
                if path.endswith('setup'):
                    if admin:raise ValueError('管理员已设置，请登录')
                    save(DASH/'admin.json',{'password':password_hash(password)})
                elif not admin or not password_valid(password,admin['password']):
                    FAILURES[address]=attempts+[time.time()];self.reply(401,{'error':'密码错误'});return
                FAILURES.pop(address,None)
                self.login_reply()
            return
        if not self.authorized():return
        if path=='/api/auth/logout':
            self.send_response(200);self.send_header('Set-Cookie','gateway_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0');self.end_headers();self.wfile.write(b'{}');return
        if path=='/api/proxy/config':
            self.apply_config();return
        if path=='/api/proxy/draft':
            self.reply(200,proxy_editor.draft(self.body(4*1024*1024)));return
        if path=='/api/proxy/rule-set':
            self.reply(200,rule_sets.refresh(str(self.body(8192).get('name',''))));return
        data=self.body(8192) if path in ('/api/password','/api/auth/settings') else self.body()
        if path in ('/api/password','/api/auth/settings'):
            if path=='/api/password':password=validate_password(data.get('password',''))
            elif type(data.get('login_required')) is not bool:raise ValueError('请选择是否启用密码登录')
            current=data.get('current_password','')
            if not isinstance(current,str) or len(current)>256:raise ValueError('请输入当前密码')
            with LOCK:
                # Re-check under the same lock as rotation to serialize concurrent requests.
                if not self.authorized():return
                address=self.headers.get('X-Real-IP',self.client_address[0])
                attempts=[t for t in FAILURES.get(address,[]) if t>time.time()-300]
                if len(attempts)>=10:self.reply(429,{'error':'尝试过多，请五分钟后重试'});return
                admin=read(DASH/'admin.json')
                if not admin or not password_valid(current,admin['password']):
                    FAILURES[address]=attempts+[time.time()]
                    self.reply(400,{'error':'当前密码错误'});return
                FAILURES.pop(address,None)
                if path=='/api/password':admin['password']=password_hash(password)
                else:admin['login_required']=data['login_required']
                save(DASH/'admin.json',admin)
                atomic(DASH/'session-key',secrets.token_hex(32))
                self.login_reply()
            return
        if path=='/api/appearance':
            value=validate_appearance(data)
            with LOCK:save(DASH/'appearance.json',value)
            self.reply(200,value);return
        if path=='/api/cards':
            card=self.validate_card(data);card['id']=uuid.uuid4().hex
            with LOCK:
                cards=legacy.read_cards()
                if len(cards)>=1000:raise ValueError('最多保存 1000 个桌面链接')
                cards.append(card);legacy.write_cards(cards)
            self.reply(201,{'ok':True});return
        if path=='/api/cards/order':
            ids=data.get('ids',[])
            with LOCK:
                cards=legacy.read_cards();desktop=desktop_settings(cards);custom={c['id'] for c in cards}
                if not isinstance(ids,list) or any(not isinstance(i,str) for i in ids) or len(set(ids))!=len(ids):raise ValueError('排序列表已变化，请刷新')
                if set(ids)==set(desktop['order']):desktop['order']=ids
                elif set(ids)==custom:
                    # Older clients and the custom-link controls keep builtins in place.
                    ordered=iter(ids);desktop['order']=[next(ordered) if i in custom else i for i in desktop['order']]
                else:raise ValueError('排序列表已变化，请刷新')
                save_desktop(desktop)
                lookup={c['id']:c for c in cards};legacy.write_cards([lookup[i] for i in desktop['order'] if i in lookup])
            self.reply(200,{'ok':True});return
        if path=='/api/desktop/layout':
            layout=validate_desktop({'dock':data.get('dock'),'positions':data.get('positions',{})})
            with LOCK:
                cards=legacy.read_cards();desktop=desktop_settings(cards)
                if not {*layout['dock'],*layout['positions']}<={*SYSTEM_APPS,*(c['id'] for c in cards)}:raise ValueError('桌面已变化，请刷新')
                desktop.update(dock=layout['dock'],positions=layout['positions']);save_desktop(desktop)
                value=desktop_settings(cards)
            self.reply(200,value);return
        if path=='/api/settings/workstation':
            url=validate_desktop({'workstation_url':data.get('url')})['workstation_url']
            with LOCK:
                value=desktop_settings(legacy.read_cards());value['workstation_url']=url;save_desktop(value,keep_url=True)
            self.reply(200,value);return
        if path=='/api/subscription':
            url=str(data.get('url','')).strip();hours=int(data.get('interval_hours',0))
            if hours not in (0,1,6,12,24):raise ValueError('请选择有效更新间隔')
            self.reply(200,refresh_subscription(url,hours));return
        if path=='/api/subscription/refresh':
            self.reply(200,refresh_subscription());return
        if path=='/api/settings/domain':
            update_domain(str(data.get('domain','')))
            self.reply(200,{'ok':True});return
        if path=='/api/tailscale/action':
            action=data.get('action')
            if action in ('login','connect','start'):
                self.reply(202,submit('tailscale-connect',connect_tailscale));return
            if action in ('disconnect','stop'):
                def disconnect():
                    if ts(['down']).returncode:raise ValueError('断开失败，请检查 Tailscale 服务后重试')
                    return {'ok':True}
                self.reply(202,submit('tailscale-disconnect',disconnect));return
            if action=='restart':
                def restart():
                    updates.control('restart','tailscale');updates.wait_health('tailscale')
                    if tailscale_raw_status().get('BackendState')=='Running':configure_tailscale_routes()
                    return tailscale_status()
                self.reply(202,submit('tailscale-restart',restart));return
            if action=='logout':
                def logout():
                    if ts(['logout']).returncode:raise ValueError('Tailscale 退出失败')
                    return {'ok':True}
                self.reply(202,submit('tailscale-logout',logout));return
            raise ValueError('无效操作')
        if path=='/api/tailscale/settings':
            configure_tailscale_routes()
            self.reply(200,{'ok':True,'note':'内网子网已自动配置'});return
        if path=='/api/web-release/check':self.reply(200,web_release.info(refresh=True));return
        if path=='/api/web-release/install':
            with JOB_LOCK:
                if any(j['status']=='running' for j in JOBS.values()):raise ValueError('请先等待当前任务完成')
                job=web_release.begin(data.get('tag'))
            self.reply(202,job);return
        if path=='/api/updates/check':self.reply(202,submit('check-updates',updates.check));return
        if path=='/api/updates/install':
            component=data.get('component')
            if component not in updates.COMPONENTS:raise ValueError('无效服务')
            self.reply(202,submit('upgrade-'+component,lambda:updates.upgrade(component)));return
        if path=='/api/restore':
            payload=base64.b64decode(data.get('data',''),validate=True)
            self.reply(202,submit('restore',lambda:restore(payload)));return
        self.reply(404,{'error':'接口不存在'})
    def validate_card(self,data):
        card=super().validate_card(dict(data,tag=data.get('tag') or '链接'))
        icon=str(data.get('icon','link'))
        if not valid_card_icon(icon):raise ValueError('请选择图标')
        card['icon']=icon;return card
    def card_id(self):
        path=urllib.parse.urlsplit(self.path).path
        match=re.fullmatch(r'/api/cards/([^/]+)',path)
        if not match:
            self.reply(404,{'error':'链接不存在'})
            return None
        return urllib.parse.unquote(match[1])

    def do_PATCH(self):
        self.change_card(delete=False)

    def do_PUT(self):
        if self.path.startswith(lan_transfer.PREFIX):return lan_transfer.handle(self)
        self.reply(404,{'error':'接口不存在'})

    def do_DELETE(self):
        if self.path.startswith(lan_transfer.PREFIX):return lan_transfer.handle(self)
        self.change_card(delete=True)

    def change_card(self,delete):
        if not self.same_origin():self.reply(403,{'error':'请从本网关页面操作'});return
        if not self.authorized():return
        ident=self.card_id()
        if ident is None:return
        try:
            card=None if delete else self.validate_card(self.body(8192))
            with LOCK:
                cards=legacy.read_cards()
                index=next((i for i,item in enumerate(cards) if item['id']==ident),None)
                if index is None:
                    self.reply(404,{'error':'链接不存在'});return
                if delete:cards.pop(index)
                else:cards[index]=dict(card,id=ident)
                legacy.write_cards(cards)
            self.reply(200,{'ok':True})
        except ValueError as exc:self.reply(400,{'error':str(exc)})

def backup_paths():
    return ['mihomo/config.yaml','adguard/AdGuardHome.yaml','tailscale/tailscaled.state']+['dashboard/'+n for n in ('cards.json','settings.json','proxy-state.json','appearance.json','desktop.json')]

def update_domain(value):
    domain=local_domain(value)
    with LOCK:
        s=settings();stopped=False;snapshot={};changed=False
        paths=(CONFIG,ROOT/'adguard/AdGuardHome.yaml',DASH/'settings.json')
        try:
            # AdGuard saves its configuration on shutdown; stop before editing YAML.
            updates.control('stop','adguard');stopped=True
            snapshot={p:p.read_bytes() for p in paths}
            changed=True
            domain_config(domain,s['domain'])
            s['domain']=domain;save(DASH/'settings.json',s)
            legacy.controller_request('/configs?force=true',method='PUT',body={'path':str(CONFIG)})
            updates.control('start','adguard');updates.wait_health('adguard')
        except Exception as exc:
            try:
                if stopped:
                    command(updates.SUPERVISOR+['stop','adguard'],check=False)
                    if changed:
                        for p,body in snapshot.items():atomic(p,body)
                        legacy.controller_request('/configs?force=true',method='PUT',body={'path':str(CONFIG)})
                    updates.control('start','adguard');updates.wait_health('adguard')
            except Exception as rollback_exc:raise ValueError('域名更新失败，自动恢复未通过检查；请检查服务日志') from rollback_exc
            raise ValueError('域名更新失败，已恢复原设置') from exc

def restore(payload):
    if len(payload)>24*1024*1024:raise ValueError('备份过大')
    allowed=set(backup_paths());files={};total=0
    with tarfile.open(fileobj=io.BytesIO(payload),mode='r:gz') as archive:
        for m in archive:
            total+=m.size
            if m.name not in allowed or not m.isfile() or m.name in files or total>32*1024*1024:raise ValueError('无效或不安全的备份')
            files[m.name]=archive.extractfile(m).read()
    if 'mihomo/config.yaml' not in files or 'dashboard/settings.json' not in files:raise ValueError('备份缺少必要配置')
    c=yaml.safe_load(files['mihomo/config.yaml']);s=json.loads(files['dashboard/settings.json'])
    if not isinstance(c,dict) or not isinstance(s,dict):raise ValueError('备份配置无效')
    local_domain(s.get('domain',''))
    legacy.validate_providers(c)
    subscription=s.get('subscription');prefs=s.get('tailscale')
    if not isinstance(subscription,dict) or subscription.get('interval_hours',0) not in (0,1,6,12,24) or not isinstance(subscription.get('url',''),str):raise ValueError('备份订阅设置无效')
    if not isinstance(prefs,dict) or type(prefs.get('accept_routes'))!=bool or not isinstance(prefs.get('routes'),str):raise ValueError('备份路由设置无效')
    for route in prefs['routes'].split(','):
        if route.strip() and ipaddress.ip_network(route.strip(),strict=False).prefixlen==0:raise ValueError('备份包含默认路由，请在设置页配置子网路由')
    for key in ('last_attempt','last_updated'):
        if key in subscription and (type(subscription[key]) not in (int,float) or subscription[key]<0):raise ValueError('备份订阅时间无效')
    if 'dashboard/appearance.json' in files:validate_appearance(json.loads(files['dashboard/appearance.json']))
    if 'dashboard/desktop.json' in files:validate_desktop(json.loads(files['dashboard/desktop.json']))
    if 'dashboard/cards.json' in files:
        cards=json.loads(files['dashboard/cards.json']);ids=set();validator=Handler.__new__(Handler)
        if not isinstance(cards,list) or len(cards)>1000:raise ValueError('备份桌面无效')
        for card in cards:
            if not isinstance(card,dict) or not isinstance(card.get('id'),str) or not card['id'] or card['id'] in ids or card['id'] in DESKTOP_BUILTINS:raise ValueError('备份桌面链接无效')
            validator.validate_card(card);ids.add(card['id'])
    if 'adguard/AdGuardHome.yaml' in files:
        agh=yaml.safe_load(files['adguard/AdGuardHome.yaml'])
        if not isinstance(agh,dict) or not isinstance(agh.get('dns'),dict):raise ValueError('备份 DNS 配置无效')
        # This installation authenticates the native UI at Nginx, never a LAN listener.
        agh.setdefault('http',{})['address']='127.0.0.1:3000';agh['users']=[]
    with LOCK:
        backup=ROOT/'backups'/('restore-'+uuid.uuid4().hex);backup.mkdir(parents=True)
        if 'adguard/AdGuardHome.yaml' in files:
            local_dns=yaml.safe_load((ROOT/'adguard/AdGuardHome.yaml').read_text())['dns']
            agh['dns']['bind_hosts']=local_dns.get('bind_hosts',['0.0.0.0'])
            agh['dns']['port']=local_dns['port']
            files['adguard/AdGuardHome.yaml']=yaml.safe_dump(agh,sort_keys=False).encode()
        previous_domain=settings()['domain']
        stopped=[];snapshot_complete=False;changed=False
        # domain_config also edits AdGuard even when it was omitted by the archive.
        affected=set(files)|{'mihomo/config.yaml','adguard/AdGuardHome.yaml'}
        state_dirs=('mihomo','adguard','tailscale');existing_dirs=set();existed=set()
        try:
            for service in ('mihomo','adguard','tailscale'):updates.control('stop',service);stopped.append(service)
            # Validation and startup can rewrite provider/geodata caches and service
            # databases. Roll back complete stopped state, not only uploaded YAML.
            for name in state_dirs:
                source=ROOT/name
                if source.exists():shutil.copytree(source,backup/name);existing_dirs.add(name)
            for name in affected:
                if name.split('/')[0] in state_dirs:continue
                dest=ROOT/name
                if dest.exists():
                    existed.add(name)
                    out=backup/name;out.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(dest,out)
            snapshot_complete=True
            # Preserve this installation's controller identity and addresses when importing another deployment.
            current=config()
            legacy.preserve_gateway_settings(c,current,edit_network=True)
            files['mihomo/config.yaml']=yaml.safe_dump(c,sort_keys=False).encode()
            changed=True
            for name,body in files.items():atomic(ROOT/name,body)
            domain_config(s['domain'],previous_domain)
            command(['/opt/gateway/runtime/service','mihomo-test'],timeout=40)
            for service in stopped:updates.control('start',service)
            for service in stopped:updates.wait_health(service)
        except Exception as exc:
            try:
                for service in stopped:command(updates.SUPERVISOR+['stop',service],check=False)
                if snapshot_complete and changed:
                    for name in state_dirs:
                        target=ROOT/name
                        if target.exists():shutil.rmtree(target)
                        if name in existing_dirs:shutil.copytree(backup/name,target)
                    for name in affected:
                        if name.split('/')[0] in state_dirs:continue
                        if name in existed:atomic(ROOT/name,(backup/name).read_bytes())
                        else:(ROOT/name).unlink(missing_ok=True)
                for service in stopped:updates.control('start',service)
                for service in stopped:updates.wait_health(service)
            except Exception as rollback_exc:
                raise ValueError('恢复失败，自动回退未通过检查；请保留数据并检查备份 '+backup.name) from rollback_exc
            raise ValueError('恢复失败，已回退原配置') from exc
    return {'ok':True,'backup':backup.name}

def refresh_subscription(url=None,hours=None,scheduled=False):
    with LOCK:
        previous=settings()['subscription']
        if scheduled:
            interval=previous.get('interval_hours',0)
            if not interval or time.time()-previous.get('last_attempt',previous.get('last_updated',0))<interval*3600:
                return
            value=settings()
            value['subscription']['last_attempt']=time.time()
            save(DASH/'settings.json',value)
        revision=legacy.revision(CONFIG.read_bytes())
        source=previous.get('url','') if url is None else url
    try:
        content=fetch_subscription(source)
        with LOCK:
            value=settings()
            if value['subscription'].get('url')!=previous.get('url'):
                raise legacy.ConfigConflict('订阅已变更，请刷新后重试')
            result=legacy.commit_proxy_config({'content':content,'filename':'subscription.yaml',
                                               'revision':revision,'refresh_providers':True})
            if url is not None:value['subscription']={'url':source,'interval_hours':hours}
            value['subscription']['last_updated']=time.time()
            value['subscription'].pop('error',None)
            save(DASH/'settings.json',value)
            return result
    except Exception:
        if scheduled:
            with LOCK:
                value=settings()
                if value['subscription'].get('url')==source:
                    value['subscription']['error']='定时刷新失败，请检查订阅和服务状态'
                    save(DASH/'settings.json',value)
        raise


def scheduler():
    while True:
        time.sleep(30)
        try:refresh_subscription(scheduled=True)
        except Exception:continue

if __name__=='__main__':
    threading.Thread(target=scheduler,daemon=True).start()
    threading.Thread(target=tailscale_scheduler,daemon=True).start()
    ThreadingHTTPServer(('127.0.0.1',8787),Handler).serve_forever()
