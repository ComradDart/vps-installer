#!/usr/bin/env bash
# shellcheck disable=SC1091,SC2154,SC2034
set -Eeuo pipefail
unset PYTHONOPTIMIZE PYTHONPATH PYTHONHOME
source "$(dirname -- "${BASH_SOURCE[0]}")/../install.sh"
[[ ! -L $ROOT ]] || die 'Symlink root refused'
init_runtime
progress=$ROOT/.migration
mark() {
    printf '%s\n%s\n' "$digest" "$1" >"$progress.tmp"
    mv -f "$progress.tmp" "$progress"
    step=$1
}
if [[ -f $STATE && ! -f $progress ]]; then
    load_state
    log "Источник · $ROLE · $DOMAIN"
    confirm 'Подготовить архив с ключами и настройками без остановки сервисов?'
    archive=$(python3 "$APP/helpers/backup.py" create "$ROOT" "$BACKUPS")
    printf 'Архив  %s\nСумма  %s.sha256\nSHA256  %s\n' "$archive" "$archive" "$(<"$archive.sha256")"
    ask target 'Адрес чистого VPS для переноса по SSH от root (Enter для ручного SFTP)'
    if [[ -z $target ]]; then
        log 'Перенесите оба файла через SFTP в /root нового VPS. На нём выберите 12.'
        exit 0
    fi
    [[ $target =~ ^[a-zA-Z0-9:][a-zA-Z0-9.:_-]*$ ]] || die 'Введите IP или имя без логина и порта'
    ask port 'Текущий SSH-порт нового VPS' 22
    valid_port "$port" || die 'Неверный порт'
    warn 'Сверьте отпечаток ключа нового VPS в консоли провайдера перед подтверждением SSH.'
    confirm "Передать архив с секретами и этот установщик на root@$target и запустить перенос?"
    peer=(ssh -p "$port" -o ForwardAgent=no -o ClearAllForwardings=yes -o StrictHostKeyChecking=ask "root@$target")
    dest=$("${peer[@]}" 'set -e; test ! -e /opt/vps-installer/state.json; umask 077; mktemp -d /root/vps-transfer.XXXXXXXX')
    [[ $dest =~ ^/root/vps-transfer\.[a-zA-Z0-9]{8}$ ]] || die 'Не удалось создать каталог назначения'
    file=${archive##*/}
    [[ $file =~ ^vps-[0-9TZ-]+[a-f0-9]+\.tar\.gz$ ]] || die 'Неверное имя архива'
    tar -czf - -C "$APP" install.sh get.sh README.md migrate-inbound.sh finish-inbound.sh lib helpers config templates \
        -C "$BACKUPS" "$file" "$file.sha256" | "${peer[@]}" "umask 077; tar -xzf - -C $dest"
    log "Для продолжения на новом VPS выполните sudo bash $dest/install.sh --migrate"
    log "Путь к архиву $dest/$file"
    flock -u 9
    "${peer[@]}" -tt "cd $dest && bash lib/migration.sh $dest/$file"
    exit 0
fi
[[ -f $progress || -z $(ls -A "$ROOT") ]] || die 'Целевой каталог должен быть пустым'
archive=${1:-}
if [[ -z $archive ]]; then ask archive 'Абсолютный путь к доверенному архиву (.tar.gz)'; fi
[[ $archive == /* && -f $archive && ! -L $archive && -f $archive.sha256 && ! -L $archive.sha256 ]] || die 'Нужны архив и файл .sha256'
for f in "$archive" "$archive.sha256"; do
    [[ $(stat -c '%u:%a' "$f") == 0:600 ]] || die 'Архив и сумма должны принадлежать root с правами 600'
done
digest=$(sha256sum <"$archive")
digest=${digest%% *}
[[ $digest == "$(<"$archive.sha256")" ]] || die 'Контрольная сумма не совпадает'
if [[ -f $progress ]]; then
    mapfile -t saved <"$progress"
    [[ ${saved[0]} == "$digest" ]] || die 'Продолжайте с тем же архивом'
    step=${saved[1]}
    confirm "Продолжить миграцию с этапа $step?"
else
    preflight
    printf 'SHA256  %s\n' "$digest"
    confirm 'Сумма совпадает с исходным сервером? Восстановить доверенный стек, SSH, UFW и службы на чистом VPS?'
    ask family 'Сеть нового VPS · 4 = IPv4, 46 = IPv4 + IPv6' 46
    [[ $family == 4 || $family == 46 ]] || die 'Введите 4 или 46'
    RESTORE_STAGE=$(mktemp -d /opt/.migration.XXXXXXXX)
    python3 "$APP/helpers/backup.py" extract "$archive" "$RESTORE_STAGE"
    src=$RESTORE_STAGE/stack
    python3 -I "$APP/helpers/migrate_native.py" "$archive" "$src/state.json" check
    if [[ $(python3 "$APP/helpers/state.py" get "$src/state.json" telemt) == yes ]]; then
        [[ ! -e /opt/mtproxyl && ! -e /etc/systemd/system/mtproxyl-telemt.service ]] || die 'Telemt уже установлен'
    fi
    backup_stack
    mkdir -m 700 "$RESTORE_STAGE/target"
    python3 -I "$APP/helpers/migrate_stack.py" "$APP/helpers" "$src" "$RESTORE_STAGE/target" "$family"
    confirm 'Роль, домен, администратор и адреса верны? Восстановить активные ключи панели?'
    mv -T "$RESTORE_STAGE/target" "$ROOT"
    chmod 700 "$ROOT"
    mark host
fi
load_state
v6=$(state_get public_ipv6)
if [[ $step == host ]]; then
    log '1/5 · Пакеты, администратор, SSH и защита'
    install_app
    log "Если соединение прервётся, выберите 12 на новом VPS. Архив $archive"
    export NEEDRESTART_MODE=l
    base_packages
    install_docker
    check_ports
    python3 "$APP/helpers/network.py" "$SUBNET"
    if [[ -n $v6 ]]; then python3 "$APP/helpers/network.py" fd4d:981a:45d3:53::/64; fi
    setup_user
    firewall_base
    setup_ssh
    hardening
    chown root:101 "$ROOT/tls/privkey.pem" "$ROOT/tls/fullchain.pem"
    chmod 640 "$ROOT/tls/privkey.pem" "$ROOT/tls/fullchain.pem"
    render
    python3 "$APP/helpers/render.py" tls "$STATE" "$ROOT" "$APP/templates"
    compose config --quiet
    validate_certificate
    for name in vps-xui vps-nginx; do
        if docker inspect "$name" >/dev/null 2>&1; then die "Конфликт контейнера $name"; fi
    done
    [[ -z $(docker ps -aq --filter label=com.docker.compose.project=vps-installer) ]] || die 'Compose project exists'
    mark docker
fi
if [[ $step == docker ]]; then
    log '2/5 · Docker, база 3x-ui и сертификаты'
    compose pull
    check_xui_image_contract
    python3 "$APP/helpers/db.py" single-user "$ROOT/db/x-ui.db"
    compose create --no-recreate
    install_guard_service
    compose up -d --no-recreate
    mark panel
fi
wait_healthy vps-xui
wait_healthy vps-nginx
docker exec vps-nginx nginx -t
mode=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["mode"])' "$ROOT/transport.json")
extra=()
if [[ $TELEMT == yes ]]; then extra+=(--telemt); fi
python3 "$APP/helpers/publications.py" "$mode" "${extra[@]}" --origin6="$v6"
curl --noproxy '*' -fsS --max-time 10 --resolve "$DOMAIN:8443:127.0.0.1" "https://$DOMAIN:8443/" -o /dev/null
if [[ $step == panel ]]; then
    log '3/5 · Туннели панели'
    python3 -I "$APP/helpers/migrate_panel.py" "$APP" "$ROOT" "$archive" "$TMPDIR_TASK"
    mark native
fi
if [[ $step == native ]]; then
    log '4/5 · Дополнительные службы'
    if [[ $TELEMT == yes ]]; then
        if [[ ! -x /opt/mtproxyl/engine/mtproxyl-telemt ]]; then
            install_native_telemt
        fi
        TELEMT_NEW=yes
        systemctl stop mtproxyl-telemt
        python3 -I "$APP/helpers/migrate_native.py" "$archive" "$STATE" restore
        systemctl enable --now mtproxyl-telemt
        systemctl is-active --quiet mtproxyl-telemt
        ufw allow 9443/tcp
        TELEMT_NEW=no
    fi
    install_backup_timer
    mark dns
fi
[[ $step == dns ]] || die 'Неизвестный этап'
log "5/5 · Проверьте клиент. В DNS укажите A $PUBLIC_IP для $DOMAIN"
if [[ -n $v6 ]]; then log "AAAA $v6"; else warn 'Уберите старую AAAA'; fi
if [[ $ROLE == outbound ]]; then warn 'Проверьте ожидаемый выходной IP на связанном Inbound'; fi
confirm 'DNS переключён и клиент работает? Иначе вернитесь к пункту 12 позже'
check_dns
certbot_stack renew --cert-name "$DOMAIN" --dry-run --non-interactive
install_cert_timer
state_set phase ready
rm -- "$progress"
backup_stack
flock -u 9
systemctl start vps-installer-firewall.service
log 'Перенос завершён. Старый сервер не изменён.'
