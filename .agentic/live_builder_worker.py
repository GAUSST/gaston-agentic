#!/usr/bin/env python3
"""Private, on-demand implementation worker invoked ONLY by the Lead MCP.

The Lead stays interactive; this process uses a task-scoped Builder session,
records implementation evidence and returns control to the SAME Lead for review.
No second reviewer model request and no reliance on session-close hooks.
"""
from __future__ import annotations
import sys
import os
import json
import time
import re
from pathlib import Path
import eng
import context_brief
import parallel_builders
import orchestration as orch
import task_runtime


# More paths than this no longer help the Builder and only fill its context.
PROMPT_PATHS=200
# A shell started with an empty command string, as Codex and PowerShell log it.
EMPTY_COMMAND=re.compile(r"""(?:-l?c|-command)\s+(?:''|"")\s*$""",re.I)


def workspace_facts(root, project, folder=None):
    """Tell the Builder what it would otherwise mistake for a blocker."""
    facts=['Serena is optional. If its tools are missing or fail, search and read files with your other tools and go on.',
           'Before you report, stop every server and other background process that you started.']
    if folder is not None:facts.append(parallel_builders.prompt_facts(root,folder))
    repos=eng.workspace_git.repositories(root,project if isinstance(project,dict) else {})
    root=Path(root).resolve()
    if root not in repos and not (root/'.git').exists():
        nested=[p.relative_to(root).as_posix() for p in repos]
        facts.append('The workspace root is not a Git repository, and that is expected. '
                     +('Run Git only inside: '+', '.join(nested[:20])+(' and others' if len(nested)>20 else '')+'.' if nested
                       else 'Work without Git; Gaston tracks your file changes itself.'))
    return '\nWORKSPACE FACTS (none of these is a reason to stop): '+' '.join(facts)+'\n'


def no_work_message(outcome):
    """Explain in plain words that the Builder quit, for the Lead to pass on.

    Advice only: the developer chooses the model, Gaston never switches it.
    """
    options=outcome.get('requested_options') or {}
    model=options.get('model') or 'its current model'
    empty=((outcome.get('native_log_observations') or {}).get('events') or {}).get('command_execution_empty',0)
    text=f'The Builder ({model}) stopped without reporting any change'
    if empty:text+=f', after running {empty} empty command'+('s' if empty>1 else '')
    text+='.'
    if outcome.get('provider')=='codex' and re.search(r'(?<![a-z])luna(?![a-z])',model):
        text+=(' Codex users report the same with Luna models on long instructions. '
               'Choosing a Sol model for the Builder in `dev models` may help.')
    elif empty:text+=' Choosing another Builder model in `dev models` may help.'
    return text


def changed_paths(root, rd, previous, reported=(), *, after=None):
    """Keep whole task scope across revisions; include application Git edits only."""
    # What the Builder or Lead says it wrote in build/ is source, not output.
    written=written_sources(root,rd,previous,reported)
    is_private=lambda p:p not in written and eng.workspace_git.is_excluded_path(p)
    paths={p for p in (previous.get('changed_files',[]) or [])
           if isinstance(p,str) and not is_private(p)}
    for value in (reported or []):
        if not isinstance(value,str) or is_private(value):
            continue
        try:paths.add(orch.relative_path(root,value))
        except (ValueError,TypeError):continue
    try:
        before=eng.load_json(rd/'preexisting-changes.json').get('files',{})
        if after is None:after=eng.workspace_git.existing_changes(root,eng.load_config().get('project'))
        before=eng.workspace_git.same_content_as_before(root,before,after)
        observed={p for p in set(before)|set(after)
                  if not is_private(p) and before.get(p)!=after.get(p)}
        task=orch.read_record(rd/'task.json');scope=task.get('write_scope') or []
        # Other Lead work may proceed in parallel. Do not attribute disjoint
        # observed Git changes to this Builder; preserve scope diagnostics.
        if scope:
            orch.put(rd/'concurrent-observed-paths.json',{'outside_builder_scope':sorted(p for p in observed if not orch.within(p,scope)), 'note':'Concurrent application edits are not automatically attributable to Builder'})
            observed={p for p in observed if orch.within(p,scope)}
        paths.update(observed-set(orch.read_record(rd/'unattributed-scope-paths.json').get('paths',[])))
    except (Exception,SystemExit):pass
    paths.update(p for p in orch.lead_paths(rd) if not is_private(p))
    normalized=set()
    for value in paths:
        try:
            name=orch.relative_path(root,value)
            if not is_private(name):normalized.add(name)
        except (ValueError,TypeError):continue
    # Test reports and installed packages change with every run. Listing them
    # would ask for their review and expire the evidence of the run itself.
    return sorted(normalized-eng.workspace_git.not_project_work(root,normalized))


