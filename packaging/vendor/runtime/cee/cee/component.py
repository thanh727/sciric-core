"""Verify component edits against a pinned source and its existing regression runner."""

from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile

from . import service, targets, upgrade
from .store import digest, encode, scope_key


DDL = (
    """CREATE TABLE IF NOT EXISTS evolution_test_profiles (
        target TEXT PRIMARY KEY, scope TEXT NOT NULL, profile TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS evolution_source_indexes (
        scope TEXT NOT NULL, commit_sha TEXT NOT NULL, facts TEXT NOT NULL,
        PRIMARY KEY(scope,commit_sha))""",
)


def command(spec, *args):
    repo = targets.source_path(spec['source']['repository'])
    return ['git','-C',str(repo),'-c','core.hooksPath=/dev/null',*args]


def git(spec, *args):
    return subprocess.check_output(command(spec,*args),env=os.environ | {'GIT_NO_LAZY_FETCH':'1'},timeout=20)


def requires_source_workflow(spec):
    if spec['source']['manifest'] != '.codex-plugin/plugin.json':
        return True
    rows = git(spec,'ls-tree','-rlz',spec['source']['commit']).split(b'\0')
    sizes = [int(meta.split()[3]) for row in rows if row and
             (meta := row.partition(b'\t')[0]).split()[1] == b'blob']
    return len(sizes) > upgrade.MAX_FILES or sum(sizes) > upgrade.MAX_BYTES


def profile(db, name, key):
    row = db.execute('SELECT profile FROM evolution_test_profiles WHERE target=? AND scope=?',(name,key)).fetchone()
    return json.loads(row[0]) if row else None


def configure(registry, name, settings):
    from .evolution import target
    if not isinstance(settings,dict) or settings.get('runner') not in ('unittest','pytest','script'):
        raise ValueError('choose a supported target regression runner')
    runner = settings['runner']
    fields = {'unittest':{'runner'},'pytest':{'runner','paths'},'script':{'runner','entry','args','passes','fails'}}
    if not fields[runner] <= set(settings) <= fields[runner]|{'python','fonts'}:
        raise ValueError('unexpected regression runner configuration')
    if 'python' in settings:
        binary = Path(settings['python'])
        if not binary.is_absolute() or not binary.is_file() or not os.access(binary,os.X_OK):
            raise ValueError('regression Python must be an existing executable')
    fonts(settings.get('fonts',{}))
    paths = settings.get('paths',[settings['entry']] if runner == 'script' else [])
    if not isinstance(paths,list) or len(paths)>12 or (runner == 'pytest' and not paths):
        raise ValueError('choose bounded explicit regression paths')
    if runner == 'script' and (not isinstance(settings['args'],list) or len(settings['args'])>12 or
            any(not isinstance(x,str) or len(x)>160 or not x.isascii() for x in settings['args']) or
            any(not isinstance(settings[x],str) or not 1<=len(settings[x])<=120 for x in ('passes','fails')) or
            settings['passes']==settings['fails']):
        raise ValueError('script validation requires exact distinct terminal evidence markers')
    with service.lock(registry,'target-policy.lock'),registry.connection() as db:
        db.execute('BEGIN IMMEDIATE')
        spec = target(db,name)
        key = scope_key(spec['scope'])
        for path in paths:
            path = str(targets.relative(path))
            if git(spec,'cat-file','-t',f"{spec['source']['commit']}:{path}").strip()!=b'blob':
                raise ValueError('regression runner paths must be pinned files')
            if path in spec['source']['paths']:
                raise ValueError('regression proof files must be outside the edit authorization')
        db.execute('INSERT OR REPLACE INTO evolution_test_profiles VALUES (?,?,?)',(name,key,encode(settings)))
    return {'target':name,'runner':runner}


