from iv_a_device import *
def stage_ssd(vm):
    assert vm.backend=='ssd'
    inspect=r'''
import json,pathlib,subprocess
nodes=list(pathlib.Path('/sys/block').glob('nvme*n*'))
assert len(nodes)==1,nodes
p=nodes[0];name=p.name
model=(p/'device/model').read_text().strip()
size=int((p/'size').read_text())*512
assert model=='FEMU BlackBox-SSD Controller' and size==96<<30,(model,size)
assert subprocess.run(['findmnt','-rn','-S','/dev/'+name],capture_output=True).returncode==1
print(json.dumps({'device':'/dev/'+name,'model':model,'bytes':size,'serial':(p/'device/serial').read_text().strip(),
 'logical_block_bytes':int((p/'queue/logical_block_size').read_text())}))
'''
    info=json.loads(remote(['python3','-c',inspect]));save(vm.runtime/'namespace-attestation.json',info)
    # Only a new, owned VM's ephemeral FEMU namespace is formatted.
    device=info['device'];assert device=='/dev/nvme0n1' and info['logical_block_bytes']==512
    delay_script=C.P6.LEGACY.GUEST_DELAY.replace('FEMU CXL-SSD Controller','FEMU BlackBox-SSD Controller')
    fast=json.loads(remote(['python3','-c',delay_script,'4'],timeout=30));assert fast['completion']==0
    save(vm.runtime/'fast-staging.json',fast)
    actual=vm.stats(vm.runtime,'fast-staging-live-state')['raw']
    assert (actual['read_ns'],actual['program_ns'],actual['erase_ns'],actual['channel_ns'])==(0,0,0,0)
    cmds=[['mkfs.ext4','-F','-b','4096','-m','0','-O','^has_journal','-E','nodiscard,lazy_itable_init=0',device],
          ['mkdir','-m','700','/mnt/page-femu'],['mount','-o','noatime',device,'/mnt/page-femu'],
          ['dd','if='+STAGE+'/exp28-native-a1/starling_bnf16_disk.index','of=/mnt/page-femu/bnf_disk.index',
           'bs=8M','iflag=fullblock','oflag=direct','conv=fsync','status=progress'],['sync'],
          ['mount','-o','remount,ro,noatime','/mnt/page-femu'],
          ['ln','-s','/mnt/page-femu/bnf_disk.index',GUEST+'/bnf_disk.index']]
    save(vm.runtime/'staging-commands.json',cmds)
    for i,cmd in enumerate(cmds):
        # Stream progress for long staging rather than retaining a large output buffer.
        with (vm.runtime/f'stage-{i}.log').open('xb') as log:
            subprocess.run([*C.TRANSPORT.ssh_argv(),shlex.join(cmd)],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=14400)
        if i==2:
            # Validate BBSSD allocation + backing data before the86GiB copy.
            remote(['dd','if='+STAGE+'/exp28-native-a1/starling_bnf16_disk.index','of=/mnt/page-femu/probe.bin','bs=4096','count=4','oflag=direct','conv=fsync','status=none'])
            remote(['sync']);vm.stats(vm.runtime,'probe-write',clear=True)
            for repeat in (1,2):
                remote(['dd','if=/mnt/page-femu/probe.bin','of='+GUEST+'/probe-read.bin','bs=4096','count=4','iflag=direct','status=none'])
                remote(['cmp','-n','16384',GUEST+'/probe-read.bin',STAGE+'/exp28-native-a1/starling_bnf16_disk.index'])
                counters=vm.stats(vm.runtime,'probe-read-'+str(repeat),clear=True)
                assert counters['demand']==4 and counters['unmapped_programs']==0,counters
            remote(['rm','/mnt/page-femu/probe.bin'])
    verify=r'''
import hashlib,json,os,pathlib,random,subprocess
target='/mnt/page-femu/bnf_disk.index';source='/mnt/exp22-stage/exp28-native-a1/starling_bnf16_disk.index'
assert os.path.getsize(target)==os.path.getsize(source)==92160004096
mount=subprocess.check_output(['findmnt','-rn','-T',target,'-o','SOURCE,FSTYPE,OPTIONS'],text=True).split()
assert mount[:2]==['/dev/nvme0n1','ext4'] and 'ro' in mount[2].split(',')
pages=os.path.getsize(target)//4096
offsets=sorted(set([0,1,pages-1]+random.Random(20261128).sample(range(pages),384)))
with open(source,'rb',buffering=0) as a,open(target,'rb',buffering=0) as b:
 for page in offsets:
  a.seek(page*4096);b.seek(page*4096);assert a.read(4096)==b.read(4096),page
print(json.dumps({'file':target,'bytes':os.path.getsize(target),'mount':mount,'sampled_pages':offsets,'sample_matches':True,
 'full_hash_recomputed':False,'full_readback_performed':False,'sampling_seed':20261128,'graph_provenance':'IV-A input-provenance.json; BNF graph'}))
'''
    save(vm.runtime/'staging-validation.json',json.loads(remote(['python3','-c',verify],timeout=180)))
    (vm.runtime/'filefrag.txt').write_bytes(remote(['filefrag','-v','-b4096','/mnt/page-femu/bnf_disk.index'],timeout=120))
    save(vm.runtime/'normal-timing.json',vm.timing(vm.latency))
    value=vm.stats(vm.runtime,'staged-nand',clear=True)
    raw=value['raw'];assert raw['pages']==96*1024*256 and raw['page_bytes']==4096
    assert (raw['channels'],raw['luns_per_channel'],raw['pages_per_block'],raw['blocks_per_plane'],raw['planes'])==(8,8,256,1536,1)
    assert not raw['device_data_cache'] and not raw['prefetch']
