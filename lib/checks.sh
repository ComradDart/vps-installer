#!/usr/bin/env bash
status_stack() {
    printf 'Role: %s | domain: %s | phase: %s\n' "$ROLE" "$DOMAIN" "$(state_get phase)"
    if command -v docker >/dev/null 2>&1; then compose ps; else warn 'Docker missing'; fi
    ss -lntup
    ufw status verbose
    systemctl list-timers 'vps-installer-*' --no-pager
    if [[ -f $WEEKLY_REBOOT_CRON ]]; then
        log 'Weekly reboot schedule installed: Sunday at 04:00 (VPS local time).'
    else
        log 'Weekly reboot is disabled.'
    fi
    if [[ $TELEMT == yes ]]; then systemctl --no-pager --full status mtproxyl-telemt.service; fi
}
check_security_updates() {
    local report="$ROOT/unattended-upgrade-check.log" code
    log "Checking automatic security updates (dry-run simulation; details: $report)"
    install -m 600 /dev/null "$report"
    if unattended-upgrade --dry-run >"$report" 2>&1; then
        log 'Automatic security-update simulation: OK (no packages installed by this check)'
    else
        code=$?
        warn "Automatic security-update simulation failed (exit $code). Last log lines:"
        tail -n 30 -- "$report" >&2
        die "Inspect $report for the full simulation output"
    fi
}
check_clock() {
    if chronyc waitsync 5 0.5 0 2; then
        chronyc tracking
        return
    fi
    warn 'Chrony did not synchronise. Showing NTP diagnostics and continuing the other checks.'
    chronyc tracking || true
    chronyc -n sources -v || true
    return 1
}
stack_uses_telemt() {
    [[ $TELEMT == yes ]] ||
        { [[ $ROLE == inbound ]] && systemctl is-active --quiet mtproxyl-telemt.service; }
}
# In installation mode retain strict error handling. In the interactive audit
# isolate each check, including helpers which exit via die. A conditional around
# the subshell would disable errexit even inside nested functions.
audit_probe() {
    local title=$1 rc
    shift
    if [[ $audit_mode != report ]]; then
        "$@"
        return
    fi
    printf '\n── %s ──\n' "$title"
    set +e
    ( trap - EXIT ERR; set -e; "$@" )
    rc=$?
    set -e
    if (( rc == 0 )); then
        passed=$((passed + 1))
        log "$title · OK"
    elif [[ $1 == ssh_effective && $rc == 42 ]]; then
        notices+=("$title")
    else
        failed+=("$title")
        warn "$title · ошибка ($rc)"
    fi
}

audit_publications() {
    local mode v6
    [[ -s $ROOT/transport.json ]] || die 'No managed transport selected; run --configure-xray first'
    mode=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["mode"])' "$ROOT/transport.json")
    v6=$(state_get public_ipv6)
    python3 "$APP/helpers/publications.py" "$mode" "$@" --origin6="$v6"
}

audit_ufw() {
    local rules
    rules=$(LC_ALL=C ufw status verbose)
    rg -q '^Status: active$' <<<"$rules" || die 'UFW is not active'
    rg -q 'Default: deny \(incoming\), allow \(outgoing\)' <<<"$rules" || die 'Unexpected UFW defaults'
}

audit_https() {
    curl --noproxy '*' --fail --silent --show-error --max-time 10 --http2 \
        --resolve "$DOMAIN:8443:127.0.0.1" "https://$DOMAIN:8443/" -o /dev/null \
        -w '%{http_version}\n' | rg -x 2 >/dev/null || die 'Origin HTTP/2 HTTPS check failed'
}

check_stack() {
    local audit_mode=${1:-strict} passed=0 clock_failed=no v6
    local -a failed=() notices=() extra=()
    if [[ $audit_mode == report ]]; then
        # --check runs in its own installer process; print named failures once.
        trap - ERR
    fi
    if stack_uses_telemt; then
        extra=(--telemt)
        if [[ $TELEMT != yes ]]; then
            warn 'Telemt запущен, но не отмечен в состоянии установщика.'
        fi
    fi
    audit_probe Docker require_docker
    audit_probe Compose compose config --quiet
    audit_probe 'Порты Docker' audit_publications "${extra[@]}"
    audit_probe 'База 3x-ui' python3 "$APP/helpers/db.py" integrity "$ROOT/db/x-ui.db"
    audit_probe 'Администратор 3x-ui' python3 "$APP/helpers/db.py" single-user "$ROOT/db/x-ui.db"
    audit_probe Nginx docker exec vps-nginx nginx -t
    audit_probe 'SSH · синтаксис' /usr/sbin/sshd -t
    audit_probe 'SSH · параметры' ssh_effective "$audit_mode"
    audit_probe UFW audit_ufw
    audit_probe 'Правила UFW' python3 "$APP/helpers/ufw_rules.py" "$SSH_PORT" "${extra[@]}"
    audit_probe 'Docker IPv4' iptables -C DOCKER-USER -d "$SUBNET" ! -s "$SUBNET" -j VPS-INSTALLER
    audit_probe 'DROP IPv4' iptables -C VPS-INSTALLER -j DROP
    v6=$(state_get public_ipv6)
    if [[ -n $v6 ]]; then
        audit_probe 'Docker IPv6' ip6tables -C DOCKER-USER -d fd4d:981a:45d3:53::/64 ! -s fd4d:981a:45d3:53::/64 -j VPS-INSTALLER
        audit_probe 'DROP IPv6' ip6tables -C VPS-INSTALLER -j DROP
    fi
    audit_probe Fail2ban fail2ban-client status sshd
    if [[ $audit_mode == report ]]; then
        audit_probe NTP check_clock
    else
        check_clock || clock_failed=yes
    fi
    audit_probe TLS validate_certificate
    audit_probe 'HTTPS · HTTP/2' audit_https
    audit_probe 'Слушающие порты' python3 "$APP/helpers/listeners.py" "$SSH_PORT" "${extra[@]}"
    audit_probe 'Продление TLS' systemctl is-active --quiet vps-installer-renew.timer
    audit_probe 'Резервные копии' systemctl is-active --quiet vps-installer-backup.timer
    audit_probe Xray python3 "$APP/helpers/automation.py" check "$ROOT"
    if ((${#extra[@]})); then audit_probe Telemt python3 "$APP/helpers/telemt.py" check "$ROOT"; fi
    audit_probe 'Обновления безопасности' check_security_updates
    if [[ $audit_mode == report ]]; then
        printf '\nИтог · OK %d   Предупреждений %d   Ошибок %d\n' "$passed" "${#notices[@]}" "${#failed[@]}"
        if ((${#notices[@]})); then printf '  ! %s\n' "${notices[@]}"; fi
        if ((${#failed[@]})); then printf '  × %s\n' "${failed[@]}"; return 1; fi
        return 0
    fi
    [[ $clock_failed == no ]] || die 'Clock check failed: inspect chronyc tracking and sources.'
    warn 'MANUAL: external scan of SSH/HTTPS and closed panel ports; actual VPS restore and renewal test.'
}

access_instructions() {
    log "HTTPS site: https://$DOMAIN/"
    log "Panel: ssh -N -L 2053:127.0.0.1:2053 -p $SSH_PORT $ADMIN@$PUBLIC_IP"
    log 'Then browse http://127.0.0.1:2053/ . Verified device URI: use --show-client.'
    if [[ $TELEMT == yes ]]; then telemt_zapret2_hint; fi
}
