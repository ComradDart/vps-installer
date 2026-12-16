import copy,json,subprocess
import pytest
from conftest import APP,bash
from managed_inbound import check_relay,relay_template
from state import validate,write
from render import render
from telemt import native_config,socks_compose,socks_route,socks_inbound,existing_native
from transport_profile import outbound
from xui_api import SetupError
from listeners import unexpected_listeners

def deployed():
    # Same route structure/tags as the supplied working VPS; no real credentials.
    peer=dict(mode='grpc',address='exit.example.test',server_name='exit.example.test',port=443,uuid='11111111-1111-4111-8111-111111111111',service='vlessgrpc',expected_ip='192.0.2.20')
    api=dict(type='field',inboundTag=['api'],outboundTag='api')
    primary=dict(type='field',inboundTag=['in-443-tcp'],outboundTag='vps-installer-exit')
    template=dict(outbounds=[dict(tag='direct',protocol='freedom',settings={}),dict(tag='blocked',protocol='blackhole',settings={}),outbound(peer,'vps-installer-exit')],routing=dict(domainStrategy='AsIs',rules=[api,primary,dict(type='field',ip=['geoip:private'],outboundTag='blocked'),dict(type='field',protocol=['bittorrent'],outboundTag='blocked'),dict(type='field',ip=['ext:geoip_RU.dat:ru'],outboundTag='direct')]))
    return peer,template

def config_native():
    return dict(general=dict(use_middle_proxy=False,links=dict(public_host='entry.example.test')),server=dict(port=9443,metrics_listen='127.0.0.1:9090',api=dict(enabled=True,listen='127.0.0.1:9091')),censorship=dict(mask=True,tls_domain='entry.example.test',mask_host='127.0.0.1',mask_port=8443,tls_fetch_scope='local-mask'),access=dict(users=dict(example='not-a-real-secret')),upstreams=[dict(type='socks5',address='127.0.0.1:1080',weight=10),dict(type='direct',weight=1,scopes='local-mask')])

def test_existing_pair_route_preserved_and_idempotent():
    peer,current=deployed();before=copy.deepcopy(current)
    planned=socks_route(current,'in-443-tcp','in-1080-tcp',peer)
    assert current==before
    assert planned['outbounds']==current['outbounds']
    assert planned['routing']['rules'][0:2]==current['routing']['rules'][0:2]
    assert planned['routing']['rules'][3:]==current['routing']['rules'][2:]
    assert planned['routing']['rules'][2]['outboundTag']=='vps-installer-exit'
    assert socks_route(planned,'in-443-tcp','in-1080-tcp',peer)==planned
    # Core repeat-run must retain SOCKS rule and existing peer identity as well.
    repeated=relay_template(planned,'in-443-tcp',peer)
    assert repeated['routing']==planned['routing']
    assert next(o for o in repeated['outbounds'] if o['protocol']=='vless')==current['outbounds'][2]
    check_relay(planned,'in-443-tcp',peer)

@pytest.mark.parametrize('change',['ip','tls','uuid','route','precedence','missing'])
def test_relay_mismatch_stops_without_changes(change):
    peer,t=deployed()
    if change=='ip':t['outbounds'][2]['settings']['vnext'][0]['address']='192.0.2.20'
    if change=='tls':t['outbounds'][2]['streamSettings']['tlsSettings']['allowInsecure']=True
    if change=='uuid':t['outbounds'][2]['settings']['vnext'][0]['users'][0]['id']='other'
    if change=='route':t['routing']['rules'][1]['outboundTag']='direct'
    if change=='precedence':t['routing']['rules'].insert(0,dict(type='field',network='tcp',outboundTag='direct'))
    if change=='missing':t['outbounds'].pop()
    before=copy.deepcopy(t)
    with pytest.raises(SetupError):socks_route(t,'in-443-tcp','in-1080-tcp',peer)
    assert t==before

def test_socks_route_cannot_keep_direct_bypass():
    peer,t=deployed()
    t['routing']['rules'].append(dict(type='field',inboundTag=['in-1080-tcp'],outboundTag='direct'))
    with pytest.raises(SetupError,match='Conflicting'):socks_route(t,'in-443-tcp','in-1080-tcp',peer)

