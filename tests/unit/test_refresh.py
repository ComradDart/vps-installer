import io
import json
import tarfile
import pytest
import refresh
import migrate_native


@pytest.mark.parametrize('case', ['same', 'updated', 'foreign', 'incompatible', 'pull-failure', 'rollback'])
def test_refresh(tmp_path, monkeypatch, config, case):
    (tmp_path/'state.json').write_text(json.dumps(config))
    refs = {s:config[s+'_image'] for s in ('nginx','xui')}
    tags = {s:'old-'+s for s in refs}
    calls = []

    def docker(*args):
        calls.append(args)
        if 'config' in args:
            return json.dumps({'services':{s:dict(image=r,container_name='vps-'+s) for s,r in refs.items()}})
        if args[:2] == ('docker','inspect'):
            s=args[-1][4:]
            if '-f' in args:
                return tags[s]
            labels={'com.docker.compose.project':'other' if case=='foreign' else 'vps-installer',
                    'com.docker.compose.service':s}
            return json.dumps([dict(Config=dict(Labels=labels),State=dict(Health=dict(Status='healthy')),Image=tags[s])])
        if 'pull' in args:
            if case!='same': tags['nginx']='new-nginx'
            if case=='pull-failure': raise RuntimeError()
        if 'tag' in args and args[-1] in refs.values():
            tags[next(s for s in refs if refs[s]==args[-1])]=args[-2]
        if args[:3]==('docker','image','inspect'):
            return tags[next(s for s in refs if refs[s]==args[-1])]
        if 'run' in args:
            return '3.12.0' if case=='incompatible' else '3.11.0'
        if args[0]=='curl' and case=='rollback' and tags['nginx']=='new-nginx':
            raise RuntimeError()
        return ''

    monkeypatch.setattr(refresh,'run',docker)
    if case in ('same','updated'):
        refresh.refresh(tmp_path)
    else:
        with pytest.raises((ValueError,RuntimeError)):
            refresh.refresh(tmp_path)
    assert tags['nginx']==('new-nginx' if case=='updated' else 'old-nginx')
    assert sum('up' in c for c in calls)=={'updated':1,'rollback':2}.get(case,0)
    assert not any('down' in c or 'prune' in c for c in calls)


@pytest.mark.parametrize('unsafe',[False,True])
def test_native_allowlist(tmp_path,monkeypatch,unsafe):
    buf=io.BytesIO()
    with tarfile.open(fileobj=buf,mode='w:gz') as inner:
        for name in ['secrets.conf','expert.conf','upstreams.conf','mtproxy/telemt.toml','../other']:
            entry=tarfile.TarInfo('opt/mtproxyl/'+name)
            if unsafe and name=='secrets.conf':
                entry.type=tarfile.SYMTYPE
                entry.linkname='/etc/shadow'
            entry.size=2
            inner.addfile(entry,io.BytesIO(b'{}' if name!='mtproxy/telemt.toml' else b'  '))
    archive=tmp_path/'a.tar.gz'
    with tarfile.open(archive,'w:gz') as outer:
        entry=tarfile.TarInfo('system.tar.gz')
        entry.size=len(buf.getvalue())
        outer.addfile(entry,io.BytesIO(buf.getvalue()))
    monkeypatch.setattr(migrate_native,'native_config',lambda *_:None)
    if unsafe:
        with pytest.raises(ValueError):
            migrate_native.read_files(archive,'example.com')
    else:
        assert len(migrate_native.read_files(archive,'example.com'))==4

@pytest.mark.parametrize('family,role', [('4','inbound'),('46','inbound'),('46','outbound')])
def test_migration_addresses_and_client_data(tmp_path, monkeypatch, config, family, role):
    import runpy, sqlite3, subprocess, sys
    from pathlib import Path
    import state
    helpers=Path(refresh.__file__).parent
    src=tmp_path/'src'
    dst=tmp_path/'dst'
    dst.mkdir()
    config.update(role=role,public_ipv6='2606:4700:4700::1111')
    for path in ('letsencrypt/renewal/example.com.conf','db/x-ui.db','tls/fullchain.pem',
                 'tls/privkey.pem','secrets/managed-xray.json','secrets/relay.json'):
        (src/path).parent.mkdir(parents=True,exist_ok=True)
        (src/path).touch()
    (src/'state.json').write_text(json.dumps(config))
    (src/'transport.json').write_text(json.dumps(dict(schema=1,active=True,topology='relay',
        mode='direct-reality' if role=='inbound' else 'cloudflare-grpc')))
    with sqlite3.connect(src/'db/x-ui.db') as db:
        db.execute('create table inbounds(settings,stream_settings,listen,port,protocol,enable)')
        db.execute('insert into inbounds values(?,?,?,?,?,?)',
                   ('{"clients":[{},{}]}','{"security":"reality"}','::',443,'vless',1))
    db.close()
    monkeypatch.setattr(subprocess,'check_output',lambda args: json.dumps([dict(
        prefsrc='1.1.1.1' if '-4' in args else '2001:4860:4860::8888')]) if args[0]=='ip' else b'key')
    monkeypatch.setattr(subprocess,'run',lambda *a,**kw:None)
    def save(path,data):
        state.validate(data)
        path.write_text(json.dumps(data))
    monkeypatch.setattr(state,'write',save)
    monkeypatch.setattr(sys,'argv',['test',str(helpers),str(src),str(dst),family])
    monkeypatch.setattr(sys,'path',sys.path[:])
    runpy.run_path(str(helpers/'migrate_stack.py'))
    result=json.loads((dst/'state.json').read_text())
    assert result.get('public_ipv6')==('2001:4860:4860::8888' if family=='46' else None)
    assert result['public_ip']=='1.1.1.1'
    with sqlite3.connect(dst/'db/x-ui.db') as db:
        settings,listen=db.execute('select settings,listen from inbounds').fetchone()
        assert len(json.loads(settings)['clients'])==2
        assert listen==('::' if family=='46' else '0.0.0.0')
    db.close()
