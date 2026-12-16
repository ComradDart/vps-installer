import sys,json,ipaddress,sqlite3,subprocess
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from state import write
from transport_profile import profile
src,dst=map(Path,sys.argv[2:4])
d=json.loads((src/'state.json').read_text())
p=profile(src)
if not p or not p['active']:sys.exit('Expected an active managed transport')
if not (src/'letsencrypt/renewal'/(d['domain']+'.conf')).is_file():
    sys.exit('Missing renewal profile')
d.pop('public_ipv6',None)
for family,peer,key in [('4','1.1.1.1','public_ip'),('6','2606:4700:4700::1111','public_ipv6')]:
    if family=='6' and sys.argv[4]=='4':continue
    row=json.loads(subprocess.check_output(['ip','-j','-'+family,'route','get',peer]))[0]
    ip=ipaddress.ip_address(row['prefsrc'])
    if ip.version!=int(family) or not ip.is_global or ip.is_multicast:sys.exit('Public host addresses required')
    d[key]=str(ip)
required=['tls/fullchain.pem','tls/privkey.pem','db/x-ui.db','secrets/managed-xray.json']
if p['topology']=='relay' and d['role']=='inbound':required.append('secrets/relay.json')
for name in required:
    f=src/name
    if not f.is_file() or f.is_symlink():sys.exit('Missing or linked: '+name)
cert=str(src/'tls/fullchain.pem')
subprocess.run(['openssl','x509','-in',cert,'-checkend','0','-noout'],check=True,stdout=subprocess.DEVNULL)
pub=subprocess.check_output(['openssl','x509','-in',cert,'-pubkey','-noout'])
if pub!=subprocess.check_output(['openssl','pkey','-in',str(src/'tls/privkey.pem'),'-passin','pass:','-pubout']):
    sys.exit('TLS certificate/key mismatch')
with sqlite3.connect(src/'db/x-ui.db') as db:
    if db.execute('pragma integrity_check').fetchall()!=[('ok',)]:sys.exit('DB integrity error')
    if p['mode']=='direct-reality':
        rows=db.execute("select settings,stream_settings,listen from inbounds where port=443 and protocol='vless' and enable=1").fetchall()
        if len(rows)!=1 or json.loads(rows[0][1]).get('security')!='reality' or rows[0][2] not in ('','0.0.0.0','::',None):
            sys.exit('Unexpected 443 inbound')
        print('VLESS clients preserved:',len(json.loads(rows[0][0])['clients']))
        db.execute("update inbounds set listen=? where port=443 and protocol='vless' and enable=1",
                   ('::' if d.get('public_ipv6') else '0.0.0.0',))
db.close()
d['phase']='configured'
d['xui_image']='ghcr.io/mhsanaei/3x-ui:v3.11.0'
print(d['role'], d['domain'], d['admin'], d['public_ip'], d.get('public_ipv6','IPv4 only'))
write(src/'state.json',d)
for name in ('db','tls','site','secrets','letsencrypt','transport.json','state.json'):
    item=src/name
    if item.is_symlink():sys.exit('Linked root: '+name)
    if item.exists():item.rename(dst/name)
