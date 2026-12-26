"""Bounded deterministic telemetry at natural engineering boundaries."""
from __future__ import annotations
from project_layout import project_state, project_state_name, project_root
from pathlib import Path
import hashlib
import json
import time
import token_intelligence as ti
import orchestration as orch


def lead_boundary(root,provider=None,sid=None):
    if provider is None or sid is None:
        from session_store import Store
        store=Store(root);provider=store._configured_roles()[1];entry=store.get(provider,'reviewer')
        if not entry:return None
        sid=entry['id']
    budget=ti.lead_context(root,provider,sid)
    folder=project_state(root)/'local'
    import serena_tools
    snapshot={'provider':provider,'session_id':sid,'recorded_at':time.time(),**budget,'serena':serena_tools.usage_summary(root)}
    orch.put(folder/'lead-efficiency-latest.json',snapshot)
    if isinstance(budget.get('model_calls'),int):
        history_path=folder/'lead-efficiency-history.json'
        history=orch.read_record(history_path).get('snapshots',[])
        if not isinstance(history,list):history=[]
        if not history or any(history[-1].get(k)!=snapshot.get(k) for k in ('provider','session_id','model_calls')):
            orch.put(history_path,{'snapshots':(history+[snapshot])[-500:]})
    if budget.get('status')!='rotate_at_safe_boundary' or ti._rotation_blockers(root):return None
    import project_continuity as continuity
    roadmap=continuity.status(root)
    if roadmap['status']!='ready':
        return {'context_tokens':budget.get('context_tokens'),
                'action':'Do not rotate. Preserve outstanding authorized work with checkpoint_lead_context and continue immediately using native compaction. Missing optional roadmap registration is not a reason to stop or ask the developer during active work. Consider registering authoritative context only at an idle boundary. Never invent a plan.'}
    fingerprint=ti.last_user_fingerprint(provider,sid)
    if not fingerprint:return None
    checkpoint=orch.read_record(folder/'lead-checkpoint.json')
    if checkpoint.get('session_id')==sid and checkpoint.get('last_user_fingerprint')==fingerprint and checkpoint.get('rotation_eligible'):return None
    return {'context_tokens':budget.get('context_tokens'),'action':'Preserve factual outstanding user intent and state with checkpoint_lead_context now. For unfinished authorized work, checkpoint and continue immediately; safe_to_rotate is for completed or explicitly stopped work only. Prefer provider-native automatic compaction. Never stop solely because the context is large or a checkpoint was saved. No second Lead or forced interruption.'}


def stop_advisory(root,provider,sid):
    # Claude Stop can request one follow-up, only once for a given user turn.
    # Never parse a session on every tool call or spawn a model ourselves.
    context=ti.latest_context(provider,sid)
    if context is None or context<ti.LEAD_CONTEXT_ROTATE:return None
    advisory=lead_boundary(root,provider,sid)
    if not advisory:return None
    fingerprint=ti.last_user_fingerprint(provider,sid)
    path=project_state(root)/'local/lead-efficiency-notice.json'
    prior=orch.read_record(path)
    if prior.get('session_id')==sid and prior.get('fingerprint')==fingerprint:return None
    orch.put(path,{'session_id':sid,'fingerprint':fingerprint,'recorded_at':time.time()})
    return advisory['action']


def _bound_scope(root,provider,sid,fingerprint):
    row=orch.read_record(project_state(root)/'local/lead-current-turn.json')
    if not fingerprint or (row.get('provider'),row.get('session_id'))!=(provider,sid):
        return {}
    if row.get('fingerprint')==fingerprint:return row
    if not row.get('fingerprint') or not ti.explicit_scope_continuation(provider,sid):return {}
    checkpoint=orch.read_record(project_state(root)/'local/lead-checkpoint.json')
    if ((checkpoint.get('provider'),checkpoint.get('session_id'),checkpoint.get('last_user_fingerprint'))==
            (provider,sid,row.get('fingerprint')) and checkpoint.get('continue_work') is False):return {}
    return row


def bound_plans(root,provider,sid,fingerprint):
    return [p for p in _bound_scope(root,provider,sid,fingerprint).get('plan_ids',[]) if isinstance(p,str)]


