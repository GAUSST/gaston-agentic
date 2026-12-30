#!/usr/bin/env python3
"""Lead-only workspace, Git, delegation and independent verification tools.

No unrestricted shell, arbitrary commands or production access. Lead may make scoped local source/test edits.
Temporary browser smoke fixtures are created under .agentic/local only.
MCP JSON-RPC stdio; stdout is *exclusively* protocol messages.
"""
from __future__ import annotations
from project_layout import project_root, project_state, project_state_name, runtime_script, runtime_manifest, central_mode
import json
import atexit
import signal
import hashlib
from contextlib import redirect_stdout
from contextvars import ContextVar
import secrets
import uuid
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread, Lock, Event, Timer
from task_runtime import BUILDER_WAIT_SECONDS
import documentation_review
import code_quality
import orchestration as orch
from web_acceptance import MAX_BROWSER_TIMEOUT_SECONDS

ROOT = project_root()
STATE = project_state(ROOT)
LOCAL = STATE / 'local'
# Snapshot identity at process startup, not from old task records or an overlay
# made while this server is still running. Every tool reports the same release.
_MANIFEST_BYTES = (Path(__file__).resolve().parent / 'manifest.json').read_bytes()
_RELEASE_MANIFEST = json.loads(_MANIFEST_BYTES)
TOOLKIT_RELEASE = _RELEASE_MANIFEST['release']
TOOLKIT_BUILD = _RELEASE_MANIFEST.get('build', TOOLKIT_RELEASE.removeprefix('v') + '.0.0')
MANIFEST_SHA256 = hashlib.sha256(_MANIFEST_BYTES).hexdigest()
SERVER_PATH = str(Path(__file__).resolve())

CENTRAL_DISABLED_TOOLS = frozenset({'stage_evolution','validate_evolution','evolution_status','queue_evolution','cancel_evolution','export_toolkit'})
CENTRAL_EVOLUTION_REASON = 'Central engine is immutable; use verified signed releases and `dev update`.'


TOOLS = [
    {'name':'workspace_overview','description':'Bounded workspace directory overview or filename search. Claude native Read/Glob/Grep remain available; never accesses private Git internals or secrets.',
     'inputSchema':{'type':'object','properties':{'action':{'type':'string','enum':['overview','find']},'relative_path':{'type':'string'},'pattern':{'type':'string'},'max_results':{'type':'integer','minimum':1,'maximum':150}},'additionalProperties':False}},
    {'name':'workspace_diagnostics','description':'Check installed developer toolchain versions, local dependency readiness, explicitly named loopback ports, or stale temporary-file candidates. No install, downloads, or arbitrary commands.',
     'inputSchema':{'type':'object','properties':{'action':{'type':'string','enum':['toolchain','dependencies','ports','maintenance']},'project':{'type':'string'},'ports':{'type':'array','items':{'type':'integer'},'maxItems':20}},'additionalProperties':False}},
    {'name':'workspace_logs','description':'Read bounded tail or matching lines of an existing workspace log/report with conservative credential redaction. No general file editing.',
     'inputSchema':{'type':'object','properties':{'relative_path':{'type':'string'},'pattern':{'type':'string'},'lines':{'type':'integer','minimum':1,'maximum':300}},'required':['relative_path'],'additionalProperties':False}},
    {'name':'workspace_processes','description':'Read-only list of current-user processes whose working directory is inside workspace, and whether Gaston owns a static preview. No process termination.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'workspace_preview','description':'Start, inspect, or stop only a Gaston-owned static localhost preview of an existing index.html. Does not launch application commands or touch unrelated processes.',
     'inputSchema':{'type':'object','properties':{'action':{'type':'string','enum':['start','status','stop']},'relative_path':{'type':'string'},'port':{'type':'integer','minimum':0,'maximum':65535}},'additionalProperties':False}},
    {'name':'workspace_housekeeping','description':'Inspect or delete only old, allowlisted Gaston temporary files; never delete source, dependency caches, sessions, commits, or unknown locks. Cleanup requires explicit user request.',
     'inputSchema':{'type':'object','properties':{'action':{'type':'string','enum':['inspect','cleanup']},'apply':{'type':'boolean'},'requested_by_user':{'type':'string'}},'additionalProperties':False}},
    {'name':'workspace_note','description':'Create or append a scoped Lead Markdown operational note in toolkit-local lead-notes or a known task lead-notes folder. Not arbitrary repository documentation or application code.',
     'inputSchema':{'type':'object','properties':{'name':{'type':'string'},'content':{'type':'string'},'task_id':{'type':'string'},'mode':{'type':'string','enum':['append','create']}},'required':['name','content'],'additionalProperties':False}},
    {'name':'workspace_document','description':'Create, append or make one exact replacement in a developer-requested Markdown/text document under a docs/ subtree. Cannot edit application code, repository root instructions or hidden agent configurations.',
     'inputSchema':{'type':'object','properties':{'relative_path':{'type':'string'},'action':{'type':'string','enum':['create','append','replace_exact']},'text':{'type':'string'},'old_text':{'type':'string'},'requested_by_user':{'type':'string'}},'required':['relative_path','action','text','requested_by_user'],'additionalProperties':False}},
    {'name':'workspace_database','description':'Bounded local PostgreSQL or MySQL diagnostics via the selected SQL client: status, metadata (tables, columns, migration-table discovery, constraints, indexes, estimated statistics), and developer-enabled synthetic fixture count, duplicates and sample. No arbitrary SQL, remote or production databases, writes, or acceptance-test pass claims. Fixture actions need a separately authorized local read-only role and GASTON_DATABASE_ALLOW_FIXTURE_DATA=1.',
     'inputSchema':{'type':'object','properties':{'action':{'type':'string','enum':['status','connectivity','tables','columns','migrations','constraints','indexes','table_stats','count','duplicates','sample']},'schema':{'type':'string'},'table':{'type':'string'},'columns':{'type':'array','items':{'type':'string'},'maxItems':8,'uniqueItems':True},'limit':{'type':'integer','minimum':1,'maximum':50}},'additionalProperties':False}},
    {'name':'git_inspect','description':'Read-only Git status for every workspace repository (including nested repos and unborn branches), with optional bounded diff and Builder-task reported-vs-observed changes. No Git writes, no Codex delegation.',
     'inputSchema':{'type':'object','properties':{'repository':{'type':'string','description':'Optional workspace-relative repository path returned by this tool'},'diff':{'type':'boolean','description':'Return bounded tracked-file diffs (untracked paths listed separately)'},'task_id':{'type':'string','description':'Optional Builder task for changed-path attribution diagnostics'}},'additionalProperties':False}},
    {'name':'git_commit','description':'Create ONE local commit in a selected discovered repository using only explicitly named changed files. Requires an explicit developer request; never automatic, no push/reset/rebase, no arbitrary shell. Refuses existing staged changes.',
     'inputSchema':{'type':'object','properties':{'repository':{'type':'string','description':'Exact workspace-relative Git repository, e.g. sample-backend'},'paths':{'type':'array','items':{'type':'string'},'minItems':1,'maxItems':75,'description':'Exact repository-relative file paths to commit, no directories or globs'},'message':{'type':'string','description':'One-line user-authorized commit message'},'explicit_user_request':{'type':'boolean','description':'True ONLY if developer expressly asked for this Git commit in chat'},'requested_by_user':{'type':'string','description':'Brief verbatim quote of the developer commit request for audit; not independent proof of authorization'}},'required':['repository','paths','message','explicit_user_request','requested_by_user'],'additionalProperties':False}},
    {'name':'finalize_delegated_task','description':'Finalize only after independently reviewing human-verifiable engineering quality and comparing actual behavior against the entire original authorized goal and all criteria, correcting missing or wrong features, and passing every required current-revision application acceptance gate. Reuse task-linked evidence; missing or failing gates prevent completion. documentation_reviews may include __integration__ for a current cross-file impact review; unchanged per-document reviews are reused by content hash. Optionally mark a superseded deletion record.',
     'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'},'reviewed':{'type':'boolean'},'review_notes':{'type':'string','description':'Specific code/deletion review evidence'},'deleted_paths':{'type':'array','items':{'type':'string'},'description':'Builder-reported workspace-relative files confirmed absent after the deletion'},'project':{'type':'string','description':'Discovered Java project if targeted backend tests need to run'},'test_filter':{'type':'string','description':'Real remaining JUnit test selector, e.g. HealthControllerTest,PingControllerTest'},'supersedes_task_id':{'type':'string','description':'Optional earlier verified task replaced by this deletion; only when its entire file set matches deleted_paths'},'documentation_reviews':{'type':'object','additionalProperties':{'type':'string'},'description':'Exact changed or relevant documentation path -> factual review findings. Unchanged documents are reused by content hash; include reserved key __integration__ with a fresh cross-file impact review for the current implementation revision.'},'documentation_gaps':{'type':'array','items':{'type':'string'},'description':'All unresolved material implementation or documentation findings, including missing required updates; [] only after actual review. Resolve in-scope gaps with same-task Builder revision before acceptance. Track genuinely deferred non-blocking work, with owner/checkpoint and rationale; obtain explicit approval for material risk.'}},'required':['task_id','reviewed','review_notes'],'additionalProperties':False}},
    {'name':'delegate_to_builder','description':'Submit one scoped development task to the persistent Builder without closing the Lead chat; report a task ID. Only use for developer-authorized local changes. High-risk changes need explicit human approval outside this tool.',
     'inputSchema':{'type':'object','properties':{'goal':{'type':'string','description':'Complete authorized local implementation instructions'},'acceptance_criteria':{'type':'array','items':{'type':'string'}},'specification_files':{'type':'array','items':{'type':'string'},'description':'Optional existing workspace-relative specification documents; snapshot once for the Builder without repeating their contents'},'risk':{'type':'string','enum':['normal','high'],'description':'Classify the requested operation, not words in the spec; high-risk external/destructive actions are not supported by this local handoff'}},'required':['goal'],'additionalProperties':False}},
    {'name':'request_builder_revision','description':'Engineering Lead directs a focused correction to the same persistent Builder task. Builder edits files only, with no automatic tests or repair loop. Does not stage, commit or stash.',
     'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'},'feedback':{'type':'string','description':'Complete reviewed implementation defects and requested edits'},'specification_files':{'type':'array','items':{'type':'string'},'description':'Optional additional workspace-relative specification documents'},'risk':{'type':'string','enum':['normal','high']}},'required':['task_id','feedback'],'additionalProperties':False}},
    {'name':'verify_delegated_backend_task','description':'Record independent backend test results and code review, reusing current results when available. A backend pass alone never finalizes a task with incomplete required gates. Run other gates and finalize separately.',
     'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'},'project':{'type':'string'},'test_filter':{'type':'string'},'reviewed':{'type':'boolean','description':'True only after independently inspecting the Builder diff and finding no defects'},'review_notes':{'type':'string','description':'Factual independent review findings'},'reviewed_files':{'type':'array','items':{'type':'string'},'description':'Exact workspace-relative implementation files independently inspected by Lead; required if Builder reported blocked after writing code'},'documentation_reviews':{'type':'object','additionalProperties':{'type':'string'},'description':'Exact changed or relevant documentation path -> factual review findings. Unchanged documents are reused by content hash; include reserved key __integration__ with a fresh cross-file impact review for the current implementation revision.'},'documentation_gaps':{'type':'array','items':{'type':'string'},'description':'All unresolved material implementation or documentation findings, including missing required updates; [] only after actual review. Resolve in-scope gaps with same-task Builder revision before acceptance. Track genuinely deferred non-blocking work, with owner/checkpoint and rationale; obtain explicit approval for material risk.'}},'required':['task_id','project','test_filter','reviewed','review_notes'],'additionalProperties':False}},
    {'name':'wait_for_builder','description':'Register ONE completion wait after delegation or revision (up to 100 minutes, covering the Builder deadline). An existing live subscription for the same task is shared, and every attached request receives the actual outcome. If already waiting, continue independent work or let the original subscription finish; do not poll. Check executable independent Lead work first. An explicit call always subscribes to actual Builder completion, even if dependency-ready items remain. The native client may manage its own background execution. If a Codex script cell yields first, resume it with the longest yield_time_ms, not short repeated waits. Never create a Bash watcher, sleep loop or background shell. Do not end with a progress-only response instead of this call. When several Builders work, pass all their IDs in task_ids: the call returns as soon as one finishes, names it in task_id and lists the others in still_to_collect. Does not start tests or repair.',
     'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'},'task_ids':{'type':'array','items':{'type':'string'},'description':'Every Builder task still to be collected; returns the first one that finishes'}},'additionalProperties':False}},
     {'name':'run_task_acceptance_check','description':'Run task-linked tests. Backend and managed API dependency resolution are offline by default. Online dependency access requires explicit approval for this exact check. Scoped Docker is available only through Gaston’s isolated cached-image gateway; host Docker sockets and host networking are never exposed. timeout_seconds controls the bounded check duration (default 600, maximum 3600 for browser checks and 1200 for backend checks). kind=web_verify executes project unit/typecheck/lint/build scripts; kind=web executes browser acceptance with the exact planned test_filter/browser_project when focused; kind=api launches the isolated Spring Boot app and loopback assertions; kind=mobile runs a supported Flutter or declared React Native Android APK and Maestro checks. Missing prerequisites are blocked, never passed. Reuse unchanged evidence.',
      'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'},'kind':{'type':'string','enum':['backend','api','web','web_verify','mobile','flutter_tests','flutter_analyze']},'project':{'type':'string'},'test_filter':{'type':'string'},'browser_project':{'type':'string','description':'Exact configured Playwright project for a task-linked web check'},'local_check':{'type':'string','description':'Exact discovered project-local npm check for web_verify only; omit for all configured checks'},'relative_path':{'type':'string'},'allow_network':{'type':'boolean','description':'Run this backend, API or (native Windows only) browser check without isolation and with network access; requires explicit developer approval'},'explicit_developer_approval':{'type':'boolean','description':'True only after the developer explicitly approved network access for this exact check'},'approval_quote':{'type':'string','description':'Verbatim developer approval; never invent or infer it'},'allow_docker':{'type':'boolean','description':'Use the scoped isolated Docker gateway for cached images only; host Docker sockets and host networking are never exposed'},'docker_approval_quote':{'type':'string','description':'Verbatim approval if requested by the current Lead; do not invent'},'timeout_seconds':{'type':'integer','minimum':1,'maximum':MAX_BROWSER_TIMEOUT_SECONDS,'description':'Bounded verification timeout in seconds (default 600; browser maximum 3600, other checks maximum 1200)'}},'required':['task_id','kind'],'additionalProperties':False}},
    {'name':'task_acceptance_report','description':'Compare real current evidence against the relevant plan. pending_calls contains exact tool names and arguments for missing/failed checks; use those, do not restart passing checks.',
     'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'}},'required':['task_id'],'additionalProperties':False}},
    {'name':'task_verification_plan','description':'Prepare a risk-based test plan from actual Builder changed files and client impacts. Optional unaffected_clients records exact client project paths and factual Lead-inspected endpoint, consumer and shared-contract rationale only for genuinely unrelated clients. Never exclude a client just because its SDK is absent or its files are unchanged. Direct and explicit checks remain mandatory. Optional focused_checks maps selected managed backend/web gate names (including individual web_verify scripts) to exact project, selections and factual impact rationale. Include every affected flow and dependency; do not select unrelated suites. Explicit full/custom and broad high-risk backend gates remain mandatory. Omit either field to reuse its current review; empty object clears it. Reports missing coverage; does not run or pass tests.',
     'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'},'unaffected_clients':{'type':'object','additionalProperties':{'type':'string'},'description':'Exact workspace-relative client project path -> concrete findings demonstrating no affected interface, shared auth, data or runtime behavior.'},'focused_checks':{'type':'object','additionalProperties':{'type':'object','properties':{'project':{'type':'string'},'reason':{'type':'string','description':'Inspected changed behavior, affected flows, selected cases and why remaining suites are unrelated'},'selections':{'type':'array','minItems':1,'maxItems':16,'items':{'type':'object','properties':{'test_filter':{'type':'string'},'browser_project':{'type':'string'},'local_check':{'type':'string'}},'additionalProperties':False}}},'required':['project','reason','selections'],'additionalProperties':False}}},'required':['task_id'],'additionalProperties':False}},
    {'name':'task_metrics','description':'Read actual worker duration, CLI-reported Codex token usage if exposed, and recorded verification evidence. Missing usage remains unknown.',
     'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'}},'required':['task_id'],'additionalProperties':False}},
    {'name':'delegation_status','description':'Read task status as a diagnostic snapshot. Prefer wait_for_builder for waiting rather than repetitive model-driven polling.',
     'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'}},'required':['task_id'],'additionalProperties':False}},
    {'name':'environment_status','description':'Inspect existing Playwright Test, local browser, Android emulators, Maestro and connected devices. No changes.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'browser_diagnose','description':'Attempt to launch the Playwright-managed Chromium headlessly, capture exact failure, no system Chrome or production access.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'run_web_smoke','description':'Run an isolated temporary Playwright counter test; default headless. Set visible=true to show a dedicated browser window for observation on a graphical desktop; clean up temporary fixtures.',
     'inputSchema':{'type':'object','properties':{'visible':{'type':'boolean','description':'Show a dedicated isolated Chromium window for visual debugging (default false). Requires a desktop display.'}},'additionalProperties':False}},
     {'name':'run_project_web_tests','description':'Execute existing Playwright tests using native webServer or an isolated project-owned backend launcher. Optional scoped Docker uses only the isolated cached-image gateway; it never exposes the host Docker socket or host network. For hosted launch scripts, inspect the existing launcher and pass its reviewed read-only fixture and legacy hosted contract in docker_fixture_contract, or reuse an existing gaston-docker-fixtures.json. No application file changes are required for an invocation contract. An explicit hosted_compatibility contract can translate one matching legacy host-mode request into the disposable private relay namespace with fixed or an unambiguously discovered private IPv4 web port; otherwise use scoped virtual ports/private managed-backend relay. Actual host networking is never exposed. Observed Docker contract denials are reported separately from test outcomes. timeout_seconds controls the overall Playwright run (default 600, maximum 3600). Never create or edit application tests.',
      'inputSchema':{'type':'object','properties':{'project':{'type':'string','description':'Web project relative path; required if multiple valid web apps exist'},'visible':{'type':'boolean','description':'Run actual project specs in a headed browser for visual review; default false'},'allow_docker':{'type':'boolean','description':'Use cached local images through Gaston’s scoped isolated Docker gateway'},'docker_approval_quote':{'type':'string','description':'Verbatim approval if requested by the current Lead; do not invent'},'test_filter':{'type':'string','description':'Playwright file regex or title:<regex> for test titles'},'browser_project':{'type':'string','description':'Optional exact Playwright project name'},'timeout_seconds':{'type':'integer','minimum':1,'maximum':MAX_BROWSER_TIMEOUT_SECONDS,'description':'Overall Playwright timeout in seconds (default 600; maximum 3600)'}},'additionalProperties':False}},
    {'name':'start_existing_emulator','description':'Start an already installed Android AVD (not a physical device). Does not install system packages.',
     'inputSchema':{'type':'object','properties':{'name':{'type':'string','description':'Exact name returned by environment_status. Optional when just one AVD exists.'}},'additionalProperties':False}},
    {'name':'finish_mobile_verification','description':'Finish the mobile verification session and shut down only the Android emulator started by this Gaston verification process. Never stop pre-existing devices.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'prepare_builder_dependencies','description':'Before delegating Java work, check or prepare the shared project-local Maven/Gradle cache via a bounded compile-only preflight. Offline by default; authorized online fallback only after explicit developer approval. This is readiness, never task acceptance.',
     'inputSchema':{'type':'object','properties':{'project':{'type':'string','description':'Exact discovered Java build root; optional only when one is found'},'allow_network':{'type':'boolean','description':'Retry online if offline dependencies are missing; requires explicit developer authorization'},'explicit_developer_approval':{'type':'boolean','description':'True only after developer has explicitly approved a dependency download for this project'},'approval_quote':{'type':'string','description':'Actual developer authorization for dependency fetching; do not fabricate'}},'additionalProperties':False}},
     {'name':'run_backend_tests','description':'Independently run bounded Maven/Gradle tests. Dependency resolution is offline by default. Scoped Docker uses only cached images through the isolated gateway. timeout_seconds is the bounded runner timeout (default 600, maximum 1200). Online dependency access requires explicit approval for this exact check.',
      'inputSchema':{'type':'object','properties':{'project':{'type':'string','description':'Relative Java project path (omit if exactly one discovered project)'},'goal':{'type':'string','enum':['test','verify']},'test_filter':{'type':'string','description':'Optional exact Maven/JUnit test selector (e.g. SlugHelperTest)'},'offline':{'type':'boolean','description':'Force offline mode even when network is approved'},'allow_network':{'type':'boolean','description':'Permit dependency downloads for this run; requires explicit developer approval'},'explicit_developer_approval':{'type':'boolean','description':'True only after explicit developer approval for this project/run'},'approval_quote':{'type':'string','description':'Verbatim developer approval; never invent or infer it'},'allow_docker':{'type':'boolean','description':'Use the scoped isolated Docker gateway for cached images only'},'docker_approval_quote':{'type':'string','description':'Verbatim approval if requested by the current Lead; do not invent'},'timeout_seconds':{'type':'integer','minimum':1,'maximum':1200,'description':'Bounded backend timeout in seconds (default 600; maximum 1200)'}},'additionalProperties':False}},
    {'name':'run_http_smoke','description':'Run a real curl HTTP/JSON assertion against a disposable loopback service. No application changes, external hosts or shell access.',
     'inputSchema':{'type':'object','properties':{},'additionalProperties':False}},
    {'name':'run_local_api_checks','description':'Run an existing declarative API assertion suite using curl against AGENTIC_TEST_API_BASE_URL (loopback only). No arbitrary commands.',
     'inputSchema':{'type':'object','properties':{'relative_path':{'type':'string','description':'Existing workspace-relative JSON assertion suite.'}},'required':['relative_path'],'additionalProperties':False}},
    {'name':'run_maestro_tests','description':'Run existing Maestro YAML test flows against a connected Android emulator; no physical or production devices.',
     'inputSchema':{'type':'object','properties':{'relative_path':{'type':'string','description':'Workspace-relative flow file/directory (default .maestro).'}},'additionalProperties':False}},
]


def response(status: str, **fields) -> dict:
    return {'status':status, **fields}


# Provider-independent orchestration, exposed through the same Lead-only server.
_item_schema={'type':'object','properties':{'id':{'type':'string'},'owner':{'type':'string','enum':['lead','builder']},'kind':{'type':'string','enum':['inspect','implement']},'goal':{'type':'string'},'paths':{'type':'array','items':{'type':'string'}},'depends_on':{'type':'array','items':{'type':'string'}},'acceptance_criteria':{'type':'array','items':{'type':'string'}},'requires_idle_workspace':{'type':'boolean','description':'True for runtime/API/browser acceptance or other tasks unsafe during active Builder edits'}},'required':['id','owner','kind','goal'],'additionalProperties':False}
_str={'type':'string'};_strings={'type':'array','items':_str}
def _schema(name,description,properties,required):
    TOOLS.append({'name':name,'description':description,'inputSchema':{'type':'object','properties':properties,'required':required,'additionalProperties':False}})
_schema('run_native_project_tests','Run an existing trusted project test command offline (native argv, no shell expansion) with fresh results and actual passing cases. reports are project-relative JUnit, TRX, Jest or RSpec files, results:<name> for a file the command writes into the private folder {results} (argv --junitxml={results}/unit.xml with reports results:unit.xml), or stdout:go, stdout:cargo, stdout:tap or stdout:minitest. Provider permission applies; not a filesystem sandbox. Task linkage for backend evidence or exact declared native_unit/native_integration full suites; web unit checks are standalone diagnostics; full_suite=true only after confirming full intended test coverage. No browser/device or generic HTTP acceptance inferred; native_integration must exercise actual application behavior. Cached scoped Docker is available. Never pass credentials.',{'project':_str,'argv':_strings,'reports':_strings,'timeout_seconds':{'type':'integer','minimum':1,'maximum':1200},'allow_docker':{'type':'boolean'},'task_id':_str,'kind':{'type':'string','enum':['backend','web_verify','native_unit','native_integration']},'test_filter':_str,'full_suite':{'type':'boolean'}},['project','argv','reports'])
_schema('plan_work','Preserve the full authorized developer request in goal, including every explicit point and constraint. Decompose into small coherent implementation slices and independent Lead inspections, mapping every requested feature to concrete acceptance criteria. Record real dependencies and narrow workspace-relative write paths. Inspection belongs to Lead. Set requires_idle_workspace=true for runtime acceptance and other exclusive checks. Do executable independent work while Builder implements. Avoid a single broad checkpoint delegation.',{'goal':_str,'items':{'type':'array','items':_item_schema}},['goal','items'])
_schema('extend_work_plan','Add concrete newly discovered remediation slices to an unaccepted plan; preserve all existing work and dependencies.',{'plan_id':_str,'items':{'type':'array','items':_item_schema}},['plan_id','items'])
_schema('defer_work_item','Mark an existing pending Lead item as requiring an idle workspace after an actual execution blocker. Does not close the item, alter dependencies or mark evidence passed.',{'plan_id':_str,'item_id':_str,'reason':_str},['plan_id','item_id','reason'])
_schema('supersede_work_item','Retire a pending or stopped unaccepted obsolete item with an auditable replacement and reason. Preserve partial edits, task history and unresolved review paths. Rewire pending dependents; never mark old work done.',{'plan_id':_str,'item_id':_str,'replacement_item_id':_str,'reason':_str},['plan_id','item_id','replacement_item_id','reason'])
_schema('explore_web_application','Use the actual local Vite or static web application like a person: open every page it can reach, then click, type unusual values, go back and reload by chance, on desktop and phone widths. Reports unhandled and console errors, server failures, broken links and pictures, programming values in text, empty or frozen pages, sideways scrolling, typed text that runs as code, changes sent twice and pages that disappeared, each with the shortest steps found and a picture. Repeats earlier problems first. Needs no test code. Uses the isolated backend if configured; without one, changes are not sent. Also renews the map of pages and controls that the Builder receives. Run it on finished screens.',{'project':_str,'routes':{**_strings,'maxItems':8},'seconds':{'type':'integer','minimum':15,'maximum':600,'description':'Default 60. Use more for a large application.'},'seed':{'type':'integer','minimum':0,'description':'Repeat an earlier run.'},'visible':{'type':'boolean'}},['project'])
_schema('inspect_web_application','Launch the actual local Vite or standalone static HTML application and associated isolated backend if configured; capture private screenshots at responsive widths, with layout and optional axe diagnostics and project-owned authentication/state fixture. Use full_page for full-page captures. Also films and measures motion while opening and scrolling, with normal and reduced motion. Inspect actual images and motion frames; capture success does not establish UI quality or formal E2E acceptance. No user environment exports or application dependency installs.',{'project':_str,'routes':_strings,'widths':{'type':'array','items':{'type':'integer'}},'height':{'type':'integer'},'visible':{'type':'boolean'},'full_page':{'type':'boolean'}},['project'])
_schema('verification_reservation_status','Inspect the current managed verification reservation and process ownership; do not poll repeatedly.',{},[])
_schema('recover_verification_reservation','Clear an interrupted reservation only after developer explicitly confirms all owned test processes have terminated. Never terminate arbitrary processes or mark evidence passed.',{'developer_confirmed':{'type':'boolean'}},['developer_confirmed'])
_schema('work_plan_usage','Show observed per-slice and checkpoint usage, handoff bytes, corrections, tests and provider interruptions. Missing usage remains unknown.',{'plan_id':_str},['plan_id'])
_schema('work_plan_status','Return compact plan state with dependency_ready, executable and execution_blockers. Only executable independent Lead work can run concurrently; detailed=true returns full goals, criteria and evidence when necessary. Do not repeatedly poll live jobs.',{'plan_id':_str,'detailed':{'type':'boolean'}},['plan_id'])
_schema('inspect_workspace_files','Batch concurrent read-only checks for explicit files; returns existence, SHA256, matching line numbers for optional literal contains; no model calls. Read relevant source using native tools before interpretation.',{'files':{'type':'array','items':{'type':'object','properties':{'path':_str,'contains':_str},'required':['path'],'additionalProperties':False}}},['files'])
_schema('record_lead_inspection','Record independent Lead evidence (exact files, findings, decisions and gaps) for an inspection item; do not delegate inspection to Builder.',{'plan_id':_str,'item_id':_str,'evidence':_str,'followup_items':{'type':'array','items':_item_schema,'description':'Required for newly discovered implementation gaps not already planned; add specific remediation work now'}},['plan_id','item_id','evidence'])
_schema('start_lead_implementation','Open a small Lead-owned local implementation/test setup slice, no Builder. Use plan_id/item_id or goal, exact paths and acceptance_criteria. Use only authorized development scope.',{'plan_id':_str,'item_id':_str,'goal':_str,'paths':_strings,'acceptance_criteria':_strings},[])
_edit_schema={'type':'object','properties':{'path':_str,'before_sha256':{'type':['string','null'],'description':'Hash from latest inspection; repeat the same original hash for all replacements in a file; null only for a new file'},'content':_str,'old_text':_str,'new_text':_str,'variable':_str,'value':{'type':'string','description':'Only for local_configuration: exact single-token value already supplied by the developer; do not request or echo secrets.'}},'required':['path'],'additionalProperties':False}
_schema('take_over_builder_task','Take over a narrow existing Builder bug when the Lead judges it beneficial. Record findings and explicit local repair paths; only when Builder is stopped. No additional model invocation.',{'task_id':_str,'reason':_str,'paths':_strings},['task_id','reason','paths'])
_schema('lead_edit_files','Optional CAS edit helper for local source/tests. Prefer normal native editors; Gaston captures actual scoped Lead changes at completion. For small Lead-owned implementation or a justified correction takeover use purpose=implementation. Batch related edits, including multiple entries for the same path with the same original SHA256 and unique non-overlapping old_text/new_text pairs. All pairs match the original file, not earlier replacements. Full content must stand alone for its path. No production writes. For one explicitly authorized local environment entry, purpose=local_configuration needs no implementation task and accepts exactly one edit with path, variable and value already supplied in a genuine developer message. If the developer already authorized this exact entry, set explicit_developer_approval=true immediately, including earlier authorization; no extra question, quote, task or transcript replay is required. If authorization is actually missing, ask a normal secret-free question and accept any clear affirmative reply. Only an ignored untracked .env.local, no overwrite, no secret in Gaston result or task ledger. Native provider history may retain tool inputs. Ordinary changes recorded against task; verification still required.',{'task_id':_str,'purpose':{'type':'string','enum':['test_setup','implementation','local_configuration']},'edits':{'type':'array','items':_edit_schema},'explicit_developer_approval':{'type':'boolean','description':'Only for local_configuration: enrolled Lead attests actual developer authorization for this exact entry, including prior consent'},'approval_quote':{'type':'string','description':'Deprecated optional compatibility field for local_configuration; no exact phrase or quote is required'}},['purpose','edits'])
_schema('complete_lead_implementation','Finish Lead-owned implementation or takeover after actual edits; marks awaiting independent review, not verified.',{'task_id':_str,'summary':_str},['task_id','summary'])
_ui_review_schema={'type':'object','properties':{
    'change':{'type':'string','enum':['new_or_redesigned','small_change','no_visual_change'],'description':'new_or_redesigned needs a recorded design direction and quality; no_visual_change needs only reason'},
    'reason':{'type':'string','description':'For no_visual_change: why nothing looks different'},
    'quality':{'type':'object','description':'How good the screens look, judged apart from defects, against the direction from record_ui_design','properties':{
        'verdict':{'type':'string','enum':['meets_direction','below_direction']},
        'comparison':{'type':'string','description':'The screens next to the direction and its reference products'},
        'icons':_str,'controls':_str,'imagery_and_charts':_str,'motion':{'type':'string','description':'What moves, seen in motion or in frames, and whether it helps; or why nothing should move'},
        'weakest':{'type':'array','minItems':3,'items':{'type':'object','properties':{'point':_str,'decision':{'type':'string','enum':['send_back','keep']},'reason':_str},'required':['point','decision','reason'],'additionalProperties':False}}},
        'required':['verdict','comparison','icons','controls','imagery_and_charts','motion','weakest'],'additionalProperties':False},
    'surfaces':{'type':'array','items':{'type':'object','properties':{
        'surface':_str,'state':_str,'viewport':_str,'observations':_str,
        'evidence':{**_strings,'description':'Paths of pictures inside the workspace. inspect_web_application saves them there; copy pictures taken elsewhere to local/visual-inspections/ in the private Gaston folder of the project first'},'evidence_gap':_str},'required':['surface','state','viewport','observations'],'additionalProperties':False}},
    'findings':{'type':'array','items':{'type':'object','properties':{
        'surface':_str,'severity':{'type':'string','enum':['material','minor']},'observed':_str,'expected':_str},
        'required':['surface','severity','observed','expected'],'additionalProperties':False}}},
    'required':['change'],'additionalProperties':False}
