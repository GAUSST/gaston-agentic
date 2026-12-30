"""Per-project persistent sessions, keyed by provider + engineering role.

A provider can have independent builder and reviewer sessions. Existing one-session
registries are migrated without losing their stored session IDs. Roles never swap
silently when a developer changes provider mode.
"""
from __future__ import annotations
from project_layout import project_state
from contextlib import contextmanager, nullcontext
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import platform
import subprocess
import shlex
import re
from platform_compat import file_lock, identity as windows_identity, process_status as windows_process_status, WINDOWS
import socket
import stat
import tempfile
import time
import uuid
import native_conversations

PROVIDERS = ('codex', 'claude')
# Each Builder that works at the same time as others has its own conversation.
BUILDER_SLOTS = ('builder', 'builder-2', 'builder-3')
ROLES = (*BUILDER_SLOTS, 'reviewer')
# Covers helpers that are still shutting down, not ones that were left behind.
PROVIDER_EXIT_GRACE_SECONDS = 5


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')


def valid_id(value):
    try:
        return str(uuid.UUID(value)) == str(value).lower()
    except (ValueError, TypeError, AttributeError):
        return False


def _ps(*args):
    try:
        return subprocess.check_output(['/bin/ps', *args], text=True, stderr=subprocess.DEVNULL, timeout=5, env={**os.environ,'LC_ALL':'C'}).strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def _mac_row(pid):
    output = _ps('-p', str(pid), '-o', 'ppid=,state=,comm=,args=')
    fields = output.split(None, 3)
    if len(fields) != 4: raise ValueError('Process ancestry unavailable')
    return int(fields[0]), fields[1], _provider_names(fields[2], fields[3])


def _provider_names(comm, args):
    try: words = shlex.split(args)[:3]
    except ValueError: words = args.split()[:3]
    return [Path(w).name for w in [comm,*words] if w]


def _mac_processes():
    output = _ps('-ax','-o','pid=,uid=,ppid=,state=,comm=,args=')
    if not output: return None
    result = {}
    for line in output.splitlines():
        fields = line.split(None, 5)
        if len(fields)!=6: continue
        try: pid,uid,parent = map(int,fields[:3])
        except ValueError: continue
        if uid==os.getuid() and not fields[3].startswith(('Z','X')):
            result[pid]=(parent,_provider_names(fields[4],fields[5]),fields[5])
    return result


def _mac_cwd(pid):
    try:
        output=subprocess.check_output(['/usr/sbin/lsof','-a','-p',str(pid),'-d','cwd','-Fn'],text=True,stderr=subprocess.DEVNULL,timeout=5)
        return next((Path(line[1:]).resolve(strict=True) for line in output.splitlines() if line.startswith('n')),None)
    except (OSError, subprocess.SubprocessError): return None


def provider_name(names):
    normalized=[Path(str(n).replace('\\','/')).name.lower().removesuffix('.exe').removesuffix('.cmd').removesuffix('.bat') for n in names]
    return next((p for p in PROVIDERS if any(n==p or n==p+'.js' or n.startswith(p+'-') for n in normalized)),None)


def parent_and_names(pid):
    if WINDOWS:
        import psutil
        p=psutil.Process(pid)
        return p.ppid(), [p.name(), *[Path(w).name for w in p.cmdline()[:3]]]
    if platform.system()=='Darwin':
        parent,_,names=_mac_row(pid)
        return parent,names
    proc=Path('/proc')/str(pid)
    argv=(proc/'cmdline').read_bytes().split(b'\0')
    names=[(proc/'comm').read_text().strip(),*[Path(os.fsdecode(a)).name for a in argv[:3] if a]]
    parent=int((proc/'stat').read_text().rsplit(')',1)[1].split()[1])
    return parent,names