def test_compose_only_adds_loopback_socks():
    current=dict(services=dict(xui=dict(image='ghcr.io/mhsanaei/3x-ui:latest',ports=[dict(target=2053,published='2053',host_ip='127.0.0.1',protocol='tcp'),dict(target=443,published='443',host_ip='0.0.0.0',protocol='tcp')]),nginx=dict(ports=[dict(target=80,published='80')],volumes=['kept'])))
    before=copy.deepcopy(current);new=socks_compose(current)
    assert current==before and new['services']['nginx']==current['services']['nginx']
    assert new['services']['xui']['ports'][:-1]==current['services']['xui']['ports']
    assert new['services']['xui']['ports'][-1]==dict(target=1080,published='1080',host_ip='127.0.0.1',protocol='tcp')
    assert socks_compose(new)==new
    for port in (dict(target=9443,published='9443'),dict(target=1080,published='1080',host_ip='0.0.0.0')):
        broken=copy.deepcopy(current);broken['services']['xui']['ports'].append(port)
        with pytest.raises(SetupError):socks_compose(broken)

@pytest.mark.parametrize('role,enabled',[('inbound',False),('outbound',False),('inbound',True)])
def test_optional_render_and_state_compatibility(tmp_path,config,role,enabled):
    config['role']=role
    validate(config) # Old state without optional key remains valid.
    config['telemt']=enabled;path=tmp_path/'state.json';write(path,config)
    render(path,tmp_path/'stack',APP/'templates');first=(tmp_path/'stack/compose.yml').read_bytes()
    assert ('127.0.0.1:1080:1080/tcp' in first.decode())==enabled
    assert '9443' not in first.decode() and '/udp' not in first.decode()
    render(path,tmp_path/'stack',APP/'templates');assert first==(tmp_path/'stack/compose.yml').read_bytes()
    config['role']='outbound';config['telemt']=True
    with pytest.raises(AssertionError):validate(config)

def test_default_no_and_outbound_do_not_install(tmp_path,config):
    config['role']='inbound';state=tmp_path/'state.json';write(state,config)
    module=(APP/'lib/telemt.sh').read_text()
    # Simpler shell doubles exercise the opt-out boundary; they never run installers.
    r=bash('source "$APP/lib/telemt.sh"; ROLE=outbound; ask(){ exit 55; }; telemt_offer; setup_telemt')
    assert r.returncode==0
    r=bash('source "$APP/lib/telemt.sh"; TELEMT=no; python3(){ exit 55; }; setup_telemt')
    assert r.returncode==0
    script='set -Eeuo pipefail\nSTATE=$1; ROLE=inbound; TELEMT=no\n'+module+'''
ask(){ printf -v "$1" no; }
state_set(){ test "$1:$2" = telemt:no; printf 'DECLINED\\n'; }
telemt_offer
setup_telemt
'''
    r=subprocess.run(['bash','-c',script,'test',str(state)],text=True,capture_output=True)
    assert r.returncode==0 and r.stdout.strip()=='DECLINED'

def test_native_adoption_reads_but_never_rotates_secrets(tmp_path,monkeypatch):
    import telemt
    manager=tmp_path/'mtproxyl';(manager/'mtproxy').mkdir(parents=True)
    (manager/'mtproxy/telemt.toml').write_text('''[general]
use_middle_proxy = false
[general.links]
public_host = "entry.example.test"
[server]
port = 9443
metrics_listen = "127.0.0.1:9090"
[server.api]
listen = "127.0.0.1:9091"
[censorship]
mask = true
tls_domain = "entry.example.test"
mask_host = "127.0.0.1"
mask_port = 8443
tls_fetch_scope = "local-mask"
[access.users]
example = "not-a-real-secret"
[[upstreams]]
type = "socks5"
address = "127.0.0.1:1080"
[[upstreams]]
type = "direct"
scopes = "local-mask"
''')
    (manager/'settings.conf').write_text("ENGINE_BACKEND='binary'\nENGINE_SERVICE_NAMING='standard'\nMTPROXYL_MODE='manager'\n")
    monkeypatch.setattr(telemt,'MANAGER',manager)
    unit=tmp_path/'telemt.service';monkeypatch.setattr(telemt,'UNIT',unit)
    unit.write_text('ExecStart=/opt/mtproxyl/engine/mtproxyl-telemt run /opt/mtproxyl/mtproxy/telemt.toml\n')
    before={p:p.read_bytes() for p in (unit,manager/'mtproxy/telemt.toml',manager/'settings.conf')}
    assert existing_native(dict(domain='entry.example.test')) is True
    assert all(p.read_bytes()==data for p,data in before.items())
    cfg=manager/'mtproxy/telemt.toml'
    cfg.write_text(cfg.read_text().replace('tls_fetch_scope = "local-mask"\n',''))
    legacy=cfg.read_bytes()
    with pytest.raises(SetupError,match='local nginx'):
        existing_native(dict(domain='entry.example.test'))
    assert existing_native(dict(domain='entry.example.test'),allow_missing_scope=True)=='existing-needs-mask'
    assert cfg.read_bytes()==legacy

