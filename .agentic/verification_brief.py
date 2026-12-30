"""Risk-based post-edit plan with enforceable, project-specific acceptance gates."""
from __future__ import annotations
from project_layout import project_state, project_state_name, project_root
from pathlib import Path
import verification_planner
import workspace_checks
from documentation_review import required_paths


def valid_focused_checks(value):
    """Exact gate/project and one or more real runner selections; no waiver."""
    if not isinstance(value,dict) or len(value)>32:return False
    for name,scope in value.items():
        if not isinstance(name,str) or name.split('__',1)[0] not in ('backend_verify','web_e2e','web_verify'):return False
        if not isinstance(scope,dict) or set(scope)!={'project','reason','selections'}:return False
        if not isinstance(scope['project'],str) or not scope['project']:return False
        if not isinstance(scope['reason'],str) or not scope['reason'].strip() or len(scope['reason'])>4000:return False
        selections=scope['selections']
        if not isinstance(selections,list) or not 1<=len(selections)<=16:return False
        seen=set()
        for item in selections:
            if not isinstance(item,dict) or set(item)-{'test_filter','browser_project','local_check'}:return False
            selector=item.get('test_filter');browser=item.get('browser_project');local=item.get('local_check')
            if name.split('__',1)[0]=='web_verify':
                if not isinstance(local,str) or selector is not None or browser is not None:return False
            elif local is not None or (selector is None and browser is None):return False
            for part in (selector,browser,local):
                if part is not None and (not isinstance(part,str) or not part.strip() or len(part)>1000
                        or part.startswith('-') or any(ord(c)<32 for c in part)):return False
            if name.split('__',1)[0]=='backend_verify':
                from backend_runner import SAFE_TEST
                if browser is not None or selector is None or not SAFE_TEST.fullmatch(selector):return False
            key=(selector,browser,local)
            if key in seen:return False
            seen.add(key)
    return True