CORRECTION_GUIDANCE=('For each defect in this correction, make the same mistake impossible or make it fail a check: first choose a design or type '
    'that rules it out, otherwise a lint rule whose message names the cause and the right way, otherwise a test. Forbid only what is always wrong. See a new test fail on the defect before you fix it. Look for the same mistake '
    'elsewhere in the project and correct it too. Name each check in your summary as path::test name. ')


def written_sources(root, rd, previous, reported=()):
    """Source in a folder named build, dist or target, known from who wrote it."""
    stated=set(previous.get('output_folder_sources') or [])|orch.lead_paths(rd)
    stated.update(p for p in reported or [] if isinstance(p,str))
    # Remembered for the project, so that every later change of the file is seen.
    return eng.workspace_git.remember_stated_sources(root,stated)|eng.workspace_git.stated_sources(root)


def codex_log_observations(path):
    """Summarize structured native events without copying prompts or tool output."""
    import hashlib
    from collections import Counter
    counts=Counter()
    digest=hashlib.sha256()
    try:
        with path.open('rb') as f:
            for raw in f:
                digest.update(raw)
                try:event=json.loads(raw)
                except (ValueError,UnicodeError):continue
                if not isinstance(event,dict):continue
                kind=event.get('type')
                if kind in ('thread.started','thread.resumed','turn.completed','turn.failed','error'):
                    counts[kind]+=1
                if kind=='item.completed':
                    item=event.get('item')
                    if not isinstance(item,dict):continue
                    item_kind=item.get('type')
                    if item_kind in ('command_execution','file_change','mcp_tool_call'):
                        counts[item_kind]+=1
                        command=item.get('command')
                        if item_kind=='command_execution' and isinstance(command,str) and (not command.strip() or EMPTY_COMMAND.search(command)):
                            counts['command_execution_empty']+=1
                        code=item.get('exit_code')
                        if item.get('status') in ('failed','declined') or (type(code) is int and code!=0):
                            counts[item_kind+'_failed']+=1
    except OSError:return {'available':False}
    return {'available':True,'sha256':digest.hexdigest(),'events':dict(counts),
            'note':'Recognized JSON event counts only. Zero observed events do not establish permissions or the absence of native activity.'}