def bound_tasks(root,provider,sid,fingerprint):
    return [t for t in _bound_scope(root,provider,sid,fingerprint).get('task_ids',[]) if isinstance(t,str)]


def bind_scope(root,provider,sid,*,plan_id=None,task_id=None):
    """Bind only successfully started/modified work, not historical reads."""
    fingerprint=ti.last_user_fingerprint(provider,sid)
    if not fingerprint:return
    plans=bound_plans(root,provider,sid,fingerprint)
    tasks=bound_tasks(root,provider,sid,fingerprint)
    if plan_id:
        orch.get_plan(root,plan_id)
        plans=list(dict.fromkeys([*plans,plan_id]))
    if task_id:
        import re
        if not re.fullmatch(r'[a-z0-9-]{8,120}',task_id):raise ValueError('Invalid task ID')
        folder=project_state(root)/'runs'/task_id
        if folder.is_symlink() or not (folder/'task.json').is_file():raise ValueError('Unknown task')
        tasks=list(dict.fromkeys([*tasks,task_id]))
    orch.put(project_state(root)/'local/lead-current-turn.json',{
        'provider':provider,'session_id':sid,'fingerprint':fingerprint,'plan_ids':plans,'task_ids':tasks})


def bind_plan(root,provider,sid,plan_id):
    bind_scope(root,provider,sid,plan_id=plan_id)


def _actions(root,plans,task_ids):
    """Return actual outstanding actions, not context-budget or rotation status."""
    actions=set()
    seen=set()
    # An active verification has its own native completion notification. Do
    # not manufacture another invocation while it owns a reservation.
    from verification_coordination import active
    verification=active(root)
    def task_action(tid):
        if not tid or tid in seen:return
        seen.add(tid)
        if not isinstance(tid,str) or not __import__('re').fullmatch(r'[a-z0-9-]{8,120}',tid):return
        folder=project_state(root)/'runs'/tid
        if folder.is_symlink():return
        state=orch.read_record(folder/'state.json')
        stage=state.get('stage')
        if stage in ('slice_reviewed','ready_for_human_release_review') and (stage=='slice_reviewed' or state.get('lead_verified')):return
        if stage in ('awaiting_lead_review','awaiting_acceptance') and not verification:
            actions.add(('review',tid))
        elif stage in ('lead_implementing','lead_takeover_required') and not verification:
            actions.add(('finish-lead-edit',tid))
        elif stage=='needs_lead_decision' and not verification:
            # The Lead must distinguish a code/scope correction from a real
            # decision requiring the developer, not auto-accept or blindly retry.
            actions.add(('resolve-or-report-blocker',tid))
        elif stage in ('blocked','checks_failed','changes_requested') and not verification:
            actions.add(('resolve-or-report-blocker',tid))
    for pid in plans:
        try:plan=orch.plan_status(root,pid)
        except (ValueError,OSError,KeyError):continue
        for item in plan.get('items',[]):
            if item.get('status') in ('done','superseded'):continue
            if item.get('executable') and item.get('status')=='pending' and not item.get('task_id'):
                actions.add(('execute',pid+'/'+item['id']))
            else:task_action(item.get('task_id'))
        if plan.get('all_items_resolved',plan.get('all_items_done')):
            checkpoint=plan.get('checkpoint_task_id')
            if checkpoint:task_action(checkpoint)
            elif any(x.get('kind')=='implement' for x in plan.get('items',[])) and not verification and not plan.get('active_builder_tasks'):
                actions.add(('integrated-acceptance',pid))
    for tid in task_ids:task_action(tid)
    return sorted(actions)


