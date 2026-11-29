#!/usr/bin/env bash
# menu_command is returned to the menu loop via Bash dynamic scope.
# shellcheck disable=SC2034
menu_heading() {
    if [[ -t 1 && -n ${TERM:-} && ${TERM:-} != dumb && ! -v NO_COLOR ]]; then
        printf '\033[1;36m%s\033[0m\n' "$1"
    else
        printf '%s\n' "$1"
    fi
}

menu_service_status() {
    if systemctl is-active --quiet "$1" 2>/dev/null; then
        printf 'работает'
    else
        printf 'не запущен'
    fi
}

maintenance_menu() {
    local choice phase reboot role='' domain
    if [[ -t 1 && -n ${TERM:-} && ${TERM:-} != dumb ]]; then
        printf '\033[2J\033[H'
    fi
    menu_heading '  VPS INSTALLER'
    printf '%s\n' '  ──────────────────────────────────────'
    if [[ -f $STATE ]]; then
        role=$(state_get role) || return 1
        domain=$(state_get domain) || return 1
        phase=$(state_get phase) || return 1
        [[ $phase == ready ]] && phase='завершена' || phase='не завершена'
        [[ -f $WEEKLY_REBOOT_CRON ]] && reboot='вс, 04:00 (время VPS)' || reboot='выключен'
        printf '  Узел     %s · %s\n' "${role^^}" "$domain"
        printf '  Установка %s\n  Авторебут %s\n' "$phase" "$reboot"
        if [[ $role == inbound ]]; then
            printf '  Telemt    %s · Zapret2 %s\n' \
                "$(menu_service_status mtproxyl-telemt.service)" \
                "$(menu_service_status mtproxyl-zapret2.service)"
        fi
    else
        printf '%s\n' '  Установка ещё не начата'
    fi

    printf '\n'
    menu_heading '  Сервер'
    printf '%s\n' '   1. Установить или продолжить установку'
    if [[ -n $role ]]; then
        printf '%s\n' '   2. Статус стека' '   3. Полная диагностика' '   4. Проверить VLESS'
        if [[ $role == inbound ]]; then
            printf '\n'
            menu_heading '  Telegram'
            printf '%s\n' '   8. Подключить или зарегистрировать Telemt' '   9. Установить или запустить Zapret2'
        fi
        printf '\n'
        menu_heading '  Обслуживание'
        printf '%s\n' '   5. Создать резервную копию' '   6. Обновить установщик' '   7. Изменить заголовок и текст сайта'
        printf '%s\n' '  10. Включить еженедельную перезагрузку' '  11. Выключить еженедельную перезагрузку'
    fi
    printf '\n%s\n\n' '   0. Выход'
    ask choice 'Выберите действие' 0
    if [[ ! -f $STATE && $choice != 0 && $choice != 1 ]]; then
        warn 'Сначала выполните установку'
        return 1
    fi
    case "$choice" in
        1) menu_command=--install;;
        2) menu_command=--status;;
        3) menu_command=--check;;
        4) menu_command=--check-xray;;
        5) menu_command=--backup;;
        6) menu_command=--update;;
        7) menu_command=--reconfigure;;
        8|9)
            if [[ $role != inbound ]]; then
                warn 'Telegram-прокси доступен только на INBOUND'
                return 1
            fi
            if [[ $choice == 8 ]]; then menu_command=--telemt; else menu_command=--telemt-zapret2; fi;;
        10) menu_command=--reboot-weekly-on;;
        11) menu_command=--reboot-weekly-off;;
        0) menu_command='';;
        *) warn 'Выберите номер из меню'; return 1;;
    esac
}
run_maintenance_menu() {
    local menu_command status
    while true; do
        menu_command=''
        if maintenance_menu; then
            [[ -n $menu_command ]] || return 0
            # Each action owns its lock and cleanup in a separate shell.
            if bash "$APP/install.sh" "$menu_command"; then
                if [[ $menu_command == --install || $menu_command == --update ]]; then
                    APP="$ROOT/app"
                fi
            else
                status=$?
                warn "Действие завершилось с ошибкой (код $status)."
            fi
        fi
        menu_pause || return 0
    done
}

menu_pause() {
    local reply
    read -r -p 'Нажмите Enter, чтобы вернуться в меню… ' reply </dev/tty
}

update_installer() {
    if [[ $APP == "$ROOT/app" ]]; then
        # shellcheck source=get.sh
        source "$APP/get.sh"
        bootstrap_fetch "$TMPDIR_TASK"
        APP="$TMPDIR_TASK/vps-installer-main"
        bash -n "$APP/install.sh"
        # Use the running version to back up the current format before replacing it.
        local new_app=$APP
        APP="$ROOT/app"
        backup_stack
        APP=$new_app
    else
        backup_stack
    fi
    install_app
    log 'Installer code updated. Server configurations and containers were not changed.'
}

readonly WEEKLY_REBOOT_CRON=/etc/cron.d/vps-installer-reboot

enable_weekly_reboot() {
    local pending
    confirm 'Enable weekly reboot every Sunday at 04:00 (VPS local time)? This interrupts VPS traffic'
    if ! command -v cron >/dev/null 2>&1; then
        apt-get update
        NEEDRESTART_MODE=l apt-get install -y --no-install-recommends cron
    fi
    systemctl enable --now cron.service
    pending=$(mktemp /etc/cron.d/.vps-installer-reboot.XXXXXX)
    cron_weekly_reboot >"$pending"
    chmod 644 "$pending"
    mv -Tf -- "$pending" "$WEEKLY_REBOOT_CRON"
    log 'Weekly reboot enabled: Sunday at 04:00 in the VPS time zone.'
}
cron_weekly_reboot() {
    cat <<'EOF'
# Managed by vps-installer. Skip a reboot while installer maintenance is running.
0 4 * * 0 root /usr/bin/flock -n /run/lock/vps-installer.lock /usr/bin/systemctl --no-block reboot
EOF
}
disable_weekly_reboot() {
    rm -f -- "$WEEKLY_REBOOT_CRON"
    log 'Weekly reboot disabled.'
}
