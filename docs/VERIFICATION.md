# Live acceptance playbook

Offline tests prove toolkit mechanics, not authenticated provider or application behavior. Run these checks in a disposable project or an authorized local development workspace after a safe overlay upgrade. Preserve existing sessions, config, application source and unrelated changes.

See [Technology compatibility](#technology-and-product-compatibility) for the distinction between managed verification and project-native verification. Never substitute an unrelated framework gate or assume an unexecuted check passed.

## Runtime and session identity

Close managed sessions and wait for the Builder before overlaying files. Restart `./dev`; call `gaston_verify/environment_status` freshly and compare `toolkit_release`, `toolkit_build`, `server_path` and `manifest_sha256` with the installation. The server handshake must use the same manifest version. `./dev sessions` should retain existing bindings. Ask an architecture question: no Builder model request or additional session should be created. Inspect native hook trust through the provider UI if necessary; never infer approval from file presence.

## Role handoff and orchestration

In a disposable repository, ask the Lead to implement a harmless, bounded production-code change with an independent test and inspection. It should plan the slices, write the test using native or scoped edit tools, and delegate only the substantial implementation to Builder; disjoint Lead work proceeds while the Builder runs. A second substantial implementation reuses the persistent Builder ID and gets a distinct task record. Both providers retain native permission controls. Test quota interruption, graceful worker termination, hard-kill orphan protection, and cancellation separately from code defects; wait once for completion, resume the same task and preserve edits. The Lead decides from actual evidence whether to continue corrections or take over; there is no forced correction count. Confirm no overlapping writes and no automatic Git actions. Explicitly requested local commits include only requested paths; nested or unborn Git repositories should be recognized. Test deletion acceptance with real missing-path and current verification evidence.

## Backend and HTTP

Use an existing genuine test selector with `run_backend_tests`; verify actual exit code, JUnit tests and selected JDK. Dependency resolution or missing Java is BLOCKED. The isolated cache does not change system Java or project build files. See `BACKEND_VERIFICATION.md` for managed actual HTTP, real persistence, negative workflows and stateful tests; a generic smoke or mocked test alone never establishes service acceptance. Confirm review and test gates are current and missing evidence blocks acceptance. Inspect real API and decision documentation and all changed source/test paths with the code-review tools. A new source revision invalidates stale attestations. Slice review requires independent implementation review, not mandatory interim test execution. Final checkpoint acceptance runs relevant combined checks once; pending_calls lists missing or failed exact invocations. Preserve valid unaffected evidence after repairs.

## Browser and mobile

Run existing application Playwright Test specs against an explicitly authorized loopback app and check real assertions. Playwright-managed Chromium smoke/diagnostics are useful but cannot establish application behavior or original browser MCP repair. Visible mode uses an isolated profile and a real display. For Flutter Android UI acceptance, call `run_task_acceptance_check` with `kind=mobile` and the discovered application path. It builds the current standard debug APK with `flutter build apk --debug --no-pub`, identifies the package and launcher from APK metadata, waits for one test emulator, installs without wiping app data, launches the exact activity, checks the application process and executes existing project `.maestro` flows. An explicit workspace-relative flow path may override the default. Evidence includes APK SHA-256, device, application identity, command outcomes and Maestro results; a failed launch/test may save a private screenshot. Missing tools, flows, ambiguous devices or unsupported custom/flavored APK paths are blocked. The Lead must inspect that the flows assert the changed behavior. iOS and custom flavors require separate project-specific verification. A Gaston-owned emulator should stop after the test; an emulator started outside Gaston must remain running. Never use production accounts or real payment data.

## Compact evidence and document review reuse

Verification tool responses keep status, counts, provenance, diagnostic excerpts and a workspace-relative log path; complete subprocess output is retained under \`.gaston/local/verification-logs/\` or the backend-specific \`.gaston/local/backend-logs/\`. Success output is compact too. A failure excerpt is not a substitute for the complete private log.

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

## Technology and product compatibility

Gaston has two distinct layers: the technology-independent native agent
workflow, and specialized managed verification adapters. An unfamiliar stack
can use the first layer today. It does not automatically inherit the second.

### Choose a product, not a mandatory stack

| Product | Example workspace | Acceptance approach |
|---|---|---|
| Website | Static HTML/CSS/JS or a web framework | Inspect actual pages, responsive behavior, accessibility, navigation, SEO and performance where relevant. |
| Web application | Frontend plus any HTTP backend | Test frontend journeys, API contracts, permissions, persistence and failure states. |
| Mobile application | Flutter or React Native/Expo, optionally an API | Native unit/component and device tests, plus backend/API checks if present. |
| Multi-product system | Dashboard, website, mobile, backend in separate folders | Discover each component and test relevant contracts; avoid unrelated test runs. |
| Library, CLI or service | Any existing supported native toolchain | Run actual native unit/integration suites and verify the intended behavior. |

Empty workspaces are valid. Gaston discovers additional technology markers as
products are created. The inventory reads local manifests and reports candidate
technologies, without installing dependencies or deciding your architecture.
React Native Android Gradle files do not constitute a separate Java backend;
a React Native package using React is not automatically a web app. Universal
Expo projects with explicit web markers can be both mobile and web candidates.

### Current support detail

| Stack | Discovery | Managed verification | Project-specific work |
|---|---|---|---|
| Java / Maven / Gradle | Build manifests | Dedicated Java backend runner | Actual application dependency/fixture setup; managed HTTP launcher currently Maven Spring Boot. |
| Flutter | Flutter pubspec | Flutter analysis and tests, supported Android debug APK + Maestro | iOS, custom flavors, Patrol and other device contracts need their real project tooling. |
| Browser UI | Web manifests, Playwright config, static HTML | Playwright real application tests and visual inspection | Existing test specs, startup command and representative local data. |
| React Native / Expo | Native package dependencies | Generic native test execution; no dedicated managed device acceptance | Jest/other unit tests, Expo/RN Android/iOS builds, Detox/Maestro/device checks as appropriate. |
| Node.js backend | Recognized server dependency markers | Generic native test execution | Existing npm/pnpm/yarn test commands with JUnit reporting, isolated API launch and data. |
| Django / FastAPI / Flask / Python | Local Python manifests and framework markers | Generic native test execution | Python environment, actual pytest (or other JUnit-capable suite), app startup, isolated test database. |
| PHP / Laravel / Symfony | Composer/entrypoint markers | Generic native test execution | PHP/Composer environment, PHPunit/Pest JUnit output, app-specific API fixtures. |
| Other stacks | Native agents inspect actual source | Generic native test execution where JUnit XML is available | SDK, commands, reporting and application-specific acceptance. |

The existing generic `run_native_project_tests` MCP operation can execute a
trusted native command using an explicit argv list and fresh JUnit XML results.
It validates real test cases and detects missing, stale or failing reports.
It is not a universal build system, package installer, API launcher or
device-test adapter. Native checks may be attached to supported backend
acceptance contexts; not every framework has automatic task-gate selection
or device/API acceptance integration. Missing managed coverage must remain
visible. For example, project-owned commands may include:

- Python: `python -m pytest --junitxml=reports/tests.xml`.
- PHP: `vendor/bin/phpunit --log-junit reports/tests.xml` (use the actual native
  executable path on the host).
- Node.js: the project's configured test script with its supported JUnit
  reporter. Do not assume npm, a particular runner or reporter is installed.
- React Native: the project's real JS test suite and its native device
  runner; a JavaScript test pass does not certify device behavior.

These are illustrative commands, not automatically installed dependencies.
The Lead must inspect the actual manifest, lockfile, report paths and test
fixture and choose compatible commands. For applications without existing
meaningful tests, implement those tests as part of the authorized work.

### Databases and infrastructure

PostgreSQL and MySQL have database-specific tooling; they are not tied
conceptually to a Java service. The interactive automatic database setup is
currently linked to detected Java backend roots. Other application stacks
can use their existing test database and native integration tooling rather
than needing a Java project. SQLite, MongoDB, Redis and other storage systems
require project-specific configuration and verification; they are not relabeled
as PostgreSQL or MySQL.

On-demand k6 performance testing is HTTP-oriented and can be used against
an isolated local HTTP API regardless of its implementation language.
Capacity recommendations require measured workloads and actual target
observability, including database metrics when relevant. No prices or provider
recommendations. See [backend verification](BACKEND_VERIFICATION.md).

### What is and is not certified

Automated CLI regression coverage exercises Linux, macOS and Windows. The
inventory and native JUnit contracts have fixtures independent of application
framework. This does not certify live authenticated providers, Serena
language-server availability, actual Android/iOS devices, or all framework
versions. Make framework-specific claims only after running the corresponding
application and real tests. Gaston reports absent dependencies, untested
journeys and missing acceptance adapters as limitations, not successful checks.
