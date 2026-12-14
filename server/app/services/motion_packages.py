"""Untrusted ZIPs remain inert files. Only verified, immutable packages can be served."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import zipfile
from fastapi import HTTPException
from app.core.config import DATA_DIR

MAX_COMPRESSED = 50 * 1024 * 1024
MAX_TOTAL = 50 * 1024 * 1024
MAX_FILE = 10 * 1024 * 1024
MAX_FILES = 500
MIMES = {'.html':'text/html', '.js':'application/javascript', '.css':'text/css', '.json':'application/json', '.svg':'image/svg+xml', '.png':'image/png', '.jpg':'image/jpeg', '.jpeg':'image/jpeg', '.webp':'image/webp', '.gif':'image/gif', '.woff':'font/woff', '.woff2':'font/woff2', '.mp4':'video/mp4', '.webm':'video/webm', '.mp3':'audio/mpeg', '.wav':'audio/wav', '.txt':'text/plain'}

def root():
    return DATA_DIR / 'motion'

def sha(data):
    return hashlib.sha256(data).hexdigest()

def path_ok(value):
    return isinstance(value,str) and len(value)<=240 and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]*',value)) and all(part not in ('','.','..') for part in value.split('/'))

def _archive_layout(names):
    """Bound only new ZIP extraction paths; existing asset lookup stays unchanged."""
    parents = set()
    for name in names:
        parts = name.split('/')
        if len(parts) > 8: raise ValueError('archive path depth exceeds 8')
        parents.update('/'.join(parts[:i]) for i in range(1, len(parts)))
        if len(parents) > 128: raise ValueError('archive parent directories exceed 128')


def strict_json(raw):
    def pairs(items):
        out={}
        for k,v in items:
            if k in out: raise ValueError('duplicate manifest key')
            out[k]=v
        return out
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('nonfinite manifest number')))

def validate_local_source_paths(steps, source, binding):
    """Resolve each component reference against the frozen article without evaluating expressions."""
    components = source['analysis']['content_json']['structure']['components']
    selected = {c['componentId'] for c in binding['components']}
    pattern = re.compile(r'(?:(?:analysis\.content_json\.)?structure\.)?components\[([0-9]+)\](.*)')
    token = re.compile(r'\.([^\[\].]+)|\[([0-9]+)\]')
    for step_no, step in enumerate(steps, 1):
        for path in step['fieldPaths']:
            match = pattern.fullmatch(path)
            try:
                if not match:
                    raise ValueError()
                value = components[int(match[1])]
                if value['component_id'] not in selected:
                    raise ValueError()
                rest = match[2]
                while rest:
                    part = token.match(rest)
                    if not part:
                        raise ValueError()
                    value = value[part[1]] if part[1] is not None else value[int(part[2])]
                    rest = rest[part.end():]
            except (KeyError, TypeError, ValueError, IndexError):
                raise ValueError(f'第 {step_no} 步的字段路径未命中冻结组件: {path}') from None


def validate_local_audit(manifest, files, expected_digest):
    """The trusted workstation runs the player. Independently bind its report to this ZIP."""
    if expected_digest:
        raw = json.dumps(manifest['qa'], ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
        if sha(raw) != expected_digest:
            raise ValueError('machine audit changed since task creation')
    audit = manifest['qa'].get('machineAudit')
    if not isinstance(audit, dict) or audit.get('schema') != 'motion-player-audit/v1':
        raise ValueError('local delivery requires machine player audit')
    count = len(manifest['presentation']['steps'])
    modes = audit.get('completedSteps')
    if (not isinstance(modes, dict) or set(modes) != {'desktop-light', 'desktop-dark', 'plugin-dark'}
            or any(type(n) is not int or n != count for n in modes.values())):
        raise ValueError('incomplete machine playback coverage')
    declaration = manifest.get('contentForm')
    scene = next((f for f in files if f['path'] == 'assets/maker/scene.js'), None)
    if (not isinstance(declaration, dict) or declaration.get('framework') != 'motion-picture-form/v2'
            or not scene or audit.get('sceneSha256') != scene['sha256']
            or not re.fullmatch('[0-9a-f]{64}', str(audit.get('reportSha256', '')))):
        raise ValueError('machine audit scene or framework mismatch')


def validate_archive(archive: Path, task: dict) -> tuple[dict,Path]:
    reservation=active_upload(); policy=reservation.policy
    try:
        if archive.stat().st_size > min(MAX_COMPRESSED,policy['compressed_bytes']): raise ValueError('compressed package too large')
        with zipfile.ZipFile(archive) as z:
            entries=z.infolist()
            if not 2 <= len(entries) <= min(MAX_FILES,policy['max_entries']): raise ValueError('invalid file count')
            names=[i.filename for i in entries]
            if any(not path_ok(n) for n in names) or len({n.casefold() for n in names})!=len(names): raise ValueError('unsafe or duplicate archive path')
            _archive_layout(names)
            for i in entries:
                kind=stat.S_IFMT(i.external_attr >> 16)
                if i.is_dir() or kind not in (0,stat.S_IFREG) or i.flag_bits & 1: raise ValueError('non-regular or encrypted ZIP entry')
                if i.compress_type not in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED): raise ValueError('unsupported compression')
                if i.file_size > min(MAX_FILE,policy['file_bytes']): raise ValueError('file too large')
            if sum(i.file_size for i in entries)>min(MAX_TOTAL,policy['expanded_bytes']): raise ValueError('expanded package too large')
            if 'manifest.json' not in names or z.getinfo('manifest.json').file_size>256*1024: raise ValueError('missing/oversized manifest')
            manifest=strict_json(z.read('manifest.json'))
            if not isinstance(manifest,dict) or manifest.get('schema')!='motion-package/v1' or manifest.get('entry')!='index.html': raise ValueError('invalid package schema/entry')
            if manifest.get('taskId')!=task['id'] or manifest.get('inputSha256')!=task['input_sha256']: raise ValueError('task/input binding mismatch')
            if not isinstance(manifest.get('title'),str) or not 1<=len(manifest['title'])<=160: raise ValueError('missing title')
            if not isinstance(manifest.get('scope'),str) or not 1<=len(manifest['scope'])<=4000: raise ValueError('missing scope')
            producer=manifest.get('producer')
            if not isinstance(producer,dict) or not all(isinstance(producer.get(k),str) and 0<len(producer[k])<=120 for k in ('name','version')): raise ValueError('missing producer version')
            expected=json.loads(task['binding_json']); binding=manifest.get('binding')
            if not isinstance(binding,dict) or binding.get('analysisId')!=expected['analysisId'] or binding.get('articleSha256')!=expected['articleSha256']: raise ValueError('article binding mismatch')
            components=binding.get('components')
            if not isinstance(components,list) or not components or any(not isinstance(c,dict) for c in components): raise ValueError('component bindings missing')
            if len(components)>256:raise ValueError('component selection exceeds 256; select a smaller frozen subset')
            ids=[c.get('componentId') for c in components]
            if any(not isinstance(i,str) for i in ids) or len(ids)!=len(set(ids)) or any(c not in expected['components'] for c in components): raise ValueError('component binding mismatch')
            from .motion_presentation import validate as validate_presentation, ADAPTERS
            if manifest.get('adapterVersion') not in ADAPTERS:
                raise ValueError('new packages must declare a J28 adapter')
            manifest['presentation'] = validate_presentation(manifest.get('presentation'), binding)
            files=manifest.get('files')
            if not isinstance(files,list) or not files or any(not isinstance(f,dict) for f in files): raise ValueError('file manifest missing')
            paths=[f.get('path') for f in files]
            if any(not path_ok(n) for n in paths) or len(paths)!=len(set(paths)) or set(paths)|{'manifest.json'}!=set(names) or 'manifest.json' in paths or 'index.html' not in paths: raise ValueError('archive does not match file manifest')
            if 'assets/form-declaration.json' in paths and 'contentForm' not in manifest:
                raise ValueError('content form declaration missing from manifest')
            if task['mode']=='manual':
                qa=manifest.get('qa')
                canonical=json.dumps(sorted(files,key=lambda f:f['path']),ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
                if (not isinstance(qa,dict) or qa.get('schema')!='motion-qa/v1' or qa.get('passed') is not True
                        or qa.get('articleSha256')!=binding['articleSha256'] or qa.get('filesSha256')!=sha(canonical)):
                    raise ValueError('completed QA record does not match article/files')
            if str(task.get('create_key', '')).startswith('local:'):
                source = strict_json(task['input_json'])
                validate_local_audit(manifest, files, source.get('machineAuditSha256'))
                validate_local_source_paths(manifest['presentation']['steps'], source, binding)
            stage=reservation.stage()
            for f in files:
                name=f['path']; suffix=Path(name).suffix.lower()
                if suffix not in MIMES: raise ValueError('unsupported resource type')
                info=z.getinfo(name)
                if type(f.get('bytes')) is not int or info.file_size!=f['bytes'] or not re.fullmatch(r'[0-9a-f]{64}',str(f.get('sha256',''))): raise ValueError('invalid file size/hash')
                target=stage/name;reservation.parents(target)
                digest=hashlib.sha256();size=0
                with z.open(info) as src,target.open('xb') as dst:
                    reservation.register(target)
                    while chunk:=src.read(65536):
                        size+=len(chunk)
                        if size>MAX_FILE or size>f['bytes']: raise ValueError('expanded file limit exceeded')
                        digest.update(chunk);dst.write(chunk)
                if size!=f['bytes'] or digest.hexdigest()!=f['sha256']: raise ValueError('file hash mismatch')
            if 'contentForm' in manifest:
                from .motion_content_form import validate as validate_form
                manifest['contentForm'] = validate_form(manifest['contentForm'], manifest['presentation'], lambda name: (stage/name).read_bytes(), strict_json(task['input_json']))
            with (stage/'manifest.json').open('x',encoding='utf-8') as out:
                reservation.register(stage/'manifest.json')
                out.write(json.dumps(manifest,ensure_ascii=False,separators=(',',':')))
        for p in stage.rglob('*'):
            if p.is_file(): p.chmod(0o444)
        return manifest,stage
    except (ValueError,TypeError,KeyError,zipfile.BadZipFile,RuntimeError,NotImplementedError,OSError) as exc:
        # The reservation owns all created paths and cleans them after failure.
        pass
        raise HTTPException(422,'invalid motion package: '+str(exc)[:180]) from None

def publish_directory(stage: Path, artifact_id: str):
    return active_upload().publish(stage, artifact_id)

def security_headers(origin: str, artifact_id: str):
    package=f'{origin}/api/motion-assets/{artifact_id}/'
    policy=f"default-src 'none'; script-src {package}; style-src {package} 'unsafe-inline'; img-src {package}; font-src {package}; media-src {package}; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-src 'none'; worker-src 'none'; frame-ancestors 'self'; sandbox allow-scripts"
    return {'Content-Security-Policy':policy,'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','Cache-Control':'no-store','Access-Control-Allow-Origin':'*','Cross-Origin-Resource-Policy':'cross-origin'}

def render_player(origin: str, artifact_id: str):
    """Trusted wrapper restricts its child's self-navigation, unlike child sandbox alone."""
    import secrets
    from urllib.parse import urlsplit
    parsed=urlsplit(origin)
    if parsed.scheme not in ('http','https') or not parsed.netloc or any(c in origin for c in "'\"; \r\n"):
        raise HTTPException(400,'invalid request origin')
    entry=f'{origin}/api/motion-assets/{artifact_id}/index.html'
    nonce=secrets.token_urlsafe(24)
    template=Path(__file__).with_name('motion_player.html').read_text(encoding='utf-8')
    html=template.replace('__SCRIPT_NONCE__',nonce).replace('__ORIGIN_JSON__',json.dumps(origin)).replace('__ENTRY_JSON__',json.dumps(entry))
    csp=f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; frame-src {entry}; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; worker-src 'none'; frame-ancestors 'self'; sandbox allow-scripts allow-same-origin"
    return html,{'Content-Security-Policy':csp,'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer','Cache-Control':'no-store'}