_quality_notes={'type':'object','properties':{k:_str for k in code_quality.DIMENSIONS},'required':list(code_quality.DIMENSIONS),'additionalProperties':False}
_code_review_fields={'reviews':{'type':'object','additionalProperties':{'anyOf':[_quality_notes,_str]}},'review_summary':_str,'reviewed_paths':_strings,'findings':_strings,'resolution':_str}
_open_points_schema={'type':'object','description':'Decision for each open point that wait_for_builder or a refusal lists, by its id. Have it finished first.','additionalProperties':{'type':'object','properties':{'result':{'type':'string','enum':['done','fine','left_open']},'note':_str,'proof':_strings},'required':['result'],'additionalProperties':False}}
_requirements_schema={'type':'object','description':'Proof for each acceptance criterion, by its number in task_acceptance_report. proof: "test file::test name" or the name of a passing test. seen: what you observed, only when no test can show it.','additionalProperties':{'type':'object','properties':{'proof':_strings,'seen':_str},'additionalProperties':False}}
_schema('review_work_slice','After reading every changed file, supply code_review, documentation_reviews (one entry for each changed document, plus __integration__ when there are any) and documentation_gaps (open problems, or []) in this one call, instead of separate task_code_review and record_code_review calls. A refusal names everything that is still missing. Record independent implementation and document review so dependent slices can proceed. Optional development checks are useful for diagnosis, but missing interim test receipts do not block review. Resolve known current failures and material engineering/readability findings; return concrete implementation corrections to Builder. No test or release pass is inferred. Verify the relevant combined work once implementation is complete. When the task changes screens, ui_review is required: change, the observed surfaces with screenshots or an explicit gap, findings, and for new or redesigned screens the quality judgement.',{'task_id':_str,'review_notes':_str,'documentation_reviews':{'type':'object','additionalProperties':_str},'documentation_gaps':_strings,'open_points':_open_points_schema,'ui_review':_ui_review_schema,'code_review':{'type':'object','description':'Independent source review of the files listed by wait_for_builder, recorded with this call under the record_code_review rules.','properties':_code_review_fields,'required':['findings'],'additionalProperties':False}},['task_id','review_notes'])
_schema('record_ui_design','Read or merge project-specific established visual decisions into Gaston private working context. Use existing design tokens/components and approved decisions; omit decisions to read; before a direction is settled this also deals starting points for a new design. A design direction for new screens has decisions named audience, references, signature (the one thing people will remember), typography, colour, icons and motion, and where they matter depth, imagery and charts. Never copy secrets or modify authoritative briefs. Each source explains the approved requirement or canonical source/component.',{'project':_str,'decisions':{'type':'object','additionalProperties':{'type':'object','properties':{'rule':_str,'source':_str},'required':['rule','source'],'additionalProperties':False}}},['project'])
_schema('prepare_checkpoint_acceptance','After all planned inspections and implementation slices are reviewed, prepare one integrated verification task. Inspect current pending_calls and execute only missing, failed or affected checks. No extra Builder or test run in this call.',{'plan_id':_str},['plan_id'])
# Final checkpoint can record the same current-surface visual attestation.
for _entry in TOOLS:
    if _entry['name']=='finalize_delegated_task':
        _entry['inputSchema']['properties'].update(ui_review=_ui_review_schema,open_points=_open_points_schema,requirements=_requirements_schema)
        _entry['description'] += ' Every requirement needs proof: a test that passed, or what you observed when no test can show it. When screens changed, supply a current ui_review; material findings and points to send back require correction.'
# Evidence-backed local learning and isolated toolkit evolution.
_schema('learning_report','Refresh local evidence signals and observed token usage from executed tasks. No extra model calls, no speculative savings. Inspect causes before proposing corrections.',{},[])
_schema('record_engineering_lesson','Record deduplicated evidence-backed prevention after a finalized project task or a validated toolkit candidate. Keep project facts local; never record secrets. Not a permission or policy override.',{'trigger':_str,'cause':_str,'prevention':_str,'evidence':_str,'scope':{'type':'string','enum':['project','toolkit']},'candidate_id':_str},['trigger','cause','prevention','evidence'])
_schema('code_health','Read-only advisory static hints: Python and Java dead-code candidates, complexity and difficult-logic comment review (Python/brace languages), historical release documents. No automatic deletion or quality score. Inspect runtime usage and actual code.',{'relative_path':_str,'max_files':{'type':'integer'}},[])
_schema('task_code_review','List exact changed source files requiring independent Lead review, and current revision status. Inspect each actual file (including tests and deletion effects); static hints do not replace semantic review.',{'task_id':_str},['task_id'])
_schema('prepare_performance_tools','Reuse native k6, or install the pinned checksum-verified official Grafana release asset privately in this project. No global package changes, telemetry or test traffic. A missing tool returns a concrete approval question; present it and pass only the genuine developer approval quote. No automatic download.',{'explicit_developer_approval':{'type':'boolean'},'approval_quote':_str},[])
_schema('performance_environment','Discover optional performance executables and configured database. No benchmark or server capacity is inferred.',{},[])
_schema('estimate_capacity_workload','Convert peak active users and requests per active user per minute into estimated RPS and explicit headroom. Model only; not measured capacity or a hosting price.',{'peak_active_users':{'type':'integer','minimum':1},'requests_per_user_minute':{'type':'number','exclusiveMinimum':0},'headroom_percent':{'type':'number','minimum':0,'maximum':400}},['peak_active_users','requests_per_user_minute','headroom_percent'])
_schema('run_performance_benchmark','Run a bounded, explicitly authorized k6 read-only benchmark against an already running isolated literal loopback origin. Confirm target and downstream isolation, representative fixture and explicit request budget; never target production. Provide RPS stages, per-route expected 2xx statuses, p95/p99 and error thresholds, optional explicit resource process IDs. Private evidence only; not task acceptance or production capacity. Project-native suites required for writes, authenticated workflows or larger workloads.',{
 'project':_str,'target':_str,'routes':{'type':'array','items':{'type':'object','properties':{'path':_str,'method':{'type':'string','enum':['GET','HEAD']},'weight':{'type':'integer'},'expected_status':{'type':'integer'}},'required':['path'],'additionalProperties':False},'minItems':1,'maxItems':20},
 'stages':{'type':'array','items':{'type':'object','properties':{'rps':{'type':'integer'},'seconds':{'type':'integer'}},'required':['rps','seconds'],'additionalProperties':False},'minItems':1,'maxItems':12},
 'max_vus':{'type':'integer','minimum':1,'maximum':2000},'p95_ms':{'type':'number'},'p99_ms':{'type':'number'},'error_percent':{'type':'number'},'isolated_target_confirmed':{'type':'boolean'},'request_budget':{'type':'integer','minimum':1,'maximum':1000000},'resource_pids':{'type':'array','items':{'type':'integer'},'maxItems':12},'context':{'type':'object','properties':{'build':_str,'target_environment':_str,'dataset':_str,'workload':_str},'required':['build','target_environment','dataset','workload'],'additionalProperties':False}},['project','target','routes','stages','max_vus','p95_ms','p99_ms','error_percent','isolated_target_confirmed','request_budget'])
_schema('compare_performance_benchmarks','Compare private completed performance receipts only when recorded workload, environment, dataset, generator and scenario match. No implied statistical significance, guaranteed capacity or cost estimate.',{'baseline_id':_str,'candidate_id':_str},['baseline_id','candidate_id'])
_schema('record_code_review','Record actual independent review of changed files. Use one concise factual note per file or one consolidated review_summary with reviewed_paths. Legacy four-dimension records also work. Address architecture, correctness, security and maintainability where relevant; evaluate human-verifiable names, control flow, justified abstractions, business rules, meaningful tests and natural product copy. Cite concrete defects and list unresolved material findings; distinguish subjective preferences. Byte-identical reviewed files can be reused after corrections.',{'task_id':_str,**_code_review_fields},['task_id','findings'])
_evo_edit={'type':'object','properties':{'path':_str,'before_sha256':{'type':['string','null']},'content':{'type':['string','null'],'description':'Full new file text; null removes an existing manifest-owned toolkit file'},'replacements':{'type':'array','items':{'type':'object','properties':{'old_text':_str,'new_text':_str},'required':['old_text','new_text'],'additionalProperties':False},'description':'Ordered unique exact text replacements against the hash-verified existing file; use instead of content'}},'required':['path','before_sha256'],'oneOf':[{'required':['content']},{'required':['replacements']}],'additionalProperties':False}
_schema('stage_evolution','Stage a toolkit-only improvement without editing live files. Use exact current SHA256, concrete root cause, and a new unittest regression. Prefer small exact replacements over full-file text for existing files; fix all affected call sites. For bugs reproduce a failure on the old source and pass on the candidate; no baseline test weakening. Review candidate source and regression with the four quality dimensions first. Protected recovery/validation files require a manual release.',{'title':_str,'root_cause':_str,'edits':{'type':'array','items':_evo_edit},'regression_test':_str,'kind':{'type':'string','enum':['bug','improvement']},'expected_benefit':_str,'incident_id':_str,'source_reviews':{'type':'object','additionalProperties':_quality_notes,'description':'Exact edited source paths plus key regression_test: clarity, difficult_logic, maintainability and correctness. Resolve material findings before staging.'}},['title','root_cause','edits','regression_test','source_reviews'])
_schema('validate_evolution','Run real baseline reproduction, candidate regression, unchanged full compatibility suites, package audit, and startup checks in disposable copies. Executes trusted local candidate code; provider-native approval applies. Not an OS sandbox; no provider credentials inherited. Long-running, register one wait; inspect failure logs.',{'candidate_id':_str},['candidate_id'])
_schema('runtime_recovery_status','Inspect Builder launch prerequisites, native recovery and durable toolkit repair incidents. Serena is required during fresh setup; a later outage is not a Builder runtime blocker. Recover only proven abandoned worker records. No model call, process termination or task restart.',{},[])
_schema('resume_builder','Resume an interrupted Builder task with original specification and correction count, or continue current fully answered Builder clarifications within the already authorized task. Resume a Builder whose worker stopped unexpectedly right away. After a provider quota stop, resume when the developer asks; the scheduled quota callback must pass approved recovery_token. Never restart cancelled or live work.',{'task_id':_str,'recovery_token':_str},['task_id'])
_schema('quota_recovery_decision','ONLY after asking developer whether to schedule one-time recovery for the current quota interruption. Record explicit yes/no; if approved provide verified future timezone-aware ISO retry timestamp. On approval schedules exactly one local deterministic Builder-only wakeup; no provider-native cron or Lead fork.',{'task_id':_str,'approved':{'type':'boolean'},'user_request':_str,'retry_at':_str},['task_id','approved','user_request'])
_schema('record_quota_recovery_job','Legacy record lookup only; new recoveries are scheduled directly by quota_recovery_decision. Never create a provider-native job.',{'task_id':_str,'recovery_token':_str,'job_id':_str},['task_id','recovery_token','job_id'])
_schema('declare_review_only_documents','Before verification, declare exact scoped docs/*.md or .rst prose paths inspected as not read by application/build/tests or requirements. Only these paths may retain backend/source review evidence after an editorial change. Other docs and all API checks remain strict.',{'task_id':_str,'paths':_strings,'reason':_str},['task_id','paths','reason'])
_schema('extend_task_scope','Extend an inactive task and its plan item with exact necessary local paths; journal reason and check conflicting task ownership. Does not approve edits or clear findings.',{'task_id':_str,'paths':_strings,'reason':_str},['task_id','paths','reason'])
_schema('resolve_builder_questions','Respond to every recorded clarification with explicit inspected answers. If code was blocked only by unanswered intent but independently inspected implementation is already complete, provide implementation_complete and completion_evidence. Never waive scope, compilation, interruption or unfinished work. Review and tests remain required.',{'task_id':_str,'answers':{'type':'object','additionalProperties':_str},'implementation_complete':{'type':'boolean'},'completion_evidence':_str},['task_id','answers'])
_schema('reconcile_builder_scope','Classify every pending observed/reported path after independent inspection. Independently attributed Builder changes extend task scope in the same operation; external changes require factual provenance; no automatic attribution, rollback or acceptance.',{'task_id':_str,'decisions':{'type':'object','additionalProperties':{'type':'object','properties':{'attribution':{'type':'string','enum':['builder','external']},'evidence':_str},'required':['attribution','evidence'],'additionalProperties':False}}},['task_id','decisions'])
_schema('abandon_empty_lead_task','Retire an unverified Lead implementation with no remaining scoped edits, including a cancelled and reverted task. Verify the rollback against Git and original edit evidence. For historical or legacy tasks, first obtain explicit developer confirmation of cancellation and rollback; never set developer_confirmed=true by inference. Preserve history and reopen the plan item, not acceptance. No files are removed.',{'task_id':_str,'reason':_str,'developer_confirmed':{'type':'boolean'}},['task_id','reason'])
_schema('acceptance_evidence_detail','Retrieve exact saved acceptance evidence by task/check ID; detailed logs remain local and are returned only on explicit request, bounded.',{'task_id':_str,'check_id':_str,'include_logs':{'type':'boolean'}},['task_id','check_id'])
_schema('project_roadmap_status','Read registered developer-owned project context sources, optional structured roadmap or discovery candidates. No fixed filename or workflow is assumed.',{},[])
_schema('register_project_context_sources','Approve existing project documents, at any safe workspace-relative text paths, as durable context for Lead startup and compaction. No document is changed. Provide current registry SHA256 when replacing an approved source list.',{'paths':_strings,'developer_confirmed':{'type':'boolean'},'expected_sha256':{'type':['string','null']}},['paths','developer_confirmed'])
_milestone={'type':'object','properties':{'id':_str,'title':_str,'scope':_str,'status':{'type':'string','enum':['planned','in_progress','completed','deferred']},'source':_str},'required':['id','title','scope','status','source'],'additionalProperties':False}
_decision={'type':'object','properties':{'id':_str,'text':_str,'source':_str},'required':['id','text','source'],'additionalProperties':False}
_schema('record_project_roadmap','Save only explicitly developer-approved future milestone titles, scopes and decisions to project-owned docs/PROJECT_ROADMAP.json. On updates provide the exact previous SHA256. Do not infer absent roadmap items from a checkpoint summary.',
        {'milestones':{'type':'array','items':_milestone},'approved_decisions':{'type':'array','items':_decision},'next_milestone_id':_str,'developer_confirmed':{'type':'boolean'},'expected_sha256':{'type':['string','null']}},
        ['milestones','approved_decisions','next_milestone_id','developer_confirmed'])
_schema('lead_context_budget','Read native Lead context and counters at a natural checkpoint. No new model call or conversation deletion.',{},[])
_schema('checkpoint_lead_context','Persist factual decisions, next steps and exact task/plan IDs once at a natural checkpoint. Safe idle rollover is eligible only above context budget, without active work or newer developer messages. Do not record secrets.',{'summary':_str,'decisions':_strings,'next_steps':_strings,'task_ids':_strings,'plan_ids':_strings,'safe_to_rotate':{'type':'boolean'},'continue_work':{'type':'boolean','description':'Defaults to continuing current unfinished authorized plan; false only for explicit developer pause or concrete unresolved blocker, with stop_reason'},'stop_reason':{'type':'string','description':'Required if continue_work=false: exact developer pause or actual unresolved blocker, never context size or milestone completion alone'}},['summary','decisions','next_steps','task_ids','plan_ids','safe_to_rotate'])
_schema('evolution_status','Show local improvement candidates, actual test outcomes and queued activation/rollback; current toolkit stays unchanged during active work.',{},[])
_schema('queue_evolution','Queue one validated candidate or rollback of latest applied candidate for an idle ./dev startup. Ordinary helper fixes activate after validation; runtime/policy changes require actual developer confirmation at startup. No live writes, no Git changes.',{'candidate_id':_str,'rollback':{'type':'boolean'}},['candidate_id'])
_schema('cancel_evolution','Cancel pending activation or rollback without changing installed toolkit.',{},[])
_schema('export_toolkit','On developer request export the exact manifest-owned installed toolkit to a local root-layout ZIP. Never include private task/learning state; review source for project-specific content before sharing. No publication.',{},[])
_schema('request_docker_approval','Legacy compatibility: isolated Docker checks are available to the enrolled Lead without per-run approval. Returns the validated proposed scope without running tests. Internet access is not included.',
        {'checks':{'type':'array','minItems':1,'maxItems':16,'items':{'type':'object','additionalProperties':False,
            'properties':{'operation':{'type':'string','enum':['backend_test','browser_test','task_backend','task_api','task_web']},
                          'project':_str,'task_id':{'type':['string','null']},'goal':{'type':'string','enum':['test','verify','managed_api','browser']},
                          'test_filter':{'type':['string','null']}},
            'required':['operation','project','goal']}}},['checks'])
_schema('explain_test_changes','Record why tests that passed before this work no longer run, only when they were removed or renamed on purpose. Name each test exactly as the comparison lists it. Never use it for a test that was skipped, disabled or deleted to get a passing result; restore that test instead.',
        {'task_id':_str,'tests':_strings,'reason':_str},['task_id','tests','reason'])
_schema('accept_without_check','Ask the developer whether to accept this work without a check that cannot be completed, such as browser tests for a library with no page. First try to set the check up. Call without developer_reply to get the exact question, show it and end your turn. Then call again with their verbatim reply. Only the developer can agree. ask_again=true restores the check.',
        {'task_id':_str,'gates':_strings,'reason':{'type':'string','description':'One plain sentence for the developer'},'developer_reply':_str,
         'remember':{'type':'boolean','description':'True only if the developer asked not to be asked again in this project'},'ask_again':{'type':'boolean'}},['task_id','gates'])
_schema('request_network_approval','Prepare a human-readable request for explicit Internet permission for specific project checks. Present approval_prompt verbatim to the developer; interpret their actual natural-language response. For a genuinely affirmative response pass its verbatim text in approval_quote and explicit_developer_approval=true. Never treat silence, refusal or unrelated text as consent. Permission is scoped to the listed checks and current developer reply, including justified retries. Approved checks run without isolation. Browser checks (task_web, goal browser) accept this only on native Windows, which has no isolated worker.',
        {'checks':{'type':'array','minItems':1,'maxItems':32,'items':{'type':'object','additionalProperties':False,
            'properties':{'operation':{'type':'string','enum':['backend_test','task_backend','task_api','task_web','prepare_dependencies']},
                          'project':_str,'task_id':{'type':['string','null']},'goal':{'type':'string','enum':['test','verify','managed_api','browser','test-compile']},
                          'test_filter':{'type':['string','null']}},
            'required':['operation','project','goal']}}},['checks'])
for _tool in TOOLS:
    if _tool['name']=='delegate_to_builder':
        _tool['description']='Delegate ONE narrow implementation slice after Lead preflight; use plan_id/item_id for substantial work or exact paths and criteria for a single small Builder task. Several Builders can work at once when their items are in different applications and neither needs the other first: work_plan_status lists them in builders_can_start_together, and each gets its own call. Two items in one application run one after the other. Lead owns investigations, test setup, small changes and review. Do not hand off a whole multi-part checkpoint. Continue independent Lead work concurrently.'
        _tool['inputSchema']['properties'].update(plan_id=_str,item_id=_str,paths=_strings,preflight={'type':'string','description':'Specific Lead-inspected files, decisions, constraints and existing test/runner contracts; identify independent work to retain'})
        _tool['inputSchema']['required']=['goal','preflight']
    if _tool['name'] in ('run_backend_tests','run_task_acceptance_check','run_project_web_tests'):
        _tool['description'] += ' For Docker-dependent checks use allow_docker=true directly in the enrolled Lead session. Scoped cached disposable local fixtures are an ordinary test capability, not Internet approval. No host socket or image pulls. Reuse existing project tests and retry within scope without asking the developer again.'
        _tool['inputSchema']['properties'].update(
            allow_docker={'type':'boolean','description':'Use isolated local Docker for this exact run; default false'},
            docker_approval_quote={'type':'string','description':'Legacy compatibility field; omit for ordinary isolated Docker runs by an enrolled Lead'})
    if _tool['name'] in ('run_project_web_tests','run_task_acceptance_check'):
        _tool['inputSchema']['properties']['docker_fixture_contract']={'type':'object','description':'Optional reviewed fixture contract for this scoped browser invocation; same folders/files/hosted_compatibility structure as gaston-docker-fixtures.json. Invocation-only fixture items can set source_root=workspace and snapshot_at=container_create for real generated assets. Hosted web_port can be auto for a single private listener. Inspect the existing launcher; do not guess values or expose secrets. No project file is created.'}
    if _tool['name'] in ('run_project_web_tests','run_backend_tests'):
        _tool['inputSchema']['properties']['task_id']={'type':'string','description':'Optional current acceptance task; record this actual execution directly without a second task-linked test run'}
        _tool['description']+=' Supply the current acceptance task_id when useful; the same execution becomes task evidence, including scoped Docker. Without task_id, eligible isolated receipts can be reused later.'
    if _tool['name']=='run_project_web_tests':
        _tool['inputSchema']['properties'].update(test_filter={'type':'string','description':'Optional Playwright spec/file regex, or title:<regex> to match test titles using --grep. Omit for full suite.'},
            browser_project={'type':'string','description':'Optional configured Playwright project name'},timeout_seconds={'type':'integer','minimum':1,'maximum':MAX_BROWSER_TIMEOUT_SECONDS})
    if _tool['name']=='run_backend_tests':
        _tool['inputSchema']['properties']['timeout_seconds']={'type':'integer','minimum':1,'maximum':1200,
            'description':'Optional backend test timeout; default 600 seconds. Use a larger budget for real integration suites.'}
    if _tool['name']=='run_task_acceptance_check':
        _tool['inputSchema']['properties']['force']={'type':'boolean','description':'Intentional fresh execution instead of reusing matching actual verification evidence'}
    if _tool['name']=='request_builder_revision':
        _tool['description']='Send one root-cause-based focused correction delta; the Lead decides whether another targeted correction or takeover is justified. For failure_kind=test_fixture, supply exact builder_test_paths for implementation self-tests previously edited by the Builder. Lead-owned independent acceptance fixtures remain Lead-owned. Do not change a Builder-authored test locally just to bypass this distinction. Quota/interruption resumes do not consume a correction round. Environment diagnosis belongs to Lead.'
        _tool['inputSchema']['properties'].update(failure_kind={'type':'string','enum':['implementation','architecture','specification','test_fixture','environment','regression']},root_cause=_str,reproduction=_str,builder_test_paths={'type':'array','items':_str,'description':'For test_fixture only: exact workspace-relative Builder-authored implementation test files to correct; must have prior reported and observed Builder change evidence, not Lead-owned independent acceptance edits.'})

# Fixed, versioned list. Adding a tool is a new permission decision, not an
# automatic consequence of upgrading Gaston. Never approve an entire server.
MCP_READ_ONLY_TOOLS = frozenset({
    'git_inspect','workspace_overview','workspace_logs','workspace_processes','inspect_workspace_files',
})
OFFLINE_MCP_ALIASES = {
    'run_backend_tests_offline':'run_backend_tests',
    'prepare_builder_dependencies_offline':'prepare_builder_dependencies',
    'run_task_acceptance_check_offline':'run_task_acceptance_check',
}
CODEX_ROUTINE_TOOLS_V1 = MCP_READ_ONLY_TOOLS | frozenset({
    'workspace_diagnostics','workspace_note','environment_status','plan_work',
    'extend_work_plan','defer_work_item','work_plan_status','work_plan_usage',
    'record_lead_inspection','start_lead_implementation','complete_lead_implementation',
    'delegate_to_builder','request_builder_revision','wait_for_builder','delegation_status',
    'task_metrics','task_verification_plan','task_acceptance_report','task_code_review',
    'record_code_review','review_work_slice','prepare_checkpoint_acceptance',
    'verification_reservation_status','project_roadmap_status','lead_context_budget',
    'checkpoint_lead_context','run_web_smoke','run_http_smoke',
    'run_backend_tests_offline','prepare_builder_dependencies_offline','run_task_acceptance_check_offline',
})

# Network-capable originals keep native approval. These aliases share their
# implementation but cannot receive any network-consent parameters.
import copy as _copy
for _alias,_target in OFFLINE_MCP_ALIASES.items():
    _entry=_copy.deepcopy(next(t for t in TOOLS if t['name']==_target))
    _entry['name']=_alias
    _entry['description']='Routine OFFLINE local verification; no Internet permission can be supplied. '+_entry['description']
    _props=_entry['inputSchema']['properties']
    for _key in ('allow_network','explicit_developer_approval','approval_quote','offline'):
        _props.pop(_key,None)
    if _alias=='run_task_acceptance_check_offline':
        _entry['description']='JAVA BACKEND AND MANAGED API ONLY. For web/browser/web_verify or mobile use run_task_acceptance_check. '+_entry['description']
        _props['kind']['enum']=['backend','api']
        _props.pop('docker_fixture_contract',None)
    _entry['inputSchema']['additionalProperties']=False
    TOOLS.append(_entry)


def _offline_mcp_args(name,args):
    schema=next(t['inputSchema'] for t in TOOLS if t['name']==name)
    if not isinstance(args,dict) or set(args)-set(schema['properties']):
        raise ValueError('Offline tool accepts only its declared local verification arguments')
    if name=='run_task_acceptance_check_offline' and args.get('kind') not in ('backend','api'):
        raise ValueError('Use run_task_acceptance_check for web, web_verify and mobile; this offline alias is limited to backend and API')
    args={**args,'allow_network':False,'explicit_developer_approval':False,'approval_quote':''}
    if name=='run_backend_tests_offline':args['offline']=True
    return args


_VERIFICATION_CANCEL = ContextVar('verification_cancel', default=None)
_VERIFICATION_JOB = ContextVar('verification_job', default=None)


def execute(argv, *, cwd=None, env=None, timeout=60, output_limit=9000):
    try:
        from platform_compat import prepare_subprocess, resolve_flutter, run_verification_process
        cwd = Path(cwd or ROOT)
        argv = list(argv)
        if argv and argv[0] == 'flutter':
            argv[0] = resolve_flutter(cwd, workspace=ROOT)
        argv, env, _ = prepare_subprocess(argv, env)
        job_name = _VERIFICATION_JOB.get()
        if job_name:
            import verification_coordination as coordination
            coordination.begin_windows_command(ROOT,job_name)
        result = run_verification_process(argv, cwd=cwd, env=env, timeout=timeout,
                                          output_limit=output_limit, cancel_event=_VERIFICATION_CANCEL.get(),
                                          job_name=job_name,log_dir=LOCAL/'verification-logs')
        if isinstance(result.get('log_path'),str):
            try:result['log_path']=Path(result['log_path']).resolve().relative_to(ROOT.resolve()).as_posix()
            except (OSError,ValueError):result.pop('log_path',None)
        if job_name and result.get('owned_processes_terminated') is True:
            coordination.confirm_windows_cleanup(ROOT,job_name)
        return result
    except (OSError, ValueError, RuntimeError) as exc:
        return {'exit_code':None, 'reason':'execution_failed', 'stderr':str(exc)[-1000:]}


_DEFAULT_EXECUTE = execute


def _execute_browser(argv, *, cwd, env, timeout):
    """Use the owned process-group runner in production, retaining Lead test injection."""
    if execute is not _DEFAULT_EXECUTE:
        return execute(argv,cwd=cwd,env=env,timeout=timeout)
    import web_acceptance
    result=web_acceptance.execute_owned(argv,cwd=cwd,env=env,timeout=timeout,log_dir=LOCAL/'verification-logs')
    if isinstance(result.get('log_path'),str):
        try:result['log_path']=Path(result['log_path']).resolve().relative_to(ROOT.resolve()).as_posix()
        except (OSError,ValueError):result.pop('log_path',None)
    return result


def sdk_tool(name):
    executable = name + '.exe' if os.name == 'nt' else name
    for key in ('ANDROID_HOME','ANDROID_SDK_ROOT'):
        sdk = os.environ.get(key)
        if sdk:
            candidate = Path(sdk)/('emulator' if name == 'emulator' else 'platform-tools')/executable
            if candidate.is_file(): return str(candidate)
    home = Path.home()
    roots = [home/'Android/Sdk', home/'Library/Android/sdk']
    if os.environ.get('LOCALAPPDATA'):
        roots.append(Path(os.environ['LOCALAPPDATA'])/'Android/Sdk')
    for root in roots:
        candidate = root/('emulator' if name == 'emulator' else 'platform-tools')/executable
        if candidate.is_file(): return str(candidate)
    return shutil.which(name)


def avd_names():
    binary=sdk_tool('emulator')
    if not binary: return []
    result=execute([binary,'-list-avds'],timeout=15)
    if result['exit_code'] != 0: return []
    return [line.strip() for line in result['stdout'].splitlines()
            if re.fullmatch(r'[a-zA-Z0-9_.-]{1,120}',line.strip())]


def connected_emulators():
    adb=sdk_tool('adb')
    if not adb: return []
    result=execute([adb,'devices'],timeout=15)
    if result['exit_code'] != 0: return []
    return [line.split('\t')[0] for line in result['stdout'].splitlines()[1:]
            if re.fullmatch(r'emulator-\d+\tdevice',line.strip())]


def playwright_folder():
    import playwright_tools
    folder=playwright_tools.test_workspace(ROOT)
    return folder if playwright_tools.package_manifest(ROOT) else None


def status():
    import playwright_tools
    folder=playwright_folder()
    from platform_compat import maestro_binary
    return response('ready', toolkit_release=TOOLKIT_RELEASE, toolkit_build=TOOLKIT_BUILD, manifest_sha256=MANIFEST_SHA256, server_path=SERVER_PATH, server_pid=os.getpid(), completion_wait_seconds=BUILDER_WAIT_SECONDS, playwright_test=bool(folder),
                    playwright_workspace=str(folder.relative_to(ROOT)) if folder else None,
                    chromium_installed=bool(folder and playwright_tools.chromium_installed(ROOT)),
                    maestro_binary=maestro_binary(),
                    configured_avds=avd_names(), connected_emulators=connected_emulators(),
                    test_tools=__import__('project_tools').status(ROOT))


def browser_diagnose():
    folder=playwright_folder()
    if not folder: return response('blocked', reason='Playwright Test is not installed in a detected test workspace')
    script=("const { chromium } = require('@playwright/test');\n"
            "(async()=>{const browser=await chromium.launch({headless:true});"
            "const page=await browser.newPage();await page.goto('about:blank');"
            "console.log('PLAYWRIGHT_CHROMIUM_LAUNCHED');await browser.close();})()"
            ".catch(e=>{console.error(e.message);process.exit(1)});\n")
    env=os.environ.copy();env['GSETTINGS_BACKEND']='memory'
    res=execute(['node','-e',script],cwd=folder,env=env,timeout=45)
    return response('pass' if res['exit_code']==0 and 'PLAYWRIGHT_CHROMIUM_LAUNCHED' in res['stdout'] else 'blocked',
                    runner='playwright-managed-chromium', evidence=res)


def run_web_smoke(visible=False):
    if not isinstance(visible,bool): return response('blocked',reason='visible must be a boolean')
    if visible and not __import__('playwright_tools').desktop_display_available():
        return response('blocked',reason='Visible browser requires a desktop display; no headless substitution performed')
    folder=playwright_folder()
    if not folder: return response('blocked',reason='Playwright Test not installed; no test executed')
    if not shutil.which('node') or not shutil.which('npm'):
        return response('blocked',reason='Node.js or npm missing; no test executed')
    scratch=LOCAL/'verification-scratch'
    scratch.mkdir(parents=True,exist_ok=True)
    # Only generated local fixtures, never application code or an external URL.
    with tempfile.TemporaryDirectory(prefix='web-',dir=scratch) as temp:
        temp=Path(temp)
        page=temp/'counter.html'
        page.write_text('<!doctype html><html><body><button id="count" onclick="this.textContent=String(Number(this.textContent)+1)">0</button></body></html>',encoding='utf-8')
        # playwright_folder() proved it is installed here or at a parent workspace root.
        package=next(p/'node_modules/@playwright/test' for p in (folder,*folder.parents)
                     if (p/'node_modules/@playwright/test').is_dir()).resolve()
        module=str(package)
        spec=temp/'counter.spec.cjs'
        spec.write_text("const { test, expect } = require("+json.dumps(module)+");\n"
                        "test('counter increments twice',async ({page})=>{await page.goto("+json.dumps(page.as_uri())+");"
                        "await page.locator('#count').click();await page.locator('#count').click();"
                        "await expect(page.locator('#count')).toHaveText('2');});\n",encoding='utf-8')
        config=temp/'playwright.config.cjs'
        config.write_text("const { defineConfig } = require("+json.dumps(module)+");\n"
                          "module.exports=defineConfig({testDir:__dirname,reporter:'line',"
                          "use:{browserName:'chromium',headless:"+ ("false" if visible else "true") + "},workers:1,retries:0});\n",encoding='utf-8')
        env=os.environ.copy();env['GSETTINGS_BACKEND']='memory';env['CI']='1'
        result=execute(['node',str(package/'cli.js'),
                        'test','--config',str(config)],cwd=temp,env=env,timeout=120)
        return response('pass' if result['exit_code']==0 else 'blocked',
                        note='Temporary HTML/spec cleaned up; application files untouched',evidence=result)