def process_identity(pid):
    """Process birth identity prevents mistaking an unrelated reused PID for the owner."""
    if WINDOWS:
        return windows_identity(pid)
    if platform.system()=='Darwin':
        started=_ps('-p',str(pid),'-o','lstart=')
        return {'start_ticks':started} if started else {}
    try:
        fields = (Path('/proc') / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()
        return {'start_ticks': fields[19], 'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except (OSError, IndexError, ValueError):
        return {}


def process_state(info):
    """Return dead, live or unknown; an unreadable owner is never proof of death."""
    if not isinstance(info, dict) or info.get('host', socket.gethostname()) != socket.gethostname():
        return 'unknown'
    pid = info.get('pid')
    if type(pid) is not int or pid <= 0:
        return 'unknown'
    if WINDOWS:
        status=windows_process_status(pid)
        if status!='live':return status
        current=process_identity(pid)
        if info.get('start_ticks') and current.get('start_ticks') and info['start_ticks']!=current['start_ticks']:
            return 'dead'
        if info.get('start_ticks') and not current.get('start_ticks'):
            return 'unknown'
        return 'live'
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return 'dead'
    except (PermissionError, OverflowError, OSError):
        return 'unknown'
    current = process_identity(pid)
    for key in ('boot_id', 'start_ticks'):
        if info.get(key) and current.get(key) and info[key] != current[key]:
            return 'dead'
    if platform.system()=='Darwin':
        state=_ps('-p',str(pid),'-o','state=')
        return 'dead' if state.startswith(('Z','X')) else 'live' if state else 'unknown'
    try:
        state = (Path('/proc') / str(pid) / 'stat').read_text().rsplit(')', 1)[1].split()[0]
        if state in ('Z', 'X'):
            return 'dead'
    except (OSError, IndexError):
        pass
    return 'live'


def isolated_group_active(pid):
    """Count live members of a managed POSIX group, not unreaped zombies."""
    if WINDOWS:
        # No POSIX groups on Windows; inspection happens in provider_child_active.
        return windows_process_status(pid) != 'dead'
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    proc = Path('/proc')
    if not proc.is_dir():
        return True  # No reliable way to distinguish a zombie-only group.
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fields=(entry/'stat').read_text().rsplit(')',1)[1].split()
            if int(fields[2])==pid and fields[0] not in ('Z','X'):
                return True
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, IndexError, ValueError):
            return True  # Unverifiable membership is not proof of exit.
    return False


def provider_child_active(child):
    """A recorded isolated provider group may outlive its original CLI process."""
    if process_state(child) != 'dead':
        return True
    if not child.get('isolated_group'):
        return False
    if WINDOWS:
        import psutil
        pid=child.get('pid')
        if type(pid) is not int:return True
        try:
            started=int(child.get('start_ticks','0'))
            if started <= 0:
                return True  # Without a launch identity, ancestry is unverifiable.

            # If the recorded PID has been reused, its current ancestry cannot
            # safely identify the old wrapper. Keep the lease blocked.
            try:
                current=psutil.Process(pid)
                if abs(current.create_time()*1000000-started) > 10000:
                    return True
            except psutil.NoSuchProcess:
                pass
            except (psutil.AccessDenied,psutil.ZombieProcess):
                return True

            # Windows retains a child's parent PID after the wrapper exits.
            # Check that recorded PID before resolving parent() / Process(),
            # which returns None or NoSuchProcess for an exited parent.
            for candidate in psutil.process_iter(['pid','create_time','ppid']):
                try:
                    info=candidate.info
                    created=info.get('create_time')
                    if not isinstance(created,(int,float)):
                        return True
                    if int(created*1000000) < started:
                        continue
                    parent_pid=info.get('ppid')
                    seen={candidate.pid}
                    while type(parent_pid) is int and parent_pid > 0 and parent_pid not in seen:
                        if parent_pid == pid:
                            return True
                        seen.add(parent_pid)
                        try:
                            parent=psutil.Process(parent_pid)
                            if int(parent.create_time()*1000000) < started:
                                break
                            parent_pid=parent.ppid()
                        except psutil.NoSuchProcess:
                            break
                        except (psutil.AccessDenied,psutil.ZombieProcess):
                            return True
                except (psutil.NoSuchProcess,psutil.ZombieProcess):
                    continue
                except (psutil.AccessDenied,OSError):
                    return True
            return False
        except (psutil.Error,OSError,ValueError,TypeError):
            return True
    pid=child.get('pid')
    if type(pid) is not int or pid <= 0:
        return True
    if child.get('boot_id') and child['boot_id'] != process_identity(os.getpid()).get('boot_id'):
        return False
    current=process_identity(pid)
    if child.get('start_ticks') and current.get('start_ticks') and child['start_ticks'] != current['start_ticks']:
        return False  # The original group ID cannot be reused while members remain.
    return isolated_group_active(pid)


def _process_provider(comm, argv):
    """Identify the program itself, not a file name it was given as an argument."""
    names = [comm, argv[0] if argv else '']
    launcher = Path(argv[0]).name.lower().removesuffix('.exe') if argv else ''
    if launcher in ('node','nodejs','bun','deno'):
        # A Node installation runs the CLI as a script: node [options] .../bin/codex
        names += [word for word in argv[1:4] if not word.startswith('-')][:1]
    elif re.fullmatch(r'(?:ba|da|z)?sh|python[\d.]*', launcher) and not argv[1:2] == ['-c']:
        names += argv[1:2]
    return provider_name([name for name in names if name])


def _provider_processes():
    """This user's running Claude and Codex programs, or None when they cannot be listed."""
    rows = {}
    if WINDOWS:
        import psutil
        user = psutil.Process().username()
        for p in psutil.process_iter(['pid','name','cmdline','username']):
            argv = p.info['cmdline'] or []
            provider = _process_provider(p.info['name'] or '', argv)
            if provider and p.info['username'] in (user, None):
                rows[p.pid] = {'pid':p.pid,'provider':provider,'argv':argv}
        return rows
    proc = Path('/proc')
    if not proc.is_dir():
        listed = _mac_processes() if platform.system()=='Darwin' else None
        if listed is None: return None
        for pid,(_,names,args) in listed.items():
            try: argv = shlex.split(args)
            except ValueError: argv = args.split()
            provider = _process_provider(names[0] if names else '', argv)
            if provider: rows[pid] = {'pid':pid,'provider':provider,'argv':argv}
        parents = {pid:listed[pid][0] for pid in listed}
        for row in rows.values(): row['parents'] = parents
        return rows
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            argv = [os.fsdecode(a) for a in (entry/'cmdline').read_bytes().split(b'\0') if a]
            provider = _process_provider((entry/'comm').read_text().strip(), argv)
        except OSError:
            continue  # It ended, or it is not one of this user's own programs.
        if provider and process_state({'pid':int(entry.name)}) != 'dead':
            rows[int(entry.name)] = {'pid':int(entry.name),'provider':provider,'argv':argv}
    return rows


def _process_folder(pid):
    """Working folder, or None when it cannot be read. A deleted folder keeps its name."""
    try:
        if WINDOWS:
            import psutil
            try: return Path(psutil.Process(pid).cwd()).resolve()
            except psutil.Error: return None
        if platform.system()=='Darwin':
            return _mac_cwd(pid)
        return Path(os.readlink(f'/proc/{pid}/cwd').removesuffix(' (deleted)'))
    except OSError:
        return None


def _in_managed_tree(row, roots):
    """True only when the process is one of roots or a proven descendant of one."""
    pid, seen = row['pid'], set()
    while pid > 1 and pid not in seen:
        if pid in roots:
            return True
        seen.add(pid)
        try:
            if 'parents' in row:
                pid = row['parents'].get(pid, 0)
            elif WINDOWS:
                import psutil
                try: pid = psutil.Process(pid).ppid()
                except psutil.Error: return False
            else:
                pid = parent_and_names(pid)[0]
        except (OSError, IndexError, ValueError):
            return False
    return False


def _service_kind(row, root):
    """Background infrastructure keeps the folder it was started from; it is not a chat."""
    if row['provider'] == 'claude':
        return 'claude-service' if (native_conversations.claude_service(row['argv'])
                                    and _conversations(row) is None) else None
    if WINDOWS or not row['argv']:
        return None
    if platform.system()=='Darwin':
        if _ps('-p',str(row['pid']),'-o','tty=') != '??': return None
        try: executable = Path(row['argv'][0]).resolve(strict=True)
        except OSError: return None
        return _codex_service_kind(executable, row['argv'], root=root, tty_nr=0)
    return _linux_codex_service(Path('/proc')/str(row['pid']), row['argv'], root)


def _conversations(row):
    """Conversation IDs this process has open; None when the CLI does not tell."""
    if row['provider'] == 'claude':
        return native_conversations.claude_conversation(
            row['pid'], process_identity(row['pid']).get('start_ticks'))
    return native_conversations.codex_conversations(row['pid'])


def _relation(row, session_ids, rows, root):
    """Compare a process with Gaston's own conversations: same, other or unknown."""
    if any(sid in row['argv'] for sid in session_ids):
        return 'same'
    if not session_ids:
        return 'other'
    found = _conversations(row)
    if found is None and row['provider'] == 'codex':
        # A terminal attached to the shared Codex service leaves the files to it.
        held = [_conversations(other) for other in rows.values()
                if other['provider'] == 'codex' and _service_kind(other, root) == 'codex-app-server']
        # The service keeps a closed conversation loaded, so a match is not proof.
        return 'other' if held and all(ids is not None and not ids & session_ids for ids in held) else 'unknown'
    if found is None:
        return 'unknown'
    return 'same' if found & session_ids else 'other'


def possible_native_chat(root, provider, session_id, *, exclude=(), ended=False):
    """The process that may still run this conversation outside its recorded owner.

    exclude holds live PIDs recorded for another role. Their process trees are
    accounted for: an open Lead is not evidence of a surviving Builder. An
    orphan is reparented away from them, and the session ID always counts.

    A legacy lock has no child PID, so its chat is never assumed to have ended.
    ended=True means the recorded provider is proven dead: a process whose
    folder cannot be read is then no evidence either.
    """
    root = Path(root).resolve()
    rows = _provider_processes()
    if rows is None:
        return {'pid':None,'provider':provider}
    excluded = set(exclude)
    for row in rows.values():
        if row['provider'] != provider or row['pid'] == os.getpid():
            continue
        relation = _relation(row, {session_id} if session_id else set(), rows, root)
        if relation == 'same' and not _service_kind(row, root):
            return row
        if _in_managed_tree(row, excluded) or _service_kind(row, root):
            continue
        if session_id and relation == 'other':
            continue
        folder = _process_folder(row['pid'])
        if folder is None:
            if not ended and not WINDOWS and process_state(row) != 'dead':
                return row
        elif folder == root or root in folder.parents:
            return row
    return None


def _codex_service_kind(executable, argv, *, root, tty_nr):
    """Recognize only the dedicated Codex background service, not its clients.

    The 0.172 daemon launches a Unix app-server and a pid-update-loop from
    CODEX_HOME/packages/app-server-daemon/releases/<release>/bin/codex.
    The service's inherited cwd is not evidence of an interactive chat.
    Unknown commands, terminals, binaries and paths remain blockers.
    This does not establish the idleness of remote app-server threads.
    """
    if tty_nr != 0 or not argv or Path(argv[0]).name != 'codex':
        return None
    executable = Path(executable)
    homes = [Path.home()/'.codex']
    if os.environ.get('CODEX_HOME'):
        selected = Path(os.environ['CODEX_HOME']).expanduser()
        homes.append(selected if selected.is_absolute() else Path(root)/selected)
    matched = False
    for home in homes:
        try:
            relative = executable.relative_to((home/'packages/app-server-daemon').resolve())
        except (ValueError, OSError, RuntimeError):
            continue
        parts = relative.parts
        if (len(parts)==4 and parts[0]=='releases' and parts[2:]==('bin','codex')
                and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9._+-]+)?',parts[1])):
            matched = True
            break
    if not matched:
        return None
    args = list(argv[1:])
    if args[:3] == ['app-server','daemon','pid-update-loop']:
        tail = args[3:]
        if not tail or (len(tail)==2 and tail[0]=='--restore-release'
                        and re.fullmatch(r'[A-Za-z0-9._+-]+',tail[1])):
            return 'codex-daemon-updater'
        return None
    if not args or args.pop(0) != 'app-server':
        return None
    if args[:1] == ['--remote-control']:
        args.pop(0)
    if args[:2] != ['--listen','unix://']:
        return None
    args = args[2:]
    if args[:1] == ['--analytics-default-enabled']:
        args.pop(0)
    # The installed 0.172.0 managed daemon appends this internal marker.
    # Accept it once, only for the validated detached packaged Unix server.
    # Keep the earlier marker-free form and known feature overrides supported.
    managed_marker = False
    while args:
        if args[0]=='--managed-daemon' and not managed_marker:
            managed_marker=True
            args=args[1:]
        elif len(args)>=2 and args[0]=='-c' and re.fullmatch(r'features\.[A-Za-z0-9_]+=(?:true|false)',args[1]):
            args=args[2:]
        else:
            return None
    return 'codex-app-server'


