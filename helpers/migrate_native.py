"""Only read the managed data files of a trusted native Telemt backup."""
import json
import os
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from telemt import native_config, MANAGER


def read_files(archive, domain):
    names = ('secrets.conf', 'upstreams.conf', 'expert.conf', 'mtproxy/telemt.toml')
    data = {}
    with tarfile.open(archive, 'r:gz') as outer:
        inner = outer.getmember('system.tar.gz')
        if not inner.isfile():
            raise ValueError('Missing system snapshot')
        with tarfile.open(fileobj=outer.extractfile(inner), mode='r|gz') as stream:
            for entry in stream:
                name = entry.name.removeprefix('opt/mtproxyl/')
                if name not in names or entry.name != 'opt/mtproxyl/' + name:
                    continue
                if not entry.isfile() or name in data or not 0 <= entry.size <= 2**22:
                    raise ValueError('Invalid native archive member')
                data[name] = stream.extractfile(entry).read()
    if set(data) != set(names) or not data['secrets.conf'].strip():
        raise ValueError('Incomplete native snapshot')
    native_config(tomllib.loads(data['mtproxy/telemt.toml'].decode()), domain)
    return data


def restore(data):
    for name, content in data.items():
        dest = MANAGER / name
        if dest.resolve() != dest or not dest.parent.is_dir():
            raise ValueError('Unsafe manager path')
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as f:
            if dest.exists():
                os.fchown(f.fileno(), dest.stat().st_uid, dest.stat().st_gid)
                os.fchmod(f.fileno(), dest.stat().st_mode & 0o640)
            f.write(content)
        os.replace(f.name, dest)


if __name__ == '__main__':
    try:
        state = json.loads(Path(sys.argv[2]).read_text())
        if state.get('telemt'):
            files = read_files(sys.argv[1], state['domain'])
            if sys.argv[3] == 'restore':
                restore(files)
    except Exception:
        sys.exit('Ошибка проверки или переноса конфигурации Telemt. Секреты скрыты.')