def fonts(mapping, destination=None):
    """Admit only specifically pinned local font dependencies into the isolated test home."""
    if not isinstance(mapping,dict) or len(mapping)>12:
        raise ValueError('expected a bounded set of pinned local fonts')
    root=(Path.home()/'Library/Fonts').resolve()
    for filename,expected in mapping.items():
        path=Path(filename)
        if (not path.is_absolute() or path.resolve(strict=True)!=path or path.parent!=root or
                path.suffix.lower() not in ('.ttf','.otf') or not path.is_file() or path.stat().st_size>16*1024*1024):
            raise ValueError('font dependency is outside the approved local font directory')
        data=path.read_bytes()
        if sha256(data).hexdigest()!=expected:
            raise ValueError('local font dependency changed')
        if destination:
            folder=destination/'Library/Fonts'
            folder.mkdir(parents=True,exist_ok=True)
            (folder/path.name).write_bytes(data)


def source_tree(spec, destination=None):
    """Stream the exact Git snapshot; only hashes and requested blobs enter memory."""
    files = {}
    source = spec['source']
    scope = spec['scope']
    root = targets.source_path(source['repository'])
    if Path(git(spec,'rev-parse','--show-toplevel').decode().strip()).resolve()!=root:
        raise ValueError('expected the exact canonical Git repository root')
    with subprocess.Popen(command(spec,'archive','--format=tar',source['commit']),stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL,env=os.environ | {'GIT_NO_LAZY_FETCH':'1'}) as process:
        with process.stdout,tarfile.open(fileobj=process.stdout,mode='r|') as entries:
            for item in entries:
                path = PurePosixPath(item.name)
                if path.is_absolute() or '..' in path.parts or '.git' in path.parts or str(path)!=item.name.rstrip('/'):
                    raise ValueError('unexpected path in pinned source')
                if item.isdir():
                    continue
                if not item.isfile() or item.name in files:
                    raise ValueError('pinned source requires unique regular files')
                if destination:
                    output = destination/path
                    output.parent.mkdir(parents=True,exist_ok=True)
                hashed = sha256()
                with entries.extractfile(item) as data:
                    if destination:
                        with output.open('xb') as local:
                            while block := data.read(1024*1024):
                                hashed.update(block)
                                local.write(block)
                        output.chmod(0o700 if item.mode&0o111 else 0o600)
                    else:
                        while block := data.read(1024*1024):
                            hashed.update(block)
                files[item.name] = hashed.hexdigest()
        if process.wait(timeout=20)!=0:
            raise ValueError('the pinned tree could not be read')
    marker = json.loads(git(spec,'show',f"{source['commit']}:{source['manifest']}"))
    if (marker.get('name'),marker.get('version'))!=(scope['package'],scope['version']):
        raise ValueError('target manifest does not match the registered edition')
    manifest = {'schema':upgrade.SCHEMA,'files':files,'package':scope['package'],'version':scope['version']}
    if digest(manifest)!=scope['source_digest']:
        raise ValueError('the source tree does not match the registered digest')
    return manifest


def select(registry, spec, paths):
    """Read exact blobs after checking the cached, content-addressed source index."""
    key = scope_key(spec['scope'])
    commit = spec['source']['commit']
    with registry.connection() as db:
        row = db.execute('SELECT facts FROM evolution_source_indexes WHERE scope=? AND commit_sha=?',(key,commit)).fetchone()
    manifest = json.loads(row[0]) if row else source_tree(spec)
    if digest(manifest)!=spec['scope']['source_digest']:
        raise ValueError('source index no longer matches the pinned digest')
    with registry.connection() as db:
        db.execute('INSERT OR IGNORE INTO evolution_source_indexes VALUES (?,?,?)',(key,commit,encode(manifest)))
    selected = {}
    for path in paths:
        if path not in manifest['files']:
            raise ValueError('requested source is absent from the pinned version')
        if int(git(spec,'cat-file','-s',f'{commit}:{path}'))>512*1024:
            raise ValueError('request a smaller authorized source file')
        data = git(spec,'show',f'{commit}:{path}')
        if sha256(data).hexdigest()!=manifest['files'][path]:
            raise ValueError('Git returned an unpinned source blob')
        selected[path]=data
    return selected