def _linux_codex_service(entry, argv, root):
    try:
        tty_nr = int((entry/'stat').read_text().rsplit(')',1)[1].split()[4])
        executable = (entry/'exe').resolve(strict=True)
        return _codex_service_kind(executable, [os.fsdecode(a) for a in argv if a],
                                   root=root, tty_nr=tty_nr)
    except (OSError, ValueError, IndexError, RuntimeError):
        return None


def native_processes(root, *, exclude=(), include_services=False, session_ids=None):
    """Claude and Codex processes of this workspace, excluding proven managed trees.

    Only report PID/provider (never argv, prompts or credentials). A native CLI
    started outside Gaston may not have a lock or registered session. Do not kill
    processes or infer that an unreadable process is stale.

    With session_ids ({provider: IDs}) each row says whether it is one of these
    conversations, and one that is open from another folder is reported too.
    """
    root = Path(root).resolve()
    rows = _provider_processes() or {}
    excluded = set(exclude)
    result = []
    for row in rows.values():
        if row['pid'] == os.getpid() or _in_managed_tree(row, excluded):
            continue
        folder = _process_folder(row['pid'])
        inside = folder is not None and (folder == root or root in folder.parents)
        if not inside and session_ids is None:
            continue
        kind = _service_kind(row, root)
        if kind and not (include_services and inside):
            continue
        found = {'pid':row['pid'],'provider':row['provider'], **({'kind':kind} if kind else {})}
        if session_ids is not None and not kind:
            found['relation'] = _relation(row, session_ids.get(row['provider'], set()), rows, root)
            if not inside and found['relation'] != 'same':
                continue
        result.append(found)
    return sorted(result,key=lambda row:row['pid'])


