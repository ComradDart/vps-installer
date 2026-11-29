#!/usr/bin/env bash
# menu_command is returned to the menu loop via Bash dynamic scope.
# shellcheck disable=SC2034
menu_section() {
    printf '\n  %s── %s%s\n' "$accent" "$1" "$reset"
}

menu_item() {
    printf '  %s[%2s]%s  %s\n' "$accent" "$1" "$reset" "$2"
}

menu_status() {
    printf '  %s  %s[%s]%s\n' "$1" "$2" "$3" "$reset"
}

menu_service_status() {
    if systemctl is-active --quiet "$2" 2>/dev/null; then
        menu_status "$1" "$green" 'работает'
    else
        menu_status "$1" "$muted" 'не запущен'
    fi
}

menu_banner() {
    if [[ $columns -ge 55 && $lines -ge 32 ]]; then
        printf '%s' "$accent"
        cat <<'EOF'
  ██    ██  ██████   ██████
  ██    ██  ██   ██  ██
   ██  ██   ██████   ██████
    ████    ██           ██
     ██     ██       ██████
EOF
        printf '%s  I N S T A L L E R%s\n' "$muted" "$reset"
    else
        printf '  %sVPS INSTALLER%s\n' "$accent" "$reset"
    fi
}

maintenance_menu() {
    local choice phase role='' domain columns=0 lines=0
    local accent='' green='' amber='' muted='' reset=''
    if [[ -t 1 && -n ${TERM:-} && $TERM != dumb ]]; then
        printf '\033[2J\033[H'
        columns=$(tput cols 2>/dev/null) || columns=0
        lines=$(tput lines 2>/dev/null) || lines=0
        if [[ ! -v NO_COLOR ]]; then
            accent=$'\033[1;36m' green=$'\033[32m' amber=$'\033[33m'
            muted=$'\033[2m' reset=$'\033[0m'
        fi
    fi

    menu_banner
    if [[ -f $STATE ]]; then
        role=$(state_get role) || return 1
        domain=$(state_get domain) || return 1
        phase=$(state_get phase) || return 1
        printf '  %s%s%s · %s\n' "$accent" "${role^^}" "$reset" "$domain"
        if [[ $phase == ready ]]; then
            menu_status 'Установка' "$green" 'завершена'
        else
            menu_status 'Установка' "$amber" 'не завершена'
        fi
        if [[ $role == inbound ]]; then
            menu_service_status Telemt mtproxyl-telemt.service
            menu_service_status Zapret2 mtproxyl-zapret2.service
        fi
        if [[ -f $WEEKLY_REBOOT_CRON ]]; then
            menu_status 'Авторебут' "$green" 'вс, 04:00 по времени VPS'
        else
            menu_status 'Авторебут' "$muted" 'выключен'
        fi
    else
        menu_status 'Установка' "$amber" 'ещё не начата'
    fi

    menu_section 'СЕРВЕР'
    menu_item 1 'Установить или продолжить установку'
    if [[ -n $role ]]; then
        menu_item 2 'Статус стека'
        menu_item 3 'Полная диагностика'
        menu_item 4 'Проверить VLESS'
        if [[ $role == inbound ]]; then
            menu_section 'TELEGRAM'
            menu_item 8 'Установить или зарегистрировать Telemt'
            menu_item 9 'Установить или запустить Zapret2'
        fi
        menu_section 'ОБСЛУЖИВАНИЕ'
        menu_item 5 'Создать резервную копию'
        menu_item 6 'Обновить установщик'
        menu_item 7 'Изменить заголовок и текст сайта'
        menu_item 10 'Включить еженедельную перезагрузку'
        menu_item 11 'Выключить еженедельную перезагрузку'
    fi
    printf '\n'
    menu_item 0 'Выход'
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
