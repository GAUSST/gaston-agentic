"""Small deterministic handoff context, no extra agent or full log replay.

This complements persistent provider sessions, rather than attempting to replace
Claude/Codex native context management with a misleading generated 'memory'.
"""
from __future__ import annotations
import json
import re


PROJECT_INSTRUCTION_GUIDANCE = (
    'Gaston supplies the engineering role contract directly. Work from the current developer request, '
    'approved project context and actual repository evidence. Respect applicable instructions already '
    'provided through the native provider. Additional instruction documents are optional; their absence is not a blocker. '
    'Do not search for, request or create missing instruction documents merely for Gaston setup. '
    'This supersedes earlier Gaston guidance that asked for project instruction files. '
    'Preserve existing developer-owned documents and ask only about actual missing project requirements.'
)


LEAD_TOOL_GUIDANCE = (
    'Match tools to the actual task and application type. For a website, including a static HTML site, '
    'use Playwright on the actual application, not Maestro, an Android emulator or a synthetic counter as acceptance. '
    'If visible browser tests are required, request visible=true with inspect_web_application and run_project_web_tests; '
    'distinguish a physical desktop from a private virtual display and never silently substitute headless tests. '
    'Use real project-owned specs for end-to-end acceptance; screenshots are visual inspection only. '
    'For hosted Docker web checks, inspect the actual project-owned launcher and fixture declarations before retrying. '
    'Inspect exact read-only mounts and the existing launcher. Pass reviewed files/folders and hosted_compatibility in docker_fixture_contract for this scoped run without creating application files, or reuse an existing matching gaston-docker-fixtures.json. '
    'For a legacy host-mode launcher with fixed loopback TCP URLs, use the exact cached image, web_port and optional managed backend_port; never guess or broaden scope. '
    'Gaston translates only that reviewed request into its private relay namespace, never actual host networking. '
    'Otherwise use scoped virtual ports/private backend relay; never relax isolation. '
    'Make necessary task-authorized project launcher and fixture changes when appropriate; preserve the intended test contract and never edit assertions to conceal failures. '
    'Ordinary project-owned files and exact .env.example placeholder templates are editable using native tools; task scope coordinates work rather than granting filesystem permission. Never put actual credentials in templates. For an ignored .env.local key already explicitly supplied and authorized by the developer, use lead_edit_files with purpose=local_configuration, the exact relative path and variable name, and the value from that developer message. Do not ask for secrets in chat, echo them, store them in task notes or claim provider history is secret-free. '
    'Report unexecuted responsive checks as untested, and a focused passing rerun separately from a failed full suite. '
    'Before substantial implementation check that Gaston coordination tools are actually callable (git_inspect, then plan_work when needed). '
    'An MCP approval denial under approval_policy=never is a native policy conflict, not a project defect. '
    'Routine Gaston coordination and native project editing should work automatically. Use the existing optional Claude-style profile for separately selected browser and tool parity. '
    'Ordinary public research and project dependency retrieval are permitted in native development; this is not consent to disclose private data, change production or perform other high-risk actions. '
    'Browser interactions can modify application data or navigate outside localhost; use only authorized test targets, never treat browser MCP as an offline test worker. '
    'Arbitrary browser code, file uploads, unapproved tools and managed native requirements remain restricted. '
    'Prefer run_backend_tests_offline, prepare_builder_dependencies_offline and run_task_acceptance_check_offline for ordinary backend/API checks when available. '
    'Use the original network-capable tools only when separate genuine developer consent is required; do not try alternate tools after a native denial. '
    'Use coordination when useful, but do not block normal task-authorized project edits solely because a coordination tool is unavailable. '
    'If approval is denied or unavailable, preserve work, identify the exact denied operation and report the blocker once; '
    'do not route around it using shell, another agent or an alternate MCP. Read-only calls and server registration '
    'are not proof of write-capable coordination. Authorization to download public resources '
    'is not evidence that native terminal network access is enabled; report actual access failures.'
)


def make(task: dict, cfg: dict, preexisting: dict, *, max_paths: int=30) -> dict:
    goal=str(task.get('goal',''))
    project=cfg.get('project',{}) if isinstance(cfg.get('project',{}),dict) else {}
    roots=project.get('discovered_roots',{})
    if not isinstance(roots,dict):roots={}
    all_roots=[{'type':k,'paths':v[:12]} for k,v in sorted(roots.items()) if isinstance(v,list)]
    hints=re.findall(r'(?<!\w)([\w./-]{2,180}\.(?:java|kt|dart|ts|tsx|jsx|js|yaml|json|sql))\b',goal)
    keys=sorted(str(key) for key in preexisting if isinstance(key,str))
    limited=keys[:max_paths]
    # Goal and acceptance criteria are already in build_prompt: do not pay for
    # them a second time in the supplemental context map.
    return {'project_roots':all_roots[:15], 'named_file_hints':hints[:20],
            'existing_change_paths':limited,
            'existing_changes_not_listed':max(0,len(keys)-len(limited)),
            'source':'local_project_discovery_not_implementation_evidence'}


def render(brief: dict) -> str:
    """Keep the supplemental context bounded without emitting malformed JSON.

    The original instructions and specifications are separate from this brief.
    Explicitly report omissions rather than slicing a serialized object.
    """
    data=dict(brief)
    for key in ('existing_change_paths','named_file_hints','project_roots'):
        if isinstance(data.get(key),list):data[key]=list(data[key])
    def encode():return json.dumps(data,ensure_ascii=False,separators=(',',':'))
    result=encode()
    if len(result)<=6500:return result
    data['context_truncated']=True
    for key in ('existing_change_paths','named_file_hints','project_roots'):
        value=data.get(key)
        while isinstance(value,list) and value and len(encode())>6500:
            value.pop()
            if key=='existing_change_paths':
                data['existing_changes_not_listed']=int(data.get('existing_changes_not_listed',0))+1
            else:
                count_key=key+'_not_listed'
                data[count_key]=int(data.get(count_key,0))+1
    result=encode()
    if len(result)<=6500:return result
    return json.dumps({'source':'local_project_discovery_not_implementation_evidence','context_truncated':True,'existing_changes_not_listed':int(data.get('existing_changes_not_listed',0))},separators=(',',':'))