def produce(root: Path, task: dict, build: dict, cfg: dict, *, review_only_documents=(), unaffected_clients=None, focused_checks=None, local_checks=False) -> dict:
    root=Path(root).resolve()
    refreshed,_=workspace_checks.refresh(root,cfg)
    changes=build.get('changed_files',[])
    if not isinstance(changes,list):changes=[]
    paths=list(dict.fromkeys(value.replace('\\','/') for value in changes
              if isinstance(value,str) and not Path(value).is_absolute() and '..' not in Path(value.replace('\\','/')).parts))
    projects=refreshed.get('project',{}).get('discovered_roots',{})
    explicit=set(task.get('scope',[]))|set(task.get('verification_areas',[]))
    explicit_checks=set(task.get('required_checks',[]))
    # Only explicitly attested ordinary prose can remove runtime obligations.
    # Never infer that a file is harmless just because it is under docs/.
    from acceptance_audit import review_only_document
    declared={x for x in review_only_documents if review_only_document(x)
              and (root/x).is_file() and not (root/x).is_symlink()
              and (root/x).resolve().is_relative_to(root)}
    runtime_paths=[x for x in paths if x not in declared]
    if (paths and not runtime_paths and not explicit and not explicit_checks
            and not any(c.get('always') for c in refreshed.get('checks',[]))):
        return {'status':'ready','policy_version':35,'document_review_only':True,
                'changed_paths':paths,'required_documentation_review':required_paths(paths),
                'areas':[],'selected_checks':[],'missing_gates':[],'managed_api_gates':[],
                'full_backend_gates':[],'advisory_gaps':[],'cross_component_checks':[],
                'notes':['Attested editorial prose only. Independent current document and integration review required; no application test is claimed.'],
                'project_roots':projects,'task_goal':str(task.get('goal',''))[:280]}
    # With explicit obligations and no material paths, keep the original path
    # context so an explicit test request cannot silently disappear.
    material_paths=runtime_paths or paths
    # Every affected project owns its own evidence, so ownership needs all stacks.
    import native_stack
    native_rows=native_stack.tested_components(root)
    owners={**projects,'native_backend':[r['path'] for r in native_rows if set(r['technologies']) & native_stack.BACKENDS],
            'native_mobile':[r['path'] for r in native_rows if set(r['technologies']) & native_stack.DEVICE],
            'native_other':[r['path'] for r in native_rows if not set(r['technologies']) & (native_stack.BACKENDS|native_stack.DEVICE)]}
    selected=verification_planner.select_checks(task,refreshed.get('checks',[]),material_paths,owners)
    checks=[];missing=set();advisory=set();managed=[];full_backend=[];areas=set(selected['areas'])
    excluded=[]
    unaffected_clients=unaffected_clients or {}
    focused_checks=focused_checks if valid_focused_checks(focused_checks) else {}
    narrowable_backend=set()
    def add(name,cwd,command=None):
        if not any(c['name']==name for c in checks):checks.append({'name':name,'cwd':cwd,'command':command or []})
    def in_project(path,rel):return rel=='.' or path==rel or path.startswith(rel.rstrip('/')+'/')
    def local_path(path,rel):return path if rel=='.' else path[len(rel.rstrip('/'))+1:]
    # Every affected Java project has its own backend gate. Changes to main
    # application behavior, migrations, build/runtime config and auth require
    # application HTTP checks, not a MockMvc or a generic smoke fixture.
    # A small package inside a web or server project does not take its files away
    # from that project: both kinds of evidence can matter.
    native_roots={r['path'] for r in native_rows if native_stack.managed(r['technologies']) or 'Android' in r['technologies']}
    language_roots={r['path'] for r in native_rows}
    all_component_roots=native_roots | {rel for group in projects.values() for rel in group}
    def owns_native(path, rel):
        return in_project(path,rel) and not any(other!=rel and in_project(other,rel) and in_project(path,other) for other in all_component_roots)
    def nearest_language(path):return max((r for r in language_roots if in_project(path,r)),key=lambda r:0 if r=='.' else len(r),default=None)
    def affects(row,path):
        if verification_planner._documentation_only(path):return False
        if native_stack.managed(row['technologies']):return owns_native(path,row['path'])
        return nearest_language(path)==row['path'] and (native_stack.relevant(row['technologies'],path) or row['path'] in declared_commands)
    declared_commands={r['path'] for r in native_rows if (root/r['path']/native_stack.DESCRIPTOR).is_file()}
    native_affected=[r for r in native_rows if any(affects(r,p) for p in material_paths)]
    if not paths:
        native_affected=[r for r in native_rows if (explicit & {'backend','api','database','security'} and set(r['technologies']) & native_stack.BACKENDS)
                         or ('mobile' in explicit and set(r['technologies']) & native_stack.DEVICE)]
    native_backend=any(set(r['technologies']) & native_stack.BACKENDS for r in native_affected)
    native_mobile=any(set(r['technologies']) & native_stack.DEVICE for r in native_affected)
    native_api=False
    for idx,row in enumerate(native_affected):
        rel=row['path']; labels=set(row['technologies']); contracts=native_stack.contracts(root,rel,labels)
        suffix='' if idx==0 else '__'+str(idx)
        if labels & native_stack.BACKENDS:areas.add('backend')
        if labels & native_stack.DEVICE:areas.add('mobile')
        # Unit and integration are independent: never let a unit pass prove API behavior.
        wanted=['native_unit']
        local_areas,_=verification_planner.infer_path_areas([local_path(p,rel) for p in material_paths if owns_native(p,rel)])
        if labels & native_stack.BACKENDS and ('native_integration' in contracts or (local_areas|explicit)&{'api','database','security'} or (labels & (native_stack.BACKENDS-{'Python'}) and task.get('checkpoint_acceptance'))):
            wanted.append('native_integration');native_api=True;areas.add('api')
        for kind in wanted:
            name=kind+suffix
            if kind not in contracts:
                gap=name+':'+rel+' (gaston-native-tests.json)'
                # Where another project's checks already cover this file, a
                # package that never had tests is reported, not demanded.
                covered=not native_stack.managed(labels) and 'Android' not in labels and any(
                    in_project(p,other) for p in material_paths if affects(row,p) for other in all_component_roots)
                (advisory if covered else missing).add(gap)
                continue
            contract=contracts[kind]
            checks.append({'name':name,'cwd':rel,'command':contract['argv'],'native_contract':contract})
        if labels & (native_stack.MOBILE|{'Android'}) and (task.get('require_device_e2e') or 'mobile_e2e' in explicit_checks):
            # Separate actual device acceptance, not the JS unit suite.
            device_name='mobile_e2e'+('__native'+str(idx))
            try:
                from mobile_acceptance import android_contract
                android_contract(root/rel)
            except (OSError,ValueError,TypeError):
                missing.add(device_name+':'+rel)
            else:
                add(device_name,rel,['managed_android','maestro'])
    java=projects.get('java',[])
    for i,rel in enumerate(java):
        local=[local_path(p,rel) for p in material_paths if in_project(p,rel)]
        relevant=bool(local) or (len(java)==1 and not native_backend and bool(explicit&{'backend','api','database','security'}))
        if not relevant:continue
        suffix='' if i==0 else f'__{i}'
        name='backend_verify'+suffix
        add(name,rel,next((s['command'] for s in refreshed.get('checks',[]) if s.get('name')==name),[]))
        main=[p.lower() for p in local if p.lower().startswith('src/main/')]
        pure=bool(main) and all(p.endswith( ('util.java','utils.java','helper.java')) or '/util/' in p or '/utils/' in p for p in main)
        inferred,_=verification_planner.infer_path_areas([p for p in local if not p.startswith('src/test/')])
        api=bool(explicit&{'api','database','security'} or inferred&{'api','database','security'} or
                 ('api_integration'+suffix) in explicit_checks or
                 (main and not pure) or any(p in ('pom.xml','build.gradle','build.gradle.kts','gaston-e2e.json') for p in local))
        broad=bool(inferred&{'database','security'} or areas&{'database','security'}
                   or task.get('risk','normal')!='normal' or len(main)>10
                   or any(p in ('pom.xml','build.gradle','build.gradle.kts','gaston-e2e.json') for p in local))
        if broad or 'checkpoint' in str(task.get('goal','')).lower():
            full_backend.append(name)
        if not broad:narrowable_backend.add(name)
        if api:
            areas.add('api');gate='api_integration'+suffix;managed.append(gate)
            add(gate,rel,['managed_backend','curl'])
            try:
                import managed_backend
                managed_backend.descriptor(root/rel)
            except (OSError,ValueError,AttributeError,TypeError):missing.add(gate)
    from web_acceptance import local_scripts
    slice_only=bool(task.get('work_plan_id') and not task.get('checkpoint_acceptance'))
    web_roots=projects.get('web',[])
    all_roots=all_component_roots
    def owns(path,rel):
        return in_project(path,rel) and not any(other!=rel and in_project(other,rel) and in_project(path,other) for other in all_roots)
    # Tests kept in their own folder belong to the application around them. They
    # are its browser evidence when it has none of its own, or when they changed.
    suites=workspace_checks.web_layout(root)[1] if web_roots else {}
    own_browser_tests={c['cwd'] for c in refreshed.get('checks',[]) if c.get('name','').startswith('web_e2e') and isinstance(c.get('cwd'),str)}
    def browser_evidence(cwd):
        owner=suites.get(cwd)
        if owner is None:return cwd in direct_web
        return owner in direct_web and (owner not in own_browser_tests or any(in_project(p,cwd) for p in material_paths))
    affected_web={rel for rel in web_roots if any(owns(p,rel) for p in material_paths)}
    affected_java=any(any(owns(p,rel) for p in material_paths) for rel in java)
    direct_web=affected_web or (set(web_roots) if 'web' in explicit and not paths else set())
    if native_mobile and not direct_web and 'web' not in explicit:areas.discard('web')
    browser_required=set(explicit_checks)
    # Real client changes demand actual client checks. Backend changes alone
    # do not demand nonexistent mobile/web projects. Existing connected tests
    # are included when they are selected by the risk planner.
    for step in selected['checks']:
        name=step['name'];cwd=step.get('cwd','.')
        if name.startswith('backend_verify'):continue
        if name.startswith('api_integration') and managed:continue
        # Only inferred ripple checks for a specific untouched client may be
        # excluded by current, independently inspected Lead impact evidence.
        # Never suppress direct, explicit, custom or always-run obligations.
        base=name.split('__',1)[0]
        client_area={'flutter_tests':'mobile','web_e2e':'web'}.get(base)
        client_kind={'mobile':'flutter','web':'web'}.get(client_area)
        reason=unaffected_clients.get(cwd)
        if (reason and isinstance(reason,str) and reason.strip() and client_kind
                and name in selected['cross_component_checks'] and client_area not in areas
                and cwd in projects.get(client_kind,[]) and name not in explicit_checks
                and step.get('managed_by')==workspace_checks.MANAGED and not step.get('always')
                and paths and not any(in_project(path,cwd) or in_project(cwd,path) for path in paths)):
            excluded.append({'name':name,'project':cwd,'reason':reason})
            continue
        if name.startswith('web_e2e') and name not in browser_required:
            if (slice_only and name not in focused_checks) or (direct_web and not browser_evidence(cwd) and not affected_java):continue
        if name.startswith(('web_e2e','mobile_e2e','flutter_tests','flutter_analyze')):
            if (cwd.startswith('.agentic/') or cwd.startswith('.gaston/')):continue # a harness smoke is not an app
            add(name,cwd,step.get('command'))
        elif name in explicit_checks:
            add(name,cwd,step.get('command'))
    # Slice verification uses actual project-local scripts; integration still
    # requires browser coverage for affected web apps (not unrelated suites).
    for i,rel in enumerate(web_roots):
        if rel not in direct_web:continue
        if slice_only:
            add('web_verify'+('' if i==0 else f'__{i}'),rel,['npm','run','project-local-checks'])
            continue
        if local_checks and local_scripts(root/rel):add('web_verify'+('' if i==0 else f'__{i}'),rel,local_scripts(root/rel))
        if not any(c['name'].startswith('web_e2e') and (c['cwd']==rel or suites.get(c['cwd'])==rel) for c in checks):
            missing.add('web_e2e:'+rel)
    if local_checks and not slice_only:
        # Linting and types see every occurrence of a mistake. Other stacks run
        # their tests on their own; these checks have no gate anywhere else.
        import project_checks
        others=[r['path'] for r in native_affected]+[r for r in java if any(owns(p,r) for p in material_paths)]
        for i,rel in enumerate(dict.fromkeys(others)):
            if rel not in web_roots and project_checks.applies(root,rel):add(f'web_verify__own{i}',rel,list(project_checks.commands(root,rel)))
    # Require real client gates even if the project has not authored tests yet.
    for kind,gate in (('flutter','flutter_tests'),):
        for i,rel in enumerate(projects.get(kind,[])):
            if not any(in_project(p,rel) for p in material_paths) and not (len(projects[kind])==1 and (kind=='web' and 'web' in explicit or kind=='flutter' and 'mobile' in explicit)):continue
            name=gate+('' if i==0 else f'__{i}')
            if not any(c['name']==name for c in checks):missing.add(name)
    names={c['name'] for c in checks}
    for gate in explicit_checks:
        if gate not in names and not (gate=='mobile_e2e' and any(n.startswith('mobile_e2e__native') for n in names)):missing.add(gate)
    # Path words alone cannot demand a Maven or native backend run in a workspace
    # that has neither. Report the untested area instead of an impossible gate.
    no_backend_runner=(not java and not owners['native_backend'] and not explicit&{'backend','api','database','security'}
                       and not any(p.lower().endswith(('.java','.kt','.groovy')) for p in material_paths))
    # Separate unconfigured specialist coverage from the enforceable gates.
    # DB/security requirements are exercised by actual task-specific JUnit and
    # live HTTP scenarios; do not claim a separate audit/benchmark ran.
    for gate in selected['missing']:
        if gate in ('postgres_integration','security_checks','performance_benchmark') and gate not in explicit_checks:
            advisory.add(gate)
        elif gate in ('api_integration','backend_verify') and no_backend_runner and gate not in explicit_checks:
            advisory.add(gate)
        elif gate=='api_integration' and (managed or native_api):continue
        elif gate=='backend_verify' and native_backend and not affected_java:continue
        elif gate=='flutter_tests' and native_mobile and not any(any(owns(p,r) for p in material_paths) for r in projects.get('flutter',[])):continue
        elif gate=='mobile_e2e' and any(n.startswith('mobile_e2e__native') for n in names):continue
        elif gate=='web_e2e' and native_mobile and not direct_web and 'web' not in explicit:continue
        elif gate=='web_e2e' and direct_web and slice_only and gate not in explicit_checks:continue
        elif gate=='web_e2e' and direct_web and gate not in explicit_checks:continue # exact project coverage checked above
        elif gate in ('backend_verify','web_e2e','flutter_tests') and any(c['name'].startswith(gate) for c in checks):continue
        else:missing.add(gate)
    # Every change needs one way to be accepted. Where nothing above applies, a
    # command declared for the workspace is it, or the developer's decision.
    if not checks and not missing and any(not verification_planner._documentation_only(p) for p in material_paths):
        missing.add('native_unit:. (gaston-native-tests.json)')
    applied={}
    for check in checks:
        name=check['name'];scope=focused_checks.get(name)
        if not scope or scope['project']!=check['cwd'] or name in explicit_checks:continue
        gate=next((s for s in refreshed.get('checks',[]) if s.get('name')==name and s.get('cwd','.')==check['cwd']),{})
        if name.split('__',1)[0]=='web_verify':
            # Final acceptance runs all of them: a selection could leave out linting or types.
            if not slice_only or check['cwd'] not in direct_web:continue
            if gate and (gate.get('managed_by')!=workspace_checks.MANAGED or gate.get('always')):continue
            try:
                available=local_scripts(root/check['cwd'])
            except (OSError,ValueError,TypeError,AttributeError):continue
            if any(item.get('local_check') not in available for item in scope['selections']):continue
        elif gate.get('managed_by')!=workspace_checks.MANAGED or gate.get('always'):continue
        if name.split('__',1)[0]=='backend_verify' and name not in narrowable_backend:continue
        check['test_selections']=scope['selections']
        check['selection_reason']=scope['reason']
        if name in full_backend:full_backend.remove(name)
        applied[name]=scope
    return {'status':'coverage_gap' if missing else 'ready','policy_version':35,
            'changed_paths':paths,'required_documentation_review':required_paths(paths),'areas':sorted(areas),'selected_checks':checks,
            'missing_gates':sorted(missing),'managed_api_gates':managed,'full_backend_gates':full_backend,'advisory_gaps':sorted(advisory),
            'cross_component_checks':[name for name in selected['cross_component_checks']
                                      if name not in {entry['name'] for entry in excluded}],
            'excluded_client_checks':excluded,'focused_checks':applied,
            'notes':['Proposed verification only. No check executed or passed.',
                     'Every selected gate must pass on this Builder revision. Lead writes and reviews isolated test launcher and HTTP scenarios; delegate only complex implementation-dependent fixtures.',
                     'Review scenario adequacy, including negative paths. Specialist audits/performance checks are separate, never implicitly passed.',
                     'When mobile_e2e is selected, run the APK build/device check before Flutter analyze and tests for that project. Build-generated input changes can expire earlier evidence; inspect expired_checks and rerun only missing or expired gates. Never reuse a pass after material input changes.'],
            'project_roots':projects,'task_goal':str(task.get('goal',''))[:280]}