@pytest.mark.parametrize('broken',['middle','direct','mask','api','domain','empty'])
def test_unsafe_native_config_is_rejected(broken):
    c=config_native();native_config(c,'entry.example.test')
    if broken=='middle':c['general']['use_middle_proxy']=True
    if broken=='direct':c['upstreams'].append(dict(type='direct'))
    if broken=='mask':c['censorship']['mask_host']='external.example.test'
    if broken=='api':c['server']['api']['listen']='0.0.0.0:9091'
    if broken=='domain':c['general']['links']['public_host']='localhost'
    if broken=='empty':c['access']['users']={}
    with pytest.raises(SetupError):native_config(c,'entry.example.test')

def test_only_optional_tcp9443_is_allowed():
    text='tcp LISTEN 0 128 0.0.0.0:9443 0.0.0.0:*\nudp UNCONN 0 0 0.0.0.0:9443 0.0.0.0:*\ntcp LISTEN 0 128 0.0.0.0:1080 0.0.0.0:*'
    assert len(unexpected_listeners(text,22))==3
    extra=unexpected_listeners(text,22,True)
    assert len(extra)==2 and extra[0].startswith('udp') and ':1080' in extra[1]

@pytest.mark.parametrize('failed',[False,True])
def test_optional_api_addition_is_idempotent_or_rolled_back(tmp_path,config,monkeypatch,failed):
    import telemt
    peer,original=deployed();config['role']='inbound';config['domain']='entry.example.test'
    write(tmp_path/'state.json',config)
    (tmp_path/'transport.json').write_text(json.dumps(dict(schema=1,mode='direct-reality',topology='relay',active=True)))
    secrets=tmp_path/'secrets';secrets.mkdir()
    (secrets/'relay.json').write_text(json.dumps(peer))
    (secrets/'managed-xray.json').write_text(json.dumps(dict(uuid=peer['uuid'],inbound_id=1)))
    main=dict(id=1,port=443,tag='in-443-tcp',settings=json.dumps(dict(clients=[dict(id=peer['uuid'],email='kept-client')])))
    baseline=copy.deepcopy(main)
    class Api:
        def __init__(self):self.rows=[main];self.tpl=copy.deepcopy(original);self.adds=0;self.sets=0
        def inbounds(self):return copy.deepcopy(self.rows)
        def template(self):return copy.deepcopy(self.tpl)
        def set_template(self,t):self.tpl=copy.deepcopy(t);self.sets+=1
        def restart(self):pass
        def request(self,path,data):
            if path.endswith('/add'):
                self.adds+=1;row=dict(data,id=2);self.rows.append(row);return copy.deepcopy(row)
            assert path.endswith('/del/2');self.rows=[main]
    api=Api()
    compose=socks_compose(dict(services=dict(xui=dict(ports=[]),nginx=dict(ports=[]))))
    (tmp_path/'compose.yml').write_text(json.dumps(compose));before=(tmp_path/'compose.yml').read_bytes()
    class Docker:
        container='fixture'
        def inspect(self,name):return dict(Config=dict(Labels={'com.docker.compose.project':'fixture'}),HostConfig=dict(PortBindings={'1080/tcp':[dict(HostIp='127.0.0.1',HostPort='1080')]}))
        def run(self,*args):
            assert args[-3:]==('config','--format','json')
            return json.dumps(compose)
    class Socket:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def sendall(self,data):pass
        def recv(self,n):return b'\x05\x00'
    monkeypatch.setattr(telemt,'Docker',Docker)
    monkeypatch.setattr(telemt,'authenticated_api',lambda *a:(api,'3.11.0'))
    monkeypatch.setattr(telemt.socket,'create_connection',lambda *a,**kw:Socket())
    def transfer(*args):
        if failed:raise SetupError('Expected OUTBOUND exit mismatch')
    monkeypatch.setattr(telemt,'transfer',transfer)
    if failed:
        with pytest.raises(SetupError,match='mismatch'):telemt.configure(tmp_path)
        assert api.rows==[baseline] and api.tpl==original
        assert not (secrets/'telemt.json').exists()
    else:
        telemt.configure(tmp_path);telemt.configure(tmp_path);telemt.configure(tmp_path,check=True)
        assert api.adds==1 and api.sets==1 and len(api.rows)==2
        assert api.tpl['outbounds']==original['outbounds']
    assert api.rows[0]==baseline and (tmp_path/'compose.yml').read_bytes()==before