def inspect_web_application(project,routes=None,widths=None,height=900,visible=False,full_page=False):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    import visual_web
    return _standalone_verification('visual_web',project,lambda:visual_web.run(ROOT,project,routes=routes,widths=widths,height=height,visible=visible,full_page=full_page))


def explore_web_application(project,routes=None,seconds=60,seed=None,visible=False):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    import web_explorer
    return _standalone_verification('visual_web',project,lambda:web_explorer.run(ROOT,project,routes=routes,seconds=seconds,seed=seed,visible=visible))


def run_project_web_tests(project=None,visible=False,*,allow_docker=False,docker_approval_quote='',_docker_grant=None,test_filter=None,browser_project=None,timeout_seconds=600,docker_fixture_contract=None):
    """Run the selected app's real Playwright specs with a managed lifecycle."""
    import workspace_checks
    import web_acceptance
    candidates=[]
    for rel in workspace_checks.browser_test_folders(ROOT):
        if (ROOT/rel).resolve().is_relative_to(ROOT) and workspace_checks.has_browser_tests(ROOT,rel):
            candidates.append(rel)
    if project is None and len(candidates)==1:project=candidates[0]
    if project not in candidates:
        return response('blocked',reason='Select exactly one app with real Playwright specs',projects=candidates)
    if docker_fixture_contract is not None and not allow_docker:
        return response('blocked',reason='Invocation Docker fixture contract requires scoped Docker')
    if allow_docker and _docker_grant is not _TASK_DOCKER_GRANT:
        denied=_grant_docker('browser_test',project,docker_approval_quote,goal='browser')
        if denied is not None:return denied
    if type(timeout_seconds) is not int or not 1<=timeout_seconds<=MAX_BROWSER_TIMEOUT_SECONDS:
        return response('blocked',reason=f'Browser timeout must be between 1 and {MAX_BROWSER_TIMEOUT_SECONDS} seconds')
    options={'visible':visible}
    if docker_fixture_contract is not None:options['docker_fixture_contract']=docker_fixture_contract
    if test_filter is not None:options['test_filter']=test_filter
    if browser_project is not None:options['browser_project']=browser_project
    if timeout_seconds!=600:options['timeout_seconds']=timeout_seconds
    if execute is not _DEFAULT_EXECUTE and not allow_docker:
        return web_acceptance.run_browser(ROOT,project,execute=_execute_browser,external_url=os.environ.get('PLAYWRIGHT_BASE_URL'),**options)
    import network_isolation
    # The backend, frontend and Playwright must share the same private
    # loopback. An external host-loopback server is not in that namespace.
    return network_isolation.run_worker('web_browser', ROOT, project,
        options=options, timeout=timeout_seconds+300, **({'allow_docker':True} if allow_docker else {}))



def _run_browser_without_isolation(project,options,approval_quote):
    """Run an approved browser check on the host, where no isolated worker exists."""
    from functools import partial
    import managed_backend,network_isolation,web_acceptance
    def run_owned(argv,**kwargs):
        result=web_acceptance.execute_with_diagnostics(argv,**kwargs,local=LOCAL,run=execute)
        diagnostics=result['browser_diagnostics']
        if 'artifact_dir' in diagnostics:
            try:diagnostics['artifact_dir']=Path(diagnostics['artifact_dir']).resolve().relative_to(ROOT.resolve()).as_posix()
            except (OSError,ValueError):diagnostics.pop('artifact_dir')
        return result
    managed=partial(managed_backend.run,allow_network=True,explicit_developer_approval=True,approval_quote=approval_quote)
    result=web_acceptance.run_browser(ROOT,project,execute=run_owned,managed_run=managed,**options)
    return {'network_usage':'unknown','network_attempted':None,'network_scope':network_isolation.NOT_ISOLATED_NOTICE,
            **network_isolation.not_isolated(result)}


def _network_approval_prompt(operation, project, *, task_id=None, goal=None, test_filter=None):
    """Exact, machine-readable scope the developer can approve in one message."""
    return 'Approve Gaston network once: ' + json.dumps(
        {'operation':operation,'project':project,'task_id':task_id,
         'goal':goal,'test_filter':test_filter},sort_keys=True,separators=(',',':'),ensure_ascii=True)


def _native_approval_context(provider,sid,*,supplied_value=None,value_events=None):
    """Last two genuine user events and visible assistant text between them.

    Optionally collect the event digest and exact span of a supplied value
    in genuine user text. Never return earlier secret-bearing message text.
    """
    import token_intelligence as ti
    last=None;previous=None;latest_text=None;between=[];shown=[]
    def digest(event):
        return hashlib.sha256(json.dumps(event,sort_keys=True,ensure_ascii=False).encode('utf-8')).hexdigest()
    for event in ti._events(ti._native_file(provider,sid)):
        if not isinstance(event,dict):continue
        user=False;text=None;assistant=None
        if provider=='codex':
            payload=event.get('payload')
            if event.get('type')=='event_msg' and isinstance(payload,dict):
                if payload.get('type')=='user_message':
                    user=True;text=payload.get('message')
                elif payload.get('type')=='agent_message':
                    assistant=payload.get('message')
            elif event.get('type')=='response_item' and isinstance(payload,dict) and payload.get('type')=='message' and payload.get('role')=='assistant':
                content=payload.get('content')
                if isinstance(content,list):
                    assistant='\n'.join(x['text'] for x in content if isinstance(x,dict) and x.get('type')=='output_text' and isinstance(x.get('text'),str))
        elif provider=='claude' and not any(event.get(key) for key in ('isSidechain','isMeta','isCompactSummary','isSynthetic')):
            message=event.get('message')
            if not isinstance(message,dict):continue
            content=message.get('content')
            if event.get('type')=='user':
                if isinstance(content,str):user=True;text=content
                elif isinstance(content,list) and not any(isinstance(x,dict) and x.get('type')=='tool_result' for x in content):
                    user=True
                    text=content[0].get('text') if len(content)==1 and isinstance(content[0],dict) and content[0].get('type')=='text' else None
            elif event.get('type')=='assistant' and isinstance(content,list):
                assistant='\n'.join(x['text'] for x in content if isinstance(x,dict) and x.get('type')=='text' and isinstance(x.get('text'),str))
        if user:
            previous=last;last=digest(event);latest_text=text if isinstance(text,str) else None
            if (value_events is not None and isinstance(supplied_value,str) and supplied_value
                    and isinstance(text,str) and supplied_value in text):
                for match in re.finditer(re.escape(supplied_value),text):
                    value_events.add((last,match.start(),match.end()))
            shown=between;between=[]
        elif isinstance(assistant,str) and last:
            between.append(assistant)
    return latest_text,last,previous,shown


def _latest_native_approval(provider,sid):
    """Read the last genuine provider user event, not a tool/model assertion."""
    text,digest,_,_=_native_approval_context(provider,sid)
    return text,digest


def _docker_approval_prompt(operation,project,*,task_id=None,goal=None,test_filter=None):
    return _network_approval_prompt(operation,project,task_id=task_id,goal=goal,test_filter=test_filter).replace(
        'Approve Gaston network once: ','Approve Gaston isolated Docker once: ',1)


def _approval_session():
    from session_store import Store
    if not LIVE_SERVER or not _authorized_delegate():raise ValueError('Live enrolled Lead authorization required')
    provider=os.environ.get('GASTON_LEAD_PROVIDER')
    if provider not in ('codex','claude'):raise ValueError('Unknown Lead provider')
    entry=Store(ROOT).get(provider,'reviewer')
    if not entry or not isinstance(entry.get('id'),str):raise ValueError('No enrolled Lead session')
    return provider,entry['id']


def _approval_directory(name):
    from platform_compat import protect_private_path
    local=project_state(ROOT)/'local'
    directory=local/name
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    if directory.is_symlink() or not directory.resolve().is_relative_to(local.resolve()):
        raise ValueError('Unsafe approval directory')
    protect_private_path(directory)
    return directory


def _batch_key(provider,sid,event):
    return hashlib.sha256((provider+':'+sid+':'+event).encode('utf-8')).hexdigest()


def _docker_scope(operation,project,task_id,goal,test_filter):
    return {'operation':operation,'project':project,'task_id':task_id,'goal':goal,'test_filter':test_filter}


def _validate_docker_batch(checks):
    import backend_runner,workspace_checks
    if not isinstance(checks,list) or not 1<=len(checks)<=16:
        raise ValueError('Select one to sixteen exact checks')
    java={x['path'] for x in backend_runner.discover(ROOT)}
    web=set(workspace_checks.browser_test_folders(ROOT))
    labels={'backend_test':('test','verify'),'task_backend':('test',),
            'task_api':('managed_api',),'browser_test':('browser',),'task_web':('browser',)}
    result=[]
    for check in checks:
        if not isinstance(check,dict) or set(check)-{'operation','project','task_id','goal','test_filter'}:
            raise ValueError('Invalid check scope')
        scope=_docker_scope(check.get('operation'),check.get('project'),check.get('task_id'),check.get('goal'),check.get('test_filter'))
        op,project,task,goal,selector=(scope[k] for k in ('operation','project','task_id','goal','test_filter'))
        if not isinstance(op,str) or op not in labels or goal not in labels[op]:
            raise ValueError('Unsupported verification operation or goal')
        if not isinstance(project,str) or project not in (web if goal=='browser' else java):
            raise ValueError('Select an exact discovered verification project')
        if any(ord(ch)<32 or ord(ch)==127 for ch in project):raise ValueError('Unsafe project label')
        if op.startswith('task_'):
            if not isinstance(task,str) or not _task_folder(task):
                raise ValueError('Select an existing task')
            if any(ord(ch)<32 or ord(ch)==127 for ch in task):raise ValueError('Unsafe task label')
        elif task is not None:raise ValueError('Standalone checks cannot have a task ID')
        if selector is not None and (goal not in ('test','verify') or not isinstance(selector,str)
                or not selector or len(selector)>1000 or any(ord(ch)<32 or ord(ch)==127 for ch in selector)):
            raise ValueError('Invalid test selector')
        if scope in result:raise ValueError('Duplicate check scope')
        result.append(scope)
    return result


def _write_exclusive_approval(path,value):
    from platform_compat import protect_private_path
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as out:
        json.dump(value,out,ensure_ascii=True,sort_keys=True);out.flush();os.fsync(out.fileno())
    protect_private_path(path)


def _read_approval(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size>65536:
        raise ValueError('Invalid approval record')
    result=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(result,dict):raise ValueError('Invalid approval record')
    return result


def request_docker_approval(checks):
    """Compatibility endpoint; routine isolated local fixtures need no consent."""
    if not LIVE_SERVER or not _authorized_delegate():
        return response('blocked',reason='Enrolled Lead authorization required',docker_allowed=False,network_allowed=False)
    try:
        return response('ready',checks=_validate_docker_batch(checks),network_allowed=False,docker_allowed=True,
            instruction='Run these local isolated Docker checks directly with allow_docker=true. No further approval needed.')
    except (ValueError,OSError,TypeError) as exc:
        return response('blocked',reason=str(exc),docker_allowed=False,network_allowed=False)


def _grant_docker(operation,project,quote,*,task_id=None,goal=None,test_filter=None):
    if LIVE_SERVER and _authorized_delegate():return None
    return response('blocked',reason='Isolated local Docker is available to an enrolled Lead; authorization missing.',
                    reason_code='DOCKER_APPROVAL_REQUIRED',network_allowed=False,docker_allowed=False,
                    approval_prompt=_docker_approval_prompt(operation,project,task_id=task_id,goal=goal,test_filter=test_filter))


def _network_scopes(checks):
    import backend_runner,network_isolation,workspace_checks
    if not isinstance(checks,list) or not 1<=len(checks)<=32:raise ValueError('Select the intended Internet-enabled checks')
    java={x['path'] for x in backend_runner.discover(ROOT)}
    web=set(workspace_checks.browser_test_folders(ROOT))
    supported={'backend_test':('test','verify'),'task_backend':('test',),
               'task_api':('managed_api',),'task_web':('browser',),'prepare_dependencies':('test-compile',)}
    scopes=[]
    for check in checks:
        if not isinstance(check,dict) or set(check)-{'operation','project','task_id','goal','test_filter'}:
            raise ValueError('Invalid network scope')
        scope=_docker_scope(check.get('operation'),check.get('project'),check.get('task_id'),check.get('goal'),check.get('test_filter'))
        operation,project,task,goal,selector=(scope[k] for k in ('operation','project','task_id','goal','test_filter'))
        if operation not in supported or goal not in supported[operation] or project not in (web if operation=='task_web' else java):
            raise ValueError('Unsupported operation, goal or project')
        if operation=='task_web' and network_isolation.isolation_implemented():
            raise ValueError(_BROWSER_STAYS_ISOLATED)
        if operation.startswith('task_'):
            if not _task_folder(task):raise ValueError('Select an existing acceptance task')
        elif task is not None:raise ValueError('Standalone check cannot have a task ID')
        if selector is not None and (goal not in ('test','verify','browser') or not isinstance(selector,str) or len(selector)>1000):
            raise ValueError('Invalid test selector')
        if any(isinstance(v,str) and any(ord(c)<32 or ord(c)==127 for c in v) for v in scope.values()):
            raise ValueError('Invalid scope label')
        if scope not in scopes:scopes.append(scope)
    return scopes


_BROWSER_STAYS_ISOLATED='Browser checks run isolated on this system; run this one without network approval'


def _network_batch_prompt(scopes):
    lines=['Allow the following project checks and necessary retries to run without isolation? They can reach the Internet and any service running on this computer, such as a local database.']
    for i,s in enumerate(scopes,1):
        label=s['goal']+' — '+s['project']
        if s['task_id']:label+=' — task '+s['task_id']
        if s['test_filter']:label+=' — '+s['test_filter']
        lines.append(str(i)+'. '+label)
    lines.append('Reply in your own words. You may decline.')
    return '\n'.join(lines)


def request_network_approval(checks):
    """Register the exact external capability before asking the developer.

    The enrolled AI interprets ordinary language. The engine verifies genuine
    native user-message provenance and the displayed scope, not a fixed list
    of affirmative words. It does not grant access from a tool result alone.
    """
    try:
        provider,sid=_approval_session()
        _,event,_,_=_native_approval_context(provider,sid)
        if not event:raise ValueError('No genuine developer message in the enrolled session')
        scopes=_network_scopes(checks)
        key=_batch_key(provider,sid,event)
        path=_approval_directory('network-requests')/(key+'.json')
        prompt=_network_batch_prompt(scopes)
        payload={'provider':provider,'session':sid,'request_event':event,'scopes':scopes,'prompt':prompt}
        try:_write_exclusive_approval(path,payload)
        except FileExistsError:
            if _read_approval(path)!=payload:raise ValueError('Different network scope already requested for this turn')
        return response('approval_required',approval_prompt=prompt,checks=scopes,network_allowed=False,
            instruction='Present the question and exact scope to the developer. If they explicitly approve in any wording, use that genuine reply as approval_quote with explicit_developer_approval=true. Do not call online tools on ambiguous or negative replies.')
    except (OSError,ValueError,TypeError,KeyError,RuntimeError) as exc:
        return response('blocked',reason=str(exc),network_allowed=False)


def _answered_request(directory_name,quote):
    """The question that the developer's latest genuine message answers, or None.

    The question must have been shown to them, and the quote must be their
    whole message. What the message means is for the Lead to interpret.
    """
    provider,sid=_approval_session()
    actual,event,previous,shown=_native_approval_context(provider,sid)
    if not isinstance(quote,str) or not quote.strip() or actual!=quote or not event or not previous:return None
    # Never interpret an explicit standalone refusal as approval even if
    # accidentally passed by the caller. All other semantics belong to Lead.
    if quote.strip().casefold().rstrip('.!') in ('no','non','no thanks','not approved','decline','reject','cancel','stop'):return None
    directory=_approval_directory(directory_name)
    key=_batch_key(provider,sid,previous);record=_read_approval(directory/(key+'.json'))
    if record.get('provider')!=provider or record.get('session')!=sid or record.get('request_event')!=previous:return None
    normalize=lambda value:' '.join(value.split())
    if normalize(str(record.get('prompt'))) not in normalize('\n'.join(shown)):return None
    return {'directory':directory,'key':key,'record':record,'request_event':previous,'approval_event':event,'message':actual}


def _consume_network_request(scope,quote):
    """Bind the Lead's semantic consent interpretation to the actual reply.

    This is an audit/provenance boundary, not an independent language model
    evaluating consent. Native provider permission remains authoritative.
    A different developer message invalidates the current reply-based grant.
    """
    try:
        found=_answered_request('network-requests',quote)
        if not found:return False
        directory,key,record,previous,event,actual=(found[k] for k in ('directory','key','record','request_event','approval_event','message'))
        if scope not in record.get('scopes',[]) or record.get('prompt')!=_network_batch_prompt(record['scopes']):return False
        scope_key=hashlib.sha256(json.dumps(scope,sort_keys=True).encode()).hexdigest()
        receipt=directory/(key+'-'+scope_key+'.approved.json')
        payload={'scope':scope,'request_event':previous,'approval_event':event,'developer_message':actual}
        try:_write_exclusive_approval(receipt,payload)
        except FileExistsError:
            if _read_approval(receipt)!=payload:return False
        return True
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,AttributeError):return False


def _grant_network(operation,project,quote,*,task_id=None,goal=None,test_filter=None):
    scope=_docker_scope(operation,project,task_id,goal,test_filter)
    if _consume_network_request(scope,quote):return None
    denied=_grant_capability(operation,project,quote,task_id=task_id,goal=goal,test_filter=test_filter)
    if denied is not None:
        denied['instruction']='Use request_network_approval for the intended Internet scope. The developer may approve in ordinary language. Legacy exact single-check authorization remains supported.'
    return denied

def _grant_capability(operation, project, quote, *, task_id=None, goal=None, test_filter=None,docker=False):
    """Consume a scoped user event once, only in the enrolled live Lead session.

    The provider log and local registry are trusted developer-owned state,
    not protection against another process with the developer's OS privileges.
    """
    prompt=_docker_approval_prompt if docker else _network_approval_prompt
    expected=prompt(operation,project,task_id=task_id,goal=goal,test_filter=test_filter)
    denied=response('blocked',reason='A fresh scoped developer message in the enrolled Lead session is required for Internet access; a tool-supplied quote is not authorization.',
                    reason_code='DOCKER_APPROVAL_REQUIRED' if docker else 'NETWORK_APPROVAL_REQUIRED',approval_prompt=expected,
                    network_allowed=False,network_enforced=None,network_usage='not_executed',
                    network_attempted=False,**({'docker_allowed':False} if docker else {}))
    if quote!=expected or not LIVE_SERVER or not _authorized_delegate():
        return denied
    try:
        from session_store import Store
        provider=os.environ.get('GASTON_LEAD_PROVIDER')
        enrolled=Store(ROOT).get(provider,'reviewer')
        if not enrolled:return denied
        sid=enrolled['id']
        actual,digest=_latest_native_approval(provider,sid)
        if actual!=expected or not digest:return denied
        local=project_state(ROOT)/'local'
        grants=local/('docker-grants' if docker else 'network-grants')
        grants.mkdir(mode=0o700,parents=True,exist_ok=True)
        if grants.is_symlink() or not grants.resolve().is_relative_to(local.resolve()):
            return denied
        from platform_compat import protect_private_path
        protect_private_path(grants)
        key=hashlib.sha256((provider+':'+sid+':'+digest).encode('utf-8')).hexdigest()
        receipt=grants/(key+'.json')
        # Atomic exclusive creation rejects parallel or later replay.
        fd=os.open(receipt,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as handle:
            json.dump({'provider':provider,'session':sid,'event_digest':digest,'scope':expected,
                       'consumed_at':time.time(),'developer_message':actual},handle,ensure_ascii=True)
            handle.flush();os.fsync(handle.fileno())
        protect_private_path(receipt)
    except (OSError,ValueError,RuntimeError,TypeError,KeyError):
        return denied
    return None


# Internal identity marker; not exposed in the MCP schema.
_TASK_NETWORK_GRANT=object()
_TASK_DOCKER_GRANT=object()


def run_backend_tests(project=None, goal='test', test_filter=None, offline=None, allow_network=False,
                      explicit_developer_approval=False, approval_quote='', *, _grant=None,allow_docker=False,docker_approval_quote='',_docker_grant=None,timeout_seconds=600):
    if type(timeout_seconds) is not int or not 1<=timeout_seconds<=1200:return response('blocked',reason='Backend timeout must be between 1 and 1200 seconds')
    if goal not in ('test','verify'):return response('blocked',reason='Lead test verification requires test or verify, not compile-only')
    if allow_network and (explicit_developer_approval is not True or not isinstance(approval_quote,str) or not approval_quote.strip()):
        return response('blocked',reason='Online dependency access requires explicit developer approval for this run',
                        network_allowed=False,network_policy='offline',network_usage='not_used_by_build_tool',network_attempted=False,
                        network_scope='Maven/Gradle dependency resolution only; project build/test code is not OS-network-isolated')
    import backend_runner
    options=backend_runner.discover(ROOT)
    if not options:
        return response('blocked',reason='No Maven/Gradle project detected in workspace',
                        network_allowed=False,network_policy='offline',network_usage='not_used_by_build_tool',network_attempted=False,
                        network_scope='Maven/Gradle dependency resolution only; project build/test code is not OS-network-isolated')
    if project is None:
        if len(options)!=1:
            return response('blocked',reason='Multiple Java projects; provide exact project path',projects=options,
                            network_allowed=False,network_policy='offline',network_usage='not_used_by_build_tool',network_attempted=False,
                            network_scope='Maven/Gradle dependency resolution only; project build/test code is not OS-network-isolated')
        project=options[0]['path']
    if project not in {item['path'] for item in options}:
        return response('blocked',reason='Choose an exact discovered Java project',network_allowed=False,network_attempted=False)
    if allow_network and allow_docker:
        return response('blocked',reason='Choose scoped Docker or online network approval, never both')
    if allow_docker and _docker_grant is not _TASK_DOCKER_GRANT:
        denied=_grant_docker('backend_test',project,docker_approval_quote,goal=goal,test_filter=test_filter)
        if denied is not None:return denied
    network_allowed=bool(allow_network and offline is not True)
    if network_allowed and _grant is not _TASK_NETWORK_GRANT:
        denied=_grant_network('backend_test',project,approval_quote,goal=goal,test_filter=test_filter)
        if denied is not None:return denied
    effective_offline=bool(offline) if offline is not None else not network_allowed
    if not network_allowed:effective_offline=True
    # Maven/Gradle are always offline unless this call carries explicit approval.
    result=_remembered('backend',project,complete=goal=='test' and test_filter is None,run=lambda:backend_runner.run(ROOT,project,goal=goal,test_filter=test_filter,
                               offline=effective_offline,allow_network=network_allowed,timeout=timeout_seconds,
                               **({'allow_docker':True} if allow_docker else {})))
    usage=result.get('network_usage','unknown')
    return {**result,'network_allowed':network_allowed,
            'network_policy':'approved_online' if network_allowed else 'offline',
            'network_usage':usage,'network_attempted':result.get('network_attempted',backend_runner.dependency_network_attempted(usage)),
            'network_scope':result.get('network_scope','Maven/Gradle dependency resolution only; project build/test code is not OS-network-isolated')}


def prepare_builder_dependencies(project=None, allow_network=False, explicit_developer_approval=False, approval_quote=''):
    """Compile trusted project state *before* delegating; never a Builder acceptance pass.

    Uses exactly the same workspace-local dependency path as the Builder helper.
    The Builder must still compile its final edits in its own sandbox/attempt.
    """
    import backend_runner
    import builder_compile
    projects=backend_runner.discover(ROOT)
    if not projects:
        return response('blocked',reason='No Maven/Gradle project detected')
    if project is None:
        if len(projects)!=1:
            return response('blocked',reason='Specify the Java project',projects=projects)
        project=projects[0]['path']
    if project not in {item['path'] for item in projects}:
        return response('blocked',reason='Project is not a discovered Java build root',projects=projects)
    if allow_network and (explicit_developer_approval is not True or not isinstance(approval_quote,str) or not approval_quote.strip()):
        return response('blocked',reason='Online dependency fetching requires explicit, project-specific developer approval; offline preflight is available without it',
                        project=project,network_allowed=False,network_policy='offline',network_usage='not_used_by_build_tool',
                        network_attempted=False,network_scope='Maven/Gradle dependency resolution only; project build/test code is not OS-network-isolated')
    if allow_network:
        denied=_grant_network('prepare_dependencies',project,approval_quote,goal='test-compile')
        if denied is not None:return denied
    result=builder_compile.check(ROOT,project,allow_network=bool(allow_network),approval_quote=approval_quote)
    return {'status':result.get('status','blocked'),'project':project,'goal':'test-compile',
            'cache_scope':'.agentic/local/backend-dependencies',
            'network_allowed':result.get('network_allowed',False),
            'network_policy':'approved_online' if result.get('network_allowed') else 'offline',
            'network_usage':result.get('network_usage','unknown'),
            'network_attempted':result.get('network_attempted'),
            'network_scope':result.get('network_scope','Maven/Gradle dependency resolution only; project build/test code is not OS-network-isolated'),
            'network_approval_quote':result.get('network_approval_quote'),
            'preflight':result,
            'ready_for_delegation':result.get('status')=='pass',
            'builder_compile_still_required':True,
            'note':'Runs against the current Lead-visible trusted source. Builder must compile changed source again and produce its own fresh receipt. No network without explicit approval.'}


def run_http_smoke():
    """Prove real curl execution against a disposable, local, assertion-friendly service."""
    if not shutil.which('curl'):
        return response('blocked', reason='curl executable missing; no HTTP request sent')
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/health':
                self.send_error(404)
                return
            payload=b'{"ok":true,"service":"gaston-smoke"}'
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        def log_message(self, *args):
            pass
    try:
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    except OSError as exc:
        return response('blocked',reason='Cannot bind disposable loopback HTTP service',error=str(exc))
    thread=Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        outcome=execute(['curl','--silent','--show-error','--noproxy','*',
                         '--max-redirs','0','--max-time','5','--write-out','\n%{http_code}',
                         f'http://127.0.0.1:{server.server_port}/health'],timeout=10)
        text=outcome.get('stdout','')
        body,sep,code=text.rpartition('\n')
        try: valid=(outcome['exit_code']==0 and sep and code.strip()=='200' and
                    json.loads(body)=={'ok':True,'service':'gaston-smoke'})
        except ValueError:valid=False
        return response('pass' if valid else 'fail',
                        evidence={'curl_exit_code':outcome['exit_code'],
                                  'http_status':code.strip() if sep else None,
                                  'json_assertions_passed':bool(valid),
                                  'assertions':{'curl_exit_zero':outcome['exit_code']==0,
                                                'http_status_200':bool(sep and code.strip()=='200'),
                                                'json_equals_expected':bool(valid)},
                                  'response_body':body[:500],
                                  'stderr':outcome.get('stderr','')[-300:]},
                        cleanup='Disposable HTTP server stopped')
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)


def run_local_api_checks(relative_path):
    """Execute the existing assertion runner with its strict loopback protections."""
    if not isinstance(relative_path,str) or not relative_path or Path(relative_path).is_absolute():
        return response('blocked',reason='Provide a workspace-relative JSON API test suite')
    spec=(ROOT/relative_path).resolve()
    if not spec.is_relative_to(ROOT) or not spec.is_file() or spec.is_symlink() or spec.suffix!='.json':
        return response('blocked',reason='API suite must be an existing JSON file within the workspace')
    if not os.environ.get('AGENTIC_TEST_API_BASE_URL'):
        return response('blocked',reason='No loopback API base URL configured; no request sent')
    # api_checks.py rejects non-loopback origins, redirects, and missing assertions.
    import api_checks
    try: api_checks.base_url()
    except ValueError as exc:return response('blocked',reason=str(exc))
    outcome=execute([sys.executable,str(runtime_script('api_checks.py')),str(spec)],timeout=180)
    code=outcome['exit_code']
    return response('pass' if code==0 else 'blocked' if code in (None,2) else 'fail',
                    evidence={'exit_code':code,'summary':outcome.get('stdout','')[-3500:],
                              'stderr':outcome.get('stderr','')[-300:]})



# Local emulator ownership is explicit: no pre-existing emulator is ever adopted.
# Process identity uses Linux /proc starttime so a recycled PID cannot be signalled.
def _proc_identity(pid):
    if os.name=='nt' or sys.platform=='darwin':
        import psutil
        try:
            process=psutil.Process(int(pid))
            if not process.is_running():return None
            argv=process.cmdline()
            return {'starttime':str(int(process.create_time()*1000000)),'argv':argv} if argv else None
        except (psutil.Error,TypeError,ValueError,OSError):return None
    try:
        raw=(Path('/proc')/str(int(pid))/'stat').read_text(encoding='utf-8')
        fields=raw.rsplit(')',1)[1].split()
        if fields[0]=='Z': return None  # zombie is already stopped
        started=fields[19]  # /proc/<pid>/stat field 22
        argv=(Path('/proc')/str(int(pid))/'cmdline').read_bytes().split(b'\x00')
        argv=[arg.decode('utf-8','replace') for arg in argv if arg]
        return {'starttime':started,'argv':argv} if argv else None
    except (OSError,ValueError,IndexError):
        return None


def _owned_emulator_file():
    return LOCAL/'emulator-runs'/'owned.json'


def _read_emulator_owner():
    path=_owned_emulator_file()
    if path.is_symlink(): return None
    try:
        obj=json.loads(path.read_text(encoding='utf-8'))
        return obj if isinstance(obj,dict) and obj.get('version')==1 else None
    except (ValueError,OSError): return None


def _write_emulator_owner(owner):
    path=_owned_emulator_file();path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name('owned-'+uuid.uuid4().hex+'.tmp')
    try:
        with tmp.open('x',encoding='utf-8') as file:
            os.chmod(tmp,0o600)
            json.dump(owner,file)
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def _forget_emulator_owner():
    path=_owned_emulator_file()
    if not path.is_symlink():path.unlink(missing_ok=True)


def _valid_owned_emulator(owner):
    """Verify the original process, including Android emulator's qemu exec form.

    The Linux Android emulator launcher may exec qemu-system-* in place, so
    checking only argv[0].startswith('emulator') loses legitimate ownership.
    PID + /proc starttime + exact AVD argument must *all* still match.
    """
    if not isinstance(owner,dict):return False
    pid=owner.get('pid')
    if type(pid) is not int or pid<=1:return False
    identity=_proc_identity(pid)
    if not identity or identity['starttime']!=owner.get('starttime'):return False
    argv=identity['argv'];avd=owner.get('avd')
    if not isinstance(avd,str) or not re.fullmatch(r'[a-zA-Z0-9_.-]{1,120}',avd):return False
    if '-avd' not in argv or argv.index('-avd')+1>=len(argv):return False
    if argv[argv.index('-avd')+1]!=avd:return False
    command=Path(argv[0]).name
    if command.lower().startswith('emulator'):return True
    if not re.fullmatch(r'qemu-system-[a-zA-Z0-9_-]+',command):return False
    # Android's qemu binary must belong to the same installed SDK emulator
    # directory, not a user-supplied unrelated qemu process.
    binary=sdk_tool('emulator')
    if not binary:return False
    try:
        sdk_dir=Path(binary).resolve().parent
        actual=Path('/proc')/str(pid)/'exe'
        actual_exe=actual.resolve(strict=True)
        return actual_exe.is_relative_to(sdk_dir)
    except (OSError,RuntimeError):return False


def _verifier_still_owns(owner):
    origin=owner.get('verifier_pid')
    if type(origin) is not int:return False
    identity=_proc_identity(origin)
    return bool(identity and identity['starttime']==owner.get('verifier_starttime'))


