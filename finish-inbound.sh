#!/usr/bin/env bash
# Post-migration steps on a staged inbound. Run from a tested admin session.
set -Eeuo pipefail
source /opt/vps-installer/app/install.sh
init_runtime
load_state
[[ $ROLE == inbound ]] || die 'Expected inbound'
case ${1:-} in
panel)
    [[ $# == 2 && $2 == /* && -f $2 && -f $2.sha256 ]] || die 'Supply archive with checksum sidecar'
    [[ $(docker port vps-xui 2053/tcp) == 127.0.0.1:2053 ]] || die 'Unexpected panel binding'
    sshd -t
    id netadmin >/dev/null
    backup_stack
    if [[ $ADMIN != netadmin ]]; then state_set admin netadmin; load_state; fi
    python3 -I - "$APP" "$ROOT" "$2" "$TMPDIR_TASK" <<'PY'
import contextlib,hashlib,io,json,os,pwd,re,sys,tarfile
from pathlib import Path
app,root,a,tmp=map(Path,sys.argv[1:])
sys.path.insert(0,str(app/'helpers'))
from panel_users import Manager,public_key
if Path('/usr/bin/sudo.ws').is_file():
    (tmp/'sudo').symlink_to('/usr/bin/sudo.ws')
    os.environ['PATH']=str(tmp)+':'+os.environ['PATH']
with a.open('rb') as f:
    if hashlib.file_digest(f,'sha256').hexdigest()!=Path(str(a)+'.sha256').read_text().split()[0]:
        sys.exit('Archive SHA256 mismatch')
    f.seek(0)
    with tarfile.open(fileobj=f,mode='r:gz') as t:
        def read(name):
            item=t.getmember('stack/'+name)
            if not item.isfile() or item.size>1048576: sys.exit('Unexpected archive member')
            return json.load(t.extractfile(item))
        state=read('state.json')
        records=read('panel-users.json')
m=Manager(root)
if state['role']!='inbound' or state['domain']!=m.state['domain']: sys.exit('Identity mismatch')
plan={}
for u,r in records.items():
    if r['status']!='active': continue
    if not re.fullmatch('panel_[a-z0-9_]{1,26}',u): sys.exit('Invalid account')
    keys=[public_key(k) for k in r['keys']]
    if not keys: sys.exit('Empty key list')
    if u in m.records:
        m.owned(u)
        if m.records[u]['status']!='active' or m.records[u]['keys']!=keys: sys.exit('Existing account differs')
    else:
        try: pwd.getpwnam(u)
        except KeyError: pass
        else: sys.exit('Unmanaged account exists')
    plan[u]=keys
if len(plan)!=2 or set(m.records)-set(plan): sys.exit('Expected two active tunnel users only')
before=m.baseline()
for u,keys in plan.items():
    if u not in m.records:
        with contextlib.redirect_stdout(io.StringIO()) as log:
            m.add(u,keys[0])
            for k in keys[1:]: m.change_key(u,k)
        for line in log.getvalue().splitlines():
            if line.startswith("Rollback:"): print(line)
    m.owned(u)
    expected=''.join('restrict,port-forwarding,permitopen="127.0.0.1:2053" '+k+'\n' for k in keys)
    if (m.keys/u).read_text()!=expected: sys.exit('Key file differs')
m.validate(before)
print('Tunnel users: 2 | keys and SSH policy: OK')
PY
    sshd -t
    ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $2}'
    backup_stack
    ;;
protect)
    sshd -t
    [[ $SSH_PORT == 22 && $(sshd -T | awk '$1=="port"{print $2}') == 22 ]] || die 'Check SSH port'
    grep -qx IPV6=yes /etc/default/ufw || die 'Check UFW IPv6'
    if systemctl is-active --quiet ssh-security-rollback.timer; then die 'SSH rollback still pending'; fi
    if LC_ALL=C ufw status | grep -q '^Status: inactive'; then
        systemd-run --unit=inbound-ufw-revert --on-active=10m /usr/sbin/ufw --force disable
    fi
    ufw allow 9443/tcp
    firewall_base
    docker_guard
    ufw status verbose
    ;;
jail)
    LC_ALL=C ufw status | grep -q '^Status: active' || die 'UFW inactive'
    cat > /etc/fail2ban/jail.d/vps-installer.local <<EOF
[sshd]
enabled = true
backend = systemd
port = $SSH_PORT
maxretry = 5
findtime = 10m
bantime = 15m
banaction = ufw
EOF
    fail2ban-client -t
    systemctl enable --now fail2ban
    for i in {1..20}; do
        if fail2ban-client ping >/dev/null 2>&1; then break; fi
        sleep 1
    done
    fail2ban-client reload
    wait_fail2ban
    ;;
timers)
    install_backup_timer
    command -v certbot >/dev/null || die 'Install certbot first'
    [[ -s $ROOT/letsencrypt/renewal/$DOMAIN.conf ]] || die 'Missing renewal profile'
    certbot_stack renew --cert-name "$DOMAIN" --dry-run --non-interactive
    install_cert_timer
    systemctl list-timers 'vps-installer-*' --no-pager
    ;;
*) die 'Use panel /absolute/archive.tar.gz, protect, jail or timers';;
esac