def tests(directory, selection, settings, scratch):
    from .evolution import tests as unittest_tests
    fonts(settings.get('fonts',{}) if settings else {},scratch)
    if (not settings or settings['runner']=='unittest') and (not settings or 'python' not in settings):
        return unittest_tests(directory,selection,scratch)
    python = settings.get('python',sys.executable)
    runner = settings['runner']
    report = scratch/'result.xml'
    report.unlink(missing_ok=True)
    if runner == 'pytest':
        args = ['-m','pytest','-q','-p','no:cacheprovider','--junitxml',str(report),*settings['paths']]
    elif runner == 'script':
        args = [settings['entry'],*settings['args']]
    else:
        return unittest_tests(directory,selection,scratch,python=python)
    env = {'PATH':os.defpath,'HOME':str(scratch),'TMPDIR':str(scratch),
           'PYTHONNOUSERSITE':'1','PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1','PYTHONPATH':str(directory)}
    started = monotonic()
    with TemporaryFile(dir=scratch) as output:
        result = subprocess.run([python,'-B',*args],cwd=directory,env=env,stdin=subprocess.DEVNULL,
                                stdout=output,stderr=subprocess.STDOUT,timeout=120)
        length=output.tell()
        output.seek(max(0,length-65536))
        tail=output.read()
    if runner=='pytest' and report.is_file() and report.stat().st_size<=2*1024*1024:
        suite=ElementTree.parse(report).getroot()
        groups=list(suite.iter('testsuite'))
        counts={k:sum(int(g.get(k,'0')) for g in groups) for k in ('tests','failures','errors','skipped')}
        total=counts['tests']-counts['skipped']
        failed=result.returncode==1 and counts['failures']>0 and counts['errors']==0
        passed=result.returncode==0 and not counts['failures'] and not counts['errors']
    elif runner=='script':
        failed=result.returncode==1 and settings['fails'].encode() in tail
        passed=result.returncode==0 and settings['passes'].encode() in tail
        total=int(failed or passed)
    else:
        total,failed,passed=0,False,False
    return {'exit':result.returncode,'tests':total,'assertion_failure':failed,'all_passed':passed,'runner':runner,
            'seconds':round(monotonic()-started,4),'log_tail_sha256':sha256(tail).hexdigest()}


def verify_files(directory, hashes):
    count=0
    for folder,dirs,names in os.walk(directory):
        if any((Path(folder)/d).is_symlink() for d in dirs):
            raise ValueError('regression run added a symlink')
        for name in names:
            path=Path(folder)/name
            rel=path.relative_to(directory).as_posix()
            if path.is_symlink() or not path.is_file() or rel not in hashes:
                raise ValueError('regression run changed the source inventory')
            with path.open('rb') as file:
                if file_digest(file,'sha256').hexdigest()!=hashes[rel]:
                    raise ValueError('regression run modified pinned source')
            count+=1
    if count!=len(hashes):
        raise ValueError('regression run removed a source file')


def commit_changes(spec, scratch, work, changed, identity, target, version):
    """Record a source-only commit against the exact baseline without touching the checkout."""
    base=spec['source']['commit']
    ref=f'refs/heads/cee-evolution/{target}/{identity[:16]}'
    environment=os.environ | {'GIT_NO_LAZY_FETCH':'1','GIT_INDEX_FILE':str(scratch/'index'),
                             'GIT_AUTHOR_NAME':'CEE','GIT_AUTHOR_EMAIL':'cee@localhost',
                             'GIT_COMMITTER_NAME':'CEE','GIT_COMMITTER_EMAIL':'cee@localhost'}
    def run(*args, data=None):
        return subprocess.check_output(command(spec,*args),input=data,env=environment,timeout=30).decode().strip()
    run('read-tree',base)
    for path in changed:
        meta=git(spec,'ls-tree',base,'--',path).partition(b'\t')[0].split()
        mode=meta[0].decode() if meta else '100644'
        blob=run('hash-object','-w','--stdin',data=(work/path).read_bytes())
        run('update-index','--add','--cacheinfo',f'{mode},{blob},{path}')
    tree=run('write-tree')
    commit=run('commit-tree',tree,'-p',base,'-m',f'Prepare verified {target} {version}')
    run('update-ref',ref,commit,'0'*40)
    if run('rev-parse',ref)!=commit or run('rev-parse',commit+'^')!=base:
        raise ValueError('component source branch is not bound to the exact baseline')
    return commit,ref


