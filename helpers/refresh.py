"""Refresh only the validated Compose project. Never prune images or volumes."""
import json
import subprocess
import sys
from pathlib import Path


def run(*args):
    return subprocess.check_output(args, text=True, timeout=600).strip()


def refresh(root):
    project = ('docker', 'compose', '--project-name', 'vps-installer',
               '--project-directory', str(root), '-f', str(root / 'compose.yml'))
    state = json.loads((root / 'state.json').read_text())
    refs = {s: state[s + '_image'] for s in ('xui', 'nginx')}
    spec = json.loads(run(*project, 'config', '--format', 'json'))['services']
    if set(spec) != set(refs):
        raise ValueError('Неожиданный состав проекта')
    old = {}
    for service, ref in refs.items():
        name = 'vps-' + service
        if spec[service]['image'] != ref or spec[service]['container_name'] != name:
            raise ValueError('Образы Compose отличаются от состояния установщика')
        info = json.loads(run('docker', 'inspect', name))[0]
        labels = info['Config']['Labels']
        if (labels.get('com.docker.compose.project') != 'vps-installer' or
                labels.get('com.docker.compose.service') != service or
                info['State']['Health']['Status'] != 'healthy'):
            raise ValueError('Проверьте владельца и состояние контейнера ' + name)
        old[service] = info['Image']

    def deploy(expected):
        print('Применяю образы и ожидаю готовности…', flush=True)
        run(*project, 'up', '-d', '--no-build', '--pull', 'never',
            '--wait', '--wait-timeout', '150', *refs)
        for service, image in expected.items():
            actual = run('docker', 'inspect', '-f', '{{.Image}}', 'vps-' + service)
            if actual != image:
                raise ValueError('Запущен неожиданный образ')
        run('docker', 'exec', 'vps-nginx', 'nginx', '-t')
        run('curl', '--noproxy', '*', '-fsS', '--max-time', '10', '-o', '/dev/null',
            '--resolve', state['domain'] + ':8443:127.0.0.1', 'https://' + state['domain'] + ':8443/')

    # Retain exact running images even if the registry has moved a mutable tag.
    for service, image in old.items():
        run('docker', 'image', 'tag', image, 'vps-installer/rollback:' + service)
    applying = False
    try:
        run(*project, 'pull', *refs)
        new = {s: run('docker', 'image', 'inspect', '-f', '{{.Id}}', ref)
               for s, ref in refs.items()}
        for s in refs:
            print(s, old[s][:19], '→', new[s][:19], flush=True)
        if new == old:
            print('Образы актуальны. Контейнеры не перезапускались.')
            return
        version = run('docker', 'run', '--rm', '--network', 'none', '--log-driver', 'none',
                      '--entrypoint', '/app/x-ui', new['xui'], '-v')
        if version not in ('3.11.0', 'v3.11.0'):
            raise ValueError('Версия 3x-ui не прошла проверку совместимости API')
        applying = True
        deploy(new)
    except (Exception, KeyboardInterrupt):
        print('Возвращаю прежние теги образов.', file=sys.stderr)
        for service, image in old.items():
            run('docker', 'image', 'tag', image, refs[service])
        if applying:
            try:
                deploy(old)
            except (Exception, KeyboardInterrupt):
                sys.exit('Автооткат не завершён. Сохранены образы vps-installer/rollback и резервная копия.')
            print('Прежние образы запущены. База не перезаписывалась.', file=sys.stderr)
        raise
    print('Контейнеры обновлены. Проверки health, Nginx и HTTPS пройдены.')


if __name__ == '__main__':
    try:
        refresh(Path(sys.argv[1]))
    except ValueError as exc:
        sys.exit(str(exc))
    except (OSError, KeyError, subprocess.SubprocessError, KeyboardInterrupt):
        sys.exit('Обновление прервано. Проверьте статус стека и журнал Docker.')
