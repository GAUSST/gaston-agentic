"""Private, opt-in local load testing and provider-independent capacity evidence."""
from __future__ import annotations

import hashlib
import json
import math
import platform
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile
import time
import uuid
from urllib.parse import urlsplit

SKILL_NAME = 'gaston-performance'
GUIDANCE = (
    'For explicit performance, stress, scalability or deployment-sizing requests apply '
    'gaston-performance. Model active/concurrent users and requests per second separately; '
    'use measured isolated workload evidence, actual database/stack diagnostics and explicit '
    'SLOs. Do not infer production capacity from local results, run load automatically during '
    'ordinary tests, target production, or estimate hosting prices. Lead can use '
    'performance_environment, prepare_performance_tools, run_performance_benchmark, compare_performance_benchmarks and estimate_capacity_workload; '
    'Builder authors project-specific scenarios and instrumentation where needed. '
)
SKILL = """---
name: gaston-performance
description: On-demand backend load, stress, spike, soak, concurrency, scaling and deployment capacity engineering for the actual application and database.
---

# Performance and capacity engineering

Use only when authorized performance or sizing work is requested. Inspect the real stack,
deployment topology, workloads and existing project benchmarks first. Reuse credible
project-native k6, Gatling, JMeter, Locust or other suites rather than duplicating them.
Do not install a tool just because it is listed; report missing prerequisites honestly.
If k6 is absent, Lead may use prepare_performance_tools after genuine developer approval
of the exact pinned project-local download. No global packages or subscriptions.
Lead owns independent execution and interpretation; Builder authors realistic fixtures,
benchmarks and instrumentation. Use performance_environment to discover optional tools.

Define registered users, daily active users, peak active users, simultaneous sessions,
requests per active user per minute, peak workload mix, data cardinality, cache state,
background jobs, concurrency, and service-level objectives (SLOs). These are different
quantities. Record the source of assumptions. Use estimate_capacity_workload to calculate
target RPS plus explicitly selected headroom, not a fabricated server size.

Use an authorized isolated local or test environment with representative synthetic data,
no paid/external communications, no real customer data or production load. Explicitly
confirm that the target and its downstream integrations are isolated. Never generate
arbitrary internet traffic or load production. Do not relax existing network/sandbox
permissions. For managed local read-only HTTP workloads, run_performance_benchmark
generates a bounded k6 scenario against a literal loopback origin with redirects disabled.
Use project-owned tests for auth, writes, non-HTTP protocols and longer/larger workloads;
require separate authorization and safe fixtures before destructive or external tests.

Select smoke, steady-load, stress ramp, spike, soak and recovery experiments as relevant.
Use open-model arrival rate to detect load-generator saturation, count dropped iterations,
check actual statuses and business assertions, collect p50/p95/p99, error rate, throughput,
and resource metrics. For capacity claims run separate stable plateaus with ramp/warm-up
and repeated comparable trials. Aggregate ramp metrics alone do not prove a sustainable
peak. Record generator and target hardware, resource limits, software/build/revision,
dataset, scenario, warm-up, duration and topology; distinguish actual measurements, gaps
and assumptions. Track CPU, memory/GC, I/O, network, pools, queue depth and thread behavior
with the appropriate stack tools. Check that the generator itself is not saturated.

Database-aware diagnostics:
- PostgreSQL: pgbench for purpose-built sandbox workload, pg_stat_statements if enabled,
  pg_stat_activity, pg_locks, EXPLAIN (ANALYZE, BUFFERS) on safe read queries.
- MySQL: Sysbench on purpose-built sandbox data, Performance Schema, sys schema,
  EXPLAIN ANALYZE on safe reads, InnoDB locks/transactions and buffer pool diagnostics.
- Other databases: use their native profiling and load tools; don't assume either SQL engine.
A database microbenchmark is not proof of application capacity. Never enable extensions,
change server parameters, execute write EXPLAIN ANALYZE, or seed/drop legitimate data
without task authorization. For JVM use JFR/JMX/Micrometer as available; for other stacks
use native profilers; Docker/OS metrics or existing observability for host/container limits.
Measure actual target resources, not just the load generator. Missing metrics are unknown.

Recommend CPU/vCPU, RAM, storage/IOPS, bandwidth, database pools, instance counts and
horizontal/vertical scaling only from measured resource envelopes and documented
headroom/assumptions. Validate on representative target hardware or constrained
containers, measure failover/recovery and bottlenecks under realistic operations.
Compare prior benchmarks only when workload, environment and revision scope match.
Do not extrapolate linearly across saturation points or promise 100,000 concurrent
users from registered-user counts. Clearly label estimates and unverified limits.
No hosting price estimates, cloud-provider recommendations, subscriptions or deployment.
Report measured sustainable RPS, p95/p99, error/drop rates, utilization, observed
bottleneck, configuration tested, proposed sizing and limitations. Keep private evidence.
"""
TARGETS = {'claude': '.claude/skills/gaston-performance/SKILL.md',
           'codex': '.agents/skills/gaston-performance/SKILL.md'}