@pytest.mark.parametrize(('role', 'choice', 'selected'), [
    ('inbound', '9', '--telemt-zapret2'),
    ('inbound', '8', '--telemt'),
    ('outbound', '5', '--backup'),
    ('outbound', '9', None),
    ('outbound', '0', ''),
    ('fresh', '1', '--install'),
    ('fresh', '2', None),
    ('fresh', '12', '--migrate'),
    ('fresh', '13', None),
    ('inbound', '12', '--migrate'),
    ('outbound', '13', '--update-containers'),
    ('inbound', '14', '--panel-users'),
])
def test_maintenance_menu_dispatches_existing_commands(tmp_path, role, choice, selected):
    state = tmp_path / "state.json"
    if role != "fresh":
        state.touch()
    result = subprocess.run(['bash', '-c', '''
source "$1/lib/maintenance.sh"
STATE=$4
state_get() {
    case "$1" in
        role) echo "$TEST_ROLE";;
        domain) echo example.test;;
        phase) echo ready;;
    esac
}
systemctl() { [[ ${*: -1} == mtproxyl-telemt.service ]]; }
TEST_ROLE=$2
warn() { printf '%s\n' "$*" >&2; }
ask() { printf -v "$1" '%s' "$test_choice"; }
test_choice=$3
maintenance_menu || exit $?
printf 'SELECTED=%s\\n' "$menu_command"
''', 'test', str(APP), role, choice, str(state)], text=True, capture_output=True)
    if selected is None:
        assert result.returncode != 0
        assert 'SELECTED=' not in result.stdout
    else:
        assert result.returncode == 0
        assert f'SELECTED={selected}\n' in result.stdout
    assert '\x1b' not in result.stdout
    if role == 'inbound':
        assert 'INBOUND · example.test' in result.stdout
        assert 'Telemt  [работает]' in result.stdout
        assert 'Zapret2  [не запущен]' in result.stdout
        assert result.stdout.index('TELEGRAM') < result.stdout.index('ОБСЛУЖИВАНИЕ')
    if role == 'outbound':
        assert '[ 9]' not in result.stdout and 'Telemt' not in result.stdout
    if role == 'fresh':
        assert 'Установка  [ещё не начата]' in result.stdout
        assert 'ОБСЛУЖИВАНИЕ' not in result.stdout


def test_check_recovers_reality_identity_after_removed_test_client():
    from managed_inbound import checked_identity, payload

    profile = {'mode': 'direct-reality'}
    state = {'role': 'inbound', 'domain': 'entry.example.test'}
    saved = dict(uuid='11111111-1111-4111-8111-111111111111',
                 email='vps-installer-test', inbound_id=7,
                 private_key='existing-private-key', public_key='existing-public-key',
                 short_id='1234')
    active = dict(saved, uuid='22222222-2222-4222-8222-222222222222', email='existing')
    row = dict(payload(state, profile, active), id=7)
    original = copy.deepcopy(row)
    found, probe = checked_identity([row], state, profile, saved)
    assert found == original and row == original
    assert probe['uuid'] == active['uuid'] and saved['uuid'] != probe['uuid']

    stream = json.loads(row['streamSettings'])
    stream['realitySettings']['privateKey'] = 'different-key'
    row['streamSettings'] = json.dumps(stream)
    with pytest.raises(SetupError, match='REALITY settings differ'):
        checked_identity([row], state, profile, saved)


def test_menu_returns_after_success_and_failure(tmp_path):
    (tmp_path / 'install.sh').write_text('printf "ACTION %s\\n" "$1"\n[[ $1 == --status ]]\n')
    result = bash('''
source "$APP/lib/maintenance.sh"
APP=$1
choices=(--status --check "")
index=0
maintenance_menu() {
    menu_command=${choices[index]}
    index=$((index + 1))
}
menu_pause() { echo PAUSE; }
run_maintenance_menu
''', tmp_path)
    assert result.returncode == 0
    assert result.stdout.splitlines() == ['ACTION --status', 'PAUSE', 'ACTION --check', 'PAUSE']
    assert 'код 1' in result.stderr