# Confirmed for this run only: another start asks again.
_ACCEPTED_CHATS = set()
PROGRAMS = {'claude':'Claude Code', 'codex':'Codex'}


def _owner_problem(owner):
    if owner.get('host') != socket.gethostname():
        return f"it was opened on a computer named {owner.get('host') or 'unknown'}, so Gaston cannot check whether it is still open"
    since = f", since {owner['since']}" if owner.get('since') else ''
    return f"Gaston is already open for this project (PID {owner.get('pid')}{since}). Use that window or close it"


def describe_conflicts(rows):
    lines = []
    for row in rows:
        name = f"{PROGRAMS[row['provider']]} (PID {row['pid']})"
        lines.append(f'{name} already has this project\'s Gaston conversation open. Close it there, then run dev again.'
                     if row.get('relation') == 'same' else
                     f'{name} is open in this folder, and Gaston cannot tell whether it is its own conversation. '
                     'Close it, or run dev in a terminal to choose.')
    return ' '.join(lines) + ' Gaston did not stop anything.'


class Store:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.local = project_state(self.root) / 'local'
        self.registry = self.local / 'sessions.json'
        self.locks = self.local / 'locks'
        self._held_leases = {}

    def _configured_roles(self):
        try:
            cfg = json.loads((project_state(self.root) / 'config.json').read_text(encoding='utf8'))
            prefs = cfg.get('preferences', {})
            builder=prefs.get('builder','codex')
            reviewer=prefs.get('reviewer','claude')
            return (builder if builder in PROVIDERS else 'codex',
                    reviewer if reviewer in PROVIDERS else 'claude')
        except (OSError, ValueError, TypeError):
            return 'codex', 'claude'

    def load(self):
        if not self.registry.exists():
            return {'root': str(self.root), 'sessions': {p: {r: None for r in ROLES} for p in PROVIDERS}, 'archive': []}
        data = json.loads(self.registry.read_text(encoding='utf-8'))
        if data.get('root') != str(self.root):
            raise RuntimeError(f'Saved conversations belong to {data.get("root")}. If you moved, renamed or copied the project, run dev init in {self.root}.')
        if 'sessions' not in data:
            # Legacy v0.9.x registry stored one primary session per provider.
            # Preserve identity under its *previous* role, not the current selection.
            old = data.get('roles', {})
            previous = data.get('assignments') or {'codex': 'builder', 'claude': 'reviewer'}
            data['sessions'] = {p:{r:None for r in ROLES} for p in PROVIDERS}
            for p in PROVIDERS:
                entry = old.get(p)
                if entry:
                    role = previous.get(p, 'builder' if p=='codex' else 'reviewer')
                    if role in ROLES: data['sessions'][p][role] = entry
        for p in PROVIDERS:
            data['sessions'].setdefault(p, {})
            for role in ROLES:
                entry = data['sessions'][p].setdefault(role, None)
                if entry and not valid_id(entry.get('id')):
                    raise RuntimeError(f'Invalid saved {p}/{role} session ID')
        data.setdefault('archive', [])
        return data

    def save(self, data):
        self.local.mkdir(parents=True, exist_ok=True)
        if data.get('root') != str(self.root):
            raise RuntimeError('Registry root mismatch')
        fd, tmp = tempfile.mkstemp(prefix='.sessions-', suffix='.tmp', dir=self.local)
        try:
            if os.name != 'nt': os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                json.dump(data, file, indent=2)
                file.write('\n'); file.flush(); os.fsync(file.fileno())
            os.replace(tmp, self.registry)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)

    def _role(self, provider, role):
        if provider not in PROVIDERS: raise ValueError('Unknown provider')
        if role is None:
            builder, reviewer = self._configured_roles()
            role = 'builder' if builder == provider else 'reviewer' if reviewer == provider else 'builder'
        if role not in ROLES: raise ValueError('Unknown role')
        return role

    def get(self, provider, role=None):
        role = self._role(provider, role)
        return self.load()['sessions'][provider][role]

    @contextmanager
    def registry_write(self):
        """Serialize short registry RMW operations, not provider execution."""
        with file_lock(self.local/'sessions.lock'):
            yield

    def bind(self, provider, session_id, status='ready', role=None):
        role = self._role(provider,role)
        if not valid_id(session_id): raise ValueError('UUID session ID required')
        with self.registry_write():
            data = self.load()
            old = data['sessions'][provider][role]
            if old and old['id'] != session_id:
                raise RuntimeError(f'{provider}/{role} already has a session; rotate explicitly')
            # One ID cannot be enrolled into both roles or two providers.
            for p in PROVIDERS:
                for r in ROLES:
                    other = data['sessions'][p][r]
                    if other and other['id'] == session_id and (p,r)!=(provider,role):
                        raise RuntimeError('Session ID already registered for another role')
            data['sessions'][provider][role] = {
                'id':session_id,'status':status,
                'created_at':(old or {}).get('created_at',now()),'last_used_at':now()}
            self.save(data)

    def mark(self, provider, status, role=None):
        role = self._role(provider, role)
        with self.registry_write():
            data = self.load()
            entry = data['sessions'][provider][role]
            if not entry: raise RuntimeError(f'No {provider}/{role} session saved')
            entry['status'] = status; entry['last_used_at'] = now()
            self.save(data)

    def rotate(self, provider, role=None):
        role = self._role(provider, role)
        with self.registry_write():
            data = self.load()
            old = data['sessions'][provider][role]
            if old: data['archive'].append({'provider':provider,'role':role,**old,'rotated_at':now()})
            data['sessions'][provider][role] = None
            self.save(data)
            return old

    def enrolled_slot(self, provider, session_id):
        """The saved conversation with this ID: a Builder's own one, or the Lead's."""
        if provider not in PROVIDERS or not valid_id(session_id): return None
        data = self.load()
        builder, reviewer = self._configured_roles()
        for role in ROLES:
            if provider == (reviewer if role == 'reviewer' else builder):
                entry = data['sessions'][provider][role]
                if entry and entry['id']==session_id: return role
        return None

    def enrolled_role(self, provider, session_id):
        found = self.enrolled_slot(provider, session_id)
        return 'builder' if found in BUILDER_SLOTS else found

    def selected(self):
        builder, reviewer = self._configured_roles()
        return [(builder,'builder'),(reviewer,'reviewer')] if builder in PROVIDERS and reviewer in PROVIDERS else []

    def marker(self, provider, role):
        return self.local / 'native-hooks' / 'active' / f'{provider}-{role}.json'

    @contextmanager
    def guard(self, provider, role):
        """Serialize ownership checks, marker writes and stale cleanup across processes."""
        role = self._role(provider, role)
        path = self.local / 'session-guards' / f'{provider}-{role}.lock'
        with file_lock(path):
            yield

    def _records(self, provider, role):
        lock = self.locks / f'{provider}-{role}'
        marker = self.marker(provider, role)
        for path in (lock, marker, lock/'owner.json'):
            if path.is_symlink():
                raise RuntimeError('Unknown linked session ownership record')
        try:
            owner = json.loads((lock/'owner.json').read_text()) if lock.exists() else None
            activity = json.loads(marker.read_text()) if marker.exists() else None
        except (OSError, ValueError):
            raise RuntimeError('Unknown session owner; preserve records')
        if ((lock.exists() and not isinstance(owner, dict)) or
                (marker.exists() and not isinstance(activity, dict))):
            raise RuntimeError('Invalid session ownership record')
        return lock, marker, owner, activity

    def _recover(self, provider, role):
        """Caller holds guard. Remove only records proven abandoned, never a chat."""
        lock, marker, owner, activity = self._records(provider, role)
        if owner is None and activity is None:
            return 'not locked'
        if owner is not None:
            if not owner.get('host') or process_state(owner) != 'dead':
                raise RuntimeError(_owner_problem(owner))
            if owner.get('child') and provider_child_active(owner['child']):
                raise RuntimeError(f"{PROGRAMS[provider]} from an earlier Gaston run is still working (PID {owner['child'].get('pid')}). "
                                   'Wait for it to finish or close it.')
        binding = self.get(provider, role)
        sid = (binding or {}).get('id')
        if activity is not None:
            if owner is None and activity.get('started_at'):
                try:
                    age = (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(activity['started_at'])).total_seconds()
                except (TypeError, ValueError):
                    raise RuntimeError('Unknown activity timestamp')
                if age < 30:
                    raise RuntimeError('Native hook startup may still be in progress')
            if activity.get('root') != str(self.root) or not sid or activity.get('session_id') != sid:
                raise RuntimeError('Activity marker does not match registered session')
            if activity.get('lease') and owner and activity['lease'] != owner.get('lease'):
                raise RuntimeError('Activity marker belongs to a different native lease')
            if activity.get('native_process') and process_state(activity['native_process']) != 'dead':
                raise RuntimeError('Native activity process is live or unknown')
        others = self._live_children(roles=[r for r in ROLES if r != role])
        surviving = possible_native_chat(self.root, provider, sid, exclude=others,
                                         ended=bool(owner and owner.get('child')))
        if surviving:
            raise RuntimeError('A native provider chat may still be active: '+PROGRAMS[provider]
                               +(f" (PID {surviving['pid']})" if surviving['pid'] else '')
                               +' may be the conversation of an earlier Gaston run. Close it, then try again.')
        # The lock and marker are reconciled as one operation under the guard.
        if activity is not None:
            marker.unlink()
        if owner is not None:
            shutil.rmtree(lock)
        return 'cleared stale lock' if owner is not None else 'cleared stale activity'

    def reconcile(self, provider, role=None):
        role = self._role(provider, role)
        with self.guard(provider, role):
            return self._recover(provider, role)

    def active(self, provider, role):
        try:
            self.reconcile(provider, role)
            return False
        except (RuntimeError, OSError, ValueError):
            return True

    @contextmanager
    def lead_gate(self):
        """Serialize Lead claims across providers; retain legacy role guards."""
        path = self.local/'session-guards'/'workspace-lead.lock'
        with file_lock(path):
            yield

    def _live_children(self, roles=None):
        """PIDs of running provider processes that Gaston recorded for these roles.

        A Builder's worker counts too: it starts its provider a moment before
        it can record it.
        """
        known = []
        for provider in PROVIDERS:
            for role in roles or ROLES:
                try:
                    _, _, owner, _ = self._records(provider,role)
                    child = (owner or {}).get('child')
                    if child and process_state(child) == 'live':
                        known.append(child['pid'])
                    if owner and role in BUILDER_SLOTS and process_state(owner) == 'live':
                        known.append(owner['pid'])
                except (RuntimeError, OSError, ValueError):
                    continue
        return known

    def unmanaged_native(self, *, include_managed=False, include_services=False, session_ids=None):
        known = [] if include_managed else self._live_children()
        return native_processes(self.root, exclude=known, include_services=include_services, session_ids=session_ids)

    def lead_caller(self, lease, provider, pid):
        """Check lease and nearest provider ancestor; an inherited token is insufficient."""
        if not lease or provider not in PROVIDERS:return False
        try:
            with self.guard(provider,'reviewer'):
                _,_,owner,_=self._records(provider,'reviewer')
                if not owner or owner.get('lease')!=lease or process_state(owner)!='live':return False
                child=owner.get('child')
                if not child or process_state(child)!='live':return False
                seen=set()
                while pid>1 and pid not in seen:
                    seen.add(pid)
                    if pid==child['pid']:return True
                    pid,names=parent_and_names(pid)
                    if provider_name(names):return False
        except (OSError,ValueError,RuntimeError,IndexError,KeyError):return False
        return False

    def assert_idle_for_setup(self):
        # Caller owns lead_gate. Never reset/kill a live owner or unknown record.
        for provider in PROVIDERS:
            for role in ROLES:
                if self.active(provider,role):
                    raise RuntimeError(f'{provider}/{role} is active or ownership is uncertain. Close it before setup.')
        self.assert_no_unmanaged_native()

    def open_chats(self):
        """Claude and Codex sessions opened outside Gaston that share this folder or a conversation.

        relation: 'same' runs one of Gaston's own conversations, 'other' provably
        does not, and 'unknown' could not be compared.
        """
        data = self.load()['sessions']
        ids = {provider:{entry['id'] for entry in data[provider].values() if entry} for provider in PROVIDERS}
        return self.unmanaged_native(session_ids=ids)

    @staticmethod
    def accept_chat(row):
        """The developer confirmed that this exact process is not Gaston's conversation."""
        _ACCEPTED_CHATS.add((row['pid'], process_identity(row['pid']).get('start_ticks')))

    def conflicting_chats(self):
        return [row for row in self.open_chats() if row.get('relation') != 'other'
                and (row['pid'], process_identity(row['pid']).get('start_ticks')) not in _ACCEPTED_CHATS]

    def assert_no_unmanaged_native(self):
        conflicts = self.conflicting_chats()
        if conflicts:
            raise RuntimeError(describe_conflicts(conflicts))

    @contextmanager
    def locked(self, provider, role=None):
        role = self._role(provider, role)
        lock = self.locks / f'{provider}-{role}'
        lease = uuid.uuid4().hex
        with (self.lead_gate() if role == 'reviewer' else nullcontext()), self.guard(provider, role):
            try:
                self._recover(provider, role)
                if role == 'reviewer':
                    for other in PROVIDERS:
                        if other != provider:
                            with self.guard(other,role):
                                self._recover(other,role)
                    self.assert_no_unmanaged_native()
            except RuntimeError as exc:
                raise RuntimeError(f'{provider}/{role} native chat is active or ownership is uncertain: {exc}') from exc
            self.locks.mkdir(parents=True, exist_ok=True)
            info = {'pid': os.getpid(), 'host': socket.gethostname(), 'since': now(), 'lease': lease, **process_identity(os.getpid())}
            # Publish a fully written lock directory atomically: a crash before
            # publication cannot leave an ambiguous ownerless live lock.
            temporary = Path(tempfile.mkdtemp(prefix='.lease-', dir=self.local/'session-guards'))
            try:
                (temporary/'owner.json').write_text(json.dumps(info))
                os.rename(temporary, lock)
            finally:
                if temporary.exists(): shutil.rmtree(temporary)
        self._held_leases[lease] = (provider, role)
        # Only this invocation's provider children and native hooks receive the lease.
        old = os.environ.get('GASTON_SESSION_LEASE')
        os.environ['GASTON_SESSION_LEASE'] = lease
        try:
            yield
        finally:
            self._held_leases.pop(lease, None)
            if old is None:
                os.environ.pop('GASTON_SESSION_LEASE', None)
            else:
                os.environ['GASTON_SESSION_LEASE'] = old
            self._await_provider_exit(provider, role, lease)
            with self.guard(provider, role):
                _, marker, owner, activity = self._records(provider, role)
                if owner and owner.get('lease') == lease:
                    # Never discard records if an orphan child outlived the wrapper.
                    if not owner.get('child') or not provider_child_active(owner['child']):
                        if activity and activity.get('lease') == lease:
                            marker.unlink()
                        shutil.rmtree(lock)

    def _await_provider_exit(self, provider, role, lease):
        """Let helpers of a finished provider exit before judging the lease.

        A CLI can return while its MCP servers are still shutting down. Checked
        only once, that keeps the lease and blocks this process's own next step.
        A helper that stays alive still keeps the lease.
        """
        deadline = time.monotonic() + PROVIDER_EXIT_GRACE_SECONDS
        while True:
            try:
                with self.guard(provider, role):
                    owner = self._records(provider, role)[2]
            except (RuntimeError, OSError):
                return  # The release below reports unreadable records.
            child = (owner or {}).get('child') if (owner or {}).get('lease') == lease else None
            # A provider that is itself alive was abandoned, not finishing.
            if not child or process_state(child) != 'dead' or not provider_child_active(child):
                return
            if time.monotonic() >= deadline:
                return
            time.sleep(0.05)

    def record_child(self, pid, *, isolated_group=False):
        lease = os.environ.get('GASTON_SESSION_LEASE')
        if not lease or type(pid) is not int:
            return
        held = self._held_leases.get(lease)
        if held is None:
            return
        provider, role = held
        with self.guard(provider, role):
            lock, _, owner, _ = self._records(provider, role)
            if not owner or owner.get('lease') != lease or owner.get('pid') != os.getpid():
                raise RuntimeError('Managed native lease changed during startup')
            owner['child'] = {'pid': pid, 'host': socket.gethostname(), **process_identity(pid)}
            if isolated_group:
                owner['child']['isolated_group'] = True
            fd, tmp = tempfile.mkstemp(dir=lock, prefix='.owner-')
            try:
                with os.fdopen(fd, 'w') as file:
                    json.dump(owner, file)
                os.replace(tmp, lock/'owner.json')
            finally:
                if os.path.exists(tmp): os.unlink(tmp)

    def unlock_stale(self, provider, role=None):
        return self.reconcile(provider, role)


def claude_transcript_missing(session_id, *, allow_absent_store=False):
    """Check the standard local Claude Code store for an exact UUID.

    Check directory entries only, not conversation content. An inaccessible
    or symlinked store is unknown, not missing. A failed first launch can
    legitimately leave no projects directory at all.
    """
    if not valid_id(session_id):
        return False
    store = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude').expanduser()/'projects'
    try:
        if store.is_symlink():
            return False
        try:
            projects = list(store.iterdir())
        except FileNotFoundError:
            return bool(allow_absent_store)
        for project in projects:
            mode = project.lstat().st_mode
            if stat.S_ISLNK(mode):
                return False  # Unknown alternate storage, do not rotate.
            if not stat.S_ISDIR(mode):
                continue
            # A transcript may have been placed under a differently encoded cwd.
            try:
                (project/(session_id+'.jsonl')).lstat()
                return False
            except FileNotFoundError:
                continue
        return True
    except OSError:
        return False
