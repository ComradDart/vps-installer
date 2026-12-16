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
        records=read('panel-users.json') if 'stack/panel-users.json' in t.getnames() else {}
m=Manager(root)
if state['role']!=m.state['role'] or state['domain']!=m.state['domain']: sys.exit('Identity mismatch')
plan={}
for u,r in records.items():
    if r['status']!='active': continue
    if not re.fullmatch('panel_[a-z0-9_]{1,26}',u): sys.exit('Invalid account')
    keys=[public_key(k) for k in r['keys']]
    if not keys: sys.exit('Empty key list')
    if u in m.records:
        m.owned(u)
        if m.records[u]['status']!='active' or m.records[u]['keys']!=keys[:len(m.records[u]['keys'])]: sys.exit('Existing account differs')
    else:
        try: pwd.getpwnam(u)
        except KeyError: pass
        else: sys.exit('Unmanaged account exists')
    plan[u]=keys
if set(m.records)-set(plan): sys.exit('Unrelated tunnel accounts on target')
before=m.baseline()
for u,keys in plan.items():
    if u not in m.records:
        with contextlib.redirect_stdout(io.StringIO()) as log:
            m.add(u,keys[0])

        for line in log.getvalue().splitlines():
            if line.startswith("Rollback:"): print(line)
    for k in keys[len(m.records[u]['keys']):]:
        m.change_key(u,k)
    m.owned(u)
    expected=''.join('restrict,port-forwarding,permitopen="127.0.0.1:2053" '+k+'\n' for k in keys)
    if (m.keys/u).read_text()!=expected: sys.exit('Key file differs')
m.validate(before)
print('Tunnel users:',len(plan),'| keys and SSH policy: OK')
