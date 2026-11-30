#!/usr/bin/env python3
"""One-shot CPU pinning for the current IV-A CMM-H VM only.

Runs through sudo -n in the already authorized page-search pane. No credential
renewal, service, capability change, process launch, or host setting changes.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct

ROOT = Path('/home/ohdh95/graduate_work')
OUT = None
SCOPE = None
SCOPE_SHA = None
VCPUS = [2,3,4,5,6,7,8,9,10,11,0,1,21,22,23,48]
CONTROL = [0,1,21,22,23,48,49,69,70,71]


def regular(path):
    assert path.resolve() == path and not path.is_symlink()
    assert stat.S_ISREG(path.stat().st_mode) and path.stat().st_uid == 1004
    return path.read_bytes()


def scope():
    data = regular(SCOPE)
    assert SCOPE_SHA is None or hashlib.sha256(data).hexdigest() == SCOPE_SHA
    value = json.loads(data)
    assert value['owner_uid'] == 1004
    assert value['boot_id'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    assert int(Path('/proc/sys/kernel/tainted').read_text()) == 8196
    assert os.uname().release == '6.4.6-cylon-dualslot-fix'
    binary = Path(value['binary']).stat()
    assert (binary.st_size, binary.st_mtime_ns) == (value['binary_bytes'], value['binary_mtime_ns'])
    return value


def start_ticks(proc):
    return int((proc/'stat').read_text().split(') ',1)[1].split()[19])


def authorization(manifest):
    assert os.getuid() == 0 and os.environ.get('SUDO_UID') == '1004'
    # sudo does not promise a SUDO_TTY environment variable. Authenticate the
    # original dedicated shell's PID lifetime/TTY through real ancestry.
    expected=manifest['authorized_pane'];parent=os.getppid()
    while parent > 1:
        proc=Path('/proc')/str(parent)
        fields=(proc/'stat').read_text().split(') ',1)[1].split()
        if parent==expected['pid']:
            assert proc.stat().st_uid==1004 and (proc/'comm').read_text().strip()=='bash'
            assert int(fields[19])==expected['start_ticks'] and int(fields[4])==expected['tty_nr']
            return
        parent=int(fields[1])
    raise RuntimeError('not a descendant of the authenticated page-search pane')


def pin(name):
    manifest = scope()
    authorization(manifest)
    assert name in manifest['runtimes']
    expected = manifest['runtimes'][name]
    runtime = OUT/'runtime'/name
    assert runtime.resolve() == runtime and runtime.stat().st_uid == 1004
    launch = json.loads(regular(runtime/'launch.json'))
    request = json.loads(regular(runtime/'pin-request.json'))
    assert not (runtime/'pinning.json').exists() and not (runtime/'guest-ready.json').exists()
    assert launch['uid'] == 1004 and launch['backend'] == 'cmmh'
    assert launch['boot_id'] == manifest['boot_id'] and launch['name'] == name
    assert launch['qemu_argv'] == expected['qemu_argv'] and launch['qmp'] == expected['qmp']
    assert request['owner_uid'] == 1004 and request['recorded_executable'] == manifest['binary']
    pid = request['pid']; assert type(pid) is int and pid > 1
    proc = Path('/proc')/str(pid)

    def authenticate():
        assert proc.stat().st_uid == 1004
        assert (proc/'exe').resolve(strict=True) == Path(manifest['binary'])
        assert [os.fsdecode(x) for x in (proc/'cmdline').read_bytes().split(b'\0') if x] == expected['qemu_argv']
        assert start_ticks(proc) == request['process_start_ticks']
        assert int(Path('/proc/sys/kernel/tainted').read_text()) == 8196

    authenticate()
    sockpath = Path(expected['qmp'])
    assert stat.S_ISSOCK(sockpath.lstat().st_mode) and sockpath.stat().st_uid == 1004
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(20);sock.connect(str(sockpath))
        peer = struct.unpack('3i',sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i')))
        assert peer[:2] == (pid,1004)
        stream = sock.makefile('rb')
        assert 'QMP' in json.loads(stream.readline())
        def command(verb,seq):
            sock.sendall((json.dumps({'execute':verb,'id':seq})+'\n').encode())
            while True:
                row=json.loads(stream.readline())
                if row.get('id') == seq:
                    assert 'error' not in row,row
                    return row['return']
        command('qmp_capabilities',1)
        assert command('query-name',2)['name'] == name
        cpus = command('query-cpus-fast',3)
        assert sorted(r['cpu-index'] for r in cpus) == list(range(16))
        tasks = {int(p.name):(p/'comm').read_text().strip() for p in (proc/'task').iterdir()}
        ftl = [tid for tid,comm in tasks.items() if comm == 'FEMU-FTL-Thread']
        log = regular(runtime/'qemu.log').decode(errors='replace')
        assert not any(token in log for token in ('WARNING: CPU:', 'BUG:', 'Kernel panic', 'Oops:', 'soft lockup', 'hard LOCKUP'))
        pollers = sorted(set(map(int,re.findall(r'FEMU-NVMe-Poller-TID:\s*(\d+)',log))))
        assert len(ftl) == 1 and len(pollers) == 8
        assert all(tid in tasks for tid in pollers)
        mapping = {r['thread-id']:[VCPUS[r['cpu-index']]] for r in cpus}
        mapping[ftl[0]] = [12]
        mapping.update({tid:[cpu] for tid,cpu in zip(pollers,range(13,21))})
        mapping.update({tid:CONTROL for tid in tasks if tid not in mapping})
        requested={int(t):v for t,v in request['affinities'].items()}
        assert all(requested.get(t)==mask for t,mask in mapping.items() if len(mask)==1)
        assert all(mask==CONTROL for t,mask in requested.items() if len(mask)!=1)
        lifetimes = {tid:start_ticks(proc/'task'/str(tid)) for tid in mapping if (proc/'task'/str(tid)).exists()}
        for tid,mask in mapping.items():
            authenticate()
            try:
                assert start_ticks(proc/'task'/str(tid)) == lifetimes[tid]
                os.sched_setaffinity(tid,mask)
            except (FileNotFoundError,ProcessLookupError,KeyError):
                if len(mask)==1:raise
        authenticate()
        mapping={tid:mask for tid,mask in mapping.items() if (proc/'task'/str(tid)).exists()}
        assert all(os.sched_getaffinity(tid) == set(mask) for tid,mask in mapping.items())
    print(json.dumps({'status':'PASS','pid':pid,'runtime':name,'affinities':mapping,
                      'scope_sha256':SCOPE_SHA,'host_changes':'exact VM thread affinity only'}),flush=True)


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--runtime')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--dry-run',action='store_true')
    parser.add_argument('--check-authorization',action='store_true')
    args=parser.parse_args()
    OUT=args.output.resolve()
    if OUT!=ROOT/'results/raw/IV-A-PageSearch/iv-a-native-smoke-20261130-a1':
        raise ValueError('wrong smoke output scope')
    SCOPE=OUT/'pin-scope.json'
    if args.check_authorization:
        authorization(scope())
        print(json.dumps({'status':'authorization_valid','mutations':False}))
    elif args.dry_run:
        print(json.dumps({'status':'scope_valid','runtimes':list(scope()['runtimes']),'mutations':False}))
    else:
        pin(args.runtime)
