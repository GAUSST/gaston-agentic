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
| React Native / Expo | Native package dependencies | Native unit gates + declared Android APK and Maestro device acceptance | Jest/other unit tests, Expo/RN Android/iOS builds, Detox/Maestro/device checks as appropriate. |
| Node.js backend | Recognized server dependency markers | Managed native unit and integration gates | Existing npm/pnpm/yarn test commands with JUnit reporting, isolated API launch and data. |
| Django / FastAPI / Flask / Python | Local Python manifests and framework markers | Managed native unit and integration gates | Python environment, actual pytest (or other JUnit-capable suite), app startup, isolated test database. |
| PHP / Laravel / Symfony | Composer/entrypoint markers | Managed native unit and integration gates | PHP/Composer environment, PHPunit/Pest JUnit output, app-specific API fixtures. |
| Other stacks | Native agents inspect actual source | Generic native test execution where JUnit XML is available | SDK, commands, reporting and application-specific acceptance. |

The existing generic `run_native_project_tests` MCP operation can execute a
trusted native command using an explicit argv list and fresh JUnit XML results.
It validates real test cases and detects missing, stale or failing reports.
For recognized native stacks, Gaston selects separate unit and integration
gates using the project-owned contract below. They do not substitute for
browser or device tests. The tests must exercise actual application behavior;
the Lead independently reviews the assertions and test isolation. Missing
contracts or missing reports block acceptance. For example, project-owned commands may include:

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
conceptually to a Java service. Interactive database setup is offered for detected Java and native server
projects; select PostgreSQL, MySQL or none. Native integration commands must
create/use isolated test data and manage the application's own startup. SQLite, MongoDB, Redis and other storage systems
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

### Native project acceptance contracts

Create `gaston-native-tests.json` at each affected React Native/Expo, Node.js,
Python or PHP project root. Example for a Node application with existing scripts:

```json
{"version":1,"checks":{
  "native_unit":{"argv":["npm","run","test:unit"],"reports":["reports/unit.xml"],"timeout_seconds":120},
  "native_integration":{"argv":["npm","run","test:integration"],"reports":["reports/integration.xml"],"timeout_seconds":300}
}}
```

Use real local scripts and report paths. Do not create empty or synthetic
passing JUnit reports. Integration tests must cover relevant HTTP, database,
authorization and failure behavior; use a distinct suite and report. Native
unit checks are selected for affected projects; server checkpoints require
integration coverage. Python applications can use a project-owned virtualenv,
and PHP can use the project's PHPUnit/Pest runner. The Lead uses the suggested
`run_native_project_tests` with the exact contract and task ID. Tests run
offline and must have fresh reports with at least one passing case. The
project owns framework-specific service startup and cleanup.

Android React Native/Expo device acceptance additionally requires
`gaston-android-e2e.json`, e.g.:

```json
{"version":1,"build_argv":["npm","run","android:test:apk"],"apk":"android/app/build/outputs/apk/release/app-release.apk"}
```

The script must produce a fresh self-contained APK using cached dependencies
(no Metro or network dependency), matching the actual Maestro flow app ID.
Use the actual local Android SDK, AVD and flows. Device acceptance is separate
from Jest. iOS and custom device runners need their project-native verification.

`dev init` inspects project manifests and offers missing applicable tooling and
lockfile-native dependency installation. It displays install commands and
requires interactive consent before running project package scripts. It does
not select new frameworks, rewrite lockfiles or start an emulator. Existing
dependency directories indicate presence, not passing tests. Re-run init after
creating a project if its stack was not present initially.

### End-to-end product qualification (live AI provider trials)

Automated regression fixtures verify Gaston's routing and evidence contracts,
not the quality of products generated by Claude or Codex. Run the following
prompts individually in fresh disposable workspaces with `dev init` and
`dev`. Keep provider/model/effort, tool version, actual Builder attempts,
Lead review, token usage where available, tests and artifact evidence. Do not
use production services or data. Do not mark a trial passed until its real
acceptance checks and review pass.

1. **React Native:** Build a TypeScript expense tracker with list, add/edit,
   category filter, totals, persistent local data, input validation, empty
   states and accessible controls. Add real component tests and a local
   Android Maestro flow that creates and edits an expense, restarts the app
   and verifies persistence. Show the fresh APK/device evidence. No backend.
2. **Node.js:** Build an Express TypeScript task API with PostgreSQL, migrations,
   authentication, per-user permissions, validation, pagination and errors.
   Test CRUD, forbidden access, invalid payloads, persistence and concurrent
   updates against isolated local data. Produce separate unit and HTTP
   integration JUnit reports. No frontend.
3. **Python:** Build a Django inventory API with MySQL, migrations, authentication,
   role restrictions, search, pagination and stock adjustment transactions.
   Verify model rules, real HTTP endpoints, rollback, forbidden actions,
   boundary cases and database persistence with separate JUnit reports.
4. **PHP:** Build a Laravel appointment API with PostgreSQL, migrations, role
   permissions, validation, duplicate booking prevention and cancellation.
   Use real PHPUnit/Pest unit and HTTP/database integration tests, including
   authorization and concurrency failure paths.
5. **Application UI/UX:** Build a desktop/mobile service-operations dashboard
   using React/TypeScript with searchable paginated records, filters, charts,
   detail drawer, create/edit forms, validation, loading/empty/error/disabled
   states and keyboard navigation. Use an original visual system, no default
   kit look or filler. Builder performs visual self-review; Lead independently
   checks actual browser screenshots, focus, interaction, contrast, alignment,
   overflow and layout at 390, 768, 1080 and 1440 px. Record findings and repair
   before acceptance. Include real Playwright workflows and accessibility evidence.
6. **Premium website:** Build an original responsive hospitality landing site
   with editorial art direction, meaningful imagery, polished typographic
   hierarchy, a restrained scroll animation sequence and an optimized local
   video with poster/fallback (no autoplay audio). Provide reduced-motion and
   keyboard alternatives, accessible mobile navigation, substantive content,
   semantic HTML, page metadata, canonical URL configuration, robots and sitemap.
   Verify responsive screenshots, actual scroll behavior, no layout overflow,
   video size/format and fallback, reduced motion, links, SEO basics and
   browser diagnostics. No Figma, external paid services or deployment.