def reconcile(root, *, output=print):
    """Install only owned skill content; preserve independent customizations."""
    from ui_quality import _safe, _read, _write, _digest, _providers
    from project_layout import read_project_marker
    root = Path(root).resolve()
    read_project_marker(root)
    state = _safe(root, '.gaston/local/performance-tools.json')
    providers = _providers(_read(_safe(root, '.gaston/config.json')))
    if not providers:
        return {'status': 'not_configured', 'skills': {}}
    previous = _read(state)
    owned = previous.get('owned', {})
    owned = dict(owned) if isinstance(owned, dict) else {}
    data = SKILL.encode('utf-8')
    expected = _digest(data)
    statuses = {}
    for provider in sorted(providers):
        relative = TARGETS[provider]
        try:
            path = _safe(root, relative)
            if path.exists():
                current = _digest(path.read_bytes())
                if current == expected:
                    statuses[provider] = 'ready'
                    continue
                if owned.get(relative) != current:
                    statuses[provider] = 'custom_preserved'
                    continue
            _write(path, data)
            owned[relative] = expected
            statuses[provider] = 'ready'
        except (OSError, ValueError):
            statuses[provider] = 'unavailable'
    report = {'status': 'ready' if all(v == 'ready' for v in statuses.values()) else 'partial',
              'skills': statuses, 'owned': owned}
    if report != previous:
        _write(state, (json.dumps(report, indent=2, sort_keys=True)+'\n').encode())
        for provider, status in statuses.items():
            output(f'Gaston performance skill ({provider}): {status}')
    return report


def remove_owned_skills(root, *, output=print):
    # The installed CLI calls uninstall before adding the engine to sys.path.
    if __package__:
        from .ui_quality import _safe, _read, _digest
    else:
        from ui_quality import _safe, _read, _digest
    root = Path(root).resolve()
    try:
        owned = _read(_safe(root, '.gaston/local/performance-tools.json')).get('owned', {})
    except (OSError, ValueError):
        return
    if not isinstance(owned, dict):
        return
    for relative in TARGETS.values():
        try:
            path = _safe(root, relative)
            if path.is_file() and owned.get(relative) == _digest(path.read_bytes()):
                path.unlink()
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
                output('Removed managed Gaston performance skill: '+relative)
        except (OSError, ValueError):
            output('Preserved unavailable or modified performance skill: '+relative)


# Published Grafana release asset SHA-256 values, pinned together with the CI fixture.
K6_VERSION = '1.3.0'
_K6_ASSETS = {
    ('Linux','amd64'): ('linux-amd64.tar.gz','84d26fc1f7bc03e02f2e016b3b1b20c032e05dfe461fca82de4e3a6ebe72ddbd'),
    ('Linux','arm64'): ('linux-arm64.tar.gz','df35a88b5ef534b39f4ab74b22a0d60362138af219228253f042650a36af7920'),
    ('Darwin','amd64'): ('macos-amd64.zip','43d1ba79139856a3be056bf19b748ae68096fd67575df5afdc27514ec7adb8dc'),
    ('Darwin','arm64'): ('macos-arm64.zip','eb06b22418e26f7394023e53aaaddf0bec739f669acf718cc9b0e2d7f12bd7be'),
    ('Windows','amd64'): ('windows-amd64.zip','06a15d69869efb9261e6c132af64078731ad7d048095eaca05198daacb17686d'),
}


