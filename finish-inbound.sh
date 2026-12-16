#!/usr/bin/env bash
# Post-migration steps on a staged inbound. Run from a tested admin session.
set -Eeuo pipefail
# shellcheck disable=SC1091
source /opt/vps-installer/app/install.sh
init_runtime
load_state
[[ $ROLE == inbound ]] || die 'Expected inbound'
case ${1:-} in
panel)
    [[ $# == 2 && $2 == /* && -f $2 && -f $2.sha256 ]] || die 'Supply archive with checksum sidecar'
    [[ $(docker port vps-xui 2053/tcp) == 127.0.0.1:2053 ]] || die 'Unexpected panel binding'
    sshd -t
    id "$ADMIN" >/dev/null
    backup_stack
    python3 -I "$APP/helpers/migrate_panel.py" "$APP" "$ROOT" "$2" "$TMPDIR_TASK"
    sshd -t
    ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | awk '{print $2}'
    backup_stack
    ;;
protect)
    sshd -t
    [[ $SSH_PORT == 22 && $(sshd -T | awk '$1=="port"{print $2}') == 22 ]] || die 'Check SSH port'
    grep -qx IPV6=yes /etc/default/ufw || die 'Check UFW IPv6'
    if systemctl is-active --quiet ssh-security-rollback.timer; then die 'SSH rollback still pending'; fi
    if grep -q '^Status: inactive' <<<"$(LC_ALL=C ufw status)"; then
        systemd-run --unit=inbound-ufw-revert --on-active=10m /usr/sbin/ufw --force disable
    fi
    ufw allow 9443/tcp
    firewall_base
    docker_guard
    ufw status verbose
    ;;
jail)
    grep -q '^Status: active' <<<"$(LC_ALL=C ufw status)" || die 'UFW inactive'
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
    for _ in {1..20}; do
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