# New uploads only: one project ledger/lock across Web processes. Existing reads
# never consult this configuration. No credential, owner mapping or scheduler.
import contextvars
import fcntl
import time
import uuid
from contextlib import contextmanager

_CURRENT_UPLOAD = contextvars.ContextVar('motion_channel_upload', default=None)
_LEDGER_MAX = 512 * 1024
_CONTROL_HEADROOM = 1024 * 1024
_LIMITS = {'compressed_bytes': MAX_COMPRESSED, 'expanded_bytes': MAX_TOTAL,
           'file_bytes': MAX_FILE, 'max_entries': 500, 'uploads': 2,
           'agent_per_minute': 6, 'project_per_minute': 12,
           'receive_seconds': 120, 'upload_reserve_bytes': 104*1024*1024,
           'staging_bytes': 208*1024*1024, 'channel_bytes': 512*1024*1024,
           'minimum_free_bytes': 1024*1024*1024, 'retention_seconds': 72*3600}


def channel_policy():
    """Protected numeric configuration; absence cannot silently open new writes."""
    from app.core.config import CONFIG_DIR
    path = CONFIG_DIR.resolve() / 'motion-channel-policy.json'
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as src:
            s = os.fstat(src.fileno())
            if (not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid()
                    or s.st_nlink != 1 or stat.S_IMODE(s.st_mode) != 0o600 or s.st_size > 4096):
                raise ValueError()
            raw = src.read(4097)
            if len(raw) != s.st_size or _pin(path) != _pin_stat(s): raise ValueError()
        value = strict_json(raw)
        if set(value) != set(_LIMITS) | {'format'} or value['format'] != 'bili-motion-channel-policy/v1': raise ValueError()
        if any(type(value[k]) is not int or not 1 <= value[k] <= limit
               for k, limit in _LIMITS.items() if k != 'minimum_free_bytes'): raise ValueError()
        if type(value['minimum_free_bytes']) is not int or value['minimum_free_bytes'] < _LIMITS['minimum_free_bytes']: raise ValueError()
        if (value['upload_reserve_bytes'] < value['compressed_bytes']+value['expanded_bytes']+_physical_slack(value, _allocation_unit())
                or value['file_bytes'] > value['expanded_bytes'] or value['max_entries'] < 2
                or value['upload_reserve_bytes'] > value['staging_bytes']
                or value['staging_bytes']+_CONTROL_HEADROOM > value['channel_bytes']): raise ValueError()
        return value
    except (OSError, ValueError, TypeError, KeyError):
        raise HTTPException(503, 'motion_channel_configuration_required') from None