def _action_progress(root,actions):
    """Meaningful recorded progress re-arms an unchanged next action.

    Ignore timestamp-only writes and repeated identical check results. This
    prevents a failed or no-op operation from creating an infinite Stop loop.
    """
    states=[]
    for kind,target in actions:
        if kind not in ('review','finish-lead-edit','resolve-or-report-blocker'):continue
        folder=project_state(root)/'runs'/target
        if folder.is_symlink():continue
        state=orch.read_record(folder/'state.json')
        build=orch.read_record(folder/'build.json')
        import acceptance_audit
        latest={}
        for check in acceptance_audit.read(folder):
            if not isinstance(check,dict):continue
            params=check.get('parameters') or {}
            selection=[check.get('kind'),*[params.get(k) for k in
                ('project','test_filter','browser_project','local_check','relative_path')]]
            key=json.dumps(selection,sort_keys=True,default=str)
            latest[key]=[check.get('result'),check.get('revision_fingerprint')]
        quality=orch.read_record(folder/'lead-code-review.json')
        docs=orch.read_record(folder/'lead-documentation-review.json')
        states.append([target,{k:state.get(k) for k in ('stage','revision','blocker','lead_verified')},
            {k:build.get(k) for k in ('status','changed_files','questions','scope_review_required')},
            latest,{k:quality.get(k) for k in ('revision_fingerprint','files','findings')},
            {k:docs.get(k) for k in ('revision_fingerprint','documents','gaps')}])
    return hashlib.sha256(json.dumps(states,sort_keys=True,default=str).encode()).hexdigest()


def continuation_reason(root,provider,sid):
    """Allow a stop retry on each distinct actionable progress boundary.

    An unchanged action and evidence state is nudged only once. A real new user message, explicit
    recorded pause/blocker or native in-flight wait is respected. No provider
    process is spawned and no extra authority is granted by a checkpoint.
    """
    fingerprint=ti.last_user_fingerprint(provider,sid)
    if not fingerprint:return None
    local=project_state(root)/'local'
    row=orch.read_record(local/'lead-checkpoint.json')
    current=ti.checkpoint_matches_turn(row,provider,sid,fingerprint)
    if current and row.get('continue_work') is False and row.get('stop_reason'):
        return None
    plans=bound_plans(root,provider,sid,fingerprint)
    tasks=bound_tasks(root,provider,sid,fingerprint)
    if current and row.get('continue_work') is not False:
        plans=list(dict.fromkeys([*plans,*row.get('plan_ids',[])]))
        tasks=list(dict.fromkeys([*tasks,*row.get('task_ids',[])]))
    actions=_actions(root,plans,tasks)
    # A native-only Lead still has an explicit authorized checkpoint. Do not
    # require invented Builder tasks simply to preserve that continuation.
    native_steps=[]
    if not plans and not tasks and current and row.get('continue_work') is True:
        native_steps=[step for step in row.get('next_steps',[]) if isinstance(step,str) and step.strip()]
        if native_steps:actions=[('continue-native',step) for step in native_steps]
    if not actions:return None
    path=local/'lead-continuation-notice.json'
    prior=orch.read_record(path)
    key={'actions':[list(x) for x in actions],'progress':_action_progress(root,actions)}
    same=(prior.get('session_id'),prior.get('fingerprint'))==(sid,fingerprint)
    history=prior.get('action_history',[]) if same else []
    if key in history:return None
    # Keep bounded history, not a global cap on legitimate milestones. A
    # repeated unchanged boundary is suppressed; a provably different one
    # re-arms. Native-only checkpoint steps remain one-shot per distinct set.
    # Keep existing bounded-loop protection for native-only model assertions.
    if native_steps and len(history)>=32:return None
    orch.put(path,{'session_id':sid,'fingerprint':fingerprint,'action_history':(history+[key])[-128:],'recorded_at':time.time()})
    return ('Gaston: the current developer-authorized plan is unfinished. Next actions: '
            +'; '.join(kind+' '+target for kind,target in actions[:8])+
            '. Continue execution now; use native automatic compaction if needed. '
            'A milestone, large context or saved checkpoint is not completion. '
            'If genuinely blocked or explicitly paused by the developer, record checkpoint_lead_context with continue_work=false and a specific stop_reason. '
            'Do not retry a failed gate blindly, bypass authorization, or request a wake-up message.')