def finish_mobile_verification(*, abandoned=False):
    """Stop only a verified Gaston-launched AVD; never stop a user-launched AVD.

    An active different verifier is not interrupted. After unexpected termination,
    the next verifier may recover an abandoned emulator after checking PID identity.
    """
    owner=_read_emulator_owner()
    if not owner:return response('ready',cleanup='No Gaston-owned emulator to stop')
    if owner.get('verifier_pid')!=os.getpid() and _verifier_still_owns(owner):
        return response('ready',cleanup='Another active Gaston verifier owns this emulator; unchanged')
    if not _valid_owned_emulator(owner):
        # Never signal if identity is uncertain. Preserve a live record for
        # diagnosis; a future invocation may see the process after it execs.
        current=_proc_identity(owner.get('pid')) if type(owner.get('pid')) is int else None
        if current is None:
            _forget_emulator_owner()
            return response('ready',cleanup='Gaston-owned emulator process no longer exists')
        return response('blocked',reason='Emulator ownership could not be verified; no process signalled',
                        recorded_pid=owner.get('pid'),recorded_avd=owner.get('avd'),
                        recorded_starttime=owner.get('starttime'),
                        observed_starttime=current.get('starttime'),
                        observed_command=Path(current['argv'][0]).name)
    pid=owner['pid']
    try:
        if os.name=='nt':
            import psutil
            psutil.Process(pid).terminate()
        else:os.kill(pid,signal.SIGTERM)
    except ProcessLookupError:
        _forget_emulator_owner()
        return response('ready',cleanup='Gaston-owned emulator already stopped')
    except PermissionError:
        return response('blocked',reason='Cannot terminate verified Gaston-owned emulator',pid=pid)
    for _ in range(100):
        if _proc_identity(pid) is None:
            _forget_emulator_owner()
            return response('pass',cleanup='Gaston-owned emulator stopped',pid=pid,avd=owner['avd'])
        time.sleep(.1)
    # Avoid SIGKILL and avoid false success. Keep ownership for a safe retry.
    return response('blocked',reason='SIGTERM sent but emulator shutdown not confirmed',pid=pid,avd=owner['avd'])


def _cleanup_on_exit():
    try:finish_mobile_verification()
    except Exception:pass
    try:
        import lead_workspace_ops
        lead_workspace_ops.preview(ROOT,action='stop')
    except Exception:pass


def _recover_abandoned_emulator():
    owner=_read_emulator_owner()
    if owner and not _verifier_still_owns(owner):
        return finish_mobile_verification(abandoned=True)
    return response('ready',cleanup='No abandoned emulator to recover')


def start_existing_emulator(name=''):
    binary=sdk_tool('emulator'); known=avd_names()
    if not binary: return response('blocked',reason='Android emulator executable missing')
    if not known: return response('blocked',reason='No already configured Android AVD found')
    if not name and len(known)==1: name=known[0]
    if name not in known: return response('blocked',reason='Select an exact installed AVD name',configured_avds=known)
    running=connected_emulators()
    if running: return response('ready', reason='An Android emulator is already connected',devices=running)
    owner=_read_emulator_owner()
    if owner and _proc_identity(owner.get('pid')) is not None and not _valid_owned_emulator(owner):
        return response('blocked',reason='Existing emulator launch record is unverifiable; cannot safely start another',
                        recorded_pid=owner.get('pid'))
    if owner and _valid_owned_emulator(owner):
        return response('starting',avd=owner['avd'],pid=owner['pid'],cleanup_tracking='enabled',
                        note='Previously launched Gaston emulator is still booting; do not launch a duplicate')
    folder=LOCAL/'emulator-runs';folder.mkdir(parents=True,exist_ok=True)
    logfile=folder/(re.sub('[^a-zA-Z0-9_.-]','_',name)+'.log')
    argv=[binary,'-avd',name,'-no-snapshot-save']
    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')): argv+=['-no-window']
    # Background startup does not grant shell access to the reviewer.
    try:
        with logfile.open('ab') as handle:
            process=subprocess.Popen(argv,stdout=handle,stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL,start_new_session=True)
    except OSError as exc:
        return response('blocked',reason='Emulator could not start',error=str(exc))
    time.sleep(1)
    if process.poll() is not None:
        return response('blocked', reason='Emulator exited during startup',exit_code=process.returncode,
                        logfile=str(logfile.relative_to(ROOT)))
    identity=_proc_identity(process.pid)
    verifier=_proc_identity(os.getpid())
    ownership=bool(identity and verifier and '-avd' in identity['argv'] and
                   identity['argv'].index('-avd')+1<len(identity['argv']) and
                   identity['argv'][identity['argv'].index('-avd')+1]==name)
    if ownership:
        _write_emulator_owner({'version':1,'avd':name,'pid':process.pid,
                               'starttime':identity['starttime'],'verifier_pid':os.getpid(),
                               'verifier_starttime':verifier['starttime']})
    return response('starting',avd=name,pid=process.pid,logfile=str(logfile.relative_to(ROOT)),
                    cleanup_tracking='enabled' if ownership else 'unverified',
                    note='Call environment_status to confirm adb connects before Maestro runs')


def _run_maestro_tests_impl(relative_path='.maestro', *, expected_device=None, cwd=None):
    devices=connected_emulators()
    if len(devices) != 1:
        return response('blocked', reason='Exactly one connected Android emulator is required; physical devices are not used',devices=devices)
    if expected_device is not None and devices != [expected_device]:
        return response('blocked', reason='Selected Android emulator changed', devices=devices)
    from platform_compat import maestro_binary
    maestro=maestro_binary()
    if not maestro:
        return response('blocked',reason='Maestro CLI not found')
    relative_path=str(relative_path or '.maestro')
    candidate=(ROOT/relative_path).resolve()
    if (not candidate.is_relative_to(ROOT) or not candidate.exists() or candidate.is_symlink() or
            candidate.is_file() and candidate.suffix not in ('.yaml','.yml')):
        return response('blocked',reason='Maestro flow must be an existing YAML file or directory inside the workspace')
    # Maestro's documented global --device flag must precede `test`.
    result=execute([maestro,'--device',devices[0],'test',str(candidate)],
                   cwd=cwd or ROOT,timeout=300)
    return response('pass' if result['exit_code']==0 else 'blocked' if result['exit_code'] is None else 'fail',device=devices[0],evidence=result)

def run_maestro_tests(relative_path='.maestro'):
    try:
        result=_run_maestro_tests_impl(relative_path)
    finally:
        # Cleanup also runs if test validation or execution unexpectedly raises.
        cleanup=finish_mobile_verification()
    return {**result, 'emulator_cleanup':cleanup}