def build(registry, identity, name, key, descriptor, spec, settings, area):
    from difflib import unified_diff
    from . import evolution

    with TemporaryDirectory(dir=area,prefix='component-') as tmp:
        scratch = Path(tmp)
        work = scratch/'source'
        work.mkdir()
        baseline=source_tree(spec,work)
        hashes=baseline['files']
        before=tests(work,spec['source']['tests'],settings,scratch)
        verify_files(work,hashes)
        old,new={},{}
        for edit in descriptor['edits']:
            path=edit['path']
            old[path]=(work/path).read_text()
            if old[path].count(edit['before'])!=1:
                raise ValueError('proposed edit does not uniquely match the pinned source')
            new[path]=old[path].replace(edit['before'],edit['after'],1)
        manifest=spec['source']['manifest']
        old[manifest]=(work/manifest).read_text()
        new[manifest]=json.dumps(json.loads(old[manifest]) | {'version':descriptor['version']},
                                 ensure_ascii=False,indent=2)+'\n'
        changelog=str(PurePosixPath(manifest).parent.parent/'CHANGELOG.md') if '/.codex-plugin/' in manifest else str(
            PurePosixPath(manifest).parent/'CHANGELOG.md') if '/' in manifest else 'CHANGELOG.md'
        old[changelog]=(work/changelog).read_text() if changelog in hashes else ''
        new[changelog]=(old[changelog] or '# Changelog\n') + (
            f"\n## {descriptor['version']}\n\n- Evidence-bound update. Lesson `{descriptor['lesson']}`.\n")
        for path,text in new.items():
            data=text.encode()
            (work/path).write_bytes(data)
            hashes[path]=sha256(data).hexdigest()
        after=tests(work,spec['source']['tests'],settings,scratch)
        verify_files(work,hashes)
        if (not before['assertion_failure'] or not after['all_passed'] or before['tests']<1 or
                before['tests']!=after['tests']):
            raise ValueError('a comparable red-to-green target regression was not verified')
        changed=sorted(new)
        patch=''.join(line for path in changed for line in unified_diff(old[path].splitlines(keepends=True),
                      new[path].splitlines(keepends=True),f'a/{path}',f'b/{path}')).encode()
        candidate_manifest=baseline | {'version':descriptor['version']}
        manifest_id=digest(candidate_manifest)
        scope=spec['scope'] | {'version':descriptor['version'],'source_digest':manifest_id}
        result=area/identity
        detail={'status':'validated','candidate':identity,'manifest':manifest_id,'scope':scope,
                'changed_paths':changed,'lesson':descriptor['lesson'],'baseline_tests':before,'candidate_tests':after,
                'release_strategy':'owner_workflow','archive':str(result/'source-changes.zip'),
                'diff':str(result/'candidate.patch'),'diff_sha256':sha256(patch).hexdigest(),'model_calls':0}
        with registry.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            evolution.check_plan(db,name,key,descriptor)
            commit,ref=commit_changes(spec,scratch,work,changed,identity,name,descriptor['version'])
            detail.update(source_commit=commit,source_ref=ref,base_commit=descriptor['source']['commit'])
            result.mkdir(mode=0o700)
            service.atomic(result/'candidate.patch',patch)
            with ZipFile(result/'source-changes.zip','x',ZIP_DEFLATED) as bundle:
                for path in changed:
                    bundle.write(work/path,'source/'+path)
                bundle.writestr('receipt.json',encode(detail | {'base_commit':spec['source']['commit']}))
            with ZipFile(result/'source-changes.zip') as bundle:
                if bundle.testzip() is not None or any(sha256(bundle.read('source/'+p)).hexdigest()!=hashes[p]
                                                         for p in changed):
                    raise ValueError('component source bundle verification failed')
            evolution.record_inheritance(db,identity,name,key,scope_key(scope),descriptor['lesson'],changed)
            db.execute("UPDATE evolution_plans SET state='validated',result=? WHERE id=?",(encode(detail),identity))
            targets.history_event(db,name,'candidate_validated',{'candidate':identity,'manifest':manifest_id})
        return detail