def native_report_reason(root,provider,sid,message):
    """One safety-bounded reconciliation when an explicit continue directive
    meets a self-reported unfinished native-only mission without a checkpoint.

    Do not infer work from a project roadmap, ordinary conversation, or a
    report alone; the user's actual current turn must direct continuation.
    Never start a provider process or override a recorded blocker.
    """
    import re
    if not isinstance(message,str):return None
    # Require explicit unfinished work or a concrete false optional-tool
    # dependency claim, not just future suggestions or a status-only reply.
    unfinished = re.search(
        r"(?im)^\s*(?:[-*]\s*)?(?:\*\*)?(?:still (?:to do|open|remaining)|remaining (?:work|tasks)|reste (?:à faire|à vérifier)|ce qui reste|ce que je n['’]ai pas (?:pu confirmer|vérifié|terminé|tranché)|pas commencé|travaux restants|encore à faire|il reste à)\b",
        message)
    serena_blocker = re.search(
        r"(?i)\bbuilder\b[^\n]{0,140}\b(?:unavailable|unusable|not working|inutilisable|indisponible)\b[^\n]{0,100}\bserena\b",
        message)
    if not unfinished and not serena_blocker:return None
    fingerprint=ti.last_user_fingerprint(provider,sid)
    if not fingerprint:return None
    local=project_state(root)/'local'
    row=orch.read_record(local/'lead-checkpoint.json')
    if (row.get('provider'),row.get('session_id'),row.get('last_user_fingerprint'))==(provider,sid,fingerprint):
        # A real current checkpoint is handled by the ordinary progress guard.
        return None
    if bound_plans(root,provider,sid,fingerprint) or bound_tasks(root,provider,sid,fingerprint):return None
    event=ti.last_developer_event(provider,sid) or {}
    content=(event.get('message') or {}).get('content') if provider=='claude' else (event.get('payload') or {}).get('message')
    if isinstance(content,list):content='\n'.join(b.get('text','') for b in content if isinstance(b,dict) and b.get('type')=='text')
    if not isinstance(content,str):return None
    # Positive explicit continuation instructions only; respect plain pause
    # or stop directives, including a final instruction after earlier text.
    if re.search(r'(?im)^\s*(?:stop(?: now| working)?|pause(?: now)?|arrête(?:-toi)?|attends|ne continue pas)\s*[.!]?\s*$',content):return None
    if not ti.explicit_scope_continuation(provider,sid) and not re.search(r"(?i)(?:continue\s+until|keep\s+(?:going|working)\s+until|do\s+not\s+stop|don't\s+stop|poursui[sv][^\n]{0,100}jusqu|ne\s+t['’]arrête\s+pas|poursuis\s+la\s+mission)",content):return None
    path=local/'lead-native-continuation-notice.json'
    prior=orch.read_record(path)
    if (prior.get('provider'),prior.get('session_id'),prior.get('fingerprint'))==(provider,sid,fingerprint):return None
    orch.put(path,{'provider':provider,'session_id':sid,'fingerprint':fingerprint})
    if serena_blocker:
        return ('Gaston: Serena is required for fresh setup, not a Builder runtime launch prerequisite. '
                'Inspect runtime_recovery_status and attempt actual delegation of an authorized implementation slice. '
                'Record the exact actual error if one occurs; do not silently substitute Lead-only implementation. '
                'Respect a genuine pause or blocker and preserve the remaining authorized mission.')
    return ('Gaston: you reported remaining work after the developer explicitly asked to continue until completion. '
            'Reconcile the original authorized scope now. For substantial implementation, delegate a concrete slice to Builder; Serena is not a prerequisite. Do not infer a failed Builder launch from a semantic tool outage. If work is locally actionable, checkpoint the concrete remaining steps '
            'with continue_work=true and execute the next action; if genuinely blocked or explicitly paused, record the specific '
            'reason. Do not infer new authorization or create a new project phase.')


def bound_plan_context(root,provider,sid):
    fingerprint=ti.last_user_fingerprint(provider,sid)
    ids=bound_plans(root,provider,sid,fingerprint)
    tasks=bound_tasks(root,provider,sid,fingerprint)
    if not ids and not tasks:return ''
    return ('Current-turn authorized plan IDs: '+', '.join(ids[:30])+'; task IDs: '+', '.join(tasks[:30])+
            '. Inspect work_plan_status and continue outstanding work unless explicitly paused or blocked. '
            'Do not expand this scope from unrelated roadmap items.')