def _mobile_failure_screenshot(device, adb):
    """Save only a bounded emulator screenshot in private Gaston state."""
    if not adb or not re.fullmatch(r'emulator-\d+', device) or connected_emulators() != [device]:
        return None
    try:
        capture = subprocess.run([adb, '-s', device, 'exec-out', 'screencap', '-p'],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=15, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    data = capture.stdout
    if capture.returncode or not data.startswith(b'\x89PNG\r\n\x1a\n') or len(data) > 16 * 1024 * 1024:
        return None
    folder = LOCAL / 'mobile-evidence'
    if folder.resolve() != folder.absolute():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (uuid.uuid4().hex + '.png')
    with path.open('xb') as stream:
        stream.write(data)
    return path.relative_to(ROOT).as_posix()


def run_project_mobile_tests(project=None, relative_path=None):
    import workspace_checks
    import mobile_acceptance
    _, discovered = workspace_checks.discover(ROOT, {})
    import native_stack
    native_projects=[r['path'] for r in native_stack.components(ROOT) if set(r['technologies']) & native_stack.MOBILE]
    projects = discovered.get('flutter', [])+native_projects
    if not projects:
        # Preserve the non-Flutter Maestro workflow.
        return run_maestro_tests(relative_path or ((project+'/.maestro') if project and project!='.' else '.maestro'))
    if project is None and len(projects) == 1:
        project = projects[0]
    if project not in projects:
        return response('blocked', reason='Select a discovered Flutter or React Native/Expo application', projects=projects)
    return mobile_acceptance.run(ROOT, project, relative_path, execute=execute,
        sdk_tool=sdk_tool, avd_names=avd_names, start_emulator=start_existing_emulator,
        finish_emulator=finish_mobile_verification, maestro_run=_run_maestro_tests_impl,
        screenshot=_mobile_failure_screenshot)


LIVE_SERVER = False

def _authorized_delegate():
    """Only the registered Lead's project-local MCP process has the secret.

    This is a guard against incidental local tool misuse, not an OS sandbox:
    the logged-in developer retains control of files and processes.
    """
    secret_file=LOCAL/'lead-verification-token'
    try:
        expected=secret_file.read_text(encoding='ascii').strip()
        supplied=os.environ.get('GASTON_LEAD_TOKEN','')
        if len(expected)<40 or not secrets.compare_digest(supplied,expected):return False
        if not LIVE_SERVER:return True
        from session_store import Store
        return Store(ROOT).lead_caller(os.environ.get('GASTON_SESSION_LEASE'),os.environ.get('GASTON_LEAD_PROVIDER'),os.getpid())
    except OSError:return False


def _builder_worker_env():
    """Do not pass the private Lead MCP credential to child implementation processes."""
    env = dict(os.environ)
    env.pop('GASTON_LEAD_TOKEN', None)
    env.pop('GASTON_SESSION_LEASE', None)
    env.pop('GASTON_LEAD_PROVIDER', None)
    return env


def _builder_refusal(folder_or_paths, *, exclude=None):
    """Two Builders may work together only where they cannot disturb each other."""
    import parallel_builders
    paths=folder_or_paths if isinstance(folder_or_paths,list) else orch.read_record(folder_or_paths/'task.json').get('write_scope')
    refused=parallel_builders.refusal(ROOT,paths,exclude=exclude)
    return response('blocked',**refused) if refused else None


def _next_wait(task_id):
    """The exact wait for this Builder and any other whose result is still to be collected."""
    import wait_guard
    ids=[task_id,*(folder.name for folder,_ in wait_guard.pending(ROOT,os.environ.get('GASTON_SESSION_LEASE')) if folder.name!=task_id)]
    if len(ids)==1:return f'wait_for_builder with task_id="{task_id}"'
    return 'wait_for_builder with task_ids='+json.dumps(ids)+' (it returns as soon as one of them finishes)'


def _mark_builder_queued(folder, **fields):
    """Publish the queue owner before spawning; a crash in that gap is recoverable."""
    import eng
    import socket
    from session_store import process_identity
    owner={'pid':os.getpid(),'host':socket.gethostname(),**process_identity(os.getpid())}
    eng.save_state(folder,'queued_for_builder',queued_at=time.time(),queued_launcher=owner,**fields)


def _launch_builder(folder, *, revision=0):
    """Reserve and spawn one Builder attempt under the workspace launch lock.

    The child claims the same lock before provider invocation. Holding it from
    reservation through publication of worker.json prevents a concurrent
    Lead/tool request from replacing worker-launch.json while the first child
    is starting (the source of false "Superseded Builder launch" exits).
    """
    import eng
    from session_store import process_identity
    import socket
    with orch.mutation_guard(ROOT):
        state = orch.read_record(folder/'state.json')
        if state.get('stage') != 'queued_for_builder':
            return None
        prior = orch.read_record(folder/'worker.json')
        if prior and type(prior.get('pid')) is int:
            owner_state = orch.process_state(prior)
            finished = orch.read_record(folder/'worker-finished.json').get('finished_at')
            begun = prior.get('started_at')
            if owner_state != 'dead' and isinstance(begun,(float,int)) and (not isinstance(finished,(float,int)) or finished < begun):
                # Another launch already owns this queued task. Never supersede it.
                return None
        started_at = time.time()
        if prior:
            # Preserve the exact old attempt even when its task and revision are reused.
            orch.put(folder/'worker-attempts'/f"{uuid.uuid4().hex}.json", prior)
        attempt = uuid.uuid4().hex
        import parallel_builders
        slot = parallel_builders.choose_slot(ROOT, folder)
        launch = {'attempt':attempt, 'started_at':started_at, 'slot':slot, 'launcher':{'pid':os.getpid(), 'host':socket.gethostname(), **process_identity(os.getpid())}}
        orch.put(folder/'worker-launch.json', launch)
        parallel_builders.record_start(ROOT, folder)
        with (folder/'worker.log').open('ab') as out:
            try:
                proc = subprocess.Popen([sys.executable, str(runtime_script('live_builder_worker.py')), folder.name, attempt],
                    cwd=ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                    **__import__('platform_compat').popen_kwargs(), env=_builder_worker_env())
            except OSError as exc:
                with redirect_stdout(sys.stderr):
                    eng.save_state(folder, 'blocked', reason=f'Cannot start Builder worker: {exc}', blocker='worker_start_failed', resumable=True, revision=revision)
                orch.put(folder/'worker-finished.json', {'finished_at':time.time(), 'stage':'blocked','revision':revision})
                return None
        orch.put(folder/'worker.json', {'pid':proc.pid, 'started_at':started_at, 'attempt':attempt, 'host':socket.gethostname(), **process_identity(proc.pid)})
        import wait_guard
        wait_guard.begin(folder, attempt, os.environ.get('GASTON_SESSION_LEASE'))
        return proc.pid


def _resume_builder(args):
    import eng
    folder = _task_folder(args.get('task_id'))
    if not folder:
        return response('blocked', reason='Unknown task')
    state = orch.read_record(folder/'state.json')
    if state.get('stage')=='needs_lead_decision':
        if 'recovery_token' in args or not orch.answered_builder_clarification(folder,state):
            return response('blocked',reason='Resolve current Builder questions with factual answers and reconcile any real blockers before continuing',
                            next_action='resolve_builder_questions')
        return request_builder_revision(folder.name,'Continue the original authorized implementation using the recorded Lead clarification answers. Complete it without a redundant confirmation.',_clarification=True)
    if state.get('stage') != 'blocked' or not state.get('resumable') or state.get('blocker') not in ('provider_quota','worker_interrupted','worker_start_failed','session_start_blocked'):
        return response('blocked', reason='Only a recorded interrupted/resumable task or current answered clarification can resume')
    if orch.read_record(folder/'takeover.json'):
        return response('blocked', reason='Lead owns the repair')
    refused = _builder_refusal(folder)
    if refused:return refused
    import recovery_consent
    scheduled=None
    if 'recovery_token' in args:
        try:scheduled=recovery_consent.check_resume(folder,args['recovery_token'])
        except ValueError as exc:return response('blocked',reason=str(exc))
    elif state.get('blocker')=='provider_quota':
        # Manual resume invalidates a pending native wakeup for the same attempt.
        current=orch.read_record(folder/'quota-recovery.json')
        if current.get('attempt')==recovery_consent.interruption(folder) and current.get('decision')=='approved':scheduled=current
    from session_store import Store
    store = Store(ROOT)
    provider = store._configured_roles()[0]
    try:
        import parallel_builders
        recovered = store.reconcile(provider, parallel_builders.slot(folder))
    except (RuntimeError, OSError) as exc:
        return response('blocked', reason=str(exc), task_id=folder.name, resumable=True)
    try:orch.validate_task_scope(ROOT,folder)
    except ValueError as exc:return response('blocked',reason=str(exc),task_id=folder.name)
    revision = orch.read_record(folder/'revision-request.json')
    number = revision.get('number', 0)
    # Reuse the immutable original goal, specification and correction request.
    with redirect_stdout(sys.stderr):
        _mark_builder_queued(folder, revision=number, verification_owner='reviewer')
    pid = _launch_builder(folder, revision=number)
    if scheduled:recovery_consent.consume(folder,scheduled)
    if pid is None:
        return response('blocked', reason='Builder start failed; task preserved', task_id=folder.name)
    return response('queued', task_id=folder.name, revision=number, correction_round=revision.get('correction_round',0), worker_pid=pid, recovery=recovered, toolkit_release=TOOLKIT_RELEASE, toolkit_build=TOOLKIT_BUILD)


def _spec_paths(specification_files):
    """Validate explicit local document inputs, not hidden configs or credentials."""
    if specification_files is None: return []
    if not isinstance(specification_files,list):
        raise ValueError('specification_files must be a list of workspace-relative document paths')
    from lead_workspace_ops import SECRET_NAMES, SECRET_SUFFIXES
    root=ROOT.resolve(); paths=[]; seen=set()
    for item in specification_files:
        if not isinstance(item,str) or not item.strip() or '\0' in item:
            raise ValueError('Invalid specification document path')
        rel=Path(item)
        if (rel.is_absolute() or '..' in rel.parts or any(part.startswith('.') for part in rel.parts)
                or rel.name.lower() in SECRET_NAMES or rel.suffix.lower() in SECRET_SUFFIXES
                or rel.suffix.lower() not in ('.md','.txt','.rst','.pdf','.json','.yaml','.yml','.csv')):
            raise ValueError('Specifications must be ordinary workspace documents, not hidden or sensitive configuration files')
        if any((root.joinpath(*rel.parts[:i])).is_symlink() for i in range(1,len(rel.parts)+1)):
            raise ValueError('Symbolic-link specification paths are not supported')
        path=(root/rel).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError('Specification document must be a regular file inside the workspace')
        if path not in seen:
            paths.append(path);seen.add(path)
    return paths


def _snapshot_specs(folder, paths, revision=0):
    """Stable, task-local copies; only paths and hashes enter the model prompt."""
    if not paths:return []
    root=ROOT.resolve()
    destination=folder/'specifications'/f'revision-{revision}'
    if not destination.resolve().is_relative_to(root) or any(
            (folder/part).is_symlink() for part in ('specifications',f'specifications/revision-{revision}')):
        raise ValueError('Unsafe task specification directory')
    destination.mkdir(parents=True,exist_ok=False)
    records=[]
    for number,source in enumerate(paths,1):
        target=destination/f'{number:02d}-{source.name}'
        digest=hashlib.sha256()
        with source.open('rb') as stream, target.open('xb') as copy:
            for chunk in iter(lambda:stream.read(1024*1024),b''):
                digest.update(chunk);copy.write(chunk)
        records.append({'original_path':source.relative_to(root).as_posix(),
                        'snapshot_path':target.relative_to(root).as_posix(),
                        'sha256':digest.hexdigest(),'bytes':target.stat().st_size})
    return records


def delegate_to_builder(goal, acceptance_criteria=None, risk='normal', specification_files=None, *, plan_id=None, item_id=None, preflight=None):
    if not _authorized_delegate():return response('blocked',reason='Only the enrolled Engineering Lead MCP may delegate')
    import eng
    try:eng.require_setup_complete()
    except SystemExit as exc:return response('blocked',reason=str(exc))
    cfg=eng.load_config(); prefs=cfg.get('preferences',{})
    builder=prefs.get('builder'); reviewer=prefs.get('reviewer')
    if builder not in ('codex','claude') or reviewer not in ('codex','claude'):
        return response('blocked',reason='No configured Lead/Builder roles')
    if not eng.SESSIONS.get(reviewer,'reviewer'):
        return response('blocked',reason='No enrolled Lead session; open ./dev')
    if risk != 'normal':
        return response('blocked',reason='High-risk change: obtain explicit developer authorization before proceeding')
    if not isinstance(goal,str) or not goal.strip():
        return response('blocked',reason='A concrete local implementation goal is required')
    if acceptance_criteria is not None and (not isinstance(acceptance_criteria,list) or
            not all(isinstance(a,str) and a.strip() for a in acceptance_criteria)):
        return response('blocked',reason='Acceptance criteria must be a list of nonempty strings')
    # Task content is descriptive, not an execution command. The declared risk
    # and local implementation contract govern delegation; mentioning production
    # readiness or credentials in a requirement is not a production operation.
    try:spec_paths=_spec_paths(specification_files)
    except (OSError,ValueError) as exc:return response('blocked',reason=str(exc))
    plan=item=None
    if plan_id is not None:
        try:plan,item=orch.select_item(ROOT,plan_id,item_id,'builder','implement')
        except ValueError as exc:return response('blocked',reason=str(exc))
        if not isinstance(preflight,str) or not preflight.strip():return response('blocked',reason='Lead must inspect existing contracts and record concrete preflight findings before handoff')
        # Never silently omit planned criteria when providing a more precise brief.
        acceptance_criteria=planned_slice_requirements(plan,item,goal.strip(),acceptance_criteria)
        try:orch._scope_conflicts(ROOT,item['paths'])
        except ValueError as exc:return response('blocked',reason=str(exc))
    refused=_builder_refusal(item['paths'] if item else [])
    if refused:return refused
    with redirect_stdout(sys.stderr):
        task_id=eng.new_task(goal.strip(),accept=acceptance_criteria or None)
        folder=eng.run_dir(task_id)
        try:
            snapshots=_snapshot_specs(folder,spec_paths)
            task=eng.load_json(folder/'task.json')
            if snapshots:task['specifications']=snapshots
            if item:task.update(owner='builder',work_plan_id=plan_id,work_item_id=item_id,planned_goal=item['goal'],write_scope=item['paths'],preflight=preflight)
            eng.write_json(folder/'task.json',task)
        except (OSError,ValueError) as exc:
            eng.save_state(folder,'blocked',reason='Cannot snapshot specifications: '+str(exc))
            return response('blocked',task_id=task_id,reason='Cannot snapshot specification documents')
        _mark_builder_queued(folder)
        if item:orch.bind(ROOT,plan,item,task_id)
        __import__('completion').remember(ROOT,folder)
    pid = _launch_builder(folder)
    if pid is None:
        return response('blocked',task_id=task_id,reason='Could not start the Builder worker; resume same task after diagnosing environment')
    work_plan=orch.plan_status(ROOT,plan_id) if plan_id else None
    more=(work_plan or {}).get('builders_can_start_together')
    return response('queued',task_id=task_id,worker_pid=pid,
                    toolkit_release=TOOLKIT_RELEASE,toolkit_build=TOOLKIT_BUILD,next_step=('These items do not collide with this work, so give each to its own Builder now, unless it needs this result first: '+', '.join(more)+'. Each answer names the wait for all Builders at work; use only the last one. ' if more else '')+'Perform independent ready Lead inspections and disjoint test setup now; call '+_next_wait(task_id)+' exactly once; never use a shell watcher or end the turn before collecting the outcome. Review then verify this slice.',work_plan=work_plan)


def _builder_test_correction_paths(folder, paths):
    """Distinguish implementation self-tests from independent Lead fixtures.

    The normal correction path remains available for implementation defects.
    For the test_fixture category, use explicit exact paths and recorded
    attempt evidence, not a filename heuristic or the cumulative diff.
    """
    if not isinstance(paths,list) or not paths or not all(isinstance(x,str) and x.strip() for x in paths):
        raise ValueError('Identify exact builder_test_paths if the defective tests were edited by the Builder. Independent Lead acceptance fixtures remain Lead-owned.')
    names={orch.relative_path(ROOT,p) for p in paths}
    for name in names:
        target=orch.path_for(ROOT,name)
        if not target.is_file():raise ValueError('Expected an existing implementation test file: '+name)
    evidence=set()
    for record in folder.glob('builder-outcome-*.json'):
        if record.is_symlink():continue
        row=orch.read_record(record)
        reported={p for p in row.get('reported_paths',[]) if isinstance(p,str)}
        observed={p for p in (row.get('observed_scope_paths') or []) if isinstance(p,str)}
        evidence.update(reported & observed)
    lead_owned=orch.lead_paths(folder)
    unauthorized=names-evidence | (names & lead_owned)
    if unauthorized:
        raise ValueError('Cannot attribute these implementation test paths exclusively to Builder attempts; preserve independent acceptance: '+', '.join(sorted(unauthorized)))
    return sorted(names)


def request_builder_revision(task_id, feedback, specification_files=None, risk='normal', *, failure_kind=None, root_cause=None, reproduction=None, builder_test_paths=None, _clarification=False):
    """Only the enrolled Lead can request another local editing pass."""
    if not _authorized_delegate():
        return response('blocked',reason='Only enrolled Lead may request Builder corrections')
    if not isinstance(task_id,str) or not re.fullmatch(r'[a-z0-9-]{8,120}',task_id):
        return response('blocked',reason='Invalid task ID')
    if risk!='normal':
        return response('blocked',reason='High-risk changes are outside the automatic local editing workflow')
    if not isinstance(feedback,str) or not feedback.strip():
        return response('blocked',reason='Specify concrete local correction instructions')
    try:spec_paths=_spec_paths(specification_files)
    except (OSError,ValueError) as exc:return response('blocked',reason=str(exc))
    folder=project_state(ROOT)/'runs'/task_id
    if folder.is_symlink() or not (folder/'task.json').is_file():
        return response('blocked',reason='Unknown task')
    import runtime_recovery
    runtime_recovery.recover(ROOT)
    try:
        state=json.loads((folder/'state.json').read_text(encoding='utf8'))
        previous=json.loads((folder/'revision-request.json').read_text(encoding='utf8')) if (folder/'revision-request.json').is_file() else {}
    except (OSError,ValueError):
        return response('blocked',reason='Missing or invalid task records')
    if state.get('stage') in ('superseded','abandoned'):return response('blocked',reason='Task retired; use current plan item or replacement')
    if state.get('stage') in ('queued_for_builder','implementing','repairing','verifying'):
        return response('blocked',reason='Builder already running')
    if state.get('stage') in ('lead_takeover_required','lead_implementing') or orch.read_record(folder/'takeover.json'):
        return response('blocked',reason='Lead owns this correction now; use lead_edit_files and complete_lead_implementation, then verify')
    refused=_builder_refusal(folder,exclude=task_id)
    if refused:return refused
    if not (folder/'build.json').is_file():
        if state.get('stage')!='blocked' or not (folder/'worker-finished.json').is_file():
            return response('blocked',reason='No prior completed or interrupted Builder attempt')
        # Older workers may have exited on quota before writing structured output.
        # Retain original task and files; retry uses the same persistent session.
        from live_builder_worker import changed_paths
        with redirect_stdout(sys.stderr):__import__('eng').write_json(folder/'build.json',{'status':'blocked','changed_files':changed_paths(ROOT,folder,{}),'interrupted':True,'questions':[]})
    if state.get('lead_verified'):
        return response('blocked',reason='Task already verified; start a new task for additional changes')
    if orch.read_record(folder/'build.json').get('scope_review_required'):
        return response('blocked',reason='Reconcile observed/reported scope changes before revising; use reconcile_builder_scope')
    try:orch.validate_task_scope(ROOT,folder)
    except ValueError as exc:return response('blocked',reason=str(exc))
    import eng
    number=int(previous.get('number',0))+1
    if _clarification and not orch.answered_builder_clarification(folder,state):
        return response('blocked',reason='Current clarification is no longer valid')
    correction=int(previous.get('correction_round',0)) if _clarification else orch.correction_round(previous,state)
    # Correction count is a signal for the Lead, not a forced ownership switch.
    # The Lead may choose takeover at any point after inspecting actual results.
    revision={'number':number,'feedback':feedback.strip(),'requested_at':time.time(),'correction_round':correction}
    if _clarification:revision['continuation']='clarification'
    if failure_kind:revision.update(failure_kind=failure_kind,root_cause=root_cause,reproduction=reproduction)
    if builder_test_paths:revision['builder_test_paths']=builder_test_paths

    try:
        snapshots=_snapshot_specs(folder,spec_paths,revision=number)
        if snapshots:revision['specifications']=snapshots
    except (OSError,ValueError) as exc:
        return response('blocked',reason='Cannot snapshot revision specifications: '+str(exc))
    with redirect_stdout(sys.stderr):
        if previous:orch.put(folder/f"revision-request-{previous.get('number',0)}.json",previous)
        eng.write_json(folder/'revision-request.json',revision)
        _mark_builder_queued(folder,revision=number,verification_owner='reviewer')
    pid = _launch_builder(folder, revision=number)
    if pid is None:
        return response('blocked',task_id=task_id,reason='Could not start correction worker; same task preserved')
    return response('queued',task_id=task_id,revision=number,worker_pid=pid,
                    toolkit_release=TOOLKIT_RELEASE,toolkit_build=TOOLKIT_BUILD,correction_round=correction,next_step='Complete independent Lead work; call '+_next_wait(task_id)+', not Bash or sleep; collect the outcome, independently review and verify the focused correction')


def _executed_backend(result):
    if result.get('status')!='pass':return result
    tests=result.get('tests')
    if isinstance(tests,dict) and tests.get('reports'):
        # Build files can ignore test failures and still exit successfully.
        if tests['failed']:
            return {**result,'status':'fail','reason':f"{tests['failed']} JUnit tests failed although the build succeeded"}
        if tests['total']>tests['skipped']:return result
        return {**result,'status':'blocked','reason':'No executed non-skipped JUnit tests observed'}
    out=result.get('evidence',{})
    text=out.get('stdout_tail','')+'\n'+out.get('stderr_tail','')
    counts=re.findall(r'Tests run:\s*(\d+)(?:, Failures:\s*\d+, Errors:\s*\d+, Skipped:\s*(\d+))?',text)
    if not any(int(n)>int(skipped or 0) for n,skipped in counts):
        return {**result,'status':'blocked','reason':'No executed non-skipped JUnit tests observed'}
    return result


def _backend_evidence(folder,project,test_filter,*,allow_run=True):
    import acceptance_audit,evidence_efficiency
    current=acceptance_audit.current(folder)
    candidates=[e for e in current if e.get('kind')=='backend' and (e.get('parameters') or {}).get('project')==project]
    if candidates:
        last=candidates[-1]
        # Full-suite evidence covers a requested subset, not the reverse.
        selector=(last.get('parameters') or {}).get('test_filter')
        if last.get('result')=='pass' and (selector is None or selector==test_filter) and _reusable_offline_backend(last):
            return last['evidence'],'recorded_task_acceptance'
    if not allow_run:return None,'missing'
    before=acceptance_audit.revision_fingerprint(folder)
    env_digest=evidence_efficiency.environment_fingerprint(ROOT,project)
    workspace_before=None
    try:
        import eng,workspace_git
        workspace_before=workspace_git.fingerprint(ROOT,eng.load_config().get('project'),review_documents=acceptance_audit.declared_review_documents(folder))
    except (OSError,ValueError,SystemExit):pass
    if before and workspace_before and env_digest:
        previous=evidence_efficiency.matching_backend_evidence(ROOT,folder,project,test_filter,workspace_before,env_digest)
        if previous and _reusable_offline_backend(previous[1]) and not previous[1].get('evidence',{}).get('docker_allowed'):
            source,entry=previous
            original=entry.get('parameters') or {}
            acceptance_audit.record(folder,'backend',entry['evidence'],
                parameters={'project':project,'test_filter':test_filter,'workspace_fingerprint':workspace_before,
                            'environment_fingerprint':env_digest, 'network_allowed':False,
                            'network_enforced':True, 'network_policy':'offline',
                            'network_usage':original.get('network_usage','unknown'),
                            'network_attempted':original.get('network_attempted'),
                            'network_scope':original.get('network_scope','unknown')},
                reused_from={'task_id':source.name,'check_id':entry['id']})
            return entry['evidence'],'reused_verified_backend_evidence'
    result=_executed_backend(run_backend_tests(project=project,goal='test',test_filter=test_filter))
    if not before or acceptance_audit.revision_fingerprint(folder)!=before:
        result={**result,'status':'blocked','reason':'Cannot bind the test to unchanged task files; re-check current revision'}
    params={'project':project or result.get('project'),'test_filter':test_filter,
            'network_allowed':result.get('network_allowed',False),
            'network_enforced':result.get('network_enforced'),
            'network_policy':'offline','network_usage':result.get('network_usage','unknown'),
            'network_attempted':result.get('network_attempted'),
            'network_scope':result.get('network_scope','unknown')}
    if env_digest:params['environment_fingerprint']=env_digest
    if workspace_before:
        try:
            if workspace_git.fingerprint(ROOT,eng.load_config().get('project'),review_documents=acceptance_audit.declared_review_documents(folder))==workspace_before:params['workspace_fingerprint']=workspace_before
        except (OSError,ValueError,SystemExit):pass
    acceptance_audit.record(folder,'backend',result,parameters=params)
    return result,'fresh_targeted_backend_tests'


def _checkpoint_current(folder):
    task=orch.read_record(folder/'task.json')
    if orch.read_record(folder/'state.json').get('stage') in ('superseded','abandoned'):return False
    if task.get('work_plan_id') and task.get('work_item_id'):
        try:
            item=orch.get_plan(ROOT,task['work_plan_id'])['items'][task['work_item_id']]
            if item.get('superseded_by'):return False
        except (ValueError,KeyError):return False
    if not task.get('checkpoint_acceptance'):return True
    report=orch.plan_status(ROOT,task['work_plan_id'])
    return report.get('checkpoint_task_id')==folder.name and report.get('all_items_resolved') is True

def _requires_integrated_checkpoint(folder):
    task=orch.read_record(folder/'task.json')
    if not task.get('work_plan_id') or task.get('checkpoint_acceptance'):return False
    plan=orch.get_plan(ROOT,task['work_plan_id'])
    return len(plan['items'])>1 or not single_slice_covers_plan(plan,task)

def _acceptance_state(folder,task_id,record):
    import eng,task_runtime
    coverage=task_acceptance_report(task_id)
    assessment=coverage.get('acceptance',{})
    complete=record.get('outcome',{}).get('status')=='pass' and assessment.get('status')=='pass'
    prior=task_runtime.read_record(folder/'state.json')
    # Never modify historical records solely because the toolkit was upgraded.
    # Explicit new verification records, however, must obey the new gate policy.
    status='pass' if complete else 'fail' if assessment.get('status')=='fail' or record.get('outcome',{}).get('status')=='fail' else 'blocked'
    stage='ready_for_human_release_review' if complete else 'awaiting_acceptance'
    with redirect_stdout(sys.stderr):
        eng.write_json(folder/'lead-backend-verification.json',record)
        eng.save_state(folder,stage,lead_verified=complete,reviewer='lead',verification='lead-backend-verification.json',revision=prior.get('revision',0),acceptance=assessment,acceptance_policy=38 if code_quality.required(folder) else 36)
    return status,stage,assessment


def verify_delegated_backend_task(task_id, project, test_filter, reviewed=False, review_notes='', reviewed_files=None, documentation_reviews=None, documentation_gaps=None):
    """Bind a real Lead-side test execution to an existing implementation task.

    The Lead must have inspected code independently. No arbitrary shell or
    human-supplied PASS claims; runner output determines verification status.
    """
    if not _authorized_delegate():
        return response('blocked', reason='Lead MCP authorization missing')
    if not isinstance(task_id,str) or not re.fullmatch(r'[a-z0-9-]{8,120}',task_id):
        return response('blocked',reason='Invalid task ID')
    folder=project_state(ROOT)/'runs'/task_id
    if folder.is_symlink() or not (folder/'task.json').is_file():
        return response('blocked',reason='Unknown task')
    if reviewed is not True or not isinstance(review_notes,str) or not review_notes.strip():
        return response('blocked',reason='Independent code review and meaningful review_notes required')
    try:
        build=_sync_lead_build(folder)
        state=json.loads((folder/'state.json').read_text(encoding='utf8'))
    except (OSError,ValueError):
        return response('blocked',reason='Missing Builder execution evidence')
    if state.get('stage')=='abandoned':return response('blocked',reason='Task abandoned; use current plan item')
    if build.get('scope_review_required'):return response('blocked',reason='Reconcile pending scope observations before verification')
    # A Builder may write valid source, then report 'blocked' solely because
    # its sandbox cannot download Maven dependencies. Permit Lead-side
    # independent recovery only with an explicit list of inspected real files.
    if build.get('status')!='done':
        if build.get('interrupted') or state.get('resumable'):
            return response('blocked',reason='Interrupted Builder must finish the same task before acceptance; request_builder_revision')
        if build.get('status')!='blocked' or not isinstance(reviewed_files,list) or not reviewed_files:
            return response('blocked',reason='Builder has not completed implementation; supply reviewed_files for a recoverable blocked build')
        for rel in reviewed_files:
            if not isinstance(rel,str) or not rel.strip() or len(rel)>350:
                return response('blocked',reason='Invalid reviewed file path')
            candidate=(ROOT/rel).resolve()
            if not candidate.is_relative_to(ROOT.resolve()) or not candidate.is_file() or (ROOT/rel).is_symlink():
                return response('blocked',reason='Reviewed implementation file unavailable or outside project')
    elif build.get('questions'):
        return response('blocked',reason='Builder implementation remains ambiguous')
    if state.get('stage') in ('queued_for_builder','implementing','repairing','verifying','lead_implementing','lead_takeover_required') or orch.active_builders(ROOT):
        return response('blocked',reason='Implementation is not finished')
    if not _checkpoint_current(folder):return response('blocked',reason='Checkpoint has new or unfinished items; prepare the current integrated acceptance task')
    if _requires_integrated_checkpoint(folder):return response('blocked',reason='Use review_work_slice for implementation review without mandatory interim acceptance, then prepare_checkpoint_acceptance for combined verification')
    # A recovered old blocked implementation must supply actual paths for risk planning.
    if reviewed_files and not build.get('changed_files'):
        build={**build,'changed_files':reviewed_files}
        with redirect_stdout(sys.stderr):__import__('eng').write_json(folder/'build.json',build)
    try:docs= documentation_review.record(folder,documentation_reviews,documentation_gaps)
    except (ValueError,OSError) as exc:return response('blocked',reason=str(exc))
    if docs['status']=='incomplete':return response('blocked',reason='Review final documentation and resolve gaps before acceptance',documentation_review=docs)
    quality=code_quality.report(folder)
    if quality['status']=='incomplete':return response('blocked',reason='Complete current source code review before acceptance',code_review=quality)
    result,evidence_source=_backend_evidence(folder,project,test_filter)
    record={'task_id':task_id,'verified_at':time.time(),'project':project,'test_filter':test_filter,
            'review_notes':review_notes.strip(),'reviewed_files':reviewed_files or build.get('changed_files',[]),
            'outcome':result,'evidence_source':evidence_source}
    status,stage,coverage=_acceptance_state(folder,task_id,record)
    return response(status,task_id=task_id,task_stage=stage,backend_test_status=result.get('status'),
                    evidence=result,evidence_path=str((folder/'lead-backend-verification.json').relative_to(ROOT)),
                    acceptance=coverage,reason='Required acceptance incomplete; run missing checks and finalize without rerunning current passes' if status=='blocked' else '')


def git_inspect(repository=None,diff=False,task_id=None):
    if not _authorized_delegate():
        return response('blocked',reason='Lead MCP authorization missing')
    import lead_git,eng
    try:cfg=eng.load_config()
    except SystemExit:return response('blocked',reason='Workspace configuration missing')
    return lead_git.inspect(ROOT,cfg.get('project'),repository=repository,diff=diff is True,task_id=task_id)


def git_commit(repository,paths,message,explicit_user_request=False,requested_by_user=''):
    if not _authorized_delegate():
        return response('blocked',reason='Lead MCP authorization missing')
    import lead_git,eng
    try:cfg=eng.load_config()
    except SystemExit:return response('blocked',reason='Workspace configuration missing')
    return lead_git.commit(ROOT,cfg.get('project'),repository=repository,paths=paths,
                           message=message,explicit_user_request=explicit_user_request,
                           requested_by_user=requested_by_user)


def finalize_delegated_task(task_id,reviewed=False,review_notes='',deleted_paths=None,
                            project=None,test_filter=None,supersedes_task_id=None,documentation_reviews=None,documentation_gaps=None,ui_review=None,
                            open_points=None,requirements=None):
    """Record actual Lead review for a deletion or other completed Builder task.

    Reuses only task-linked, post-Builder passing verification or runs a focused
    backend test. A prior task may be superseded but its evidence remains intact.
    """
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(task_id)
    if not folder:return response('blocked',reason='Unknown task')
    if reviewed is not True or not isinstance(review_notes,str) or not review_notes.strip():
        return response('blocked',reason='Explicit independent review and factual review_notes required')
    import task_runtime,acceptance_audit,eng
    build=_sync_lead_build(folder)
    state=task_runtime.read_record(folder/'state.json')
    if state.get('stage')=='abandoned':return response('blocked',reason='Task abandoned; use current plan item')
    if build.get('scope_review_required'):return response('blocked',reason='Reconcile pending scope observations before finalization')
    if state.get('stage')=='ready_for_human_release_review' and state.get('lead_verified') and state.get('acceptance_policy') in (35,36,38):
        coverage=task_acceptance_report(task_id)
        if coverage.get('acceptance',{}).get('status')=='pass' and documentation_reviews is None and documentation_gaps is None and ui_review is None and not (folder/'ui-review.json').exists():
            return response('ready',task_id=task_id,task_stage=state['stage'],note='Current required gates already verified; no tests rerun')
    if state.get('stage') in task_runtime.RUNNING or state.get('stage') in ('lead_implementing','lead_takeover_required') or orch.active_builders(ROOT):
        return response('blocked',reason='Implementation not finished; complete implementation first')
    if not _checkpoint_current(folder):return response('blocked',reason='Checkpoint has new or unfinished items; prepare the current integrated acceptance task')
    if _requires_integrated_checkpoint(folder):return response('blocked',reason='Use review_work_slice for this slice; finalize the integrated checkpoint after all items')
    if build.get('status')!='done' or build.get('questions'):
        return response('blocked',reason='Builder has no completed unambiguous implementation')
    reported=build.get('changed_files')
    if not isinstance(reported,list) or not reported:
        return response('blocked',reason='Builder reported no changed files to review')
    deleted_paths=deleted_paths or []
    if not isinstance(deleted_paths,list):
        return response('blocked',reason='Invalid deleted_paths list')
    for item in deleted_paths:
        if not isinstance(item,str) or item not in reported:
            return response('blocked',reason='Each deleted path must occur in the Builder change report')
        path=Path(item)
        resolved=(ROOT/path).resolve()
        if path.is_absolute() or '..' in path.parts or not resolved.is_relative_to(ROOT.resolve()):
            return response('blocked',reason='Deletion path outside workspace')
        if (ROOT/path).exists() or (ROOT/path).is_symlink():
            return response('blocked',reason=f'Deleted path still exists: {item}')
    if len(set(deleted_paths)) != len(deleted_paths):
        return response('blocked',reason='Duplicate deleted paths')
    import design_review
    problems,detail=_open_review_work(folder,documentation_reviews,documentation_gaps,open_points=open_points,requirements=requirements,final=True)
    revision=acceptance_audit.revision_fingerprint(folder)
    problems+=design_review.open_work(ROOT,folder,ui_review,revision)
    if problems:return _review_blocked(problems,detail)
    if ui_review is not None:
        try:
            visual=design_review.record(ROOT,folder,ui_review,revision)
        except (ValueError,OSError) as exc:
            return response('blocked',reason=str(exc))
        # Screens that nobody could open do not hold work back; the result says so.
        if visual['status']=='changes_required':
            return response('blocked',reason='Have the Builder correct the design findings before final acceptance',ui_review=visual)
    else:
        prior=orch.read_record(folder/'ui-review.json')
        if prior and not design_review.is_current(ROOT,prior,revision):
            return response('blocked',reason='Re-review previously recorded UI/UX scope with current evidence')
        if not prior:
            source_tasks=orch.read_record(folder/'task.json').get('source_tasks',[])
            if any(isinstance(t,str) and re.fullmatch(r'[a-z0-9-]{8,120}',t)
                   and orch.read_record(folder.parent/t/'ui-review.json').get('status','no_visual_change')!='no_visual_change' for t in source_tasks):
                return response('blocked',reason='Record integrated UI/UX review for the changed surfaces; reuse valid current evidence without unnecessary reruns')
    # A deletion-only task may legitimately leave no source file to inspect.
    # Review notes assert the Lead inspected the remaining sources and paths.
    if project is not None and (not isinstance(project,str) or Path(project).is_absolute() or '..' in Path(project).parts):
        return response('blocked',reason='Project path must be workspace-relative')
    if test_filter is not None:
        result,evidence_source=_backend_evidence(folder,project,test_filter)
    else:
        result,evidence_source=None,'recorded_task_acceptance'
    coverage=task_acceptance_report(task_id)
    report=coverage.get('acceptance',{})
    if result is None and report.get('status')=='pass' and report.get('coverage')=='documentation_only':
        result={'status':'pass','kind':'documentation_review','tests_executed':False}
        evidence_source='document_review_only'
    if result is None:
        current=acceptance_audit.current(folder)
        result=next((e['evidence'] for e in reversed(current) if e.get('result')=='pass'),None)
    if result is None and report.get('status')=='pass' and report.get('accepted_without'):
        # Nothing passed, and the developer accepted every check that is missing or fails.
        result={'status':'pass','kind':'developer_exception','tests_executed':bool(report.get('observed_gates'))}
        evidence_source='developer_accepted_without_checks'
    if result is None:
        return response('blocked',reason=('Some checks still hold this work back; see acceptance.next_steps' if report.get('next_steps') else
                        'No current passing task-linked check; run required acceptance gates first'),acceptance=report)
    record={'task_id':task_id,'verified_at':time.time(),'project':project,
            'test_filter':test_filter,'review_notes':review_notes.strip(),
            'reviewed_files':reported,'confirmed_deleted_paths':deleted_paths,
            'evidence_source':evidence_source,'outcome':result}
    status,stage,report=_acceptance_state(folder,task_id,record)
    if status!='pass':
        return response(status,task_id=task_id,task_stage=stage,acceptance=report,
                        reason='Required acceptance gates not all passed; run missing or failed gates and finalize again',
                        verification_source=evidence_source)
    superseded=None
    if supersedes_task_id is not None:
        prior=_task_folder(supersedes_task_id)
        if not prior or prior==folder:
            return response('pass',task_id=task_id,task_stage='ready_for_human_release_review',
                            note='Verified, but prior task not identified; no supersession applied')
        old_build=task_runtime.read_record(prior/'build.json')
        old_paths=old_build.get('changed_files',[])
        old_state=task_runtime.read_record(prior/'state.json')
        if (isinstance(old_paths,list) and old_paths and set(old_paths)==set(deleted_paths)
                and old_state.get('stage')=='ready_for_human_release_review'):
            with redirect_stdout(sys.stderr):
                eng.save_state(prior,'superseded',lead_verified=True,superseded_by=task_id,
                               reason='Verified deletion task removed all files from this earlier task')
            superseded=supersedes_task_id
    import before_after
    coverage=task_acceptance_report(task_id)
    known=sorted({name for row in coverage.get('acceptance',{}).get('test_comparison',{}).values() for name in row.get('already_failing',[])})
    return response('pass',task_id=task_id,task_stage='ready_for_human_release_review',**({'already_failing_before_this_work':known} if known else {}),
                    **({'not_compared_with_before':missed} if (missed:=before_after.not_recorded(folder)) else {}),
                    verification_source=evidence_source,confirmed_deleted_paths=deleted_paths,
                    superseded_task=superseded,acceptance=coverage.get('acceptance',{}),
                    **({'result_for_developer':told} if (told:=__import__('completion').for_developer(ROOT,folder,coverage.get('acceptance'))) else {}),
                    **({'design':design} if (design:=design_review.verdict(ROOT,folder)) else {}),
                    note=('The developer accepted this work without some of its checks. Name them when you report the result: '
                          +', '.join(x['label'] for x in coverage['acceptance']['accepted_without'].values())
                          if coverage.get('acceptance',{}).get('accepted_without') else
                          'Independent review and all selected current-revision acceptance gates passed; human release approval remains separate'))


def _prepare_performance_tools(args):
    if not _authorized_delegate():
        return response('blocked',reason='Lead MCP authorization missing')
    try:
        return __import__('performance_engineering').prepare_tools(ROOT,**args)
    except (OSError,ValueError,RuntimeError,TypeError) as exc:
        return response('blocked',reason=str(exc))


def _performance_benchmark(args, *, cancel_event=None):
    if not _authorized_delegate():
        return response('blocked',reason='Lead MCP authorization missing')
    import performance_engineering as perf
    import verification_coordination as coordination
    try:
        plan=perf.validate_plan(**{k:args.get(k) for k in (
            'target','routes','stages','max_vus','p95_ms','p99_ms','error_percent',
            'isolated_target_confirmed','request_budget')})
        with coordination.reserve(ROOT,'performance',args.get('project'),integrated=True):
            return perf.run(ROOT,args.get('project'),plan,resource_pids=args.get('resource_pids'),
                            context=args.get('context'),cancel_event=cancel_event)
    except coordination.Busy as exc:
        return response('blocked',reason=str(exc),blocker='verification_active')
    except (OSError,ValueError,TypeError) as exc:
        return response('blocked',reason=str(exc))


def _ui_design(args):
    import design_review
    if not _authorized_delegate():
        return response('blocked',reason='Lead MCP authorization missing')
    try:
        result=__import__('ui_quality').design_context(ROOT,args.get('project'),args.get('decisions'))
        start=design_review.starting_points(ROOT,result['project']) if args.get('decisions') is None else None
        if start:
            result.update(starting_points=start,starting_points_use='Dealt by chance so that products do not all start from the same page. For a new product or a redesign, build at least one of three directions on them, compare the directions as pictures, and drop a point that makes the page poorer or that the user ruled out. For an existing product, ignore them and record its design.')
        return response('ready',**result)
    except (TypeError,ValueError,OSError) as exc:
        return response('blocked',reason=str(exc))


def _task_folder(task_id):
    if not isinstance(task_id,str) or not re.fullmatch(r'[a-z0-9-]{8,120}',task_id):return None
    folder=project_state(ROOT)/'runs'/task_id
    if folder.is_symlink() or not (folder/'task.json').is_file():return None
    state=orch.read_record(folder/'state.json')
    worker=orch.read_record(folder/'worker.json')
    if state.get('stage') not in orch.RUNNING:
        orch.normalize_private_scope_state(ROOT,folder)
    return folder


def _builder_active(folder):
    """Whether this task's own Builder still works. Others do not hold up its review."""
    return any(row['task_id']==folder.name for row in orch.active_builders(ROOT))


def _retry_known_startup_failure(folder):
    """One safe retry for a pre-provider lease refusal, not an interrupted edit."""
    with orch.mutation_guard(ROOT):
        state = orch.read_record(folder/'state.json')
        reason = str(state.get('reason', ''))
        if state.get('stage') != 'blocked' or not state.get('resumable'):
            return None
        if state.get('blocker') != 'session_start_blocked' and not (
            state.get('blocker') == 'worker_interrupted' and
            'native chat is active; cannot resume that session concurrently' in reason
        ):
            return None
        rev = orch.read_record(folder/'revision-request.json').get('number', 0)
        if type(rev) is not int or rev < 0:
            return None
        marker = folder/f'native-start-retry-{rev}.json'
        if marker.exists():
            return None
        result = _resume_builder({'task_id':folder.name})
        if result.get('status') == 'queued':
            orch.put(marker, {'worker_pid':result['worker_pid'], 'retried_at':time.time()})
            return result
        return None


def _pending_review(folder):
    """Name what the Lead must read next, saving a separate status call."""
    try:
        quality=code_quality.report(folder)
        documents=documentation_review._required(folder)
        import completion
        left=completion.report(ROOT,folder)
    except (OSError,ValueError,TypeError,KeyError) as exc:
        return {'reason':f'Use task_code_review: {type(exc).__name__}'}
    planned=bool(orch.read_record(folder/'task.json').get('work_plan_id'))
    return {'source_files':quality.get('missing_files',[]),'documents':documents,
            'open_findings':quality.get('open_findings',[]),
            **({'open_points':left['open_points'],'open_points_use':completion.HOW} if left.get('open_points') else {}),
            'next_step':'Read every listed file independently, then '+(
                'call review_work_slice once with code_review and documentation_reviews.' if planned else
                'record_code_review before finalizing.')}


def wait_for_builder(task_id, timeout_seconds=BUILDER_WAIT_SECONDS, *, cancel_event=None, progress=None):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(task_id)
    if not folder:return response('blocked',reason='Unknown task')
    import task_runtime
    import runtime_recovery
    runtime_recovery.recover(ROOT)
    if cancel_event is None or not cancel_event.is_set():
        _retry_known_startup_failure(folder)
    # Explicit completion subscriptions are never refused based on plan labels.
    # Independent work is advertised through work_plan_status, not a hard
    # prerequisite: legacy/misclassified inspections can themselves be blocked.
    # This guarantees the safe escape path even if a plan item is misclassified.
    def trace(event, **details):
        try:
            with (folder/'wait-events.jsonl').open('a',encoding='utf8') as f:
                f.write(json.dumps({'event':event,'time':time.time(),'release':TOOLKIT_RELEASE,'build':TOOLKIT_BUILD,**details})+'\n')
        except OSError:pass
    import wait_guard
    lease = os.environ.get('GASTON_SESSION_LEASE')
    attempt = wait_guard.attach(folder, lease)
    trace('registered',requested_timeout=timeout_seconds,effective_timeout=BUILDER_WAIT_SECONDS,attempt=attempt)
    started=time.monotonic()
    waited=task_runtime.wait_worker(folder,timeout_seconds=BUILDER_WAIT_SECONDS,cancel_event=cancel_event,progress=progress)
    if not _authorized_delegate():return response('blocked',reason='Lead ownership changed during wait; no settlement performed')
    if waited.get('builder_finished'):
        recovered = runtime_recovery.recover(ROOT)
        if any(row['task_id'] == task_id for row in recovered):
            waited.update(stage='blocked',status='blocked',resumable=True,next_action='resume_builder')
    remaining=int(BUILDER_WAIT_SECONDS-(time.monotonic()-started))
    if waited.get('status')=='blocked' and remaining>0 and (cancel_event is None or not cancel_event.is_set()):
        retried=_retry_known_startup_failure(folder)
        if retried:
            attempt = wait_guard.attach(folder, lease)
            trace('native_retry',worker_pid=retried['worker_pid'],attempt=attempt)
            waited=task_runtime.wait_worker(folder,timeout_seconds=remaining,cancel_event=cancel_event,progress=progress)
            if waited.get('builder_finished'):
                runtime_recovery.recover(ROOT)
    if waited.get('status')=='blocked':
        state=orch.read_record(folder/'state.json')
        pending=[x for x in runtime_recovery.incidents(ROOT) if x.get('task_id')==task_id and x.get('status')!='candidate_applied']
        if pending:waited.update(repair_incidents=pending,next_action='Investigate toolkit incident before retrying Builder')
        elif state.get('blocker')=='provider_quota':
            import recovery_consent
            recovery=recovery_consent.current(folder)
            waited.update(resumable=True,provider_retry_hint=state.get('provider_retry_hint'),recovery=recovery,
                          next_action='Ask developer whether to schedule one-time recovery. Do not schedule without explicit yes; confirm timezone. If declined preserve task for manual resume.' if not recovery or recovery.get('decision')=='pending' else 'Respect recorded recovery decision; do not schedule again.')
        elif state.get('resumable'):waited.update(resumable=True,next_action='resume_builder')
    if waited.get('builder_finished'):
        build=orch.read_record(folder/'build.json')
        outcome=build.get('builder_outcome')
        if isinstance(outcome,dict):
            waited['implementation_outcome']=outcome
            if outcome.get('classification') in ('no_change','no_reported_implementation_with_observed_delta') and orch.read_record(folder/'state.json').get('blocker')=='builder_no_change':
                if outcome.get('developer_message'):waited['developer_message']=outcome['developer_message']
                waited.update(status='blocked',next_action='Tell the developer the developer_message, in their language; the choice of model is theirs. Inspect the actual provider log and requirement. Do not count this as implementation or abandon Builder for other tasks. Correct a diagnosed blocker or verify the requested behavior was already satisfied; no blind retries.')
    wait_guard.finish(folder, lease, attempt, waited, cancelled=cancel_event is not None and cancel_event.is_set())
    trace('settled',status=waited.get('status'),builder_finished=waited.get('builder_finished'),elapsed=waited.get('elapsed_wait_seconds'),attempt=attempt)
    if waited.get('builder_finished') and waited.get('status')=='ready' and not waited.get('questions'):
        waited['review']=_pending_review(folder)
    return {**waited,'task_id':task_id,'toolkit_release':TOOLKIT_RELEASE,'toolkit_build':TOOLKIT_BUILD,'metrics':task_runtime.task_metrics(folder)}


def _wait_call(args, **options):
    if args.get('task_ids'):
        named=[*([args['task_id']] if args.get('task_id') else []),*args['task_ids']] if isinstance(args['task_ids'],list) else args['task_ids']
        return _wait_for_first_builder(named,**options)
    return wait_for_builder(args.get('task_id'),args.get('timeout_seconds',BUILDER_WAIT_SECONDS),**options)


def _wait_for_first_builder(task_ids, *, cancel_event=None, progress=None):
    """Collect whichever Builder finishes first; the others keep working."""
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    if not isinstance(task_ids,list) or not task_ids or len(task_ids)>16:return response('blocked',reason='Name the Builder tasks in task_ids')
    folders=[_task_folder(tid) for tid in dict.fromkeys(tid if isinstance(tid,str) else None for tid in task_ids)]
    if None in folders:return response('blocked',reason='Unknown task in task_ids')
    import runtime_recovery,task_runtime,wait_guard
    runtime_recovery.recover(ROOT)
    lease=os.environ.get('GASTON_SESSION_LEASE')
    open_work=[folder for folder in folders if not wait_guard.collected(folder,lease)] or folders[:1]
    if len(open_work)==1:first=open_work[0]
    else:
        for folder in open_work:_retry_known_startup_failure(folder)
        attempts={folder:wait_guard.attach(folder,lease) for folder in open_work}
        first=None
        try:first=task_runtime.wait_first(open_work,cancel_event=cancel_event,progress=progress)
        finally:
            for folder,attempt in attempts.items():
                if folder!=first:wait_guard.finish(folder,lease,attempt,{'status':'other_builder_finished' if first else 'cancelled'})
        if first is None:return response('cancelled',builder_finished=False,reason='Completion subscription cancelled; no Builder was stopped')
    out=wait_for_builder(first.name,cancel_event=cancel_event,progress=progress)
    left=[folder.name for folder in open_work if folder!=first]
    if left:out.update(still_to_collect=left,next_step='Handle this result now, start any item listed in builders_can_start_together, then call wait_for_builder with task_ids='+json.dumps(left)+' plus any newly started task.')
    return out


def get_task_metrics(task_id):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(task_id)
    if not folder:return response('blocked',reason='Unknown task')
    import task_runtime
    return response('ready',**task_runtime.task_metrics(folder))


def task_verification_plan(task_id, unaffected_clients=None, focused_checks=None):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(task_id)
    if not folder:return response('blocked',reason='Unknown task')
    import eng, verification_brief, acceptance_audit, completion
    task=eng.load_json(folder/'task.json')
    build=_sync_lead_build(folder)
    if not build:return response('blocked',reason='No implementation file changes to plan from')
    cfg=eng.load_config()
    def produce(clients,focus):
        return verification_brief.produce(ROOT,task,build,cfg,
                review_only_documents=acceptance_audit.declared_review_documents(folder),
                unaffected_clients=clients,focused_checks=focus,local_checks=completion.required(folder))
    if unaffected_clients is None and focused_checks is None:
        prior=acceptance_audit.current_client_review(folder,cfg)
        result=produce(prior.get('clients',{}),prior.get('focused_checks',{}))
    else:
        if unaffected_clients is not None and (not isinstance(unaffected_clients,dict) or len(unaffected_clients)>32
                or any(not isinstance(k,str) or not isinstance(v,str) or not v.strip()
                       or len(v)>4000 for k,v in unaffected_clients.items())):
            return response('blocked',reason='Provide exact client project paths with inspected impact findings')
        if focused_checks is not None and not verification_brief.valid_focused_checks(focused_checks):
            return response('blocked',reason='Provide exact managed gate, project, test selections and inspected impact rationale')
        try:
            import verification_coordination as coordination
            with orch.mutation_guard(ROOT):
                _,task,_=orch._idle_task(ROOT,task_id)
                if orch.active_builders(ROOT) or coordination.active(ROOT):
                    raise ValueError('Complete active implementation or verification before recording impact review')
                build=_sync_lead_build(folder)
                if build.get('status')!='done' or build.get('questions') or build.get('scope_review_required'):
                    raise ValueError('Complete and reconcile implementation before recording impact review')
                prior=acceptance_audit.current_client_review(folder,cfg)
                clients=prior.get('clients',{}) if unaffected_clients is None else unaffected_clients
                focus=prior.get('focused_checks',{}) if focused_checks is None else focused_checks
                signature=acceptance_audit.client_impact_signature(folder,cfg) if clients or focus else None
                if (clients or focus) and not signature:
                    raise ValueError('Cannot bind impact review to current workspace and task revision')
                result=produce(clients,focus)
                eligible={entry['project'] for entry in result.get('excluded_client_checks',[])}
                if set(clients)!=eligible:
                    raise ValueError('Only inferred, untouched client gates may be excluded; direct, explicit and custom checks remain required')
                if focus!=result.get('focused_checks',{}):
                    raise ValueError('Focused scope must match a selected managed gate/project; explicit full, custom, always and broad high-risk backend gates remain required')
                if signature and acceptance_audit.client_impact_signature(folder,cfg)!=signature:
                    raise ValueError('Workspace changed during impact review; inspect the current revision')
                orch.put(folder/'client-impact-review.json',{'clients':clients,'focused_checks':focus,'signature':signature,'recorded_at':time.time()})
        except (OSError,ValueError,RuntimeError) as exc:return response('blocked',reason=str(exc))
    _,summary=acceptance_audit.assess(folder,result)
    result['pending_calls']=acceptance_audit.pending_calls(task_id,result,summary)
    with redirect_stdout(sys.stderr):eng.write_json(folder/'verification-plan-lead.json',result)
    return response(result['status'],**{k:v for k,v in result.items() if k!='status'})

def run_task_acceptance_check(task_id,kind,project=None,test_filter=None,relative_path=None,force=False,
                              allow_network=False,explicit_developer_approval=False,approval_quote='',*,cancel_event=None,allow_docker=False,docker_approval_quote='',timeout_seconds=600,docker_fixture_contract=None,browser_project=None,local_check=None):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(task_id)
    if not folder:return response('blocked',reason='Unknown task')
    import acceptance_audit,evidence_efficiency,task_runtime
    if kind not in acceptance_audit.GATE_TYPES or kind in ('native_unit','native_integration'):return response('blocked',reason='Use run_native_project_tests for declared native suites')
    if browser_project is not None and kind!='web':return response('blocked',reason='Playwright project applies only to web checks')
    if local_check is not None and kind!='web_verify':return response('blocked',reason='Local npm check applies only to web_verify')
    if kind=='web_verify' and test_filter is not None:return response('blocked',reason='Select a local_check script; web_verify does not accept a browser or Java test filter')
    limit=MAX_BROWSER_TIMEOUT_SECONDS if kind=='web' else 1200
    if type(timeout_seconds) is not int or not 1<=timeout_seconds<=limit:
        return response('blocked',reason=f'Acceptance timeout must be between 1 and {limit} seconds for {kind}')
    if docker_fixture_contract is not None and (kind!='web' or not allow_docker):
        return response('blocked',reason='Invocation Docker fixture contracts require scoped browser Docker')
    if allow_docker and (allow_network or kind not in ('backend','api','web')):
        return response('blocked',reason='Scoped Docker applies to offline backend, API or browser checks only')
    if allow_network and kind not in ('backend','api'):
        if kind!='web':return response('blocked',reason='Network approval applies only to backend, API and browser checks')
        import network_isolation
        if network_isolation.isolation_implemented():return response('blocked',reason=_BROWSER_STAYS_ISOLATED)
    if allow_network and (explicit_developer_approval is not True or not isinstance(approval_quote,str) or not approval_quote.strip()):
        return response('blocked',reason='Online dependency access requires explicit developer approval for this exact check',
                        network_allowed=False,network_policy='offline',network_usage='not_used_by_build_tool',network_attempted=False,
                        network_scope='Maven/Gradle dependency resolution only; project build/test code is not OS-network-isolated')
    state=__import__('task_runtime').read_record(folder/'state.json')
    if state.get('stage') in ('superseded','abandoned'):return response('blocked',reason='Task retired; use current plan item or replacement')
    if state.get('stage') in ('queued_for_builder','implementing','repairing','verifying','lead_implementing','lead_takeover_required'):
        return response('blocked',blocker='workspace_not_idle',requires_idle_workspace=True,active_builder_tasks=orch.active_builders(ROOT),
                        reason='This acceptance task is still being implemented; collect completion first',
                        task_id=task_id, recovery_hint=('If the developer cancelled and reverted this Lead task, inspect its scope and use abandon_empty_lead_task with explicit confirmation. Do not fabricate edits.' if state.get('stage')=='lead_implementing' else None))
    task=task_runtime.read_record(folder/'task.json')
    project=_verification_project(kind,project)
    # Avoid accidentally expanding a reviewed focused plan when the selector is omitted.
    if kind in ('backend','web','web_verify') and test_filter is None and browser_project is None and local_check is None and not force:
        impact=task_runtime.read_record(folder/'client-impact-review.json')
        if impact.get('focused_checks'):
            plan=task_verification_plan(task_id)
            gate=acceptance_audit.GATE_TYPES[kind]
            matches=[c for c in plan.get('selected_checks',[]) if c['name'].split('__',1)[0]==gate
                     and (project is None or c['cwd']==project)]
            if len(matches)==1 and matches[0].get('test_selections'):
                selections=matches[0]['test_selections']
                if len(selections)!=1:return response('blocked',reason='Run each reviewed selection, not the unrelated full suite',planned_test_selections=selections,project=matches[0]['cwd'])
                project=matches[0]['cwd'];test_filter=selections[0].get('test_filter');browser_project=selections[0].get('browser_project');local_check=selections[0].get('local_check')
    import verification_coordination as coordination
    if cancel_event is not None and cancel_event.is_set():return response('blocked',reason='Verification cancelled before execution')
    try:
        with coordination.reserve(ROOT,kind,project,integrated=bool(task.get('checkpoint_acceptance')),task_id=task_id) as reservation:
            token = _VERIFICATION_CANCEL.set(cancel_event)
            job_token = _VERIFICATION_JOB.set(reservation.get('windows_job'))
            try:
                return _run_reserved_acceptance(task_id,kind,project,test_filter,relative_path,force,folder,task,reservation,cancel_event,
                                                allow_network=allow_network,explicit_developer_approval=explicit_developer_approval,
                                                approval_quote=approval_quote,
                                                **({'allow_docker':True,'docker_approval_quote':docker_approval_quote} if allow_docker else {}),
                                                **({'timeout_seconds':timeout_seconds} if timeout_seconds!=600 else {}),
                                                **({'docker_fixture_contract':docker_fixture_contract} if docker_fixture_contract is not None else {}),
                                                **({'browser_project':browser_project} if browser_project is not None else {}),
                                                **({'local_check':local_check} if local_check is not None else {}))
            finally:
                _VERIFICATION_JOB.reset(job_token)
                _VERIFICATION_CANCEL.reset(token)
    except coordination.Busy as exc:
        return response('blocked',reason=str(exc),requires_idle_workspace=exc.fields['blocker']=='workspace_not_idle',**exc.fields)
    except (OSError,ValueError) as exc:return response('blocked',reason='Verification coordination: '+str(exc))


def _reusable_offline_backend(entry):
    """Reuse evidence only if the original check proved enforced offline execution.

    A prior online grant, or an older dependency-flag-only receipt, cannot
    authorize or establish an isolated check on the current task.
    """
    evidence = entry.get('evidence') or {}
    parameters = entry.get('parameters') or {}
    return (evidence.get('network_enforced') is True
            and evidence.get('network_allowed') is False
            and parameters.get('network_allowed') is False
            and not parameters.get('network_approval_quote')
            and (not evidence.get('docker_allowed') or evidence.get('docker_cleanup')=='complete'))


def _run_reserved_acceptance(task_id,kind,project,test_filter,relative_path,force,folder,current_task,reservation,cancel_event,
                             *,allow_network=False,explicit_developer_approval=False,approval_quote='',allow_docker=False,docker_approval_quote='',timeout_seconds=600,docker_fixture_contract=None,browser_project=None,local_check=None):
    import acceptance_audit,evidence_efficiency,task_runtime
    # Slice checks select concrete changed JUnit test classes automatically;
    # integrated acceptance retains full-suite verification.
    if kind=='backend' and test_filter is None and current_task.get('work_plan_id') and not current_task.get('checkpoint_acceptance'):
        test_filter=evidence_efficiency.focused_test_selector(ROOT,folder,project)
    if allow_network:
        if kind=='web':
            import workspace_checks
            discovered=set(workspace_checks.browser_test_folders(ROOT))
        else:
            import backend_runner
            discovered={entry['path'] for entry in backend_runner.discover(ROOT)}
        if project is None and len(discovered)==1:project=next(iter(discovered))
        if project not in discovered:
            return response('blocked',reason='Choose an exact discovered project for network approval',
                            network_allowed=False,network_attempted=False)
        denied=_grant_network('task_'+kind,project,approval_quote,task_id=task_id,
                              goal={'backend':'test','api':'managed_api','web':'browser'}[kind],test_filter=test_filter)
        if denied is not None:return denied
    if allow_docker:
        if kind=='web':
            import workspace_checks
            discovered=set(workspace_checks.browser_test_folders(ROOT))
        else:
            import backend_runner
            discovered={entry['path'] for entry in backend_runner.discover(ROOT)}
        if project is None and len(discovered)==1:project=next(iter(discovered))
        if project not in discovered:
            return response('blocked',reason='Choose an exact discovered project for Docker approval',docker_allowed=False)
        denied=_grant_docker('task_'+kind,project,docker_approval_quote,task_id=task_id,
                             goal={'backend':'test','api':'managed_api','web':'browser'}[kind],test_filter=test_filter)
        if denied is not None:return denied
    before_inputs={}
    before=acceptance_audit.revision_fingerprint(folder,input_hashes=before_inputs)
    # Keep the scheduling reservation exclusive when required, but bind evidence
    # to proven read dependencies rather than every unrelated project.
    import verification_coordination as coordination
    evidence_scope=coordination.scope_for(ROOT,kind,project)
    evidence_fingerprints=reservation['fingerprints'] or coordination.fingerprints(ROOT,evidence_scope)
    evidence_context=acceptance_audit.scoped_task_context(folder)
    if kind=='web_verify' and evidence_fingerprints and evidence_context and not force and before:
        candidates=[e for e in acceptance_audit.current(folder) if e.get('kind')=='web_verify'
                    and (e.get('parameters') or {}).get('project')==project]
        exact=[e for e in candidates if (e.get('parameters') or {}).get('local_check')==local_check]
        status,_=acceptance_audit.scoped_test_result(
            {'test_selections':[{'local_check':local_check}] if local_check is not None else []},candidates)
        if exact and status=='pass':
            last=exact[-1];params=last.get('parameters') or {}
            if (last.get('result')=='pass' and params.get('verification_scope_fingerprints')==evidence_fingerprints
                    and params.get('scoped_task_context')==evidence_context):
                return response('pass',task_id=task_id,check_id=last['id'],kind=kind,evidence=last['evidence'],
                                reused=True,note='Reused current project-local check on unchanged verified component inputs; use force for a fresh run.')
    # Reuse only a current actual backend pass, same selector and explicit project,
    # with a verifiable unchanged Git workspace fingerprint. External/runtime
    # checks deliberately run fresh; never infer them from a previous smoke test.
    workspace_before=None
    env_digest=None
    context=None
    if (kind in ('backend','web') and project is not None and before
            and not allow_network and not allow_docker and not reservation['parallel_with']
            and not (folder/'recovery-generation.json').exists() and _checkpoint_current_for_receipt(folder)):
        selection={'test_filter':test_filter,'browser_project':browser_project}
        context=evidence_efficiency.standalone_context(ROOT,kind,project)
        current=acceptance_audit.current(folder)
        # Task-linked browser executions are also reusable. Previously only
        # standalone-to-task transfer was supported, so repeated acceptance
        # calls restarted the whole managed application and browser.
        if not force and kind=='web':
            linked=evidence_efficiency.matching_task_web(ROOT,project,selection,context,current)
            if (linked and not (cancel_event and cancel_event.is_set())
                    and _authorized_delegate() and acceptance_audit.revision_fingerprint(folder)==before
                    and evidence_efficiency.standalone_context(ROOT,kind,project)==context):
                return response('pass',task_id=task_id,check_id=linked['id'],kind=kind,
                                evidence=linked['evidence'],reused=True,
                                note='Reused the current actual browser execution on identical isolated inputs; use force for a fresh run.')
        checkpoint=(evidence_efficiency.matching_checkpoint_web(ROOT,folder,project,selection,context,current)
                    if kind=='web' and not force else None)
        prior=checkpoint[1] if checkpoint else None if force else evidence_efficiency.matching_standalone(ROOT,kind,project,selection,context,current)
        if (prior and not (cancel_event and cancel_event.is_set())
                and _authorized_delegate() and acceptance_audit.revision_fingerprint(folder)==before
                and evidence_efficiency.standalone_context(ROOT,kind,project)==context):
            params={'project':project,**selection,'network_allowed':False,'network_enforced':True,
                    'verification_read_scope':reservation['read_scope'],'isolated_receipt_context':context}
            if evidence_fingerprints is not None:
                params['verification_scope_fingerprints']=evidence_fingerprints
                if evidence_context:params['scoped_task_context']=evidence_context
            source=({'task_id':checkpoint[0],'check_id':prior['id'],'recorded_at':prior['recorded_at']} if checkpoint
                    else {'standalone_check_id':prior['id'],'recorded_at':prior['recorded_at']})
            entry=acceptance_audit.record(folder,kind,prior['evidence'],parameters=params,reused_from=source)
            return response('pass',task_id=task_id,check_id=entry['id'],kind=kind,evidence=prior['evidence'],
                            reused=True,reused_from=source,note='Actual isolated execution reused on matching inputs; no test rerun.')
    if kind=='backend' and not reservation['parallel_with']:
        env_digest=evidence_efficiency.environment_fingerprint(ROOT,project)
        try:
            import eng,workspace_git
            workspace_before=workspace_git.fingerprint(ROOT,eng.load_config().get('project'),review_documents=acceptance_audit.declared_review_documents(folder))
        except (OSError,ValueError,SystemExit):pass
        if workspace_before and before and project is not None and not force and not allow_network and not allow_docker:
            candidates=[e for e in acceptance_audit.current(folder) if e.get('kind')=='backend' and (e.get('parameters') or {}).get('project')==project and (e.get('parameters') or {}).get('test_filter')==test_filter]
            if candidates:
                last=candidates[-1]
                if (_reusable_offline_backend(last) and last.get('result')=='pass' and last.get('parameters',{}).get('workspace_fingerprint')==workspace_before
                        and (not env_digest or last.get('parameters',{}).get('environment_fingerprint')==env_digest)):
                    return response('pass',task_id=task_id,check_id=last['id'],kind=kind,evidence=last['evidence'],reused=True,note='Reused actual passing check on unchanged Git workspace and environment.')
            if env_digest:
                previous=evidence_efficiency.matching_backend_evidence(ROOT,folder,project,test_filter,workspace_before,env_digest)
                if previous and _reusable_offline_backend(previous[1]) and not previous[1].get('evidence',{}).get('docker_allowed'):
                    source,prior=previous
                    prior_parameters=prior.get('parameters') or {}
                    prior_evidence=prior.get('evidence') or {}
                    reused_parameters={
                        'project':project,'test_filter':test_filter,'relative_path':relative_path,
                        'workspace_fingerprint':workspace_before,'environment_fingerprint':env_digest,
                        'network_allowed':False,
                        'network_enforced':True,
                        'network_policy':prior_parameters.get('network_policy',prior_evidence.get('network_policy','unknown')),
                        'network_usage':prior_parameters.get('network_usage',prior_evidence.get('network_usage','unknown')),
                        'network_attempted':prior_parameters.get('network_attempted',prior_evidence.get('network_attempted')),
                        'network_scope':prior_parameters.get('network_scope',prior_evidence.get('network_scope','unknown')),
                    }
                    entry=acceptance_audit.record(folder,'backend',prior['evidence'],parameters=reused_parameters,
                        reused_from={'task_id':source.name,'check_id':prior['id']})
                    return response('pass',task_id=task_id,check_id=entry['id'],kind=kind,
                                    evidence=prior['evidence'],reused=True,reused_from=entry['reused_from'],
                                    note='Identical real backend check reused on unchanged inputs; remaining integration checks are independent.')
    if kind=='backend':result=_executed_backend(run_backend_tests(project=project,goal='test',test_filter=test_filter,
        allow_network=allow_network,explicit_developer_approval=explicit_developer_approval,approval_quote=approval_quote,
        **({'_grant':_TASK_NETWORK_GRANT} if allow_network else {}),
        **({'allow_docker':True,'_docker_grant':_TASK_DOCKER_GRANT} if allow_docker else {}),
        **({'timeout_seconds':timeout_seconds} if timeout_seconds!=600 else {})))
    elif kind=='api':
        if project is None:
            import backend_runner
            options=backend_runner.discover(ROOT)
            if len(options)==1:project=options[0]['path']
        if project is None:result=response('blocked',reason='Choose the backend project for managed live HTTP verification')
        else:
            import managed_backend
            result=managed_backend.run(ROOT,project,allow_network=allow_network,
                explicit_developer_approval=explicit_developer_approval,approval_quote=approval_quote,
                **({'allow_docker':True} if allow_docker else {}))
    elif kind=='web' and allow_network:result=_run_browser_without_isolation(project,
        {'test_filter':test_filter,'browser_project':browser_project,'timeout_seconds':timeout_seconds},approval_quote)
    elif kind=='web':result=run_project_web_tests(project,**({'allow_docker':True,'_docker_grant':_TASK_DOCKER_GRANT} if allow_docker else {}),
        **({'test_filter':test_filter} if test_filter is not None else {}),**({'browser_project':browser_project} if browser_project is not None else {}),**({'timeout_seconds':timeout_seconds} if timeout_seconds!=600 else {}),
        **({'docker_fixture_contract':docker_fixture_contract} if docker_fixture_contract is not None else {}))
    elif kind=='web_verify':
        import web_acceptance
        result=_remembered(kind,project,complete=local_check is None,
            run=lambda:web_acceptance.run_local(ROOT,project,execute=execute,**({'local_check':local_check} if local_check is not None else {})))
    elif kind in ('flutter_tests','flutter_analyze'):
        import workspace_checks
        _,discovered=workspace_checks.discover(ROOT,{})
        paths=discovered.get('flutter',[])
        if project is None and len(paths)==1:project=paths[0]
        if project not in paths:result=response('blocked',reason='Select a discovered Flutter application')
        else:
            evidence=execute(['flutter','test' if kind=='flutter_tests' else 'analyze'],cwd=ROOT/project,timeout=1200 if kind=='flutter_tests' else 600)
            result=response('pass' if evidence['exit_code']==0 else 'blocked' if evidence['exit_code'] is None else 'fail',project=project,evidence=evidence)
    else:
        result=run_project_mobile_tests(project, relative_path)
    params={'project':project or result.get('project'),'test_filter':test_filter,'relative_path':relative_path}
    if kind=='web':params['browser_project']=browser_project
    if kind=='web_verify':params['local_check']=local_check
    if kind in ('backend','api','web'):
        params.update(network_allowed=result.get('network_allowed',False),
                      network_enforced=result.get('network_enforced'),
                      network_policy='approved_online' if allow_network else 'offline',
                      network_usage=result.get('network_usage','unknown'),
                      network_attempted=result.get('network_attempted'),
                      network_scope=result.get('network_scope','Maven/Gradle dependency resolution only; project test code is not OS-network-isolated'))
        if result.get('network_allowed') is True:params['network_approval_quote']=approval_quote
        if allow_docker:
            params.update(docker_allowed=result.get('docker_allowed',False),docker_approval_quote=docker_approval_quote,
                          docker_cleanup=result.get('docker_cleanup'),docker_images=result.get('docker_images',[]))
    if env_digest:params['environment_fingerprint']=env_digest
    if workspace_before:
        try:
            if workspace_git.fingerprint(ROOT,eng.load_config().get('project'),review_documents=acceptance_audit.declared_review_documents(folder))==workspace_before:params['workspace_fingerprint']=workspace_before
        except (OSError,ValueError,SystemExit):pass
    if evidence_fingerprints is not None:
        params['verification_scope_fingerprints']=evidence_fingerprints
        if evidence_context:params['scoped_task_context']=evidence_context
        if (coordination.fingerprints(ROOT,list(evidence_fingerprints))!=evidence_fingerprints
                or (evidence_context and acceptance_audit.scoped_task_context(folder)!=evidence_context)):
            result={**result,'status':'blocked','reason':'Verification source or task context changed during execution; rerun on stable inputs'}
    if cancel_event is not None and cancel_event.is_set():result={**result,'status':'blocked','reason':'Client cancelled the verification subscription; no acceptance claim'}
    after_inputs={}
    after=acceptance_audit.revision_fingerprint(folder,input_hashes=after_inputs)
    if not _authorized_delegate() or not before or after!=before:
        result={**result,'status':'blocked','reason':'Cannot bind the check to unchanged task files and current Lead; re-check current revision'}
        if before and after and after!=before:
            result['changed_verification_inputs']=acceptance_audit.changed_inputs(before_inputs,after_inputs)
    params['verification_read_scope']=reservation['read_scope']
    if (kind=='web' and context and result.get('project')==project
            and evidence_efficiency.standalone_context(ROOT,kind,project)==context):
        params['isolated_receipt_context']=context
    if cancel_event is not None and cancel_event.is_set():
        result={**result,'status':'blocked','reason':'Verification cancelled or deadline exceeded; no acceptance claim'}
    entry=acceptance_audit.record(folder,kind,result,parameters=params)
    return _judged_response(folder,entry,task_id=task_id,
                    check_id=entry['id'],kind=kind,parallel_with=reservation['parallel_with'],verification_read_scope=reservation['read_scope'],
                    note='Evidence recorded. Use task_acceptance_report for cross-component gaps; only Lead may decide acceptance.')


def _sync_lead_build(folder):
    prior=orch.read_record(folder/'build.json')
    if orch.read_record(folder/'state.json').get('stage')=='abandoned':return prior
    if prior:
        merged=orch.merge_lead_paths(folder,prior)
        if not orch.lead_paths(folder) and 'lead_changed_files' not in prior:
            merged.pop('lead_changed_files',None)
        if merged!=prior and not _builder_active(folder):
            orch.put(folder/'build.json',merged)
    return orch.read_record(folder/'build.json')

def acceptance_evidence_detail(task_id,check_id,include_logs=False):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(task_id)
    if not folder:return response('blocked',reason='Unknown task')
    import acceptance_audit,evidence_efficiency
    matches=[row for row in acceptance_audit.read(folder) if row.get('id')==check_id]
    if len(matches)!=1:return response('blocked',reason='Unknown acceptance evidence ID')
    entry=matches[0]
    result={'status':'ready','task_id':task_id,'check_id':check_id,'kind':entry.get('kind'),
            'recorded_at':entry.get('recorded_at'),'result':entry.get('result'),
            'parameters':entry.get('parameters'), 'reused_from':entry.get('reused_from'),
            'evidence':evidence_efficiency.compact_outcome(entry.get('evidence',{}),failure=entry.get('result')!='pass')}
    if include_logs:
        rel=(entry.get('evidence') or {}).get('log_path')
        if isinstance(rel,str) and rel.startswith(project_state_name()+'/local/backend-logs/'):
            path=(ROOT/rel).resolve()
            allowed=(project_state(ROOT)/'local/backend-logs').resolve()
            if path.is_relative_to(allowed) and path.is_file() and not path.is_symlink():
                import evidence_efficiency
                result['log_excerpt']=evidence_efficiency._safe_diagnostic_excerpt(path.read_text(encoding='utf8',errors='replace')[-8000:])
        else:
            result['log_excerpt']='Full log unavailable for this check'
    return result


def task_acceptance_report(task_id):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(task_id)
    if not folder:return response('blocked',reason='Unknown task')
    import task_runtime,acceptance_audit,eng,verification_brief,completion
    task=task_runtime.read_record(folder/'task.json')
    build=_sync_lead_build(folder)
    if not build:return response('blocked',reason='No implementation output yet')
    try:cfg=eng.load_config()
    except SystemExit:
        return response('blocked',reason='Workspace configuration unavailable; cannot infer cross-component coverage')
    impact=acceptance_audit.current_client_review(folder,cfg)
    plan=verification_brief.produce(ROOT,task,build,cfg,review_only_documents=acceptance_audit.declared_review_documents(folder),
                                    unaffected_clients=impact.get('clients',{}),focused_checks=impact.get('focused_checks',{}),
                                    local_checks=completion.required(folder))
    with redirect_stdout(sys.stderr):eng.write_json(folder/'verification-plan-lead.json',plan)
    results,summary=acceptance_audit.assess(folder,plan)
    summary['pending_calls']=acceptance_audit.pending_calls(task_id,plan,summary)
    expired=acceptance_audit.expired_checks(folder,results)
    if expired:summary['expired_checks']=expired
    docs=documentation_review.report(folder)
    summary['documentation_review']=docs
    quality=code_quality.report(folder)
    summary['code_review']=quality
    if (docs['status']=='incomplete' or quality['status']=='incomplete' or (plan.get('document_review_only') and docs['status']!='pass')) and summary['status']!='fail':
        summary.update(status='incomplete',coverage='partial')
    finished=completion.report(ROOT,folder,final=not _requires_integrated_checkpoint(folder),evidence=results) if completion.required(folder) else {'status':'not_required'}
    if finished['status']!='not_required':summary['completion']=finished
    if finished['status']=='incomplete' and summary['status']!='fail':summary.update(status='incomplete',coverage='partial')
    if build.get('scope_review_required'):summary.update(status='incomplete',coverage='partial',scope_review_required=build['scope_review_required'])
    if not _checkpoint_current(folder):summary.update(status='incomplete',coverage='partial',checkpoint_superseded_or_unfinished=True)
    return response('ready',task_id=task_id,acceptance=summary,recorded_checks=len(results),
                    lead_backend_verification=task_runtime.read_record(folder/'lead-backend-verification.json').get('outcome',{}).get('status'),toolkit_release=TOOLKIT_RELEASE,toolkit_build=TOOLKIT_BUILD,historical_verification_policy=task_runtime.read_record(folder/'state.json').get('acceptance_policy'))


def delegation_status(task_id):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    if not isinstance(task_id,str) or not re.fullmatch(r'[a-z0-9-]{8,120}',task_id):
        return response('blocked',reason='Invalid task ID')
    folder=project_state(ROOT)/'runs'/task_id
    if not (folder/'task.json').is_file():return response('blocked',reason='Unknown task')
    def read(name):
        try:return json.loads((folder/name).read_text(encoding='utf8'))
        except (OSError,ValueError):return {}
    state=read('state.json'); verification=read('verify.json'); build=read('build.json')
    import runtime_recovery
    if state.get('stage') in ('queued_for_builder','implementing','repairing','verifying'):
        runtime_recovery.recover(ROOT)
        state=read('state.json'); build=read('build.json')
    lead_verification=read('lead-backend-verification.json')
    currently_verified=False
    if state.get('lead_verified') and state.get('acceptance_policy') in (35,36,38) and state.get('stage')=='ready_for_human_release_review':
        currently_verified=task_acceptance_report(task_id).get('acceptance',{}).get('status')=='pass'
    return response('ready',task_id=task_id,stage=state.get('stage','queued_for_builder'),
                    summary=build.get('summary','')[:800],checks=verification.get('checks',[])[:24],
                    all_passed=currently_verified,
                    historical_lead_verified=bool(state.get('lead_verified')),toolkit_release=TOOLKIT_RELEASE,toolkit_build=TOOLKIT_BUILD,
                    reason=state.get('reason',''),
                    lead_must_review=not currently_verified,
                    blocker=state.get('blocker'),resumable=state.get('resumable',False),
                    scope_review_required=build.get('scope_review_required',[]),
                    lead_verification=lead_verification.get('outcome',{}).get('status'),
                    evidence_paths=[str(x.relative_to(ROOT)) for x in (folder/'task.json',folder/'verify.json',folder/'lead-backend-verification.json',folder/'verification-plan-lead.json',folder/'acceptance-evidence.json',folder/'lead-documentation-review.json',folder/'wait-events.jsonl',folder/'context-brief.json') if x.exists()])


def _workspace_op(name, *args, **kwargs):
    if not _authorized_delegate():
        return response('blocked',reason='Lead MCP authorization missing')
    import lead_workspace_ops
    return getattr(lead_workspace_ops,name)(ROOT,*args,**kwargs)


def _orchestrate(action, args):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    if action in ('status','usage','inspect'):
        return _orchestration_action(action,args)
    try:
        with orch.mutation_guard(ROOT):
            if action in ('delegate','resume','revision','takeover','lead_start'):
                import runtime_recovery
                runtime_recovery.reconcile_tasks(ROOT)
            return _orchestration_action(action,args)
    except (ValueError,OSError,KeyError,TypeError) as exc:return response('blocked',reason=str(exc))

def _with_design_note(report,items):
    import design_review
    items=[item for item in items if isinstance(item,dict) and item.get('kind')=='implement']
    note=design_review.plan_note(ROOT,[item.get('goal') for item in items],[path for item in items for path in item.get('paths') or []])
    return {**report,'design_next_step':note} if note else report


def _orchestration_action(action, args):
    try:
        if action=='resume':return _resume_builder(args)
        if action=='plan':return _with_design_note(orch.create_plan(ROOT,args.get('goal'),args.get('items')),args.get('items'))
        if action=='status':return orch.plan_status(ROOT,args.get('plan_id'))
        if action=='usage':
            import task_runtime
            report=orch.plan_status(ROOT,args.get('plan_id'))
            ids=list(dict.fromkeys([x['task_id'] for x in report['items'] if x.get('task_id')]+([report['checkpoint_task_id']] if report.get('checkpoint_task_id') else [])))
            data=[task_runtime.task_metrics(project_state(ROOT)/'runs'/tid) for tid in ids]
            return response('ready',plan_id=report['plan_id'],tasks=data,codex_usage_reported_tasks=sum(x['provider_usage']['tokens'] is not None for x in data),note='Only CLI-reported token counts. Unreported provider/Lead usage and savings remain unknown.')
        if action=='extend':return _with_design_note(orch.extend_plan(ROOT,args.get('plan_id'),args.get('items')),args.get('items'))
        if action=='defer':return orch.defer_until_idle(ROOT,args.get('plan_id'),args.get('item_id'),args.get('reason'))
        if action=='supersede':return orch.supersede_work_item(ROOT,args.get('plan_id'),args.get('item_id'),args.get('replacement_item_id'),args.get('reason'))
        if action=='inspect':return orch.inspect_files(ROOT,args.get('files'))
        if action=='record_inspection':return orch.inspection(ROOT,args.get('plan_id'),args.get('item_id'),args.get('evidence'),args.get('followup_items'))
        if action=='delegate':
            if args.get('risk','normal')!='normal':raise ValueError('Only authorized local low-risk operations may be delegated')
            goal=args.get('goal');criteria=args.get('acceptance_criteria');pid=args.get('plan_id');iid=args.get('item_id');preflight=args.get('preflight')
            if not isinstance(preflight,str) or not preflight.strip():raise ValueError('Perform Lead preflight first; record relevant code, decisions and test contract findings')
            if not pid:
                # One small implementation can be planned and dispatched in one call.
                item={'id':'implementation','owner':'builder','kind':'implement','goal':goal,'paths':args.get('paths'),'acceptance_criteria':criteria}
                pid=orch.create_plan(ROOT,goal,[item])['plan_id'];iid='implementation'
            if args.get('paths') is not None:
                plan,item=orch.select_item(ROOT,pid,iid,'builder','implement')
                additions=orch.normalize_scope(ROOT,args['paths'])
                orch.extend_item_scope(ROOT,plan,item,additions,reason='Explicit delegation paths: '+preflight)
            return _with_design_note(delegate_to_builder(goal,criteria,args.get('risk','normal'),args.get('specification_files'),plan_id=pid,item_id=iid,preflight=preflight),
                                     [{'kind':'implement','goal':goal,'paths':args.get('paths') or orch.get_plan(ROOT,pid)['items'].get(iid,{}).get('paths')}])
        if action=='revision':
            f=_task_folder(args.get('task_id'))
            if not f:raise ValueError('Unknown task')
            state=orch.read_record(f/'state.json')
            if state.get('blocker') not in ('provider_quota','worker_interrupted','worker_start_failed','session_start_blocked') and not (state.get('stage')=='needs_lead_decision' and state.get('clarification_only') is True and state.get('questions')):
                if args.get('failure_kind') not in ('implementation','architecture','specification','test_fixture','environment','regression') or not all(isinstance(args.get(k),str) and args[k].strip() for k in ('root_cause','reproduction')):
                    raise ValueError('Investigate actual failure first: failure_kind, root_cause and reproduction/evidence required; do not blindly retry')
                if args.get('failure_kind')=='environment':raise ValueError('Lead owns environment diagnosis and repair. Do not burn a Builder correction on environment failures.')
            builder_tests=None
            if args.get('failure_kind')=='test_fixture':
                builder_tests=_builder_test_correction_paths(f,args.get('builder_test_paths'))
            return request_builder_revision(args.get('task_id'),args.get('feedback'),args.get('specification_files'),args.get('risk','normal'),failure_kind=args.get('failure_kind'),root_cause=args.get('root_cause'),reproduction=args.get('reproduction'),builder_test_paths=builder_tests)
        if action=='review_only_docs':return orch.declare_review_only_documents(ROOT,args.get('task_id'),args.get('paths'),args.get('reason'))
        if action=='extend_scope':return orch.extend_task_scope(ROOT,args.get('task_id'),args.get('paths'),args.get('reason'))
        if action=='resolve_questions':return orch.resolve_questions(ROOT,args.get('task_id'),args.get('answers'),args.get('implementation_complete',False),args.get('completion_evidence',''))
        if action=='reconcile_scope':return orch.reconcile_scope(ROOT,args.get('task_id'),args.get('decisions'))
        if action=='abandon':return orch.abandon_empty_lead_task(ROOT,args.get('task_id'),args.get('reason'),developer_confirmed=args.get('developer_confirmed',False))
        if action=='lead_start':return start_lead_implementation(args)
        if action=='takeover':return take_over_builder_task(args)
        if action=='lead_edit':return lead_edit_files(args)
        if action=='lead_finish':return complete_lead_implementation(args)
        if action=='slice_review':return review_work_slice(args)
        if action=='checkpoint':return prepare_checkpoint_acceptance(args)
    except (ValueError,OSError,KeyError,TypeError) as exc:return response('blocked',reason=str(exc))
    return response('blocked',reason='Unknown orchestration action')


def _tests_before(folder):
    import before_after
    try:
        with redirect_stdout(sys.stderr):return before_after.capture(ROOT,folder,budget=60)
    except (OSError,ValueError,RuntimeError,TypeError,KeyError):return []


def start_lead_implementation(args):
    import eng
    pid=args.get('plan_id');iid=args.get('item_id')
    if pid:
        plan,item=orch.select_item(ROOT,pid,iid,'lead','implement')
    else:
        item={'id':'lead-implementation','owner':'lead','kind':'implement','goal':args.get('goal'),'paths':args.get('paths'),'acceptance_criteria':args.get('acceptance_criteria')}
        pid=orch.create_plan(ROOT,args.get('goal'),[item])['plan_id'];iid='lead-implementation'
        plan,item=orch.select_item(ROOT,pid,iid,'lead','implement')
    orch._scope_conflicts(ROOT,item['paths'])
    with redirect_stdout(sys.stderr):
        tid=eng.new_task(item['goal'],accept=planned_slice_requirements(plan,item,item['goal']));folder=eng.run_dir(tid)
        task=eng.load_json(folder/'task.json');task.update(owner='lead',work_plan_id=pid,work_item_id=iid,write_scope=item['paths']);eng.write_json(folder/'task.json',task)
        orch.put(folder/'build.json',{'status':'in_progress','changed_files':[],'questions':[],'implementation_owner':'lead'})
        orch.snapshot_native_lead_scope(ROOT,folder)
        __import__('completion').remember(ROOT,folder)
        eng.save_state(folder,'lead_implementing',verification_owner='reviewer');orch.bind(ROOT,plan,item,tid)
    # A failure that was already there must not look like this work's fault, nor hide it.
    unknown=_tests_before(folder)
    return response('ready',task_id=tid,plan_id=pid,**({'tests_before_not_recorded':unknown,
        'tests_before_note':'These suites could not be recorded before your work. If one fails later, check whether it failed before, and tell the developer that it was not compared.'} if unknown else {}),next_step='Use native editors or lead_edit_files in the scoped project; then complete_lead_implementation captures actual changes and run independent verification')


def take_over_builder_task(args):
    """Choose a direct small fix earlier than the mandatory two-correction limit."""
    import eng
    folder=_task_folder(args.get('task_id'))
    if not folder:raise ValueError('Unknown task')
    state=orch.read_record(folder/'state.json');task=orch.read_record(folder/'task.json');build=orch.read_record(folder/'build.json')
    if build.get('scope_review_required'):raise ValueError('Reconcile pending scope observations before takeover')
    if task.get('owner')=='lead' or state.get('lead_verified') or state.get('stage')=='slice_reviewed':raise ValueError('Task already owned by Lead or accepted; open a new scoped remediation item if needed')
    if _builder_active(folder) or not build:raise ValueError('Wait for active Builder to settle; preserve its work')
    reason=args.get('reason')
    if not isinstance(reason,str) or not reason.strip():raise ValueError('Record the inspected root cause and why this is a focused Lead repair')
    paths=orch.normalize_scope(ROOT,args.get('paths'))
    prior_scope=task.get('write_scope') or build.get('changed_files',[])
    orch.extend_task_scope(ROOT,folder.name,sorted(set(prior_scope)|set(paths)),reason)
    orch.snapshot_native_lead_scope(ROOT,folder)
    old=orch.read_record(folder/'takeover.json')
    orch.put(folder/'takeover.json',{**old,'reason':old.get('reason') or reason,'lead_fix_reason':reason,'approved_local_fix_paths':paths,'created_at':old.get('created_at',time.time())})
    with redirect_stdout(sys.stderr):eng.save_state(folder,'lead_takeover_required',revision=state.get('revision',0),verification_owner='reviewer',reason=reason)
    return response('ready',task_id=folder.name,next_step='Lead repairs with native edits or lead_edit_files, then completes and independently verifies.')


def _local_configuration_consent(edit,args,task_id):
    """Use the enrolled Lead's ordinary developer authorization.

    This local-only write does not grant network access or expose existing
    secrets. The enrolled Lead attests actual developer intent; do not
    require a second tool-created consent question or transcript replay.
    """
    provider,sid=_approval_session()
    if args.get('explicit_developer_approval') is True:
        # This is an enrolled agent's attestation, not independent proof
        # of native transcript consent.
        return None
    # Compatibility for direct current requests from older Lead guidance.
    actual,event,_,_=_native_approval_context(provider,sid)
    if event and isinstance(actual,str) and all(edit[k] in actual for k in ('path','variable','value')):
        normalized=actual.strip().casefold()
        if not normalized.startswith(('no ','do not ',"don't ",'cancel ','stop ','never ')):
            return None
    return response('approval_required',reason='The enrolled Lead must attest actual developer authorization for the exact local entry',
        instruction='If the developer already authorized this entry, retry with explicit_developer_approval=true. Do not ask again, require an exact quote, or repeat the secret. Ask a normal question only if actual authorization is missing.')


def lead_edit_files(args):
    purpose=args.get('purpose')
    tid=args.get('task_id')
    folder=_task_folder(tid) if purpose!='local_configuration' and tid is not None else None
    if not folder and purpose!='local_configuration':
        raise ValueError('Unknown task')
    if purpose=='local_configuration':
        # The existing authenticated Lead workflow handles this non-source
        # operation, independently of application Git acceptance evidence.
        # Require an enrolled Lead and its ordinary developer authorization.
        edits=args.get('edits')
        if not isinstance(edits,list) or len(edits)!=1 or not isinstance(edits[0],dict):
            return response('blocked',reason='Select exactly one local configuration edit with path, variable and value')
        edit=edits[0]
        if not {'path','variable','value'}<=set(edit) or set(edit)-{'path','variable','value','before_sha256'}:
            return response('blocked',reason='Local configuration accepts path, variable and value only (optional before_sha256=null); omit source-edit content and replacements')
        if edit.get('before_sha256') is not None:
            return response('blocked',reason='Omit before_sha256 for local configuration; the helper checks its own private file snapshot')
        if not all(isinstance(edit[k],str) and edit[k] for k in ('path','variable','value')):
            return response('blocked',reason='Invalid local configuration request')
        try:
            import local_env
            # Validate the path and variable before including them in a question.
            local_env._target(ROOT,edit['path'],edit['variable'])
            if not local_env._VALUE.fullmatch(edit['value']):
                return response('blocked',reason='Expected one valid single-token developer-supplied key')
            pending=_local_configuration_consent(edit,args,None)
            if pending is not None:return pending
            return local_env.add(ROOT,edit['path'],edit['variable'],edit['value'])
        except (OSError,ValueError,TypeError,RuntimeError,KeyError,AttributeError):
            return response('blocked',reason='Local configuration not written: require an authorized ignored untracked .env.local, valid new variable, and no active conflicting work')
    out=orch.apply_edits(ROOT,folder,args.get('edits'),purpose)
    task=orch.read_record(folder/'task.json');state=orch.read_record(folder/'state.json')
    # The worker merges the ledger at finish. Avoid overwriting its live result.
    if not _builder_active(folder):
        prior=orch.read_record(folder/'build.json')
        orch.put(folder/'build.json',orch.merge_lead_paths(folder,prior))
    if state.get('stage')=='lead_takeover_required' or task.get('owner')=='lead' and state.get('stage')!='lead_implementing':
        with redirect_stdout(sys.stderr):__import__('eng').save_state(folder,'lead_implementing',takeover=state.get('stage')=='lead_takeover_required' or state.get('takeover',False),revision=state.get('revision',0),verification_owner='reviewer')
    return {**out,'task_id':folder.name}


def complete_lead_implementation(args):
    import eng
    folder=_task_folder(args.get('task_id'))
    if not folder:raise ValueError('Unknown task')
    task=orch.read_record(folder/'task.json');state=orch.read_record(folder/'state.json')
    if state.get('stage') not in ('lead_implementing','lead_takeover_required') or not (task.get('owner')=='lead' or state.get('takeover') or state.get('stage')=='lead_takeover_required'):raise ValueError('Not a Lead-owned implementation or takeover')
    orch.capture_native_lead_edits(ROOT,folder)
    if not orch.lead_paths(folder):raise ValueError('No observed Lead edits; inspect actual scoped changes first')
    if not isinstance(args.get('summary'),str) or not args['summary'].strip():raise ValueError('Describe completed implementation and self-review')
    if _builder_active(folder):raise ValueError('Builder still active')
    prior=orch.read_record(folder/'build.json')
    if prior.get('scope_review_required'):raise ValueError('Reconcile pending scope observations before completing implementation')
    built=orch.merge_lead_paths(folder,{**prior,'status':'done','questions':[],'interrupted':False,'implementation_owner':'lead','summary':args['summary'],'takeover':bool(state.get('takeover') or state.get('stage')=='lead_takeover_required')})
    orch.put(folder/'build.json',built)
    with redirect_stdout(sys.stderr):eng.save_state(folder,'awaiting_lead_review',verification_owner='reviewer',revision=state.get('revision',0),takeover=bool(built.get('takeover')))
    return response('ready',task_id=folder.name,next_step='Review actual changes and documents. For planned slices use review_work_slice; verify the combined implementation when all work is complete. No acceptance inferred from edits.')


def _named(paths,limit=20):
    return ', '.join(paths[:limit])+(f' and {len(paths)-limit} more' if len(paths)>limit else '')


def _open_review_work(folder,documents,gaps,*,open_points=None,requirements=None,final=False):
    """Record the document review, then name everything that is still open at once.

    A refusal that names one requirement at a time costs a round trip for each.
    """
    problems,detail=[],{}
    supplied=set(documents) if isinstance(documents,dict) else set()
    # Without documents there is nothing to map: an answer about gaps is enough.
    if documents is None and gaps is not None and not documentation_review._required(folder):documents={}
    try:doc=documentation_review.record(folder,documents,gaps)
    except (ValueError,OSError) as exc:
        problems.append('documentation: '+str(exc))
        doc=documentation_review.report(folder)
        doc['missing_documents']=[name for name in doc['missing_documents'] if name not in supplied]
        doc['integration_review_required']=doc['integration_review_required'] and documentation_review.INTEGRATION_KEY not in supplied
    if doc['missing_documents']:
        problems.append('documentation_reviews needs what you found in each of: '+_named(doc['missing_documents']))
    if doc['integration_review_required']:
        problems.append(f"documentation_reviews needs {documentation_review.INTEGRATION_KEY}: whether these documents and the current code agree")
    if doc['unresolved_gaps']:
        problems.append('documentation_gaps still lists open problems. Have them corrected, review again, then pass []')
    if problems and gaps is None and not any('documentation_gaps' in text for text in problems):
        problems.append('documentation_gaps is missing: pass the open problems, or [] when there are none')
    if problems:detail['documentation_review']=doc
    quality=code_quality.report(folder)
    if quality['status']=='incomplete':
        missing=quality.get('missing_files') or []
        if missing:problems.append(f'code_review does not cover {len(missing)} changed source file'+('s: ' if len(missing)>1 else ': ')+_named(missing))
        if quality.get('open_findings'):problems.append('code_review still has open findings. Have them corrected, then record the review with findings [] and a resolution')
        detail['code_review']=quality
    import completion
    unfinished,found=completion.open_work(ROOT,folder,open_points,requirements,final=final)
    return problems+unfinished,{**detail,**found}


def _review_blocked(problems,detail):
    return response('blocked',reason='Nothing is accepted yet. Supply everything in still_needed in one call.',
                    still_needed=problems,**detail)


def review_work_slice(args):
    """Implementation review only; no mandatory interim acceptance campaign."""
    import eng,acceptance_audit
    f=_task_folder(args.get('task_id'))
    if not f:raise ValueError('Unknown task')
    task=orch.read_record(f/'task.json');state=orch.read_record(f/'state.json');build=_sync_lead_build(f)
    if not task.get('work_plan_id') or task.get('checkpoint_acceptance'):raise ValueError('Only planned implementation slices may be provisionally reviewed')
    if not _checkpoint_current(f):raise ValueError('Task superseded; review the replacement')
    if build.get('scope_review_required'):raise ValueError('Reconcile pending scope observations before slice review')
    if state.get('stage') in ('lead_implementing','lead_takeover_required') or _builder_active(f) or build.get('status')!='done' or build.get('questions'):raise ValueError('Finish implementation before review')
    if not args.get('review_notes') or not str(args['review_notes']).strip():raise ValueError('Actual code review findings required')
    if not build.get('changed_files'):raise ValueError('No changed implementation files to review')
    problems,detail=[],{}
    if args.get('code_review') is not None:
        if not isinstance(args['code_review'],dict):raise ValueError('code_review must contain the source review fields')
        recorded=_code_review('record',{**args['code_review'],'task_id':f.name})
        if recorded.get('status')=='blocked':problems.append('code_review: '+recorded['reason'])
    more,found=_open_review_work(f,args.get('documentation_reviews'),args.get('documentation_gaps'),open_points=args.get('open_points'))
    problems+=more;detail.update(found)
    evidence=acceptance_audit.current(f)
    failures=acceptance_audit.unresolved_failures(evidence)
    if failures:
        problems.append('Current test failures must be resolved first; do not start another full suite.')
        detail['failed_checks']=failures
    import design_review
    revision=acceptance_audit.revision_fingerprint(f)
    problems+=design_review.open_work(ROOT,f,args.get('ui_review'),revision)
    if problems:return _review_blocked(problems,detail)
    if not revision:return response('blocked',reason='Cannot bind implementation review to current changed inputs')
    visual=design_review.record(ROOT,f,args.get('ui_review'),revision)
    if visual and visual['status']=='changes_required':
        return response('blocked',reason='Resolve material UI/UX findings with Builder before slice review',ui_review=visual)
    if not visual:
        prior=orch.read_record(f/'ui-review.json')
        if prior.get('status')=='changes_required':
            return response('blocked',reason='Re-review previously identified material UI/UX defects using current evidence')
    orch.put(f/'slice-review.json',{'reviewed_at':time.time(),'review_notes':args['review_notes'],
                                   'evidence_ids':[e['id'] for e in evidence],'revision_fingerprint':revision,
                                   'release_verified':False,'verification_deferred':True})
    with redirect_stdout(sys.stderr):eng.save_state(f,'slice_reviewed',lead_verified=False,revision=state.get('revision',0))
    return response('pass',task_id=f.name,slice_only=True,release_verified=False,verification_deferred=True,
                    work_plan=orch.plan_status(ROOT,task['work_plan_id']),
                    **({'show_developer':look} if (look:=design_review.first_look(ROOT,f,visual)) else {}),
                    note='Implementation review complete. Continue remaining work; verify the combined changes once at final acceptance.')


def planned_slice_requirements(plan,item,goal,extra=None):
    """A single-item plan has no later integrated review to recover omissions."""
    criteria=list(dict.fromkeys(item['acceptance_criteria']+(extra or [])))
    if len(plan['items'])==1 and plan['goal']!=goal:
        criteria=list(dict.fromkeys(['Complete original authorized deliverable: '+plan['goal'],*criteria]))
    if item['goal']!=goal:
        criteria=list(dict.fromkeys(['Complete planned work item: '+item['goal'],*criteria]))
    return criteria


def single_slice_covers_plan(plan,task):
    """Check that the original goal is actually bound to the reviewed task."""
    criteria=task.get('acceptance_criteria') or []
    return (task.get('goal')==plan['goal']
            or 'Complete original authorized deliverable: '+plan['goal'] in criteria)


def checkpoint_requirements(plan, items):
    # Retain the original deliverable independently of decomposed criteria.
    # Retired items are not proof, but their obligations must not disappear.
    criteria=['Complete original authorized deliverable: '+plan['goal']]
    for item in items:
        criteria.extend(item.get('acceptance_criteria',[]))
    return list(dict.fromkeys(criteria))


def prepare_checkpoint_acceptance(args):
    import eng,workspace_git
    pid=args.get('plan_id');plan=orch.get_plan(ROOT,pid);report=orch.plan_status(ROOT,pid)
    if not report.get('all_items_resolved',report['all_items_done']):return response('blocked',reason='Complete every replacement Lead investigation and implementation slice first',work_plan=report)
    if orch.active_builders(ROOT):raise ValueError('No integrated acceptance while a Builder is active')
    if plan.get('checkpoint_task_id'):return response('ready',task_id=plan['checkpoint_task_id'],work_plan=report,
            next_step='Inspect task_acceptance_report pending_calls; run only missing, failed or affected checks')
    ids=[x['task_id'] for x in report['items'] if x.get('task_id')]
    if not ids:return response('ready',work_plan=report,note='Inspection-only plan; no implementation or acceptance claim')
    if (len(ids)==1 and len(report['items'])==1
            and single_slice_covers_plan(plan,orch.read_record(project_state(ROOT)/'runs'/ids[0]/'task.json'))
            and delegation_status(ids[0]).get('all_passed')):
        plan['checkpoint_task_id']=ids[0];orch.put(orch.plan_file(ROOT,pid),plan)
        return response('ready',task_id=ids[0],work_plan=orch.plan_status(ROOT,pid),note='One fully verified slice; reuse its current acceptance without rerun')
    paths=set()
    for tid in ids:paths.update(orch.read_record(project_state(ROOT)/'runs'/tid/'build.json').get('changed_files',[]))
    for item in report['items']:paths.update(item.get('retired_changed_paths',[]))
    # Slices reviewed under an earlier release can still list packages and test reports.
    paths-=workspace_git.not_project_work(ROOT,paths)
    if not paths:raise ValueError('No recorded changed files for integrated verification')
    reviewed_docs=set();required_checks=set();verification_areas=set();risk='normal'
    for source_id in ids:
        source_folder=project_state(ROOT)/'runs'/source_id
        reviewed_docs.update(orch.read_record(source_folder/'lead-documentation-review.json').get('documents',{}))
        source_task=orch.read_record(source_folder/'task.json')
        reviewed_docs.update(x['original_path'] for x in source_task.get('specifications',[]) if isinstance(x,dict) and isinstance(x.get('original_path'),str))
        required_checks.update(source_task.get('required_checks',[]))
        verification_areas.update(source_task.get('verification_areas',[]))
        verification_areas.update(source_task.get('scope',[]))
        if source_task.get('risk') in ('high','critical') and risk!='critical':risk=source_task['risk']
    reviewed_docs=set(documentation_review.required_paths(reviewed_docs))
    with redirect_stdout(sys.stderr):
        tid=eng.new_task('Checkpoint acceptance: '+plan['goal'],risk=risk,accept=checkpoint_requirements(plan,report['items']))
        f=eng.run_dir(tid);task=eng.load_json(f/'task.json');task.update(owner='lead',work_plan_id=pid,checkpoint_acceptance=True,source_tasks=ids,write_scope=sorted(paths),required_documentation_paths=sorted(reviewed_docs),required_checks=sorted(required_checks),verification_areas=sorted(verification_areas));eng.write_json(f/'task.json',task)
        orch.put(f/'build.json',{'status':'done','changed_files':sorted(paths),'questions':[],'summary':'Integrated checkpoint acceptance across recorded slices; not a new Builder execution'})
        eng.save_state(f,'awaiting_lead_review',verification_owner='reviewer')
        plan['checkpoint_task_id']=tid;orch.put(orch.plan_file(ROOT,pid),plan)
    return response('ready',task_id=tid,work_plan=orch.plan_status(ROOT,pid),next_step='Compare actual integrated behavior against the full original plan goal and every criterion, including missing features. Extend the plan for gaps before final acceptance. Select relevant acceptance once; run only missing, failed or affected checks.')



def _code_review(action,args):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(args.get('task_id'))
    if not folder:return response('blocked',reason='Unknown task')
    build=_sync_lead_build(folder)
    if action=='status':return response('ready',task_id=folder.name,review=code_quality.report(folder),changed_source_files=code_quality.source_paths(folder))
    if (build.get('status')!='done' or build.get('questions') or _builder_active(folder)):
        return response('blocked',reason='Finish implementation before recording source review')
    state=orch.read_record(folder/'state.json')
    if state.get('stage') in ('lead_implementing','lead_takeover_required'):
        return response('blocked',reason='Finish Lead implementation before recording source review')
    try:return response('ready',task_id=folder.name,review=code_quality.record(folder,args.get('reviews'),args.get('findings'),args.get('resolution',''),summary=args.get('review_summary'),reviewed_paths=args.get('reviewed_paths')))
    except (ValueError,OSError,TypeError) as exc:return response('blocked',reason=str(exc))


def _evolution(action,args):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    if central_mode() and action in ('stage','validate','status','queue','cancel','export'):
        return response('blocked',reason=CENTRAL_EVOLUTION_REASON)
    import evolution as evo
    import learning_engine as learning
    if action=='learning':return learning.collect(ROOT)
    if action=='lesson':return learning.lesson(ROOT,**args)
    if action=='health':return learning.health(ROOT,**args)
    if action=='stage':return evo.stage(ROOT,**args)
    if action=='validate':return evo.validate(ROOT,args.get('candidate_id'))
    if action=='status':return evo.status(ROOT)
    if action=='queue':return evo.queue(ROOT,args.get('candidate_id'),rollback=args.get('rollback',False))
    if action=='cancel':return evo.cancel(ROOT)
    if action=='export':return evo.export_toolkit(ROOT)
    raise ValueError('Unknown evolution action')

def _runtime_recovery_status():
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    import runtime_recovery
    import eng
    import serena_tools
    recovered=runtime_recovery.recover(ROOT)
    setup_error=None
    prefs={}
    try:
        eng.require_setup_complete()
        prefs=eng.load_config().get('preferences',{})
    except SystemExit as exc:
        setup_error=str(exc)
    builder=prefs.get('builder')
    reviewer=prefs.get('reviewer')
    configured=builder in ('claude','codex') and reviewer in ('claude','codex')
    semantic_binary=serena_tools.executable(ROOT)
    executable=bool(configured and eng.command_exists(builder))
    enrolled=bool(configured and eng.SESSIONS.get(reviewer,'reviewer'))
    return response('ready', recovered=recovered, incidents=runtime_recovery.incidents(ROOT),
        builder={'provider':builder if configured else None,'setup_error':setup_error,
                 'native_executable_available':executable,'lead_enrolled':enrolled,
                 'launch_prerequisites_present':bool(configured and not setup_error and executable and enrolled),
                 'serena_available':bool(semantic_binary), 'serena_required':False, 'serena_required_for_fresh_setup':True,
                 'serena_cli_supported':serena_tools.supported(semantic_binary),
                 'serena_usage':serena_tools.usage_summary(ROOT),
                 'active_builder_tasks':orch.active_builders(ROOT),
                 'note':'Local prerequisites only; authentication, quota and actual provider invocation require real delegation evidence.'})


def quota_decision_tool(args, *, job=False):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(args.get('task_id'))
    if not folder:return response('blocked',reason='Unknown task')
    import recovery_consent
    try:
        with orch.mutation_guard(ROOT):
            if job:return response('blocked',reason='Native scheduling retired. Use quota_recovery_decision; no additional Lead or native job.')
            result=recovery_consent.decision(folder,args.get('approved'),user_request=args.get('user_request'),retry_at=args.get('retry_at'))
            if result.get('decision')=='approved':
                from quota_worker import schedule
                return schedule(ROOT,folder,result)
            return result
    except (ValueError,OSError) as exc:return response('blocked',reason=str(exc))


def lead_context_status():
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    from session_store import Store
    import token_intelligence as ti
    store=Store(ROOT);provider=store._configured_roles()[1];entry=store.get(provider,'reviewer')
    if not entry:return response('unavailable',context_tokens=None)
    import serena_tools
    return {**ti.lead_context(ROOT,provider,entry['id']),'serena':serena_tools.usage_summary(ROOT)}


def register_approved_project_context(args):
    import project_continuity as continuity
    with orch.mutation_guard(ROOT):
        return continuity.register_sources(ROOT,paths=args.get('paths'),
            developer_confirmed=args.get('developer_confirmed'),expected_sha256=args.get('expected_sha256'))


def record_approved_roadmap(args):
    import project_continuity as continuity
    with orch.mutation_guard(ROOT):
        return continuity.record(ROOT, milestones=args.get('milestones'),
            approved_decisions=args.get('approved_decisions'), next_milestone_id=args.get('next_milestone_id'),
            developer_confirmed=args.get('developer_confirmed'), expected_sha256=args.get('expected_sha256'))


def _remembered(kind,project,*,complete,run):
    """Keep the outcome of a complete run with the exact files it tested."""
    import before_after
    source=before_after._source(ROOT) if complete else None
    started=time.monotonic();result=run()
    if source and result.get('outcomes_file') and before_after._source(ROOT)==source:
        try:before_after.remember(ROOT,kind,project,{**result,'seconds':round(time.monotonic()-started,1)},source)
        except (OSError,ValueError):pass  # The check itself stands without it.
    return result


def _judged_response(folder,entry,**fields):
    import before_after
    judged=before_after.judge(folder,entry)
    advice=before_after.advice(judged)
    return response(judged['result'],**fields,evidence=judged['evidence'],**({'next_step':advice} if advice else {}))


def explain_test_changes(args):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(args.get('task_id'))
    if not folder:return response('blocked',reason='Unknown task')
    import before_after
    try:rows=before_after.explain(ROOT,folder,args.get('tests'),args.get('reason'))
    except (OSError,ValueError,TypeError) as exc:return response('blocked',reason=str(exc))
    return response('ready',explained_tests=len(rows),note='Report these removed or renamed tests to the developer with the result.')


def accept_without_check(task_id,gates,reason='',developer_reply=None,remember=False,ask_again=False):
    """Let the developer, and nobody else, accept work without one of its checks."""
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    folder=_task_folder(task_id)
    if not folder:return response('blocked',reason='Unknown task')
    import developer_exceptions as exceptions,acceptance_audit
    report=task_acceptance_report(task_id)
    if report.get('status')=='blocked':return report
    plan=orch.read_record(folder/'verification-plan-lead.json')
    if not isinstance(gates,list) or not 1<=len(gates)<=16 or any(not isinstance(x,str) for x in gates):
        return response('blocked',reason='Name the gates exactly as task_acceptance_report lists them')
    if ask_again:
        exceptions.forget(folder,plan,gates)
        return response('ready',note='Gaston asks for these checks again.')
    evidence=acceptance_audit.current(folder)
    summary=acceptance_audit.summarize({k:v for k,v in plan.items() if k!='accepted_exceptions'},evidence)
    states=exceptions.outstanding(summary)
    unknown=[x for x in gates if x not in states]
    if unknown:return response('blocked',reason='Not an open check of this task: '+', '.join(unknown),open_checks=states)
    if not isinstance(reason,str) or not reason.strip() or len(reason)>1000:
        return response('blocked',reason='Say in one plain sentence why this check cannot be completed now')
    lines=['Accept this work without '+('this check?' if len(gates)==1 else 'these checks?')]
    for number,name in enumerate(sorted(gates),1):
        failing=exceptions.failing_tests(evidence,plan,name) if states[name]=='failed' else None
        lines.append(f'{number}. {exceptions.describe(plan,name)}: {states[name]}'+(' ('+', '.join(failing[:10])+(f' and {len(failing)-10} more' if len(failing)>10 else '')+')' if failing else ''))
    lines.append('Why: '+' '.join(reason.split()))
    lasting=any(states[x]=='not set up' for x in gates)
    lines.append('Reply in your own words. You may decline.'+(' Say "always" to stop this question for checks that are not set up in this project.' if lasting else ''))
    prompt='\n'.join(lines)
    try:
        if developer_reply is None:
            provider,sid=_approval_session()
            _,event,_,_=_native_approval_context(provider,sid)
            if not event:raise ValueError('No genuine developer message in the enrolled session')
            path=_approval_directory('exception-requests')/(_batch_key(provider,sid,event)+'.json')
            orch.put(path,{'provider':provider,'session':sid,'request_event':event,'prompt':prompt,'task_id':task_id,'gates':sorted(gates)})
            # Windows restricts the folder again before reading the answer. A file
            # without permissions of its own would then be closed to its owner too.
            from platform_compat import protect_private_path
            protect_private_path(path)
            return response('approval_required',approval_prompt=prompt,
                instruction='Show this question to the developer exactly as written and end your turn. If they agree in any wording, call again with the same arguments and their exact message as developer_reply. Set remember=true only if they asked not to be asked again. Silence, doubt or a refusal is not agreement.')
        found=_answered_request('exception-requests',developer_reply)
        if (not found or found['record'].get('prompt')!=prompt or found['record'].get('task_id')!=task_id
                or found['record'].get('gates')!=sorted(gates)):
            return response('blocked',reason='This needs the developer\'s own reply to the current question. Ask again if anything changed.')
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,AttributeError) as exc:
        return response('blocked',reason=str(exc))
    entries=exceptions.record(folder,plan,summary,evidence,gates,reason=reason.strip(),developer_message=developer_reply,always=remember is True and lasting)
    return response('ready',accepted_without=[x['label'] for x in entries.values()],acceptance=task_acceptance_report(task_id).get('acceptance',{}),
                    note='Recorded with the developer\'s own words. The checks are not reported as passed.')