def _allocation_unit():
    # The current target is 4KiB; larger filesystems cannot silently use that value.
    target = root() if root().exists() else DATA_DIR
    v = os.statvfs(target)
    values = (v.f_bsize, v.f_frsize)
    if any(type(n) is not int or n <= 0 or n > 1024*1024 or n & (n-1) for n in values):
        raise ValueError('unsupported motion allocation unit')
    # f_bsize 是推荐I/O块（APFS可能1MiB），f_frsize才是实际分配单位。
    return max(512, v.f_frsize)


def _physical_slack(policy, unit):
    """File tails, bounded directory trees/entries and per-owner ledger metadata."""
    entries = policy['max_entries']
    rounded = lambda n: ((n+unit-1)//unit)*unit
    extra = ((entries+1)*unit + 2*(128+4)*unit
             + rounded(entries*(240+64))
             + 2*rounded(entries*(240+96)+4096) + 8*unit)
    return ((extra+1024*1024-1)//(1024*1024))*(1024*1024)


def _registered_path_ok(value):
    if path_ok(value): return True
    if not isinstance(value, str): return False
    head, separator, resource = value.partition('/')
    return bool(separator and re.fullmatch(r'expanded-[A-Za-z0-9_-]{1,32}', head)
                and path_ok(resource))


def _pin_stat(s):
    return [s.st_dev, s.st_ino, s.st_uid, s.st_gid, stat.S_IFMT(s.st_mode)]


def _pin(path):
    return _pin_stat(path.lstat())


def _directory(path, mode=0o700):
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.geteuid() or s.st_mode & 0o022:
        raise HTTPException(503, 'motion_channel_unsafe_directory')


def _object_bytes(path):
    s = path.lstat()
    if not (stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode)):
        raise HTTPException(503, 'motion_channel_unknown_object')
    return max(s.st_size, getattr(s, 'st_blocks', 0)*512)


def _bytes(path):
    """Charge root and every directory/file, including unknown retained objects."""
    try: total = _object_bytes(path)
    except FileNotFoundError: return 0
    for base, dirs, files in os.walk(path, followlinks=False):
        for name in dirs+files: total += _object_bytes(Path(base)/name)
    return total


def _contents_bytes(path):
    # Shared sessions/staging containers are charged to the channel's 1MiB
    # control headroom; per-upload directories still count in each 104MiB slot.
    try: container = _object_bytes(path)
    except FileNotFoundError: return 0
    return _bytes(path)-container


def _save(path, value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    if len(raw) > _LEDGER_MAX: raise HTTPException(503, 'motion_channel_ledger_limit')
    tmp = path.with_name('.'+uuid.uuid4().hex+'.partial')
    try:
        fd = os.open(tmp, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as out: out.write(raw); out.flush(); os.fsync(out.fileno())
        os.replace(tmp, path)
        fd = os.open(path.parent, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try: os.fsync(fd)
        finally: os.close(fd)
    finally: tmp.unlink(missing_ok=True)


@contextmanager
def _gate():
    base = root().resolve(); _directory(base)
    control = base/'.channel'; _directory(control)
    fd = os.open(control/'project.lock', os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK, 0o600)
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) != 0o600 or s.st_nlink != 1:
            raise HTTPException(503, 'motion_channel_unsafe_lock')
        fcntl.flock(fd, fcntl.LOCK_EX)
        path = control/'ledger.json'
        if path.exists():
            readfd = os.open(path, os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(readfd, 'rb') as src:
                s = os.fstat(src.fileno())
                if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or s.st_size > _LEDGER_MAX or s.st_nlink != 1 or stat.S_IMODE(s.st_mode) != 0o600:
                    raise HTTPException(503, 'motion_channel_unsafe_ledger')
                state = strict_json(src.read(_LEDGER_MAX+1))
            if (set(state) != {'format','rates','owners'} or state['format'] != 'motion-channel-ledger/v1'
                    or type(state['rates']) is not list or type(state['owners']) is not dict):
                raise HTTPException(503, 'motion_channel_unsafe_ledger')
        else: state = {'format':'motion-channel-ledger/v1','rates':[],'owners':{}}
        for ident, owner in state['owners'].items():
            if (not re.fullmatch(r'[0-9a-f]{32}', ident) or owner.get('id') != ident
                    or type(owner.get('pins')) is not dict
                    or any(n != '' and not _registered_path_ok(n) for n in owner['pins'])
                    or any(type(p) is not list or len(p) != 5 or any(type(v) is not int for v in p)
                           for p in owner['pins'].values())):
                raise HTTPException(503, 'motion_channel_unsafe_ledger')
            pub = owner.get('published')
            if pub and (not re.fullmatch(r'[0-9a-f-]{36}',pub.get('artifact',''))
                        or any(n != '' and not path_ok(n) for n in pub['pins'])):
                raise HTTPException(503, 'motion_channel_unsafe_ledger')
        yield base, control, path, state
    finally: os.close(fd)


def _referenced(artifact):
    from app.core.database import get_db
    with get_db() as db:
        return db.execute('SELECT 1 FROM motion_artifacts WHERE storage_key=?', (artifact,)).fetchone() is not None


def _directory_fd(path):
    # Component-by-component NOFOLLOW: even a replaced ancestor cannot redirect
    # a cleanup into a different tree.
    fd = os.open('/', os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            new = os.open(part, os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = new
        return fd
    except BaseException:
        os.close(fd); raise


def _remove_known(directory, pins):
    """Unknown/replaced objects survive and keep their disk charge."""
    if not directory.exists(): return
    actual = {'':_pin(directory)}
    for base, dirs, files in os.walk(directory, followlinks=False):
        for name in dirs+files:
            p = Path(base)/name; actual[str(p.relative_to(directory))] = _pin(p)
    pins = {n:p for n,p in pins.items() if (directory/n).exists()}
    if actual != pins: raise HTTPException(503, 'motion_channel_cleanup_unknown')
    for name in sorted(pins, key=lambda x: (x.count('/'), len(x)), reverse=True):
        p = directory/name
        if _pin(p) != pins[name] or pins[name][4] not in (stat.S_IFREG, stat.S_IFDIR):
            raise HTTPException(503, 'motion_channel_cleanup_unknown')
        parentfd = _directory_fd(p.parent)
        try:
            if _pin_stat(os.stat(p.name, dir_fd=parentfd, follow_symlinks=False)) != pins[name]:
                raise HTTPException(503, 'motion_channel_cleanup_unknown')
            if pins[name][4] == stat.S_IFDIR: os.rmdir(p.name, dir_fd=parentfd)
            else: os.unlink(p.name, dir_fd=parentfd)
        finally: os.close(parentfd)


def _clean_owner(base, owner):
    published = owner.get('published')
    if published and not _referenced(published['artifact']):
        _remove_known(base/'artifacts'/published['artifact'], published['pins'])
    _remove_known(base/'.channel'/'sessions'/owner['id'], owner['pins'])


def reap_stale_uploads():
    """Explicit/request-bound controlled sweep; no daemon and no unknown deletion."""
    policy = channel_policy(); cleaned = 0
    with _gate() as (base, control, ledger, state):
        for ident, owner in list(state['owners'].items()):
            if time.time()-owner['created'] < policy['retention_seconds']: continue
            fd = os.open(control/(ident+'.lock'), os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK)
            try:
                try: fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: continue
                _clean_owner(base, owner)
                del state['owners'][ident]; _save(ledger, state)
                (control/(ident+'.lock')).unlink(); cleaned += 1
            finally: os.close(fd)
    return {'cleaned':cleaned}


class UploadReservation:
    def __init__(self, agent, task, attempt, key, digest):
        self.key = sha(json.dumps([agent, task, attempt, key, digest], separators=(',', ':')).encode())
        self.agent, self.ident = agent, uuid.uuid4().hex
        self.fd = self.token = None

    def __enter__(self):
        try: return self._admit()
        except BaseException:
            if self.fd is not None:
                try:
                    with _gate() as (_, _, ledger, state):
                        if self.ident in state['owners']:
                            state['owners'][self.ident]['active'] = False
                            state['owners'][self.ident]['reserve'] = 0
                            _save(ledger, state)
                finally: os.close(self.fd); self.fd = None
            raise

    def _recover_same_key(self, base, control, ledger, state, owners):
        matches = [o for o in owners.values() if o['key'] == self.key and o.get('active',True)]
        if not matches: return
        if len(matches) != 1: raise HTTPException(503, 'motion_channel_unsafe_ledger')
        owner = matches[0]; ident = owner['id']
        fd = os.open(control/(ident+'.lock'), os.O_RDWR|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            s = os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_uid != os.geteuid() or stat.S_IMODE(s.st_mode) != 0o600 or s.st_nlink != 1:
                raise HTTPException(503, 'motion_channel_unsafe_lock')
            try: fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError: raise HTTPException(409, 'motion_upload_already_registered') from None
            try: _clean_owner(base, owner)
            except BaseException:
                owner['active'] = False; owner['reserve'] = 0
                state['owners'][ident] = owner; _save(ledger, state)
                raise
            del state['owners'][ident]; _save(ledger, state)
            (control/(ident+'.lock')).unlink()
        finally: os.close(fd)

    def _admit(self):
        self.policy = channel_policy()
        with _gate() as (base, control, ledger, state):
            self.base, self.control = base, control
            now = time.time(); owners = state['owners']
            self._recover_same_key(base, control, ledger, state, owners)
            if sum(o.get('active',True) for o in owners.values()) >= self.policy['uploads']: raise HTTPException(429, 'motion_upload_slots_exceeded')
            rates = [r for r in state['rates'] if now-r['at'] < 60]
            if not any(r['key'] == self.key for r in rates):
                if len(rates) >= self.policy['project_per_minute'] or sum(r['agent']==self.agent for r in rates) >= self.policy['agent_per_minute']:
                    raise HTTPException(429, 'motion_upload_rate_exceeded')
            reserve = self.policy['upload_reserve_bytes']
            remaining = sum(max(0, o['reserve']-_bytes(base/'.channel'/'sessions'/o['id'])) for o in owners.values())
            used = _bytes(base)
            temp_used = _contents_bytes(control/'sessions')+_contents_bytes(base/'staging')
            if temp_used+remaining+reserve > self.policy['staging_bytes']:
                raise HTTPException(507, 'motion_staging_budget_exceeded')
            if used+remaining+reserve+_CONTROL_HEADROOM > self.policy['channel_bytes']:
                raise HTTPException(507, 'motion_channel_quota_exceeded')
            if shutil.disk_usage(base).free-remaining-reserve-_CONTROL_HEADROOM < self.policy['minimum_free_bytes']:
                raise HTTPException(507, 'motion_channel_free_space_floor')
            sessions = control/'sessions'; _directory(sessions)
            self.directory = sessions/self.ident
            self.fd = os.open(control/(self.ident+'.lock'), os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600)
            fcntl.flock(self.fd, fcntl.LOCK_EX)
            self.owner = {'id':self.ident,'key':self.key,'agent':self.agent,'created':now,'reserve':reserve,'active':True,'pins':{}}
            state['owners'][self.ident] = self.owner
            state['rates'] = rates if any(r['key']==self.key for r in rates) else rates+[{'at':now,'agent':self.agent,'key':self.key}]
            _save(ledger, state)
            self.directory.mkdir(mode=0o700); self.owner['pins'][''] = _pin(self.directory); _save(ledger, state)
        self.token = _CURRENT_UPLOAD.set(self)
        return self

    def register(self, path):
        rel = str(path.relative_to(self.directory))
        with _gate() as (_, _, ledger, state):
            self.owner['pins'][rel] = _pin(path)
            state['owners'][self.ident] = self.owner; _save(ledger, state)
        return path

    def stage(self):
        return self.register(Path(tempfile.mkdtemp(prefix='expanded-', dir=self.directory)))

    def parents(self, path):
        for parent in reversed(path.parent.parents):
            if parent != self.directory and self.directory in parent.parents and not parent.exists():
                parent.mkdir(mode=0o700); self.register(parent)
        if not path.parent.exists(): path.parent.mkdir(mode=0o700); self.register(path.parent)

    def publish(self, stage, artifact):
        destination = self.base/'artifacts'/artifact
        with _gate() as (_, _, ledger, state):
            _directory(destination.parent)
            if destination.exists(): raise HTTPException(409, 'artifact storage collision')
            prefix = str(stage.relative_to(self.directory)); pins = {}
            for name, pin in self.owner['pins'].items():
                if name == prefix: pins[''] = pin
                elif name.startswith(prefix+'/'): pins[name[len(prefix)+1:]] = pin
            self.owner['published'] = {'artifact':artifact,'pins':pins}
            state['owners'][self.ident] = self.owner; _save(ledger, state)
            os.rename(stage, destination)
            self.owner['pins'] = {n:p for n,p in self.owner['pins'].items() if n != prefix and not n.startswith(prefix+'/')}
            _save(ledger, state)
        return artifact

    def __exit__(self, typ, value, tb):
        try:
            with _gate() as (base, control, ledger, state):
                _clean_owner(base, self.owner)
                del state['owners'][self.ident]; _save(ledger, state)
                (control/(self.ident+'.lock')).unlink()
        except BaseException:
            # Unknown objects remain charged by inventory, but no dead producer slot
            # or future-write reservation survives a finished/cancelled request.
            with _gate() as (_, _, ledger, state):
                if self.ident in state['owners']:
                    state['owners'][self.ident]['active'] = False
                    state['owners'][self.ident]['reserve'] = 0
                    _save(ledger, state)
            raise
        finally:
            if self.token is not None: _CURRENT_UPLOAD.reset(self.token)
            if self.fd is not None: os.close(self.fd)


def active_upload():
    reservation = _CURRENT_UPLOAD.get()
    if reservation is None: raise HTTPException(503, 'motion_upload_reservation_required')
    return reservation
