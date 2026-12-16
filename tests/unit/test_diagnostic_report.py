import subprocess
import pytest
from conftest import APP


@pytest.mark.parametrize('mode,tries,root,expected', [
    ('report', 4, 'no', 42), ('report', 4, 'yes', 1),
    ('strict', 4, 'no', 1), ('report', 3, 'no', 0),
    ('report', 6, 'no', 1),
])
def test_ssh_policy(mode, tries, root, expected):
    script = r'''
set -Eeuo pipefail
source "$1/lib/common.sh"
source "$1/lib/ssh.sh"
ADMIN=test DOMAIN=example.org SSH_PORT=22
TRIES=$3 ROOT_LOGIN=$4
rg(){ grep "$@"; }
function /usr/sbin/sshd {
    printf 'port 22\npasswordauthentication no\npubkeyauthentication yes\nkbdinteractiveauthentication no\nx11forwarding no\nmaxauthtries %s\npermitrootlogin %s\n' "$TRIES" "$ROOT_LOGIN"
}
ssh_effective "$2"
'''
    p = subprocess.run(['bash','-c',script,'test',str(APP),mode,str(tries),root],
                       capture_output=True,text=True)
    assert p.returncode == expected, p.stderr
    assert 'will be rolled back' not in p.stderr


def test_audit_collects_helper_exit_and_intermediate_failure():
    script = r'''
set -Eeuo pipefail
source "$1/lib/common.sh"
source "$1/lib/checks.sh"
audit_mode=report passed=0
failed=() notices=()
broken(){ false; echo UNREACHABLE; }
ssh_effective(){ return 42; }
audit_probe first die failed
audit_probe second broken
audit_probe ssh ssh_effective
audit_probe last true
printf 'RESULT %s %s %s\n' "$passed" "${failed[*]}" "${notices[*]}"
'''
    p = subprocess.run(['bash','-c',script,'test',str(APP)],capture_output=True,text=True)
    assert p.returncode == 0, p.stderr
    assert 'UNREACHABLE' not in p.stdout
    assert 'RESULT 1 first second ssh' in p.stdout