def run_native_project_tests(project,argv,reports,timeout_seconds=600,allow_docker=False,task_id=None,kind='backend',test_filter=None,full_suite=False,*,cancel_event=None):
    """Provider-permitted local commands, real reports and optional task linkage."""
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    import native_test_runner,network_isolation,verification_coordination as coordination,acceptance_audit
    try:native_test_runner.validate(ROOT,project,argv,reports,timeout_seconds)
    except (ValueError,OSError,TypeError) as exc:return response('blocked',reason=str(exc))
    if kind not in ('backend','web_verify','native_unit','native_integration'):
        return response('blocked',reason='Unsupported native test evidence kind')
    native_kind=kind in ('native_unit','native_integration')
    if native_kind:
        import native_stack
        try:declared=native_stack.contracts(ROOT,project).get(kind)
        except (OSError,ValueError,TypeError) as exc:return response('blocked',reason=str(exc))
        if not full_suite or test_filter is not None or declared!={'argv':argv,'reports':reports,'timeout_seconds':timeout_seconds}:
            return response('blocked',reason=native_stack.problem(ROOT,project) or (f'{kind} is not declared for {project}. Declare it in {native_stack.DESCRIPTOR} there: '+native_stack.FORMAT if not declared
                            else 'Native acceptance requires full_suite=true, no test_filter and exactly the values in declared'),**({'declared':declared} if declared else {}))
    if full_suite and test_filter is not None:return response('blocked',reason='A focused selection is not a full suite')
    if allow_docker:
        denied=_grant_docker('native_tests',project,'',task_id=task_id,goal='test',test_filter=test_filter)
        if denied is not None:return denied
    folder=_task_folder(task_id) if task_id else None
    if task_id and not folder:return response('blocked',reason='Unknown task')
    if folder:
        if kind!='backend' and not native_kind:return response('blocked',reason='Web unit evidence alone cannot replace the combined project-local-checks gate; run it standalone')
        state=orch.read_record(folder/'state.json')
        if state.get('stage') in ('superseded','abandoned','queued_for_builder','implementing','repairing','verifying','lead_implementing','lead_takeover_required') or not _checkpoint_current(folder):
            return response('blocked',reason='Task is not ready for independent acceptance')
    def execute_native():
        return _remembered(kind,project,complete=native_kind,run=lambda:network_isolation.run_worker('native_tests',ROOT,project,
            options={'argv':argv,'reports':reports,'timeout_seconds':timeout_seconds},timeout=timeout_seconds+60,allow_docker=allow_docker))
    if not folder:return _standalone_verification(kind,project,execute_native)
    task=orch.read_record(folder/'task.json')
    try:
        with coordination.reserve(ROOT,kind,project,integrated=bool(task.get('checkpoint_acceptance')),task_id=task_id) as reservation:
            before=acceptance_audit.revision_fingerprint(folder)
            if not before or (cancel_event is not None and cancel_event.is_set()):return response('blocked',reason='Cannot establish current task inputs')
            result=execute_native()
            if native_kind:
                try:current_contract=native_stack.contracts(ROOT,project).get(kind)
                except (OSError,ValueError,TypeError):current_contract=None
                if current_contract!=declared:
                    result={**result,'status':'blocked','reason':'Native test contract changed during execution'}
            if not _authorized_delegate() or acceptance_audit.revision_fingerprint(folder)!=before or (cancel_event is not None and cancel_event.is_set()):
                result={**result,'status':'blocked','reason':'Task inputs or Lead authorization changed during native execution'}
            if reservation['fingerprints'] is not None and coordination.fingerprints(ROOT,reservation['read_scope'])!=reservation['fingerprints']:
                result={**result,'status':'blocked','reason':'Verification source changed during execution'}
            if result.get('status')=='pass' and result.get('network_enforced') is not True:
                result={**result,'status':'blocked','reason':'Native offline isolation not established'}
            params={'project':project,'test_filter':None if full_suite else (test_filter or 'native-focused'),
                    'native_command':argv,'native_reports':reports,'native_timeout':timeout_seconds,'network_allowed':False,'network_enforced':result.get('network_enforced'),
                    'verification_read_scope':reservation['read_scope']}
            if reservation['fingerprints'] is not None:params['verification_scope_fingerprints']=reservation['fingerprints']
            entry=acceptance_audit.record(folder,kind,result,parameters=params)
            return _judged_response(folder,entry,task_id=task_id,check_id=entry['id'],kind=kind)
    except coordination.Busy as exc:return response('blocked',reason=str(exc),**exc.fields)
    except (ValueError,OSError) as exc:return response('blocked',reason=str(exc))


