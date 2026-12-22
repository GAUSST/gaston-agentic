# Live acceptance playbook

Offline tests prove toolkit mechanics, not authenticated provider or application behavior. Run these checks in a disposable project or an authorized local development workspace after a safe overlay upgrade. Preserve existing sessions, config, application source and unrelated changes.

## Runtime and session identity

Close managed sessions and wait for the Builder before overlaying files. Restart `./dev`; call `gaston_verify/environment_status` freshly and compare `toolkit_release`, `toolkit_build`, `server_path` and `manifest_sha256` with the installation. The server handshake must use the same manifest version. `./dev sessions` should retain existing bindings. Ask an architecture question: no Builder model request or additional session should be created. Inspect native hook trust through the provider UI if necessary; never infer approval from file presence.

## Role handoff and orchestration

In a disposable repository, ask the Lead to implement a harmless, bounded production-code change with an independent test and inspection. It should plan the slices, write the test using native or scoped edit tools, and delegate only the substantial implementation to Builder; disjoint Lead work proceeds while the Builder runs. A second substantial implementation reuses the persistent Builder ID and gets a distinct task record. Both providers retain native permission controls. Test quota interruption, graceful worker termination, hard-kill orphan protection, and cancellation separately from code defects; wait once for completion, resume the same task and preserve edits. The Lead decides from actual evidence whether to continue corrections or take over; there is no forced correction count. Confirm no overlapping writes and no automatic Git actions. Explicitly requested local commits include only requested paths; nested or unborn Git repositories should be recognized. Test deletion acceptance with real missing-path and current verification evidence.

## Backend and HTTP

Use an existing genuine test selector with `run_backend_tests`; verify actual exit code, JUnit tests and selected JDK. Dependency resolution or missing Java is BLOCKED. The isolated cache does not change system Java or project build files. See `BACKEND_VERIFICATION.md` for managed actual HTTP, real persistence, negative workflows and stateful tests; a generic smoke or mocked test alone never establishes service acceptance. Confirm review and test gates are current and missing evidence blocks acceptance. Inspect real API and decision documentation and all changed source/test paths with the code-review tools. A new source revision invalidates stale attestations. Slice review requires independent implementation review, not mandatory interim test execution. Final checkpoint acceptance runs relevant combined checks once; pending_calls lists missing or failed exact invocations. Preserve valid unaffected evidence after repairs.

## Browser and mobile

Run existing application Playwright Test specs against an explicitly authorized loopback app and check real assertions. Playwright-managed Chromium smoke/diagnostics are useful but cannot establish application behavior or original browser MCP repair. Visible mode uses an isolated profile and a real display. For Flutter Android UI acceptance, call `run_task_acceptance_check` with `kind=mobile` and the discovered application path. It builds the current standard debug APK with `flutter build apk --debug --no-pub`, identifies the package and launcher from APK metadata, waits for one test emulator, installs without wiping app data, launches the exact activity, checks the application process and executes existing project `.maestro` flows. An explicit workspace-relative flow path may override the default. Evidence includes APK SHA-256, device, application identity, command outcomes and Maestro results; a failed launch/test may save a private screenshot. Missing tools, flows, ambiguous devices or unsupported custom/flavored APK paths are blocked. The Lead must inspect that the flows assert the changed behavior. iOS and custom flavors require separate project-specific verification. A Gaston-owned emulator should stop after the test; an emulator started outside Gaston must remain running. Never use production accounts or real payment data.

## Compact evidence and document review reuse

Verification tool responses keep status, counts, provenance, diagnostic excerpts and a workspace-relative log path; complete subprocess output is retained under \`.agentic/local/verification-logs/\` or the backend-specific \`.agentic/local/backend-logs/\`. Success output is compact too. A failure excerpt is not a substitute for the complete private log.

Documentation review attestations are per-file: an unchanged document with the same SHA-256 may reuse its previous review. A changed document requires a new per-file review. Every implementation revision still requires one fresh \`__integration__\` review explaining how the current code changes interact with the relevant unchanged documents. Existing unresolved gaps remain open until explicitly resolved.

## Self-improvement and maintenance

Reproduce a known toolkit defect across all affected call sites in a disposable candidate, add a failing baseline and passing candidate regression, review the exact changes and validate compatibility plus package integrity. Queue activation only for idle startup; verify changed files, manifest and regression survive, then test rollback. Preserve configured model, local learning, session and task evidence. Check the shared contract and docs contain no contradictory old instructions. Scanners identify candidates, not proof of dead code or semantic readability. Do not delete dynamic registrations or intentional historical evidence merely to improve metrics.

Use `task_metrics` and `work_plan_usage` to compare measured durations, correction rounds, actual provider tokens and tests for matched work. Missing provider usage is unknown, not zero. No efficiency guarantee follows from offline tests.

### UI/UX reviews

For meaningful interface changes, use the managed `gaston-ui-ux` skill and
actual platform tooling. Read project design decisions and component conventions;
use `record_ui_design` to save source-backed project-specific rules in private
working context, which is scoped into subsequent Builder prompts;
for new design, establish the direction first. Builder performs scoped visual
self-review, Lead independently reviews the current rendered result. Use
`review_work_slice` and `finalize_delegated_task` with `ui_review`: a list of
surfaces (surface, state, viewport, observations, workspace-relative evidence
paths or concrete evidence_gap) and explicit findings (surface, severity
material/minor, observed, expected). A material finding requires a correction;
final review must have actual current evidence. Integrated UI checkpoints
reuse appropriate existing evidence rather than repeat unchanged checks.

`inspect_web_application` accepts `full_page: true` and up to eight widths,
captures actual local screens, and reports horizontal overflow, potentially
undersized controls and controls outside the viewport as diagnostic hints;
intentional scroll containers and dense layouts may produce legitimate hints.
If project-owned `gaston-web-e2e.json` specifies `visual_ready_selector`, each
capture waits for that selector. Its existing `visual_setup` module may
additionally export `prepareCapture({page, context, route, width, height})` for
deterministic test-state preparation after navigation at each width. Use existing
E2E specs for actual interaction assertions, keyboard navigation and visual
baseline comparisons in a normalized browser environment. Optional local
axe-core reports WCAG A/AA rule findings, not compliance certification.
Review screenshot content and the reported final route; redirects, skeletons,
and other mismatched states are not meaningful proof. Screenshots and reports
remain private.
