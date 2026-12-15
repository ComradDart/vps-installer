"""Offline regression tests for IPv4 and optional dual-stack installs."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'helpers'))
import automation, dns, render, state

V6 = '2606:4700:4700::1111'
V4 = '192.0.2.1'


class DualStack(unittest.TestCase):
    def test_dns(self):
        answers = {'A': {V4}, 'AAAA': {V6}}
        with self.assertRaises(ValueError):
            dns.check_answers(V4, answers)
        with self.assertRaises(ValueError):
            dns.check_answers(V4, answers, origin6='2606:4700:4700::1001')
        self.assertEqual(dns.check_answers(V4, answers, origin6=V6), 'direct')
        self.assertEqual(dns.check_answers(V4, dict(answers, AAAA=set()), origin6=V6), 'direct')

    def test_switch(self):
        base = {'services': {'xui': {'ports': []}, 'nginx': {'ports': []}}}
        for mode, owner in [('direct-reality','xui'), ('cloudflare-grpc','nginx')]:
            base = automation.candidate_compose(base, mode, origin6=V6)
            ports = base['services'][owner]['ports']
            self.assertEqual([p['host_ip'] for p in ports], ['0.0.0.0',V6])
            self.assertEqual(sum(len(s['ports']) for s in base['services'].values()),2)

    def test_render(self):
        d = dict(schema='1',role='inbound',domain='unit.example.org',admin='vpsadmin',
                 ssh_port='22',public_ip=V4,email='test@example.org',subnet='172.30.53.0/24',
                 xui_image='ghcr.io/mhsanaei/3x-ui:latest',nginx_image='nginx:latest',
                 title='Demo',text='Demo',phase='configured')
        for bad in ['::1','::','fe80::1','ff02::1','fd00::1',V6+'/64']:
            with self.assertRaises(ValueError):
                state.validate(dict(d,public_ipv6=bad))
        with tempfile.TemporaryDirectory(dir='.') as tmp:
            root=Path(tmp).relative_to(Path.cwd()) if Path(tmp).is_absolute() else Path(tmp)
            for dual in (False,True):
                if dual:
                    d['public_ipv6']=V6
                path=root/'state.json'
                path.write_text(json.dumps(d))
                for mode in ('direct-reality','cloudflare-grpc'):
                    (root/'transport.json').write_text(json.dumps(dict(schema=1, mode=mode,topology='relay',active=True)))
                    render.render(path,root,BASE/'templates')
                    for name in ('fullchain.pem','privkey.pem'):
                        (root/'tls'/name).touch()
                    render.tls(path,root,BASE/'templates')
                    text=(root/'compose.yml').read_text()
                    target=443 if mode=='direct-reality' else 8443
                    self.assertIn(f'0.0.0.0:443:{target}/tcp',text)
                    self.assertEqual(f'[{V6}]:443:{target}/tcp' in text,dual)
                    self.assertEqual(text.count(f'[{V6}]'),2 if dual else 0)
                    self.assertIn('127.0.0.1:2053:2053/tcp',text)
                    self.assertEqual('enable_ipv6: true' in text,dual)
                    for name in ('http','tls'):
                        self.assertEqual('listen [::]' in (root/f'conf.d/{name}.conf').read_text(),dual)


if __name__ == '__main__':
    unittest.main()