def _asset():
    machine=platform.machine().lower()
    arch={'x86_64':'amd64','amd64':'amd64','aarch64':'arm64','arm64':'arm64'}.get(machine)
    return _K6_ASSETS.get((platform.system(),arch))


def _private_k6(root):
    from project_layout import project_state
    from ui_quality import _safe
    root=Path(root).resolve()
    base=project_state(root).relative_to(root).as_posix()+'/local/performance-dependencies/k6-'+K6_VERSION
    return _safe(root,base+('/k6.exe' if os.name=='nt' else '/k6'))


def _file_digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def k6_binary(root):
    from ui_quality import _safe, _read
    native=shutil.which('k6')
    if native:return native
    root=Path(root).resolve()
    try:
        path=_private_k6(root)
        receipt=_read(_safe(root,path.with_name('receipt.json').relative_to(root).as_posix()))
        asset=_asset()
        if (asset and path.is_file() and receipt.get('archive_sha256')==asset[1]
                and receipt.get('version')==K6_VERSION and receipt.get('binary_sha256')==_file_digest(path)):
            return str(path)
    except (OSError,ValueError):
        pass
    return None


def _download(url,path):
    # HTTPS only; reject unexpected redirect hosts. SHA-256 remains authoritative.
    class Redirects(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            parsed=urlsplit(newurl)
            if parsed.scheme!='https' or parsed.hostname not in (
                    'github.com','release-assets.githubusercontent.com','objects.githubusercontent.com'):
                raise ValueError('Unexpected k6 download redirect')
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    opener=urllib.request.build_opener(Redirects())
    deadline=time.monotonic()+180
    with opener.open(urllib.request.Request(url,headers={'User-Agent':'Gaston-performance'}),timeout=20) as stream, path.open('wb') as dest:
        total=0
        while True:
            if time.monotonic()>deadline:raise TimeoutError('k6 download deadline exceeded')
            chunk=stream.read(1024*1024)
            if not chunk:break
            total+=len(chunk)
            if total>64*1024*1024:raise ValueError('Unexpected k6 archive size')
            dest.write(chunk)


def _extract_binary(archive, dest, zip_format):
    # Extract exactly one regular executable; never extract an archive tree.
    name='k6.exe' if os.name=='nt' else 'k6'
    if zip_format:
        with zipfile.ZipFile(archive) as z:
            matches=[x for x in z.infolist() if not x.is_dir() and
                     x.filename.split('/')[-1]==name and (x.external_attr>>16)&0o170000!=0o120000]
            if len(matches)!=1 or not 1<=matches[0].file_size<=200*1024*1024:
                raise ValueError('Unexpected k6 archive contents')
            with z.open(matches[0]) as src,dest.open('wb') as out:shutil.copyfileobj(src,out)
    else:
        with tarfile.open(archive,'r:gz') as t:
            matches=[x for x in t.getmembers() if x.isfile() and x.name.split('/')[-1]==name]
            if len(matches)!=1 or not 1<=matches[0].size<=200*1024*1024:
                raise ValueError('Unexpected k6 archive contents')
            with t.extractfile(matches[0]) as src,dest.open('wb') as out:shutil.copyfileobj(src,out)


def prepare_tools(root, explicit_developer_approval=False, approval_quote=''):
    from ui_quality import _safe, _write
    from session_store import file_lock
    root=Path(root).resolve()
    existing=k6_binary(root)
    if existing:return {'status':'ready','version':'existing executable','source':'native_or_managed'}
    if explicit_developer_approval is not True or not isinstance(approval_quote,str) or not approval_quote.strip():
        return {'status':'needs_approval','question':f'Install pinned k6 {K6_VERSION} from Grafana GitHub releases into this private Gaston project? No global installation or test traffic.'}
    asset=_asset()
    if not asset:return {'status':'blocked','reason':'No pinned k6 asset for this platform'}
    path=_private_k6(root)
    path.parent.mkdir(parents=True,exist_ok=True)
    lock=_safe(root,path.with_name('install.lock').relative_to(root).as_posix())
    receipt=_safe(root,path.with_name('receipt.json').relative_to(root).as_posix())
    with file_lock(lock):
        if k6_binary(root):return {'status':'ready','source':'native_or_managed'}
        if path.exists() or receipt.exists():
            return {'status':'blocked','reason':'Existing unverified private k6 files preserved'}
        name='k6-v'+K6_VERSION+'-'+asset[0]
        with tempfile.TemporaryDirectory(dir=path.parent,prefix='download-') as tmp:
            archive=Path(tmp)/name;binary=Path(tmp)/path.name
            _download('https://github.com/grafana/k6/releases/download/v'+K6_VERSION+'/'+name,archive)
            if _file_digest(archive)!=asset[1]:raise ValueError('k6 release archive SHA-256 mismatch')
            _extract_binary(archive,binary,asset[0].endswith('.zip'))
            if os.name!='nt':binary.chmod(0o700)
            fingerprint=_file_digest(binary)
            os.replace(binary,path)
            _write(receipt,(json.dumps({'version':K6_VERSION,'archive_sha256':asset[1],
                'binary_sha256':fingerprint,'source':'Grafana release asset'},indent=2)+'\n').encode())
    return {'status':'ready','version':K6_VERSION,'source':'verified_private_asset'}


def environment(root):
    from project_layout import project_state
    from ui_quality import _read
    cfg = _read(project_state(Path(root).resolve())/'config.json')
    engine = cfg.get('preferences', {}).get('database_engine', 'not_configured')
    tools = ['k6', 'jmeter', 'gatling', 'locust', 'docker', 'jfr', 'jcmd']
    if engine == 'postgresql':
        tools += ['pgbench', 'psql']
    elif engine == 'mysql':
        tools += ['sysbench', 'mysql']
    return {'status': 'ready', 'configured_database': engine,
            'tools': {name: bool(k6_binary(root) if name=='k6' else shutil.which(name)) for name in tools},
            'logical_cpus_of_generator': os.cpu_count(),
            'note': 'Availability is executable discovery, not proof of runtime or server capacity. Optional tools are not installed automatically.'}


def _number(value, name, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} must be a finite number between {low} and {high}')
    return value


def _integer(value, name, low, high):
    if type(value) is not int:
        raise ValueError(name+' must be an integer')
    return _number(value, name, low, high)


def estimate_workload(peak_active_users, requests_per_user_minute, headroom_percent):
    users = _integer(peak_active_users, 'peak_active_users', 1, 100_000_000)
    rate = _number(requests_per_user_minute, 'requests_per_user_minute', .001, 60000)
    headroom = _number(headroom_percent, 'headroom_percent', 0, 400)
    rps = users * rate / 60
    return {'status': 'ready', 'peak_active_users': users, 'requests_per_user_minute': rate,
            'headroom_percent': headroom, 'estimated_peak_rps': round(rps, 3),
            'target_benchmark_rps': math.ceil(rps*(1+headroom/100)),
            'note': 'Workload model only; active users are not registered users. Not a measured capacity or server specification.'}


def validate_plan(target, routes, stages, max_vus, p95_ms, p99_ms, error_percent,
                  isolated_target_confirmed, request_budget):
    if isolated_target_confirmed is not True:
        raise ValueError('Explicit confirmation of an isolated target and safe downstream integrations is required')
    if not isinstance(target, str) or not re.fullmatch(r'http://(?:127\.0\.0\.1|\[::1\]):[0-9]{1,5}', target):
        raise ValueError('Managed benchmark target must be a literal HTTP loopback origin with explicit port')
    if not 1 <= urlsplit(target).port <= 65535:
        raise ValueError('Invalid loopback port')
    if not isinstance(routes, list) or not 1 <= len(routes) <= 20:
        raise ValueError('Supply 1 to 20 read-only routes')
    clean = []
    for route in routes:
        if not isinstance(route, dict) or set(route) - {'path', 'method', 'weight', 'expected_status'}:
            raise ValueError('Invalid route fields')
        path = route.get('path')
        if (not isinstance(path, str) or not re.fullmatch(r'/[A-Za-z0-9._~/%+@:-]{0,499}', path)
                or path.startswith('//') or '..' in path.split('/') or re.search(r'%2f|%5c|%2e',path,re.I)):
            raise ValueError('Use a local path without query, fragment, credentials or traversal')
        method = route.get('method', 'GET')
        if method not in ('GET', 'HEAD'):
            raise ValueError('Managed benchmarks only support GET and HEAD; use authorized project fixtures for writes')
        clean.append({'path': path, 'method': method,
                      'weight': _integer(route.get('weight', 1), 'weight', 1, 100),
                      'expected_status': _integer(route.get('expected_status', 200), 'expected_status', 200, 299)})
    if not isinstance(stages, list) or not 1 <= len(stages) <= 12:
        raise ValueError('Supply 1 to 12 stages')
    schedule = []
    for stage in stages:
        if not isinstance(stage, dict) or set(stage) != {'rps', 'seconds'}:
            raise ValueError('Stages require rps and seconds')
        schedule.append({'rps': _integer(stage['rps'], 'rps', 1, 2000),
                         'seconds': _integer(stage['seconds'], 'seconds', 1, 1800)})
    duration = sum(s['seconds'] for s in schedule)
    budget = _integer(request_budget, 'request_budget', 1, 1_000_000)
    # Bound each linear ramp by its higher endpoint. One iteration = one request.
    upper = sum(max(schedule[max(0, i-1)]['rps'], s['rps'])*s['seconds'] for i,s in enumerate(schedule))
    if duration > 1800 or upper > budget:
        raise ValueError('Test exceeds the explicit request budget or 30-minute managed duration')
    p95 = _number(p95_ms, 'p95_ms', 1, 60000)
    p99 = _number(p99_ms, 'p99_ms', p95, 60000)
    return {'target': target, 'routes': clean, 'stages': schedule,
            'duration_seconds': duration, 'max_requests_upper_bound': upper,
            'request_budget': budget, 'max_vus': _integer(max_vus, 'max_vus', 1, 2000),
            'p95_ms': p95, 'p99_ms': p99, 'error_percent': _number(error_percent,'error_percent',0,100)}


def script(plan):
    stages = plan['stages']
    common = {'timeUnit': '1s', 'preAllocatedVUs': plan['max_vus'],
              'maxVUs': plan['max_vus'], 'gracefulStop': '5s'}
    scenario = ({**common, 'executor': 'constant-arrival-rate', 'rate': stages[0]['rps'],
                 'duration': str(stages[0]['seconds'])+'s'} if len(stages)==1 else
                {**common, 'executor':'ramping-arrival-rate','startRate':stages[0]['rps'],
                 'stages':[{'target':s['rps'],'duration':str(s['seconds'])+'s'} for s in stages]})
    thresholds = _thresholds(plan)
    options = {'scenarios':{'workload':scenario}, 'thresholds':thresholds,'maxRedirects':0,
               'discardResponseBodies':True,'summaryTrendStats':['min','med','p(95)','p(99)','max'],
               'systemTags':['status','method','name','scenario','expected_response']}
    weighted = [i for i,r in enumerate(plan['routes']) for _ in range(r['weight'])]
    return (
        "import http from 'k6/http';\nimport exec from 'k6/execution';\n"
        + 'export const options = '+json.dumps(options)+';\n'
        + 'const origin = '+json.dumps(plan['target'])+';\n'
        + 'const routes = '+json.dumps(plan['routes'])+';\n'
        + 'const weighted = '+json.dumps(weighted)+';\n'
        + 'const requestBudget = '+str(plan['request_budget'])+';\n'
        + """export default function () {
  if (exec.scenario.iterationInTest >= requestBudget) return;
  const i = weighted[exec.scenario.iterationInTest % weighted.length];
  const r = routes[i];
  http.request(r.method, origin + r.path, null, {
    redirects: 0, timeout: '10s', tags: {route: 'r'+i, name: 'route-'+i},
    responseCallback: http.expectedStatuses(r.expected_status)
  });
}
export function handleSummary(data) {
  return {'summary.json': JSON.stringify(data)};
}
""")


def summarize(plan, raw, exit_code):
    metrics = raw.get('metrics', {}) if isinstance(raw, dict) else {}
    def value(name, key):
        v = metrics.get(name, {}).get('values', {}).get(key)
        return v if type(v) in (int,float) and math.isfinite(v) and v >= 0 else None
    total = value('http_reqs','count')
    dropped = value('dropped_iterations','count')
    if dropped is None and 'dropped_iterations' not in metrics:
        # k6 omits unused counters; the threshold receipt below must still exist.
        dropped = 0
    stages=plan['stages']
    offered=sum((stages[max(0,i-1)]['rps']+stage['rps'])*stage['seconds']/2 for i,stage in enumerate(stages))
    result = {'expected_iterations':offered,'requests':total,'achieved_rps':value('http_reqs','rate'),
              'p50_ms':value('http_req_duration','med'),'p95_ms':value('http_req_duration','p(95)'),
              'p99_ms':value('http_req_duration','p(99)'),'error_rate':value('http_req_failed','rate'),
              'dropped_iterations':dropped, 'observed_max_vus':value('vus_max','max')}
    route_results=[]
    for i,r in enumerate(plan['routes']):
        tag='{route:r'+str(i)+'}'
        route_results.append({'path':r['path'],'method':r['method'],
                              'requests':value('http_reqs'+tag,'count'),
                              'p95_ms':value('http_req_duration'+tag,'p(95)'),
                              'p99_ms':value('http_req_duration'+tag,'p(99)'),
                              'error_rate':value('http_req_failed'+tag,'rate')})
    result['routes']=route_results
    thresholds_ok=True
    for name, expected in _thresholds(plan).items():
        actual=metrics.get(name,{}).get('thresholds',{})
        if not all(isinstance(actual.get(t),dict) and actual[t].get('ok') is True for t in expected):
            thresholds_ok=False
    complete = (total is not None and total>0 and all(result[k] is not None for k in
                ('achieved_rps','p50_ms','p95_ms','p99_ms','error_rate','dropped_iterations'))
                and all(all(r[k] is not None for k in ('requests','p95_ms','p99_ms','error_rate')) and r['requests']>0 for r in route_results))
    if not complete or exit_code not in (0,99):
        status='blocked'
    elif (exit_code!=0 or not thresholds_ok or dropped or total>plan['request_budget']
          or total<max(1,math.floor(offered)-len(stages))
          or result['p95_ms']>plan['p95_ms'] or result['p99_ms']>plan['p99_ms']
          or result['error_rate']>plan['error_percent']/100
          or any(r['p95_ms']>plan['p95_ms'] or r['p99_ms']>plan['p99_ms']
                 or r['error_rate']>plan['error_percent']/100 for r in route_results)):
        status='fail'
    else:
        status='pass'
    return {'status':status,'metrics':result,'thresholds_verified':thresholds_ok,'exit_code':exit_code,
            'note':'Local HTTP benchmark only. Aggregate stage metrics do not establish sustainable peak or deployment sizing.'}


def _thresholds(plan):
    thresholds={'http_req_duration':[f"p(95)<={plan['p95_ms']}",f"p(99)<={plan['p99_ms']}"],
                'http_req_failed':[f"rate<={plan['error_percent']/100}"],
                'dropped_iterations':['count==0']}
    for i in range(len(plan['routes'])):
        suffix='{route:r'+str(i)+'}'
        thresholds['http_reqs'+suffix]=['count>0']
        thresholds['http_req_duration'+suffix]=thresholds['http_req_duration']
        thresholds['http_req_failed'+suffix]=thresholds['http_req_failed']
    return thresholds


def _sample(pid):
    """Explicitly selected process only; no argv, credentials or unknown ownership."""
    try:
        if os.name != 'nt' and Path('/proc').is_dir():
            base=Path('/proc')/str(pid)
            if base.stat().st_uid!=os.getuid():
                return None
            fields=(base/'stat').read_text().rsplit(')',1)[1].split()
            if fields[0] in ('Z','X'):return None
            return (fields[19],(int(fields[11])+int(fields[12]))/os.sysconf('SC_CLK_TCK'),
                    int(fields[21])*os.sysconf('SC_PAGE_SIZE'))
        import psutil
        p=psutil.Process(pid)
        if p.username()!=psutil.Process().username():return None
        cpu=p.cpu_times()
        return (p.create_time(),cpu.user+cpu.system,p.memory_info().rss)
    except (OSError,ValueError,IndexError,ImportError):
        return None
    except Exception:
        return None  # Inaccessible or vanished samples remain unknown.


def _generator():
    try:
        memory=os.sysconf('SC_PHYS_PAGES')*os.sysconf('SC_PAGE_SIZE')
    except (AttributeError,ValueError,OSError):
        try:
            import psutil
            memory=psutil.virtual_memory().total
        except (ImportError,OSError):
            memory=None
    return {'os':platform.system(),'architecture':platform.machine(),
            'logical_cpus':os.cpu_count(),'physical_memory_bytes':memory}


def _context(context):
    if context is None:
        return {}
    required={'build','target_environment','dataset','workload'}
    if (not isinstance(context,dict) or set(context)!=required or any(
            not isinstance(v,str) or not v.strip() or len(v)>500 for v in context.values())):
        raise ValueError('Context must specify build, target_environment, dataset and workload (no secrets)')
    return dict(context)


def compare(root, baseline_id, candidate_id):
    from project_layout import project_state
    from ui_quality import _safe
    root=Path(root).resolve()
    def read(identifier):
        if not isinstance(identifier,str) or not re.fullmatch(r'[0-9a-f]{32}',identifier):
            raise ValueError('Use exact private benchmark IDs')
        path=_safe(root,project_state(root).relative_to(root).as_posix()+'/local/performance-runs/'+identifier+'/report.json')
        return json.loads(path.read_text(encoding='utf-8'))
    before,after=read(baseline_id),read(candidate_id)
    keys=('target_environment','dataset','workload')
    contexts=[x.get('context',{}) for x in (before,after)]
    if (baseline_id==candidate_id or any(x.get('status') not in ('pass','fail') for x in (before,after))
            or before.get('plan')!=after.get('plan') or before.get('project')!=after.get('project')
            or before.get('generator')!=after.get('generator')
            or not before.get('k6_version') or before.get('k6_version')!=after.get('k6_version')
            or not all(c.get('build') and all(c.get(k) for k in keys) for c in contexts)
            or any(contexts[0][k]!=contexts[1][k] for k in keys)):
        raise ValueError('Benchmarks are incomplete or not comparable: require identical scenario, declared environment, dataset, workload and generator; recorded build labels')
    changes={}
    for key in ('achieved_rps','p50_ms','p95_ms','p99_ms','error_rate','dropped_iterations'):
        a,b=before['metrics'].get(key),after['metrics'].get(key)
        if type(a) not in (int,float) or type(b) not in (int,float) or not math.isfinite(a) or not math.isfinite(b):
            raise ValueError('Missing comparable metric: '+key)
        changes[key]={'baseline':a,'candidate':b,'delta':round(b-a,6),
                      'relative_percent':round((b-a)*100/a,3) if a else None}
    return {'status':'ready','baseline':baseline_id,'candidate':candidate_id,
            'builds':[c['build'] for c in contexts],'changes':changes,
            'note':'Comparison of matching recorded local scenarios, not automatic regression or production capacity. Confirm actual runtime build and repeat trials.'}


def run(root, project, plan, *, resource_pids=None, context=None, cancel_event=None):
    from ui_quality import _safe
    from project_layout import project_state
    from platform_compat import popen_kwargs
    from task_runtime import stop_owned_process
    root=Path(root).resolve()
    if not isinstance(project,str) or Path(project).is_absolute() or '..' in Path(project).parts or not (root/project).is_dir() or not (root/project).resolve().is_relative_to(root):
        raise ValueError('Project must be an existing workspace-relative directory')
    context=_context(context)
    pids=[] if resource_pids is None else resource_pids
    if not isinstance(pids,list) or len(pids)>12 or any(type(p) is not int or p<1 for p in pids):
        raise ValueError('Provide up to twelve explicit target process IDs')
    binary=k6_binary(root)
    if not binary:
        return {'status':'blocked','reason':'Optional k6 executable not installed; no load test ran'}
    folder=_safe(root, project_state(root).relative_to(root).as_posix()+'/local/performance-runs/'+uuid.uuid4().hex)
    folder.mkdir(parents=True,mode=0o700)
    (folder/'scenario.js').write_text(script(plan),encoding='utf-8')
    (folder/'plan.json').write_text(json.dumps({'project':project,**plan,'resource_pids':pids,'context':context,'generator':_generator()},indent=2),encoding='utf-8')
    # No inherited k6 outputs, proxy routing, or telemetry. Generated script only.
    env={k:v for k,v in os.environ.items() if not k.upper().startswith('K6_') and not k.lower().endswith('_proxy')}
    env.update({'K6_NO_USAGE_REPORT':'true','NO_PROXY':'127.0.0.1,::1','K6_CONFIG':str(folder/'empty-config.json')})
    (folder/'empty-config.json').write_text('{}',encoding='utf-8')
    try:
        version=subprocess.run([binary,'version'],cwd=folder,env=env,stdin=subprocess.DEVNULL,
                               capture_output=True,text=True,timeout=10,check=True).stdout.strip()[:200]
    except (OSError,subprocess.SubprocessError):
        return {'status':'blocked','reason':'Could not verify k6 runtime version'}
    start=time.monotonic(); observed={p:[] for p in set(pids)}
    code=None; reason=None
    with (folder/'run.log').open('wb') as log:
        proc=subprocess.Popen([binary,'run','--no-usage-report','--no-color','--quiet',
                               '--config',str(folder/'empty-config.json'),str(folder/'scenario.js')],
                              cwd=folder,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=log,**popen_kwargs())
        try:
            deadline=start+plan['duration_seconds']+45
            while True:
                now=time.monotonic()
                for pid,samples in observed.items():
                    samples.append((now,_sample(pid)))
                if proc.poll() is not None:
                    code=proc.returncode;break
                if cancel_event is not None and cancel_event.is_set():
                    reason='cancelled';break
                if now>=deadline:
                    reason='timed out';break
                time.sleep(.5)
        finally:
            if proc.poll() is None:
                stop_owned_process(proc,isolated_group=True)
    try:
        raw=json.loads((folder/'summary.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):
        raw={}
    result=summarize(plan,raw,code)
    if reason:
        result.update(status='cancelled' if reason=='cancelled' else 'blocked',reason=reason)
    resources=[]
    for pid,samples in observed.items():
        actual=[(t,x) for t,x in samples if x is not None]
        if len(actual)<2 or len(actual)!=len(samples) or len({x[0] for _,x in actual})!=1:
            resources.append({'pid':pid,'status':'unavailable_or_incomplete'})
            continue
        elapsed=actual[-1][0]-actual[0][0]
        cpu=actual[-1][1][1]-actual[0][1][1]
        resources.append({'pid':pid,'status':'sampled','mean_cpu_cores':round(cpu/elapsed,3) if elapsed>0 and cpu>=0 else None,
                          'peak_sampled_rss_bytes':max(x[2] for _,x in actual),'sample_count':len(actual)})
    result.update(project=project,benchmark_id=folder.name,evidence=str(folder.relative_to(root)),
                  resource_samples=resources,resource_note='Selected processes only; excludes unselected children, database, container and host limits. Samples are not server sizing.',
                  duration_seconds=round(time.monotonic()-start,3),k6_version=version,plan=plan,context=context,generator=_generator())
    (folder/'report.json').write_text(json.dumps(result,indent=2),encoding='utf-8')
    return result