def _verification_project(kind,project):
    if project is not None:return project
    if kind in ('backend','api'):
        import backend_runner
        candidates=[row['path'] for row in backend_runner.discover(ROOT)]
    elif kind=='web':
        import workspace_checks
        candidates=[rel for rel in workspace_checks.browser_test_folders(ROOT)
                    if workspace_checks.has_browser_tests(ROOT,rel)]
    else:return project
    return candidates[0] if len(candidates)==1 else None


def _checkpoint_current_for_receipt(folder):
    try:return _checkpoint_current(folder)
    except (ValueError,KeyError,OSError,TypeError):return False


def _standalone_verification(kind,project,run,*,receipt_options=None,task_id=None,cancel_event=None):
    import verification_coordination as coordination
    import acceptance_audit,evidence_efficiency
    project=_verification_project(kind,project)
    folder=_task_folder(task_id) if task_id is not None else None
    if task_id is not None:
        if not _authorized_delegate() or not folder:return response('blocked',reason='Select an existing authorized acceptance task')
        task=orch.read_record(folder/'task.json');state=orch.read_record(folder/'state.json')
        build=orch.read_record(folder/'build.json')
        if (kind not in ('backend','web') or project is None or receipt_options is None
                or state.get('stage') in ('superseded','abandoned','queued_for_builder','implementing','repairing','verifying','lead_implementing','lead_takeover_required')
                or build.get('status')!='done' or build.get('questions') or build.get('scope_review_required')
                or not _checkpoint_current_for_receipt(folder)):
            return response('blocked',reason='Task is not ready for independent acceptance; use standalone without task_id for development feedback')
    else:task={}
    try:
        with coordination.reserve(ROOT,kind,project,integrated=bool(task.get('checkpoint_acceptance')),task_id=task_id) as reservation:
            revision=acceptance_audit.revision_fingerprint(folder) if folder else None
            if folder and not revision:return response('blocked',reason='Cannot bind check to current task inputs')
            options=receipt_options or {}
            selection={'test_filter':options.get('test_filter'),'browser_project':options.get('browser_project')}
            eligible=(receipt_options is not None and project is not None and _authorized_delegate()
                      and not reservation['parallel_with'] and not options.get('allow_docker')
                      and not options.get('allow_network') and not options.get('visible'))
            context=evidence_efficiency.standalone_context(ROOT,kind,project) if eligible else None
            if cancel_event is not None and cancel_event.is_set():return response('blocked',reason='Verification cancelled before execution')
            token=_VERIFICATION_CANCEL.set(cancel_event)
            try:result=run()
            finally:_VERIFICATION_CANCEL.reset(token)
            if reservation['fingerprints'] is not None and coordination.fingerprints(ROOT,reservation['read_scope'])!=reservation['fingerprints']:
                return {**result,'status':'blocked','reason':'Verification source changed during execution'}
            if cancel_event is not None and cancel_event.is_set():
                return {**result,'status':'blocked','reason':'Verification cancelled; no acceptance evidence'}
            out={**result,'parallel_with':reservation['parallel_with'],'verification_read_scope':reservation['read_scope']}
            if receipt_options is None:return out
            # Do not convert a skipped/empty backend execution into acceptance.
            checked=_executed_backend(result) if kind=='backend' else result
            if checked.get('project')!=project:return out
            if folder:
                if (not _authorized_delegate() or acceptance_audit.revision_fingerprint(folder)!=revision
                        or not _checkpoint_current_for_receipt(folder)):
                    return {**out,'status':'blocked','reason':'Task inputs or Lead authorization changed during execution'}
                if checked.get('status')=='pass' and checked.get('network_enforced') is not True and not checked.get('network_allowed'):
                    checked={**checked,'status':'blocked','reason':'Offline isolation not established'}
                params={'project':project,**selection,'network_allowed':checked.get('network_allowed',False),
                        'network_enforced':checked.get('network_enforced'),'docker_allowed':checked.get('docker_allowed',False),
                        'verification_read_scope':reservation['read_scope']}
                if reservation['fingerprints'] is not None:
                    params['verification_scope_fingerprints']=reservation['fingerprints']
                    task_context=acceptance_audit.scoped_task_context(folder)
                    if task_context:params['scoped_task_context']=task_context
                if context and evidence_efficiency.standalone_context(ROOT,kind,project)==context:
                    params['isolated_receipt_context']=context
                entry=acceptance_audit.record(folder,kind,checked,parameters=params)
                out.update(status=checked['status'],task_id=task_id,check_id=entry['id'],acceptance_recorded=True)
            if context and _authorized_delegate() and evidence_efficiency.standalone_context(ROOT,kind,project)==context:
                row=evidence_efficiency.record_standalone(ROOT,kind,project,selection,context,checked)
                if row:out['standalone_check_id']=row['id']
            return out
    except coordination.Busy as exc:return response('blocked',reason=str(exc),**exc.fields)
    except (OSError,ValueError) as exc:return response('blocked',reason='Verification coordination: '+str(exc))


