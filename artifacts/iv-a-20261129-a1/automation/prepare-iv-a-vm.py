#!/usr/bin/env python3
"""Scoped one-time preparation for the 2026-11-29 IV-A Page Search VM.

Capture as ohdh95; --prepare requires explicit sudo in the page-search pane.
Only its two memlock limits and ohdh95's /dev/mem ACL can be changed. Physical
reservation and host health are checked first. No cache drop or sudo renewal.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import resource
import runpy
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
ROOT = Path('/home/ohdh95/graduate_work')
OUT = ROOT/'results/raw/IV-A-PageSearch/iv-a-20261129-a1/vm-preparation'
BINARY = ROOT/'Cylon/worktrees/ispass03-v2/CylonFEMU/build-ispass03/qemu-system-x86_64'
LIMIT = 96 << 30


def process(pid):
    p = Path('/proc')/str(pid)
    return dict(pid=pid, uid=p.stat().st_uid, comm=(p/'comm').read_text().strip(),
                start_ticks=int((p/'stat').read_text().split(') ',1)[1].split()[19]),
                cmdline=(p/'cmdline').read_bytes().replace(b'\0',b' ').decode().strip())


def write(name, data):
    path = OUT/name
    with path.open('x') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    os.chmod(path, 0o644)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--capture', action='store_true')
    modes.add_argument('--prepare', action='store_true')
    args = parser.parse_args()
    uid = pwd.getpwnam('ohdh95').pw_uid
    if args.capture:
        if os.getuid() != uid:
            raise ValueError('capture must run as ohdh95')
        server, pane, socket = subprocess.check_output(['tmux','-L','iv-a-page-search','display-message',
            '-p','-t','%0','#{pid} #{pane_pid} #{socket_path}'], text=True).strip().split()
        OUT.mkdir(exist_ok=False)
        record = dict(owner_uid=uid, boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                      server=process(int(server)), pane=process(int(pane)), socket=socket,
                      kernel=os.uname().release, memlock_bytes=LIMIT, binary=str(BINARY))
        write('session.json', record)
        print('PAGE_PIPELINE_SESSION_CAPTURED '+str(OUT/'session.json'))
        return
    if os.getuid() != 0 or int(os.environ.get('SUDO_UID','-1')) != uid:
        raise ValueError('explicit ohdh95 sudo required')
    if OUT.resolve() != OUT or OUT.stat().st_uid != uid:
        raise ValueError('unexpected canonical preparation directory or owner')
    record = json.loads((OUT/'session.json').read_text())
    if record['boot_id'] != Path('/proc/sys/kernel/random/boot_id').read_text().strip() or \
       record['kernel'] != os.uname().release or os.uname().release != '6.4.6-cylon-dualslot-fix':
        raise ValueError('host boot/kernel changed')
    if record['owner_uid'] != uid or record['memlock_bytes'] != LIMIT or record['binary'] != str(BINARY):
        raise ValueError('scope mismatch')
    if record['socket'] != f'/tmp/tmux-{uid}/iv-a-page-search':
        raise ValueError('wrong tmux socket')
    sock = Path(record['socket']).stat()
    if not stat.S_ISSOCK(sock.st_mode) or sock.st_uid != uid:
        raise ValueError('wrong socket owner')
    for name in ('server','pane'):
        if process(record[name]['pid']) != record[name] or record[name]['uid'] != uid:
            raise ValueError('captured session process changed')
    if not record['server']['comm'].startswith('tmux') or record['pane']['comm'] != 'bash':
        raise ValueError('unexpected session processes')
    if (OUT/'APPLY.json').exists() or (OUT/'COMPLETE.json').exists():
        raise ValueError('prior preparation exists; no repeat')
    if int(Path('/proc/sys/kernel/tainted').read_text()) != 8196 or \
       int(Path('/sys/fs/ext4/dm-0/errors_count').read_text()):
        raise ValueError('host health changed')
    if subprocess.check_output(['getcap',str(BINARY)],text=True).strip() != str(BINARY)+' cap_sys_rawio=ep':
        raise ValueError('unexpected QEMU capability; no automatic modification')
    # Read-only checks precede all changes, including SRAT/iomem reservation.
    physical = runpy.run_path(str(ROOT/'scripts/exp35-host-node1-preflight.py'))['collect']()
    memory = runpy.run_path(str(ROOT/'scripts/paper04-memory-preflight.py'))['check'](96)
    old_limits = {name:list(resource.prlimit(record[name]['pid'],resource.RLIMIT_MEMLOCK))
                  for name in ('server','pane')}
    old_acl = subprocess.check_output(['getfacl','-p','/dev/mem'],text=True)
    report = dict(status='applying', utc=datetime.now(timezone.utc).isoformat(),
                  memory=memory, old_memlock=old_limits, old_dev_mem_acl=old_acl,
                  exact_session=record, commands=[['setfacl','-m','u:ohdh95:rw','/dev/mem']],
                  no_cache_drop=True, no_kernel_or_sudo_policy_change=True)
    write('APPLY.json', report)
    for name in ('server','pane'):
        if process(record[name]['pid']) != record[name]:
            raise ValueError('session identity changed before prlimit')
        limits=tuple(x if x==resource.RLIM_INFINITY else max(x,LIMIT) for x in old_limits[name])
        resource.prlimit(record[name]['pid'],resource.RLIMIT_MEMLOCK,limits)
    subprocess.run(['setfacl','-m','u:ohdh95:rw','/dev/mem'],check=True)
    write('host-node1-preflight.json', physical)
    report.update(status='PASS', new_memlock={name:list(resource.prlimit(record[name]['pid'],resource.RLIMIT_MEMLOCK))
                  for name in ('server','pane')}, new_dev_mem_acl=subprocess.check_output(['getfacl','-p','/dev/mem'],text=True))
    write('COMPLETE.json',report)
    print('PAGE_PIPELINE_VM_PREPARATION_PASS')


if __name__ == '__main__':
    main()