@pytest.mark.parametrize(('role', 'saved', 'active', 'expected'), [
    ('inbound', 'no', 'yes', True),
    ('inbound', 'no', 'no', False),
    ('outbound', 'no', 'yes', False),
    ('inbound', 'yes', 'no', True),
])
def test_stack_checks_running_legacy_telemt(role, saved, active, expected):
    result = bash('''
source "$APP/lib/checks.sh"
ROLE=$1 TELEMT=$2
systemctl() {
    [[ "$*" == "is-active --quiet mtproxyl-telemt.service" && $active == yes ]]
}
active=$3
stack_uses_telemt
''', role, saved, active)
    assert (result.returncode == 0) is expected


@pytest.mark.parametrize('stream', [None, '', '  ', '{}', {}])
def test_legacy_socks_inbound_allows_default_stream_settings(stream):
    row = dict(id=2, tag='in-1080-tcp', port=1080, protocol='mixed',
               listen='0.0.0.0', enable=True, settings=dict(auth='noauth', udp=False))
    if stream is not None:
        row['streamSettings'] = stream
    assert socks_inbound([row], dict(inbound_id=2, tag='in-1080-tcp')) == row


@pytest.mark.parametrize('stream', ['invalid JSON', '[]', '{"security":"tls"}', '{"network":"ws"}'])
def test_legacy_socks_inbound_rejects_unexpected_stream_settings(stream):
    row = dict(id=2, tag='in-1080-tcp', port=1080, protocol='mixed',
               listen='0.0.0.0', enable=True, settings=dict(auth='noauth', udp=False),
               streamSettings=stream)
    with pytest.raises(SetupError):
        socks_inbound([row])


@pytest.mark.parametrize('protocol', ['mixed', 'socks'])
def test_socks_adoption_accepts_xray_defaults(protocol):
    row = dict(id=2, tag='in-1080-tcp', port=1080, protocol=protocol, listen='',
               enable=True, settings='{}', streamSettings='')
    assert socks_inbound([row], dict(inbound_id=2, tag='in-1080-tcp')) == row


def test_socks_adoption_reports_incompatible_fields_without_credentials():
    row = dict(id=2, tag='in-1080-tcp', port=1080, protocol='socks',
               listen='127.0.0.1', enable=True,
               settings=dict(auth='password', udp=True, users=[{'pass': 'do-not-print'}]))
    with pytest.raises(SetupError) as error:
        socks_inbound([row])
    assert all(field in str(error.value) for field in ('listen', 'auth', 'UDP'))
    assert 'do-not-print' not in str(error.value)


@pytest.mark.parametrize('auth', [None, '', 'noauth'])
@pytest.mark.parametrize('account_field', ['accounts', 'users'])
def test_socks_adoption_ignores_unused_credentials_for_noauth(auth, account_field):
    settings = {account_field: [{'user': 'unused', 'pass': 'not-a-real-password'}]}
    if auth is not None:
        settings['auth'] = auth
    row = dict(id=2, tag='in-1080-tcp', port=1080, protocol='socks', listen='',
               enable=True, settings=settings, streamSettings='')
    assert socks_inbound([row]) == row
    assert row['settings'][account_field] == settings[account_field]


def test_adopts_existing_3x_ui_socks_rule_without_changes():
    peer, template = deployed()
    rule = dict(type='field', inboundTag=['in-1080-tcp'], outboundTag='vps-installer-exit',
                enabled=True, comment='Telegram SOCKS')
    template['routing']['rules'].insert(2, rule)
    original = copy.deepcopy(template)
    assert socks_route(template, 'in-443-tcp', 'in-1080-tcp', peer) == original
    assert template == original


@pytest.mark.parametrize('change', [{'enabled': False}, {'network': 'udp'}, {'outboundTag': 'direct'}])
def test_socks_rule_metadata_does_not_bypass_validation(change):
    peer, template = deployed()
    rule = dict(type='field', inboundTag=['in-1080-tcp'], outboundTag='vps-installer-exit',
                enabled=True, comment='Telegram SOCKS')
    rule.update(change)
    template['routing']['rules'].insert(2, rule)
    with pytest.raises(SetupError, match='Conflicting or disabled SOCKS route'):
        socks_route(template, 'in-443-tcp', 'in-1080-tcp', peer)