def implementation_outcome(rd, built, before, after, scope, *, provider, revision, attempt, elapsed,
                           observation_error=None, written=()):
    """Record this attempt's observed delta separately from cumulative task files.

    A structured response is not proof of implementation. Scope-less tasks can
    have concurrent edits, so observed paths are evidence for review, never
    attribution or proof of a particular cause.
    """
    observable=isinstance(before,dict) and isinstance(after,dict)
    reported=[p for p in (built.get('changed_files') or []) if isinstance(p,str)
              and (p in written or not eng.workspace_git.is_excluded_path(p))]
    observed=None
    if observable:
        observed=sorted(p for p in set(before)|set(after)
                        if (p in written or not eng.workspace_git.is_excluded_path(p))
                        and before.get(p)!=after.get(p)
                        and (not scope or orch.within(p,scope)))
    outside_observed=observable and any((p in written or not eng.workspace_git.is_excluded_path(p))
                        and before.get(p)!=after.get(p) and scope and not orch.within(p,scope)
                        for p in set(before)|set(after))
    if observed==[] and outside_observed:
        classification='outside_scope_delta_requires_reconciliation'
    elif observed==[] and not reported and not built.get('questions'):
        classification='no_change'
    elif not observable:
        classification='observation_unavailable'
    elif observed==[] and reported:
        classification='reported_without_observed_scope_delta'
    elif built.get('questions'):
        classification='clarification_or_blocker'
    elif built.get('status')!='done' and not reported and observed:
        classification='no_reported_implementation_with_observed_delta'
    elif built.get('status')!='done':
        classification='provider_reported_blocked'
    else:
        classification='implementation_reported'
    log_name=('build-revision-'+str(revision) if revision else 'build')+'.log'
    usage=orch.read_record(rd/Path(log_name).with_suffix('.usage.json'))
    record={'requested_options':usage.get('requested_options'),'observed_turn_options':usage.get('observed_turn_options'),
            'provider_returncode':usage.get('returncode'),'provider':provider,'revision':revision,'attempt':attempt,
            'elapsed_seconds':round(elapsed,2),'classification':classification,
            'provider_status':built.get('status'),'reported_paths':reported,
            'observed_scope_paths':observed,'provider_summary':built.get('summary',''),
            'provider_questions':built.get('questions',[]),
            'provider_remaining_risks':built.get('remaining_risks',[]),
            'provider_log':log_name,
            'native_log_observations':codex_log_observations(rd/log_name) if provider=='codex' else None,
            'note':'A no-change response may be a genuine already-satisfied request, a model no-op, or a blocker; inspect the provider evidence and actual requirement before deciding. Native Lead edits are not proof of Builder work.'}
    if not observable:
        record['observation_error']=observation_error or 'The changed files could not be listed.'
        record['note']='Gaston could not compare the files before and after this attempt. Only what the Builder reported is listed: check the actual files. '+record['note']
    if classification in ('no_change','no_reported_implementation_with_observed_delta'):
        record['developer_message']=no_work_message(record)
    orch.put(rd/f'builder-outcome-{revision}-{attempt}.json',record)
    return record


def provider_messages(log):
    """Keep what the provider itself said; the work it did can mention any limit.

    Claude's event stream repeats edited files and command output, and reports
    its remaining allowance even when nothing is wrong.
    """
    kept=[]
    for line in log.splitlines():
        try:event=json.loads(line)
        except ValueError:event=None
        if isinstance(event,dict):
            info=event.get('rate_limit_info')
            if event.get('type') in ('assistant','user','system'):continue
            if event.get('type')=='rate_limit_event' and (not isinstance(info,dict) or info.get('status')!='rejected'):continue
        elif re.match(r'\{"type":"(?:assistant|user|system)"',line):continue  # Cut off when the run stopped.
        kept.append(line)
    return '\n'.join(kept)


def interrupted(task_id, exc):
    rd=eng.run_dir(task_id)
    prior=eng.load_json(rd/'build.json') if (rd/'build.json').is_file() else {}
    log=''
    logs=sorted([*rd.glob('build*.log'),*rd.glob('report-build*.log')],key=lambda p:p.stat().st_mtime)
    if logs:
        with logs[-1].open('rb') as fh:
            start=max(0,logs[-1].stat().st_size-32000)
            fh.seek(start);log=fh.read().decode('utf8','replace')
        if start and '\n' in log.rstrip('\n'):log=log.split('\n',1)[1]  # The first line lost its beginning.
        log=provider_messages(log)
    session_blocked = 'native chat is active' in str(exc)
    signal_exit=isinstance(exc,SystemExit) and isinstance(exc.code,int) and exc.code>128
    deadline='Builder execution deadline reached (' in str(exc)
    quota=not deadline and not signal_exit and not session_blocked and bool(re.search(r'usage limit|rate.limit|insufficient.quota|usage_limit_reached|quota exceeded|out of credits',log,re.I))
    reason='Provider usage/quota limit reached; partial edits preserved; retry this task after access is restored' if quota else task_runtime.interruption_reason(exc)
    built={**prior,'status':'blocked','changed_files':changed_paths(eng.ROOT,rd,prior),'questions':[],
           'summary':reason,'interrupted':True,'paths_policy':orch.PATHS_POLICY}
    eng.write_json(rd/'build.json',orch.merge_lead_paths(rd,built))
    revision=eng.load_json(rd/'revision-request.json').get('number',0) if (rd/'revision-request.json').is_file() else 0
    blocker='provider_quota' if quota else 'worker_interrupted'
    if session_blocked:blocker='session_start_blocked'
    import recovery_consent
    eng.save_state(rd,'blocked',reason=reason,blocker=blocker,revision=revision,resumable=True,
                   **({'provider_retry_hint':recovery_consent.retry_hint(log),'schedule_consent_required':True} if quota else
                      {'reason_code':'BUILDER_DEADLINE'} if deadline else {}))
    if not quota and not deadline:
        try:
            import runtime_recovery
            runtime_recovery.record_internal_error(eng.ROOT,'builder_worker',exc,task_id=task_id)
        except (OSError,ValueError,RuntimeError,TypeError,KeyError):
            pass


