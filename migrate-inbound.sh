#!/usr/bin/env bash
# First deployment to an empty host. No SSH, DNS, cron or host firewall reset.
set -Eeuo pipefail
set +x
unset PYTHONOPTIMIZE PYTHONPATH PYTHONHOME
source "$(dirname -- "${BASH_SOURCE[0]}")/install.sh"
[[ $EUID == 0 && $# == 1 && ( $1 == /* || $1 == --resume ) ]] || die 'Run as root: bash migrate-inbound.sh /absolute/archive.tar.gz'
[[ ! -L $ROOT ]] || die 'Symlink root refused'
if [[ $1 == --resume ]]; then
    [[ -s $STATE && -s $ROOT/db/x-ui.db && -s $ROOT/compose.yml ]] || die 'Missing staged stack'
    init_runtime
    load_state
    [[ $ROLE == inbound && $(state_get phase) == configured && -n $(state_get public_ipv6) ]] || die 'Not a staged dual-stack inbound'
    require_docker
    existing=$(docker ps -aq --filter label=com.docker.compose.project=vps-installer)
    [[ -z $existing ]] || die 'Containers already exist; refusing to replace them'
    python3 "$APP/helpers/db.py" integrity "$ROOT/db/x-ui.db"
    check_ports
    backup_stack
    log 'Continuing without archive import or package changes'
else
archive=$1
[[ ! -L $ROOT && ! -e $ROOT/state.json && ! -e $ROOT/compose.yml ]] || die 'Existing installation: nothing overwritten'
init_runtime
preflight
[[ -z $(ls -A "$ROOT") ]] || die 'Target must be empty'
stage=$(mktemp -d /opt/.inbound.XXXXXXXX)
trap 'rc=$?; rm -rf -- "$stage"; exit "$rc"' EXIT
python3 "$APP/helpers/backup.py" extract "$archive" "$stage"
python3 - "$APP/helpers" "$stage/stack" "$ROOT" <<'PY'
import sys,json,ipaddress,sqlite3,subprocess
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from state import write
src,dst=map(Path,sys.argv[2:])
d=json.loads((src/'state.json').read_text())
p=json.loads((src/'transport.json').read_text())
if d['role']!='inbound' or not p['active'] or (p['mode'],p['topology'])!=('direct-reality','relay'):
    sys.exit('Expected active Inbound REALITY relay')
for family,peer,key in [('4','1.1.1.1','public_ip'),('6','2606:4700:4700::1111','public_ipv6')]:
    row=json.loads(subprocess.check_output(['ip','-j','-'+family,'route','get',peer]))[0]
    ip=ipaddress.ip_address(row['prefsrc'])
    if not ip.is_global or ip.is_multicast:sys.exit('Public host addresses required')
    d[key]=str(ip)
for name in ['tls/fullchain.pem','tls/privkey.pem','db/x-ui.db','secrets/relay.json','secrets/managed-xray.json']:
    f=src/name
    if not f.is_file() or f.is_symlink():sys.exit('Missing or linked: '+name)
cert=str(src/'tls/fullchain.pem')
subprocess.run(['openssl','x509','-in',cert,'-checkend','0','-noout'],check=True,stdout=subprocess.DEVNULL)
pub=subprocess.check_output(['openssl','x509','-in',cert,'-pubkey','-noout'])
if pub!=subprocess.check_output(['openssl','pkey','-in',str(src/'tls/privkey.pem'),'-passin','pass:','-pubout']):
    sys.exit('TLS certificate/key mismatch')
with sqlite3.connect(src/'db/x-ui.db') as db:
    if db.execute('pragma integrity_check').fetchall()!=[('ok',)]:sys.exit('DB integrity error')
    rows=db.execute("select settings,stream_settings,listen from inbounds where port=443 and protocol='vless' and enable=1").fetchall()
    if len(rows)!=1 or json.loads(rows[0][1]).get('security')!='reality' or rows[0][2] not in ('','0.0.0.0','::',None):
        sys.exit('Unexpected 443 inbound')
    count=len(json.loads(rows[0][0])['clients'])
    if not count:sys.exit('No clients')
    db.execute("update inbounds set listen='::' where port=443 and protocol='vless' and enable=1")
    print('VLESS clients preserved:',count)
db.close()
for name in ('db','tls','site','secrets','letsencrypt','transport.json'):
    item=src/name
    if item.is_symlink():sys.exit('Linked root: '+name)
    if item.exists():item.rename(dst/name)
d['phase']='configured'
write(dst/'state.json',d)
PY
trap cleanup EXIT
rm -rf -- "$stage"
fi
load_state
chown root:101 "$ROOT/tls/privkey.pem" "$ROOT/tls/fullchain.pem"
chmod 640 "$ROOT/tls/privkey.pem" "$ROOT/tls/fullchain.pem"
install_app
if [[ $1 != --resume ]]; then
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl gnupg ripgrep iptables
install_docker
fi
check_ports
python3 "$APP/helpers/network.py" "$SUBNET"
python3 "$APP/helpers/network.py" fd4d:981a:45d3:53::/64
state_set xui_image ghcr.io/mhsanaei/3x-ui:v3.11.0
load_state
render
python3 "$APP/helpers/render.py" tls "$STATE" "$ROOT" "$APP/templates"
compose config --quiet
if [[ $1 == --resume ]]; then
    compose pull xui
else
    compose pull
fi
check_xui_image_contract
python3 "$APP/helpers/db.py" single-user "$ROOT/db/x-ui.db"
compose create
install_guard_service
compose up -d --no-recreate
wait_healthy vps-nginx
wait_healthy vps-xui
docker exec vps-nginx nginx -t
extra=()
if [[ $TELEMT == yes ]]; then extra+=(--telemt); fi
python3 "$APP/helpers/publications.py" direct-reality "${extra[@]}" --origin6="$(state_get public_ipv6)"
for addr in "$PUBLIC_IP" "[$(state_get public_ipv6)]"; do
    curl -fsS --noproxy '*' --max-time 10 --resolve "$DOMAIN:443:$addr" "https://$DOMAIN/" -o /dev/null
    log 'Local HTTPS OK'
done
log 'Inbound staged. DNS unchanged. Test a real client before cutover.'
warn 'Pending: native Telemt, host hardening, backups and certificate renewal.'