def _standalone_web_call(args,*,cancel_event=None):
    return _standalone_verification('web',args.get('project'),lambda:run_project_web_tests(
        args.get('project'),args.get('visible',False),allow_docker=args.get('allow_docker',False),
        docker_approval_quote=args.get('docker_approval_quote',''),test_filter=args.get('test_filter'),
        browser_project=args.get('browser_project'),timeout_seconds=args.get('timeout_seconds',600),
        docker_fixture_contract=args.get('docker_fixture_contract')),
        receipt_options=args,task_id=args.get('task_id'),cancel_event=cancel_event)


def _standalone_backend_call(args,*,cancel_event=None):
    return _standalone_verification('backend',args.get('project'),lambda:run_backend_tests(
        args.get('project'),args.get('goal','test'),args.get('test_filter'),args.get('offline'),
        args.get('allow_network',False),args.get('explicit_developer_approval',False),args.get('approval_quote',''),
        allow_docker=args.get('allow_docker',False),docker_approval_quote=args.get('docker_approval_quote',''),
        timeout_seconds=args.get('timeout_seconds',600)),receipt_options=args,
        task_id=args.get('task_id'),cancel_event=cancel_event)


def lead_checkpoint_tool(args):
    if not _authorized_delegate():return response('blocked',reason='Lead MCP authorization missing')
    from session_store import Store
    import token_intelligence as ti
    store=Store(ROOT);provider=store._configured_roles()[1];entry=store.get(provider,'reviewer')
    if not entry:return response('blocked',reason='No registered Lead')
    try:
        with orch.mutation_guard(ROOT):return ti.record_lead_checkpoint(ROOT,provider,entry['id'],**args)
    except (ValueError,OSError,TypeError) as exc:return response('blocked',reason=str(exc))


CALLS={
       'run_native_project_tests':lambda args:run_native_project_tests(**args),
       'declare_review_only_documents':lambda args:_orchestrate('review_only_docs',args),
       'extend_task_scope':lambda args:_orchestrate('extend_scope',args),
       'resolve_builder_questions':lambda args:_orchestrate('resolve_questions',args),
       'reconcile_builder_scope':lambda args:_orchestrate('reconcile_scope',args),
       'abandon_empty_lead_task':lambda args:_orchestrate('abandon',args),
       'verification_reservation_status':lambda args:response('ready',active_verification=__import__('verification_coordination').active(ROOT)),
       'recover_verification_reservation':lambda args:__import__('verification_coordination').recover_reservation(ROOT,developer_confirmed=args.get('developer_confirmed')) if _authorized_delegate() else response('blocked',reason='Lead authorization missing'),
       'checkpoint_lead_context':lambda args:lead_checkpoint_tool(args),
       'project_roadmap_status':lambda args:__import__('project_continuity').status(ROOT),
       'register_project_context_sources':lambda args:register_approved_project_context(args),
       'record_project_roadmap':lambda args:record_approved_roadmap(args),
       'quota_recovery_decision':lambda args:quota_decision_tool(args),
       'record_quota_recovery_job':lambda args:quota_decision_tool(args,job=True),
       'lead_context_budget':lambda args:lead_context_status(),
       'runtime_recovery_status':lambda args:_runtime_recovery_status(),
       'resume_builder':lambda args:_orchestrate('resume',args),
       'task_code_review':lambda args:_code_review('status',args),
       'record_code_review':lambda args:_code_review('record',args),
       **{name:(lambda args, action=action:_evolution(action,args)) for name,action in {'learning_report':'learning','record_engineering_lesson':'lesson','code_health':'health','stage_evolution':'stage','validate_evolution':'validate','evolution_status':'status','queue_evolution':'queue','cancel_evolution':'cancel','export_toolkit':'export'}.items()},
       **{name:(lambda args, action=action:_orchestrate(action,args)) for name,action in {'plan_work':'plan','extend_work_plan':'extend','defer_work_item':'defer','supersede_work_item':'supersede','work_plan_status':'status','work_plan_usage':'usage','inspect_workspace_files':'inspect','record_lead_inspection':'record_inspection','start_lead_implementation':'lead_start','take_over_builder_task':'takeover','lead_edit_files':'lead_edit','complete_lead_implementation':'lead_finish','review_work_slice':'slice_review','prepare_checkpoint_acceptance':'checkpoint'}.items()},'workspace_overview':lambda args:_workspace_op('inspect',args.get('action','overview'),args.get('relative_path',''),args.get('pattern',''),args.get('max_results',80)),
       'workspace_diagnostics':lambda args:_workspace_op('diagnostics',args.get('action','toolchain'),args.get('project',''),args.get('ports')),
       'workspace_logs':lambda args:_workspace_op('logs',args.get('relative_path'),args.get('pattern',''),args.get('lines',120)),
       'workspace_processes':lambda args:_workspace_op('processes'),
       'workspace_preview':lambda args:_workspace_op('preview',args.get('action','status'),args.get('relative_path',''),args.get('port',0)),
       'workspace_housekeeping':lambda args:_workspace_op('housekeeping',args.get('action','inspect'),args.get('apply',False),args.get('requested_by_user','')),
       'workspace_note':lambda args:_workspace_op('note',args.get('name'),args.get('content'),args.get('task_id',''),args.get('mode','append')),
       'workspace_document':lambda args:_workspace_op('document',args.get('relative_path'),args.get('action'),args.get('text',''),args.get('old_text',''),args.get('requested_by_user','')),
       'workspace_database':lambda args:_workspace_op('database',args.get('action','connectivity'),args.get('schema','public'),args.get('table',''),args.get('columns'),args.get('limit',20)),
       'git_inspect':lambda args:git_inspect(args.get('repository'),args.get('diff',False),args.get('task_id')),
       'git_commit':lambda args:git_commit(args.get('repository'),args.get('paths'),args.get('message'),args.get('explicit_user_request',False),args.get('requested_by_user','')),
       'finalize_delegated_task':lambda args:finalize_delegated_task(args.get('task_id'),args.get('reviewed',False),args.get('review_notes',''),args.get('deleted_paths'),args.get('project'),args.get('test_filter'),args.get('supersedes_task_id'),args.get('documentation_reviews'),args.get('documentation_gaps'),args.get('ui_review'),args.get('open_points'),args.get('requirements')),
       'request_docker_approval':lambda args:request_docker_approval(args.get('checks')),
       'explain_test_changes':explain_test_changes,
       'accept_without_check':lambda args:accept_without_check(**args),
       'request_network_approval':lambda args:request_network_approval(args.get('checks')),
       'run_task_acceptance_check':lambda args:run_task_acceptance_check(args.get('task_id'),args.get('kind'),args.get('project'),args.get('test_filter'),args.get('relative_path'),args.get('force',False),args.get('allow_network',False),args.get('explicit_developer_approval',False),args.get('approval_quote',''),allow_docker=args.get('allow_docker',False),docker_approval_quote=args.get('docker_approval_quote',''),timeout_seconds=args.get('timeout_seconds',600),docker_fixture_contract=args.get('docker_fixture_contract'),browser_project=args.get('browser_project'),local_check=args.get('local_check')),
       'task_acceptance_report':lambda args:task_acceptance_report(args.get('task_id')),
       'task_verification_plan':lambda args:task_verification_plan(args.get('task_id'),args.get('unaffected_clients'),args.get('focused_checks')),
       'wait_for_builder':lambda args:_wait_call(args),
       'task_metrics':lambda args:get_task_metrics(args.get('task_id')),
       'delegate_to_builder':lambda args:_orchestrate('delegate',args),
       'delegation_status':lambda args:delegation_status(args.get('task_id')),
       'request_builder_revision':lambda args:_orchestrate('revision',args),
       'verify_delegated_backend_task':lambda args:verify_delegated_backend_task(args.get('task_id'),args.get('project'),args.get('test_filter'),args.get('reviewed',False),args.get('review_notes',''),args.get('reviewed_files'),args.get('documentation_reviews'),args.get('documentation_gaps')),
       'environment_status':lambda args:status(),
       'record_ui_design':_ui_design,
       'prepare_performance_tools':_prepare_performance_tools,
       'performance_environment':lambda args:__import__('performance_engineering').environment(ROOT),
       'estimate_capacity_workload':lambda args:__import__('performance_engineering').estimate_workload(**args),
       'run_performance_benchmark':_performance_benchmark,
       'compare_performance_benchmarks':lambda args:__import__('performance_engineering').compare(ROOT,**args),
       'browser_diagnose':lambda args:browser_diagnose(),
       'run_web_smoke':lambda args:run_web_smoke(args.get('visible',False)),
       'explore_web_application':lambda args:explore_web_application(args.get('project'),args.get('routes'),args.get('seconds',60),args.get('seed'),args.get('visible',False)),
       'inspect_web_application':lambda args:inspect_web_application(args.get('project'),args.get('routes'),args.get('widths'),args.get('height',900),args.get('visible',False),args.get('full_page',False)),
       'run_project_web_tests':_standalone_web_call,
       'start_existing_emulator':lambda args:start_existing_emulator(args.get('name','')),
       'run_maestro_tests':lambda args:run_maestro_tests(args.get('relative_path','.maestro')),
       'finish_mobile_verification':lambda args:finish_mobile_verification(),
       'acceptance_evidence_detail':lambda args:acceptance_evidence_detail(args.get('task_id'),args.get('check_id'),args.get('include_logs',False)),
       'prepare_builder_dependencies':lambda args:prepare_builder_dependencies(args.get('project'),args.get('allow_network',False),args.get('explicit_developer_approval',False),args.get('approval_quote','')),
       'run_backend_tests':_standalone_backend_call,
       'run_http_smoke':lambda args:run_http_smoke(),
       'run_local_api_checks':lambda args:run_local_api_checks(args.get('relative_path'))}

for _alias,_target in OFFLINE_MCP_ALIASES.items():
    CALLS[_alias]=(lambda args, alias=_alias, target=_target:CALLS[target](_offline_mcp_args(alias,args)))


GOAL_ECHO_CHARS=300


def _without_empty(value):
    """Drop unmeasured fields only: a zero or false is a recorded fact."""
    if not isinstance(value,dict):return value
    kept={k:_without_empty(v) for k,v in value.items()}
    return {k:v for k,v in kept.items() if v is not None and v not in ('',[],{})}


def compact_tool_response(name,out,args):
    if not isinstance(out,dict):return out
    compact_tools={
        'run_task_acceptance_check','verify_delegated_backend_task','run_backend_tests',
        'run_project_web_tests','inspect_web_application','explore_web_application','run_maestro_tests',
        'run_http_smoke','run_local_api_checks','run_web_smoke',
    }
    if name in compact_tools:
        import evidence_efficiency
        out=evidence_efficiency.compact_outcome(out,failure=out.get('status') in ('blocked','fail'))
    def compact(plan, *, detail_ids=()):
        if not isinstance(plan,dict) or not isinstance(plan.get('items'),list):return plan
        items=[]
        for item in plan['items']:
            row={k:item[k] for k in ('id','owner','kind','status','ready','dependency_ready','executable','execution_blockers','requires_idle_workspace','idle_reason','task_id','depends_on','superseded_by','superseded_reason') if k in item}
            if item.get('ready') or item.get('id') in detail_ids:
                row.update({k:item[k] for k in ('goal','paths','acceptance_criteria') if k in item})
            items.append(row)
        return {**plan,'items':items,'detail_available':'work_plan_status(detailed=true); full evidence retained on disk'}
    def shorten_goal(plan):
        # The Lead already holds the request it planned. Repeating it on every
        # call costs more than any other field; checkpoints keep the full text.
        goal=plan.get('goal') if isinstance(plan,dict) else None
        if not isinstance(goal,str) or len(goal)<=GOAL_ECHO_CHARS or name=='prepare_checkpoint_acceptance':return plan
        return {**plan,'goal':f'{goal[:GOAL_ECHO_CHARS]}... [shortened from {len(goal)} characters; work_plan_status(detailed=true) returns the full request]'}
    result=_short_lists(dict(out))
    if name=='wait_for_builder':
        for key in ('metrics','implementation_outcome'):
            if isinstance(result.get(key),dict):result[key]=_without_empty(result[key])
        if isinstance(result.get('metrics'),dict):
            result['metrics']['omitted']='Fields without a measured value are left out; task_metrics lists every field.'
    if name in ('record_lead_inspection','extend_work_plan','defer_work_item','supersede_work_item','work_plan_status') and not args.get('detailed'):
        result=compact(result,detail_ids=[args.get('item_id')])
    if isinstance(result.get('work_plan'),dict):result['work_plan']=shorten_goal(compact(result['work_plan']))
    if name in ('plan_work','extend_work_plan','record_lead_inspection','defer_work_item','supersede_work_item','work_plan_status') and not args.get('detailed'):
        result=shorten_goal(result)
    if name in ('task_code_review','record_code_review') and isinstance(result.get('review'),dict):
        # required_files is the authoritative list; only emit missing subset if
        # it differs. Never lose open findings or historical changed paths.
        review=dict(result['review']);changed=result.get('changed_source_files')
        if changed==review.get('required_files'):result.pop('changed_source_files',None)
        if review.get('missing_files')==review.get('required_files'):
            review.pop('missing_files',None);review['all_required_files_missing_review']=True
        result['review']=review
    return result

LISTED_NAMES=300


def _short_lists(value):
    """Cap long lists of names, and say how many are left out.

    A provider refuses an oversized result as a whole. Review lists shrink as
    files are recorded, so the next call shows the following names.
    """
    if isinstance(value,list):return [_short_lists(item) for item in value]
    if not isinstance(value,dict):return value
    result={}
    for key,item in value.items():
        if isinstance(item,list) and len(item)>LISTED_NAMES and all(isinstance(name,str) for name in item):
            result[key]=item[:LISTED_NAMES];result[key+'_not_shown']=len(item)-LISTED_NAMES
        elif key=='reused_source_reviews' and isinstance(item,dict) and len(item)>20:
            # One entry per file repeats the same few tasks; the record keeps them all.
            tasks=[row.get('task_id') for row in item.values() if isinstance(row,dict)]
            result[key]={'files':len(item),'by_task':{task:tasks.count(task) for task in dict.fromkeys(tasks)}}
        else:result[key]=_short_lists(item)
    return result


_JSON_KINDS={'string':str,'array':list,'object':dict,'boolean':bool,'integer':int,'number':(int,float),'null':type(None)}


def _input_problem(name,args):
    """Name the fields that do not fit the tool's own schema, or return None."""
    schema=next((tool['inputSchema'] for tool in TOOLS if tool['name']==name),{})
    fields=schema.get('properties') or {}
    problems=['missing: '+field for field in schema.get('required') or [] if field not in args]
    if schema.get('additionalProperties') is False:
        problems+=['unknown: '+str(field)[:80] for field in args if field not in fields]
    for field,value in args.items():
        kinds=(fields.get(field) or {}).get('type')
        kinds=[kinds] if isinstance(kinds,str) else kinds or []
        if kinds and not any(isinstance(value,_JSON_KINDS[kind]) and (kind=='boolean' or not isinstance(value,bool)) for kind in kinds):
            problems.append(f"{field} must be {' or '.join(kinds)}")
    return '; '.join(problems) or None


def handle(request, *, cancel_event=None, progress=None):
    method=request.get('method')
    if method=='initialize':
        offered=request.get('params',{}).get('protocolVersion','2025-06-18')
        return {'protocolVersion':offered,'capabilities':{'tools':{'listChanged':False}},
                'serverInfo':{'name':'gaston-verify','version':TOOLKIT_BUILD}}
    if method=='ping':return {}
    if method=='tools/list':
        entries=[x for x in TOOLS if not central_mode() or x.get('name') not in CENTRAL_DISABLED_TOOLS]
        # Accurate logical read-only metadata; native approval remains authoritative.
        return {'tools':[{**x,'annotations':{'readOnlyHint':True,'destructiveHint':False,'openWorldHint':False}}
                          if x['name'] in MCP_READ_ONLY_TOOLS else x for x in entries]}
    if method=='tools/call':
        tool_started=time.monotonic()
        params=request.get('params',{})
        name=params.get('name');args=params.get('arguments') or {}
        if name not in CALLS or not isinstance(args,dict):
            return {'content':[{'type':'text','text':'Unknown tool or invalid input'}],'isError':True}
        if name in OFFLINE_MCP_ALIASES:
            try:args=_offline_mcp_args(name,args)
            except ValueError as exc:return {'content':[{'type':'text','text':str(exc)}],'isError':True}
            # Use the original path for authorization, cancellation, reservation,
            # evidence, compact responses and telemetry; no second execution path.
            name=OFFLINE_MCP_ALIASES[name]
        try:
            if LIVE_SERVER and name!='environment_status' and hashlib.sha256((runtime_manifest() if central_mode() else ROOT/'.agentic/manifest.json').read_bytes()).hexdigest()!=MANIFEST_SHA256:
                out=response('blocked',reason='This MCP instance loaded an outdated toolkit. Close the stale session and reopen ./dev.')
            elif LIVE_SERVER and os.environ.get('GASTON_LEAD_TOKEN') and not _authorized_delegate():
                out=response('blocked',reason='This MCP instance no longer belongs to the active Engineering Lead.')
            elif central_mode() and name in CENTRAL_DISABLED_TOOLS:
                out=response('blocked',reason=CENTRAL_EVOLUTION_REASON)
            elif LIVE_SERVER and (refused:=__import__('project_tools').refusal(ROOT,name,args)):
                out=response('blocked',blocker='test_tools_installing',reason=refused)
            elif name=='wait_for_builder' and cancel_event is not None:
                out=_wait_call(args,cancel_event=cancel_event,progress=progress)
            elif name=='run_performance_benchmark' and cancel_event is not None:
                out=_performance_benchmark(args,cancel_event=cancel_event)
            elif name=='run_native_project_tests' and cancel_event is not None:
                out=run_native_project_tests(**args,cancel_event=cancel_event)
            elif name=='run_project_web_tests' and cancel_event is not None:
                out=_standalone_web_call(args,cancel_event=cancel_event)
            elif name=='run_backend_tests' and cancel_event is not None:
                out=_standalone_backend_call(args,cancel_event=cancel_event)
            elif name=='run_task_acceptance_check' and cancel_event is not None:
                out=run_task_acceptance_check(args.get('task_id'),args.get('kind'),args.get('project'),args.get('test_filter'),args.get('relative_path'),args.get('force',False),args.get('allow_network',False),args.get('explicit_developer_approval',False),args.get('approval_quote',''),cancel_event=cancel_event,allow_docker=args.get('allow_docker',False),docker_approval_quote=args.get('docker_approval_quote',''),timeout_seconds=args.get('timeout_seconds',600),docker_fixture_contract=args.get('docker_fixture_contract'),browser_project=args.get('browser_project'),local_check=args.get('local_check'))
            elif name in ('prepare_builder_dependencies','verify_delegated_backend_task','finalize_delegated_task','prepare_checkpoint_acceptance','review_work_slice','validate_evolution') and __import__('verification_coordination').active(ROOT):
                out=response('blocked',blocker='verification_active',reason='Collect active verification before starting another gate or integrated review')
            elif name=='validate_evolution' and cancel_event is not None:
                if not _authorized_delegate():out=response('blocked',reason='Lead MCP authorization missing')
                else:
                    import evolution
                    out=evolution.validate(ROOT,args.get('candidate_id'),cancel_event=cancel_event,progress=progress)
            else:out=CALLS[name](args)
            if name in ('review_work_slice','finalize_delegated_task','verify_delegated_backend_task'):
                try:
                    if _authorized_delegate():
                        import learning_engine
                        learning_engine.collect(ROOT,limit=12)
                except (OSError,ValueError,TypeError,KeyError):
                    pass  # Learning telemetry must never override real verification outcomes.
        except Exception as exc:
            # A forgotten field is the caller's to correct, not a defect of Gaston to investigate.
            problem=_input_problem(name,args)
            out=response('blocked',reason=f'{name} cannot use this input. Correct it and call again: {problem}' if problem
                         else f'Verification tool error: {type(exc).__name__}: {exc}')
            if not problem and _authorized_delegate():
                try:
                    import runtime_recovery
                    incident=runtime_recovery.record_internal_error(ROOT,name,exc,task_id=args.get('task_id'))
                    if incident:out.update(repair_incident=incident)
                except (OSError,ValueError,RuntimeError,TypeError,KeyError):
                    pass  # Preserve the original failure if local telemetry cannot be written.
        if LIVE_SERVER and name in ('plan_work','extend_work_plan','delegate_to_builder','resume_builder','request_builder_revision','start_lead_implementation','take_over_builder_task','lead_edit_files','complete_lead_implementation','record_lead_inspection','review_work_slice','prepare_checkpoint_acceptance','run_task_acceptance_check','finalize_delegated_task') and out.get('status') not in ('blocked','fail','cancelled') and _authorized_delegate():
            try:
                from session_store import Store
                import efficiency_runtime
                store=Store(ROOT);provider=store._configured_roles()[1];entry=store.get(provider,'reviewer')
                pid=out.get('plan_id') or args.get('plan_id') or (out.get('work_plan') or {}).get('plan_id')
                folder=_task_folder(out.get('task_id') or args.get('task_id'))
                if not pid and folder:pid=orch.read_record(folder/'task.json').get('work_plan_id')
                if entry and (pid or folder):
                    with orch.mutation_guard(ROOT):efficiency_runtime.bind_scope(ROOT,provider,entry['id'],plan_id=pid,task_id=folder.name if folder else None)
            except (ValueError,OSError,TypeError,KeyError,RuntimeError):
                pass  # Never conceal the actual operation result.
        out=compact_tool_response(name,out,args)
        if LIVE_SERVER and _authorized_delegate():
            try:
                import project_tools
                # New applications appear with an implementation, whoever wrote it.
                if name in ('wait_for_builder','complete_lead_implementation') and out.get('status')!='blocked':project_tools.check(ROOT)
                changed=project_tools.news(ROOT)
                if changed:out={**out,'test_tools':changed}
            except (OSError,ValueError,RuntimeError,TypeError,KeyError) as exc:
                print('Test tools not checked: '+str(exc),file=sys.stderr)  # Never conceal the actual operation result.
            try:
                import evidence_efficiency
                evidence_efficiency.record_tool_telemetry(ROOT,name,args.get('task_id'),time.monotonic()-tool_started,out)
            except (OSError,RuntimeError,ValueError,TypeError):pass
        if LIVE_SERVER and name in ('review_work_slice','finalize_delegated_task','prepare_checkpoint_acceptance','verify_delegated_backend_task') and isinstance(out,dict) and out.get('status') in ('pass','ready','ready_for_human_release_review'):
            try:
                if _authorized_delegate():
                    import efficiency_runtime
                    advisory=efficiency_runtime.lead_boundary(ROOT)
                    if advisory:out['context_checkpoint']=advisory
            except (OSError,ValueError,TypeError,RuntimeError):pass
        return {'content':[{'type':'text','text':json.dumps(out,ensure_ascii=False,separators=(',',':'))}],
                'isError':out.get('status') in ('blocked','fail')}
    return {'error':{'code':-32601,'message':f'Method not found: {method}'}}


def verification_reply_deadline(req):
    """Bound the complete managed call, not just its test subprocess.

    Browser execution already has a 300s startup allowance and native
    PostgreSQL can add 120s. Reserve a further 120s for cleanup/reporting.
    Do not change Builder subscriptions or their native completion behavior.
    """
    params=req.get('params',{})
    name=OFFLINE_MCP_ALIASES.get(params.get('name'),params.get('name'))
    args=params.get('arguments') or {}
    if not isinstance(args,dict):return None
    if name=='run_performance_benchmark':
        return 1920  # 30-minute maximum plus process cleanup and receipt.
    if name=='run_task_acceptance_check':
        kind=args.get('kind')
    else:
        kind={'run_project_web_tests':'web','run_backend_tests':'backend',
              'run_native_project_tests':'native','inspect_web_application':'visual_web','explore_web_application':'visual_web'}.get(name)
    limit=args.get('timeout_seconds',600)
    if type(limit) is not int or limit<1 or limit>MAX_BROWSER_TIMEOUT_SECONDS:return None
    if kind=='web':return limit+540
    if kind=='backend':return 2*min(limit,1200)+300
    if kind=='api':return 1800
    if kind=='native':return min(limit,1200)+540
    if kind in ('visual_web','web_verify','flutter_tests','flutter_analyze','mobile'):return 3600
    return None


def main():
    global LIVE_SERVER
    LIVE_SERVER=True
    def _terminate(signum, frame):
        raise SystemExit(128+signum)
    signal.signal(signal.SIGTERM,_terminate)
    _recover_abandoned_emulator()
    try:
        if _authorized_delegate():
            __import__('verification_coordination').recover_proven_interruption(ROOT)
    except (OSError,ValueError,RuntimeError):
        pass  # Unverifiable reservations remain blocked, never silently erased.
    atexit.register(_cleanup_on_exit)
    protocol_out=sys.stdout  # Only send() writes JSON-RPC; concurrent tool diagnostics go to stderr.
    sys.stdout=sys.stderr
    output_lock=Lock(); waits_lock=Lock(); waits={}; builder_waits={}

    def send(result):
        with output_lock:
            protocol_out.write(json.dumps(result,separators=(',',':'))+'\n')
            protocol_out.flush()

    def reply(req, cancel_event=None):
        token=req.get('params',{}).get('_meta',{}).get('progressToken')
        response_lock=Lock()
        finished=Event()
        deadline=verification_reply_deadline(req) if cancel_event is not None else None
        def log_deadline():
            try:
                from platform_compat import persist_verification_log
                args=req.get('params',{}).get('arguments') or {}
                task_id=args.get('task_id') if isinstance(args,dict) else None
                persist_verification_log(LOCAL/'verification-logs',json.dumps({
                    'event':'verification_deadline','tool':req.get('params',{}).get('name'),
                    'task_id':task_id if isinstance(task_id,str) and re.fullmatch(r'[a-z0-9-]{8,120}',task_id) else None,
                    'deadline_seconds':deadline,'recorded_at':time.time()}),'')
            except (OSError,ValueError,RuntimeError):pass
        def expired():
            with response_lock:
                if finished.is_set() or cancel_event.is_set():return
                cancel_event.set()
                finished.set()
                outcome=response('blocked',reason='Managed verification exceeded its end-to-end deadline; cancellation requested. Owned cleanup may still be running; do not clear the reservation or accept this result.',
                                 reason_code='VERIFICATION_DEADLINE',deadline_seconds=deadline,
                                 cleanup='unconfirmed')
                # Send independently of a blocked verification/cleanup thread.
                # Never emit a second response when the underlying call returns.
                # A stalled MCP transport must not prevent local diagnostics.
                Thread(target=log_deadline,daemon=True).start()
                send({'jsonrpc':'2.0','id':req['id'],'result':{
                    'content':[{'type':'text','text':json.dumps(outcome)}],'isError':True}})
        timer=Timer(deadline,expired) if deadline is not None else None
        if timer:
            timer.daemon=True
            timer.start()
        def progress(elapsed, stage):
            if token is not None and (cancel_event is None or not cancel_event.is_set()):
                evolution=req.get('params',{}).get('name')=='validate_evolution'
                # Elapsed seconds measure the subscription, not implementation completion.
                # Keep total absent so the client cannot display a fictitious percentage.
                send({'jsonrpc':'2.0','method':'notifications/progress','params':{
                    'progressToken':token,'progress':elapsed,
                    'message':('Evolution validation: ' if evolution else 'Builder: ')+stage+
                              f' (waiting {int(elapsed)}s; completion unknown)'}})
        try:
            if deadline is not None:
                import network_isolation
                cancel_token=network_isolation.VERIFICATION_CANCEL.set(cancel_event)
                try:out=handle(req,cancel_event=cancel_event,progress=progress if token is not None else None)
                finally:network_isolation.VERIFICATION_CANCEL.reset(cancel_token)
            else:out=handle(req,cancel_event=cancel_event,progress=progress if token is not None else None)
            if 'error' in out:result={'jsonrpc':'2.0','id':req['id'],**out}
            else:result={'jsonrpc':'2.0','id':req['id'],'result':out}
            with response_lock:
                if not finished.is_set() and (cancel_event is None or not cancel_event.is_set()):send(result)
                finished.set()
        finally:
            if timer:timer.cancel()

    def background_wait(req, event):
        try:reply(req,event)
        finally:
            with waits_lock:
                if waits.get(req['id']) is event:waits.pop(req['id'],None)

    def shared_builder_wait(task_key, group, predecessor):
        # A replacement must not race the cancelled attempt's wait_guard.finish.
        if predecessor is not None:predecessor['done'].wait()
        event=group['event']
        def progress(elapsed, stage):
            with waits_lock:
                for subscriber in group['subscribers'].values():
                    token=subscriber.get('params',{}).get('_meta',{}).get('progressToken')
                    if token is not None:
                        send({'jsonrpc':'2.0','method':'notifications/progress','params':{
                            'progressToken':token,'progress':elapsed,
                            'message':f'Builder: {stage} (waiting {int(elapsed)}s; completion unknown)'}})
        try:
            if not event.is_set():
                out=handle(group['request'],cancel_event=event,progress=progress)
                with waits_lock:
                    if not event.is_set():
                        for request_id in group['subscribers']:
                            result={'jsonrpc':'2.0','id':request_id}
                            result.update(out if 'error' in out else {'result':out})
                            send(result)
                    # Remove the group atomically with publishing its outcome.
                    if builder_waits.get(task_key) is group:builder_waits.pop(task_key,None)
                    for request_id in group['subscribers']:
                        if waits.get(request_id) is group:waits.pop(request_id,None)
                    group['subscribers'].clear()
        finally:
            with waits_lock:
                if builder_waits.get(task_key) is group:builder_waits.pop(task_key,None)
                for request_id in group['subscribers']:
                    if waits.get(request_id) is group:waits.pop(request_id,None)
                group['subscribers'].clear()
                group['done'].set()

    try:
        for line in sys.stdin:
            try:
                req=json.loads(line)
                if not isinstance(req,dict):continue
                if req.get('method')=='notifications/cancelled':
                    with waits_lock:
                        request_id=req.get('params',{}).get('requestId')
                        entry=waits.pop(request_id,None)
                        if isinstance(entry,dict):
                            entry['subscribers'].pop(request_id,None)
                            if not entry['subscribers']:entry['event'].set()
                        elif entry:entry.set()
                    continue
                if 'id' not in req:continue
                if req.get('method')=='tools/call' and OFFLINE_MCP_ALIASES.get(req.get('params',{}).get('name'),req.get('params',{}).get('name')) in ('wait_for_builder','validate_evolution','run_native_project_tests','run_task_acceptance_check','run_project_web_tests','run_backend_tests','inspect_web_application','explore_web_application','run_performance_benchmark'):
                    event=Event()
                    is_builder_wait=req.get('params',{}).get('name')=='wait_for_builder'
                    args=req.get('params',{}).get('arguments')
                    task_key=args.get('task_id') if is_builder_wait and isinstance(args,dict) else None
                    if is_builder_wait and isinstance(args,dict) and args.get('task_ids'):task_key=None
                    if not isinstance(task_key,str) or not re.fullmatch(r'[a-z0-9-]{8,120}',task_key):task_key=None
                    if task_key is not None:
                        with waits_lock:
                            existing=builder_waits.get(task_key)
                            if existing is not None and not existing['event'].is_set():
                                existing['subscribers'][req['id']]=req
                                waits[req['id']]=existing
                                continue
                            group={'event':event,'done':Event(),'request':req,'subscribers':{req['id']:req}}
                            builder_waits[task_key]=group
                            waits[req['id']]=group
                        Thread(target=shared_builder_wait,args=(task_key,group,existing),daemon=True).start()
                    else:
                        with waits_lock:waits[req['id']]=event
                        Thread(target=background_wait,args=(req,event),daemon=is_builder_wait).start()
                else:reply(req)
            except (ValueError,TypeError) as exc:
                send({'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':str(exc)}})
    finally:
        # A closed Lead session drops its subscriptions, not implementation work.
        with waits_lock:
            for entry in waits.values():
                (entry['event'] if isinstance(entry,dict) else entry).set()


if __name__=='__main__':main()