def process(task_id):
    eng.require_setup_complete()
    cfg=eng.load_config(); prefs=cfg.get('preferences',{})
    builder, reviewer=prefs.get('builder'),prefs.get('reviewer')
    if builder not in ('codex','claude') or reviewer not in ('codex','claude'):
        raise RuntimeError('Roles not configured')
    if not eng.SESSIONS.get(reviewer,'reviewer'):
        raise RuntimeError('No registered Lead')
    task=eng.load_task(task_id)
    rd=eng.run_dir(task_id)
    # Dirty trees are ordinary development state, not a reason to block a task.
    # Do not stage, commit, stash or push. The user owns every Git-write decision;
    # this is also enforced by eng.build_prompt for the Builder.
    # Record existing changes so the Builder can preserve unrelated work and
    # the Lead can see overlaps. No git add/stash/commit is performed here.
    # The tests as they are now show later what this work changed. They run
    # first, so that files they write are not taken for the Builder's.
    if not (rd/'revision-request.json').is_file() and not (rd/'build.json').is_file():
        try:
            import before_after
            missed=before_after.capture(eng.ROOT,rd,notify=lambda project:orch.put(rd/'activity.json',
                {'text':'running the tests of '+('this project' if project=='.' else project)+' before the work starts'}))
            eng.write_json(rd/'tests-before-status.json',{'not_recorded':missed})
        except (OSError,ValueError,RuntimeError,TypeError,KeyError,SystemExit) as exc:
            print('Tests before the work not recorded: '+type(exc).__name__,flush=True)
        finally:(rd/'activity.json').unlink(missing_ok=True)
    eng.workspace_git.remember_stated_sources(eng.ROOT, task.get('write_scope') or [], need_rules=True, unchanged=True)
    prior_files = eng.workspace_git.existing_changes(eng.ROOT, cfg.get('project'))
    # Keep the initial comparison baseline across crashes and revisions, so
    # edits made before a worker died remain attributable to the same task.
    if not (rd/'preexisting-changes.json').is_file():
        eng.write_json(rd/'preexisting-changes.json', {'files': prior_files})
    # Engineering Lead owns all verification and decisions. Builder implements using native tools.
    # A subsequent Lead-requested correction reuses this task and the same
    # task-scoped Builder session when within budget, without autonomous repair cycles.
    revision_file=rd/'revision-request.json'
    revision=eng.load_json(revision_file) if revision_file.is_file() else None
    plan={'status':'ready','steps':['Make the requested implementation edits'],
          'risk_flags':[],'verification_areas':[],
          'verification_rationale':[],'verification_checks':[]}
    eng.save_state(rd,'implementing',builder=builder,
                   revision=revision.get('number') if revision else 0)
    # One bounded, deterministic context handoff; no extra model request.
    cfg=eng.refresh_workspace_checks(cfg)
    brief=context_brief.make(task,cfg,prior_files)
    eng.write_json(rd/'context-brief.json',brief)
    previous=eng.load_json(rd/'build.json') if (rd/'build.json').is_file() else {}
    if revision:
        # Session may be fresh at a context boundary; reference complete immutable original task and
        # specs on disk. No second copy of original goal/criteria or old logs.
        prior_paths=previous.get('changed_files',[])
        task_prompt=(('ENGINEERING LEAD ANSWERED YOUR CLARIFICATION. CONTINUE THE SAME AUTHORIZED TASK.\n' if revision.get('continuation')=='clarification' else 'ENGINEERING LEAD REQUESTED A TARGETED CORRECTION IN THE SAME TASK.\n')
                     + 'Task ID: '+task_id+'\nOriginal complete task: '+str((rd/'task.json').relative_to(eng.ROOT))
                     + '\nPrior structured implementation result: '+str((rd/'build.json').relative_to(eng.ROOT))
                     + '\nRead the task/specification snapshots when needed to preserve all original requirements. '
                       'Stay within the requested task; the initial write scope coordinates work rather than restricting necessary edits. Run appropriate self-tests and fix discovered implementation defects before handoff. Independent acceptance belongs to the Lead. '
                       'Inspect the relevant code, self-review wiring, readability and contract consistency; explain non-obvious invariants near difficult logic, before returning JSON. '
                     + CORRECTION_GUIDANCE + eng.FINISH_GUIDANCE
                     + eng.BUILDER_REFERENCE_DOCUMENT_GUIDANCE + ' Follow the engineering and interface guidance in your Gaston Builder role instructions. '
                     + '\nWrite scope: '+json.dumps(task.get('write_scope',[]),ensure_ascii=False)
                     + '\nPreviously changed paths: '+json.dumps(prior_paths[:PROMPT_PATHS],ensure_ascii=False)
                     + (f' and {len(prior_paths)-PROMPT_PATHS} more, listed in the prior structured result' if len(prior_paths)>PROMPT_PATHS else '')
                     + ('\nContinuation: ' if revision.get('continuation')=='clarification' else '\nCurrent correction and observed failure: ')+revision['feedback'])
        if (previous.get('builder_outcome') or {}).get('classification') in ('no_change','no_reported_implementation_with_observed_delta'):
            task_prompt+='\nThe previous attempt ended without reporting implementation. Read the complete original task and specification snapshots now. Make the authorized edits and focused self-tests, rather than repeating discovery alone. If genuinely blocked, identify the exact attempted operation, concrete error or missing prerequisite and why it prevents progress. If already satisfied, cite specific source and test evidence. Do not run empty shell commands.'
        clarifications=orch.read_record(rd/'clarifications.json')
        if clarifications:task_prompt+='\nRecorded Lead clarification answers: '+json.dumps(clarifications.get('answers',{}),ensure_ascii=False)
        if revision.get('root_cause'):task_prompt+='\nRoot cause: '+revision['root_cause']
        if revision.get('reproduction'):task_prompt+='\nReproduction/evidence: '+revision['reproduction']
        if revision.get('builder_test_paths'):
            task_prompt+='\nBuilder implementation self-tests to correct: '+json.dumps(revision['builder_test_paths'],ensure_ascii=False)+'. Correct the erroneous test or expectation using the approved behavior; do not weaken independent acceptance or discard coverage merely to pass.'
        if revision.get('specifications'):
            task_prompt+='\nCORRECTION SPECIFICATIONS: Read each snapshot_path completely.\n'+json.dumps(revision['specifications'],ensure_ascii=False)
    else:
        task_prompt=eng.build_prompt(task,plan)+'\nTASK-SPECIFIC WORKSPACE MAP:\n'+context_brief.render(brief)
        if previous.get('interrupted'):
            task_prompt+='\nThis is the same interrupted task. Any partial edits remain in the workspace. Inspect '+str((rd/'build.json').relative_to(eng.ROOT))+' and actual scoped changes before continuing; do not redo completed implementation.'
        if task.get('specifications'):
            task_prompt += ('\nTASK SPECIFICATIONS: Read each snapshot_path in TASK completely before implementation. '
                            'These task-local copies preserve the exact delegated documents; original_path is provenance.\n')
    task_prompt+=workspace_facts(eng.ROOT,cfg.get('project'),rd)
    prompt_bytes=len(task_prompt.encode('utf8'))
    attempt=orch.read_record(rd/'worker.json').get('attempt') or 'local'
    orch.put(rd/f"handoff-{revision['number'] if revision else 0}-{attempt}.json",{'prompt_bytes':prompt_bytes,'mode':'delta' if revision else 'initial','created_at':time.time()})
    build_file=rd/(f"build-revision-{revision['number']}.json" if revision else 'build.json')
    # Scope helper and native edit guard to this exact active worker attempt.
    keys={'GASTON_BUILDER_TASK_ID':task_id,'GASTON_BUILDER_ATTEMPT':attempt,'GASTON_BUILDER_SLOT':parallel_builders.slot(rd)}
    old_env={key:os.environ.get(key) for key in keys};os.environ.update(keys)
    invoked=time.monotonic()
    try:built=eng.provider_structured(builder,task_prompt,eng.BUILD_SCHEMA,build_file,cfg,'build')
    finally:
        for key,value in old_env.items():
            if value is None:os.environ.pop(key,None)
            else:os.environ[key]=value
    reported=built.get('changed_files',[]) or [];scope=task.get('write_scope') or []
    written=written_sources(eng.ROOT,rd,previous,reported)
    outside={p for p in reported if isinstance(p,str) and (p in written or not eng.workspace_git.is_excluded_path(p)) and scope and not orch.within(p,scope) and p not in orch.lead_paths(rd)}
    outside=sorted(outside-eng.workspace_git.not_project_work(eng.ROOT,outside))
    observation_error=None
    try:after=eng.workspace_git.existing_changes(eng.ROOT,cfg.get('project'))
    except (OSError,ValueError) as exc:after=None;observation_error=str(exc)
    else:prior_files=eng.workspace_git.same_content_as_before(eng.ROOT,prior_files,after)
    others={}
    if isinstance(after,dict):
        elsewhere=[p for p in set(prior_files)|set(after) if prior_files.get(p)!=after.get(p) and not (scope and orch.within(p,scope))]
        others=parallel_builders.changes_by_others(eng.ROOT,rd,elsewhere,reported)
    without=lambda files:{p:v for p,v in files.items() if p not in others} if isinstance(files,dict) else files
    outcome=implementation_outcome(rd,built,without(prior_files),without(after),scope,
                    provider=builder,revision=revision.get('number',0) if revision else 0,
                    attempt=attempt,elapsed=time.monotonic()-invoked,
                    observation_error=observation_error,written=written)
    # A blocked response with no claimed files cannot attribute concurrent
    # in-scope edits to the Builder. Preserve the paths as observation, not
    # implementation credit, across subsequent cumulative reports.
    unclaimed=set(orch.read_record(rd/'unattributed-scope-paths.json').get('paths',[]))
    if outcome['classification']=='no_reported_implementation_with_observed_delta':
        unclaimed.update(outcome['observed_scope_paths'])
    unclaimed.difference_update(reported)
    unclaimed.difference_update(orch.lead_paths(rd))
    if unclaimed or (rd/'unattributed-scope-paths.json').exists():
        orch.put(rd/'unattributed-scope-paths.json',{'paths':sorted(unclaimed)})
    built={**built,'revision_changed_files':reported,'changed_files':changed_paths(eng.ROOT,rd,previous,reported,after=after),
           'builder_outcome':outcome,'paths_policy':orch.PATHS_POLICY,'output_folder_sources':sorted(written)}
    # No reported or observed changes in this specific attempt cannot close a
    # new implementation or correction. Prior task changes do not count twice.
    if outcome['classification'] in ('no_change','no_reported_implementation_with_observed_delta'):
        built['status']='blocked'
    built=orch.merge_lead_paths(rd,built)
    # Read sandbox-local compile preflight receipts. Never execute newly written
    # project build plugins on the host before the Lead has reviewed them.
    if built.get('status')=='done' and not built.get('questions'):
        import builder_compile
        projects=builder_compile.projects_for_paths(eng.ROOT,built['changed_files'])
        if projects:
            checks=builder_compile.receipts(eng.ROOT,rd,attempt,projects)
            built['compile_preflight']=checks
            blockers=builder_compile.blocking_receipts(checks)
            if blockers:
                # Optional compile helper receipts are diagnostic, not the only
                # valid proof of compilation. The independent Lead must still
                # execute real current tests before accepting the implementation.
                built['compile_preflight_advisory']=blockers
    observation=orch.scope_observation(eng.ROOT,rd,prior_files,after,scope,outside,written=written,others=others)
    if observation['settled_outside_scope']:built['outside_scope_not_from_builder']=observation['settled_outside_scope']
    else:built.pop('outside_scope_not_from_builder',None)
    if observation['pending_paths']:
        prior_questions=list(built.get('questions') or [])
        scope_question='Scope reconciliation needed: '+', '.join(observation['pending_paths'])
        built.update(scope_review_required=observation['pending_paths'],scope_prior_status=built['status'],scope_prior_questions=prior_questions,scope_question=scope_question,out_of_scope_reported=outside,status='blocked',questions=prior_questions+[scope_question])
    # Retain original revision output and cumulative scope for risk planning.
    eng.write_json(rd/'build.json',built)
    overlaps=eng.workspace_git.changed_existing_files(eng.ROOT,prior_files)
    eng.write_json(rd/'existing-change-overlaps.json',{'observed_in_scope':[p for p in overlaps if not scope or orch.within(p,scope)],'concurrent_outside_scope':[p for p in overlaps if scope and not orch.within(p,scope)]})
    if built.get('status')=='done' and not built.get('questions'):
        eng.save_state(rd,'awaiting_lead_review',
                       revision=revision.get('number') if revision else 0,
                       verification_owner='reviewer')
    else:
        eng.save_state(rd,'needs_lead_decision',
                       questions=built.get('questions',[]),
                       clarification_only=bool(built.get('questions') and not built.get('revision_changed_files') and not built.get('changed_files')),
                       revision=revision.get('number') if revision else 0,
                       verification_owner='reviewer',
                       **({'blocker':'builder_no_change','reason':outcome['developer_message']+' Inspect the attempt outcome and native provider log before deciding on a correction or takeover.'} if outcome['classification'] in ('no_change','no_reported_implementation_with_observed_delta') else {}))
    # No eng.verify(), no build-worker tests, no automatic repair. The Lead
    # independently runs relevant tests and directs any further edits.


if __name__=='__main__':
    if len(sys.argv)!=3 or not sys.argv[1].replace('-','').isalnum() or not re.fullmatch(r'[0-9a-f]{32}',sys.argv[2]):
        raise SystemExit('Expected valid internal task and launch IDs')
    import runtime_recovery
    if not runtime_recovery.claim_worker(eng.ROOT,eng.run_dir(sys.argv[1]),sys.argv[2]):
        raise SystemExit('Superseded Builder launch; no provider invoked')
    task_runtime.install_termination_handlers()
    try:process(sys.argv[1])
    except (SystemExit,Exception) as exc:
        interrupted(sys.argv[1],exc)
        raise
    finally:
        # Independent worker-exit timestamp survives subsequent Lead review
        # state transitions; the Builder's own duration is never inflated.
        folder=eng.run_dir(sys.argv[1]);state=orch.read_record(folder/'state.json')
        finished={'finished_at':time.time(),'stage':state.get('stage'),'blocker':state.get('blocker'),'revision':state.get('revision',0)}
        eng.write_json(folder/'worker-finished.json',finished)
        orch.put(folder/f"attempt-{finished['revision']}-{sys.argv[2]}.json",finished)
        orch.put(folder/'worker-attempts'/f"{sys.argv[2]}-finished.json",finished)
