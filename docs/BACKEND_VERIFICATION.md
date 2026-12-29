# Backend validation playbook

This is a **plan and engineering contract**, not proof that any particular app has passed. Gaston Agentic's shipped toolkit does **not** include your Java project, database, APIs, test fixtures, credentials or running services. The Lead/Builder must inspect the real project and implement only justified checks.

For a technology-independent overview and framework-specific managed/native boundaries, see [Technology compatibility](GUIDE.md#technology-compatibility). Java-specific managed commands below do not apply automatically to non-Java applications.

## What can run today

`./dev init` detects a Java backend by Maven/Gradle files, then configures `backend_verify` for a Maven `verify` or Gradle `test` run. These commands execute in the project, when its build tools are installed. They say nothing about PostgreSQL integration coverage unless the app build itself includes those tests.

`dev init`, or a later `dev` when the web app was added after setup, can, once you accept, register Playwright MCP for the Engineering Lead and prepare an isolated Playwright Test harness. The test harness is created under `.gaston/local/playwright-tests/` (local/ignored). **No fabricated tests** are created. Once real `.spec.js/.spec.ts` tests exist, `web_e2e` is automatically included in the verification steps. The Builder and Engineering Lead run meaningful tests through the normal development/review workflow; no developer test command is needed. Set `PLAYWRIGHT_BASE_URL` for a local or sandbox app.

Maestro remains responsible for **native mobile** E2E. Playwright tests may cover browser-based UI or sandbox API flows, not native Flutter screens.

## What a backend feature must prove

| Area | Concrete test/evidence | Implementation prerequisite |
| --- | --- | --- |
| Service/domain | Business invariant + failure-path unit tests | Actual project + real requirements |
| API contract | Authn/authz, status/error and request/response compatibility | Running sandbox API or controller integration tests |
| PostgreSQL | Disposable Postgres test; constraints, migrations, rollback strategy | Testcontainers or authorized local DB |
| Concurrency | Simultaneous requests cannot double-post or violate uniqueness | Real DB + deterministic fixture |
| Idempotency | Duplicate requests and retry-after-timeout behave as specified | Business-defined idempotency contract |
| Security | Tenant isolation, secrets in logs, dependency scans | Real auth model and configured scanner |
| Performance | EXPLAIN ANALYZE on safe fixtures, measured throughput/latency | Approved sandbox + representative data |
| Compliance | Applicability mapping and expert review where needed | Official texts, legal owner and jurisdiction |

## Native project acceptance contracts

Many projects need no configuration. Gaston uses the test command it can see in
Go, Rust, .NET, Android (Gradle) and Swift packages, in Ruby projects with RSpec,
Rake or Rails tests, in Python projects with pytest, in PHP projects with PHPUnit or
Pest, and in JavaScript packages whose `test` script only runs Vitest, Jest or `node --test`.
A script that also builds or checks something else needs a declaration, so that nothing
is left out.

Create `gaston-native-tests.json` in the project's folder when Gaston finds no
command, when you want another one, or to add server integration tests. It works for
any language, and what it declares comes first. Example for a Node application with
existing scripts:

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

`reports` says where the results are:

| Value | Results |
|---|---|
| `reports/unit.xml`, `**/results/*.xml` | A file or pattern in the project: JUnit XML, .NET TRX, or the JSON of Jest or RSpec |
| `results:tests.xml` | A file the command writes to `{results}`, a new private folder. Use `{results}` in `argv`. |
| `stdout:go`, `stdout:cargo`, `stdout:tap`, `stdout:minitest` | What the command prints: `go test -json`, `cargo test`, TAP, or `minitest -v` |

## Tests before and after the work

Gaston compares each test by name with a run from before the work. It reuses the last
full run if the project files have not changed since, and otherwise runs the tests before the
Builder starts, for up to three minutes. A longer suite is not run then, and the
result says that no comparison was possible.

| Test | What happens |
|---|---|
| Passed before, fails now | The work is not accepted until this is fixed. |
| Failed before, still fails | Named in the result. It does not hold the work back. |
| Passed before, now skipped or gone | The Lead restores it, or records why it was removed on purpose. |
| Fails, and there is no earlier run | Counts as a failure. The Lead fixes it or asks you. |

This covers Java tests and the project commands above. Browser, Flutter and Android
device checks are not compared.

## Accepting work without a check

Some checks cannot be done, for example browser tests for a component library. The
Lead first tries to set the check up. If that makes no sense, it asks you, names the
check and says why. Answer in your own words. If you agree, the work can be accepted,
and the summary keeps naming the check that did not run. Say "always" and Gaston stops
asking about checks that are not set up in this project. Ask the Lead to bring the
question back at any time. If you accept a failing test, a different failure later
needs a new answer.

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
lockfile-native dependency installation. The plan displays the exact install
commands, which may run project package scripts, before you accept it. It does
not select new frameworks, rewrite lockfiles or start an emulator. Existing
dependency directories indicate presence, not passing tests. Re-run init after
creating a project if its stack was not present initially.

## Enabling project-specific gates

Only add a gate to `.gaston/config.json` once a **real executable** test command exists. Example for an *existing* Java integration test profile:

```json
{
  "name": "postgres_integration",
  "cwd": "backend",
  "command": ["./mvnw", "-B", "-Ppostgres-it", "verify"],
  "timeout_seconds": 1200
}
```

That command is **illustrative**; do not enable it unless the actual backend supports the `postgres-it` profile. For a database-scoped task Gaston Agentic requires a `postgres_integration` gate; for API tasks it requires `api_integration`, for security tasks `security_checks`, for performance tasks `performance_benchmark`, and for web tasks `web_e2e`. These named gates must map to real project commands. The toolkit never fabricates their success. The app must supply the corresponding real tests.

## Network policy and activity evidence

Maven and Gradle dependency resolution for \`run_backend_tests\`, task-linked backend checks and managed API startup is **offline by default** (\`-o\` / \`--offline\`). Inherited HTTP proxy settings are removed for these offline dependency runs. If the wrapper distribution or a required dependency is missing from the local cache, the check is BLOCKED; it must not silently download anything.

An online dependency-resolution run requires `allow_network=true`, `explicit_developer_approval=true` and the genuine verbatim developer `approval_quote`. Use `request_network_approval` to register intended online checks and present its generated scope question verbatim. The developer may explicitly approve in ordinary language; the Lead interprets intent and never treats refusal, ambiguity or unrelated requests as consent. Necessary retries within those exact scopes and current reply are covered. New scopes or a new user turn need renewed consent. Legacy exact single-check consent is supported. `network_allowed` records permission; `network_usage` and `network_attempted` describe observed dependency-manager activity, not proof of all process network activity.

Offline managed backend/API/browser checks on Linux require private network, PID and mount namespaces. Worker-local AF_UNIX IPC is available for JVM attach and test tooling. Gaston mounts a PID-namespace-matched `/proc`, uses private `/tmp` and `/run` mounts, and masks host pathname Unix sockets discovered at worker start (including sockets inside the selected workspace) when the worker has DAC permission to reach them. Sockets protected by host ownership or permissions may remain visible, but the same permission check is applied during final verification and the worker must not be able to connect to them. Gaston preserves only the private broker sockets required by the scoped Docker relay. Abstract Unix sockets are isolated through the network namespace. Direct IP egress is blocked; loopback remains available. Docker clients can reach only the scoped internal gateway, through either its explicit TCP endpoint or a private `/var/run/docker.sock` proxy inside the worker namespace; the host Docker socket and host network are never exposed. This is not a filesystem sandbox. macOS uses a different mechanism, described in [Isolation on macOS](#isolation-on-macos). Other operating systems fail closed when native isolation is required. `dev init` probes the current machine and reports the outcome as "Offline managed verification"; on Ubuntu 24.04 and later the kernel refuses unprivileged user namespaces to most programs even though the tools are installed. When `kernel.apparmor_restrict_unprivileged_userns` is on, bubblewrap builds the same private space instead, under an AppArmor permission that gives the worker no capability and no nested user namespace. `dev init` offers to add that permission where Ubuntu does not include it; a noninteractive run never changes it, and a blocked check names the cause. See [Allow the checks on Ubuntu 24.04](GUIDE.md#allow-the-checks-on-ubuntu-2404). Approved online backend/API checks do not have this OS isolation. `network_usage=unknown` describes unobserved build-manager activity, not a failure of the enforced boundary.


Browser and backend verification tools expose `timeout_seconds` (default 600 seconds; browser 1–3600, backend 1–1200). The timeout is part of the tool contract and should be set explicitly for known long-running suites; it does not change the network or Docker permissions for the run.

### Approved checks on native Windows

Native Windows has no isolated worker. `request_network_approval` accepts `task_backend`, `task_api` and `task_web` (goal `browser`) checks; after a genuine approval, pass it to `run_task_acceptance_check` with `allow_network=true`. The check then runs directly on the computer. It can reach the Internet and every local service, so it needs test accounts and test data. Gaston still stops every process it started and confirms that the application port is closed.

The evidence records `isolation=none`, `network_enforced=false` and the approval. It can complete a task but is never reused as isolated evidence. Browser checks refuse this approval on Linux and macOS, where the isolated worker exists. Standalone browser checks and native unit and integration contracts have no approved path and stay blocked on Windows.

### Isolation on macOS

macOS offers no private network namespace to an ordinary program. Gaston runs the whole worker under the system Seatbelt sandbox (`sandbox-exec`), which every descendant inherits and none can leave. No administrator rights are needed and no system setting changes.

| Guarantee | Linux | macOS |
|---|---|---|
| Outside connections, datagrams and name lookups | Blocked | Blocked |
| Local services already running, TCP and Unix sockets | Not visible | Denied by port and path |
| Local TCP service another program starts during the check | Not visible | Not blocked. The check stops with `LOCAL_SERVICE_REACHED` when Gaston sees it connect to one, but a very short connection can be missed |
| macOS printing service (port 631), which starts on demand | Not visible | Always denied |
| Starting programs through the system (launchd, Launch Services, Apple events) | Separate process space | Denied |
| Process cleanup | Private process space | Every process carrying the sandbox is found and stopped, or the check is blocked |
| Connections from outside to a server the check opens | Impossible | Possible while the check runs, as for any local development server |
| Filesystem | Not restricted | Not restricted |

Before project code runs, the worker tests this boundary from inside: a service that was already running, an outside address and a signal to another program must all be refused, and its own loopback and Unix sockets must work. `network_enforced=true` is recorded only after that test, a clean watch and a confirmed cleanup.

A port that another program opens during a check does not stop it. The result lists such ports in `local_ports_opened_by_others`. While one is open, Gaston looks at the connections of the Mac up to twenty times a second. It lists the port in `local_ports_with_unidentified_connections` when something connected and the program behind it can no longer be named. A connection that is reset between two looks leaves no trace.

Known differences for project tests on macOS:

- Local UDP is denied, because UDP ports of other programs change too often to exclude reliably.
- Java runs with `java.net.preferIPv4Stack=true` through `JAVA_TOOL_OPTIONS`. Java otherwise uses an address form that the sandbox does not recognize as local. A Java test that needs `::1` fails.
- Scoped Docker checks need Linux, because Docker on a Mac runs in a virtual machine without the internal bridge they rely on. The [native PostgreSQL fixture](#disposable-postgresql-inside-offline-verification) works with a Homebrew `postgresql@<major>` or Postgres.app server.
- Visible browser runs need Linux. Chromium is the browser verified in this sandbox.

## Evidence standard

Record exact commands, exit codes and short results. State whether tests used mocks, in-memory databases, or real disposable PostgreSQL. A successful compilation is not a passed functional test; an LLM review is not a legal/security audit; a Playwright MCP walkthrough is not a repeatable Playwright Test suite.

## Playwright and backend limitations

The Lead's native tools include Playwright MCP browser navigation/click tools, but **browser actions can still modify the sandbox web app's data**. Do not point them at production or perform transactions without explicit developer authorization. Independent scripted source review can run without a browser; missing browser checks must be disclosed.

For Java projects, `mvn verify` or `gradle check` is a baseline, **not** proof of PostgreSQL, API, security or performance test coverage. Connect each required gate to an existing executable test command, preferably tests using disposable PostgreSQL, then verify actual logs and exit codes.

## Risk-based verification and related sections

The **Engineering Lead** now plans verification before delegation. For each task it selects only meaningful checks based on the requested behavior, changed files, and likely knock-on effects. It runs a configured check only when relevant, **but follows dependencies beyond the edited module when necessary**: a controller or shared contract change can also run Flutter/widget and browser contract tests; a migration also prompts API checks when present; security/auth changes prompt permission and client checks. A financial operation can require backend + API + PostgreSQL + security evidence even if only one class changed.

This avoids blanket reruns without mistaking a passing unit suite for proof that a multi-component workflow works. Existing configured checks remain the source of executable commands; duplicate commands in the same directory execute once per verification pass and the second gate is labeled as **shared evidence, not an independent test**. Important regression suites are retained and rerun when they can detect a relevant consequence. Unconfigured *required* checks become **blocked**, and the Lead authors or configures real tests/gates. The selection and rationale are stored in `.gaston/runs/<task-id>/verification_plan.json` and the final report.

### Focused curl API checks

The Lead should prefer existing HTTP integration tests, but may write `.gaston/local/api-checks.json` when real local black-box endpoint verification is needed. Gaston automatically discovers this file as `api_integration`; there is no extra setup menu or command. Example (replace the paths and response assertions with **real project contracts**):

```json
{
  "cases": [
    {"name":"health", "method":"GET", "path":"/actuator/health", "expected_status":200, "expect_json":{"status":"UP"}},
    {"name":"requires authentication", "method":"GET", "path":"/api/private", "expected_status":401}
  ]
}
```

To run, a real disposable/local API must be running and the Lead must set `AGENTIC_TEST_API_BASE_URL=http://127.0.0.1:<test-port>` in the process environment. The runner uses `curl` against **loopback only**; it checks actual HTTP codes and selected JSON values, refuses remote targets and redirects, and never prints response bodies or credentials in its evidence. For a test-only POST/PUT/PATCH/DELETE case, the Lead must explicitly set `"allow_local_mutation":true` *after* ensuring the local environment is disposable. For auth headers, `header_env` maps header names to preexisting environment variables rather than hardcoding tokens. No tests run against production.

A successful `curl` HTTP response **does not** independently prove database atomicity, idempotency, accounting invariants or performance. Those require actual appropriate project integration/concurrency tests, and the reviewer must inspect coverage and the persisted effects.

**Java backend verification:** The Lead can invoke `gaston_verify.run_backend_tests` for a named Maven/Gradle project and optional test class. It uses `.gaston/local/backend-dependencies` instead of the developer’s `~/.m2`, records real exit codes and output, and reports dependency resolution issues as BLOCKED. Maven/Gradle plugins execute the trusted project’s build code; no arbitrary command or `pom.xml` modification is permitted through the verifier.  Gaston detects the project Java release, discovers installed JDKs, selects a compatible JAVA_HOME for the test process only, and can retry once if an inherited compiler release is revealed by Maven. Missing compatible JDKs are reported as BLOCKED; Gaston never installs a JDK or changes pom.xml without approval. A successful browser/API smoke test does not prove Maven tests ran.

## Managed actual application HTTP checks

Use this workflow for task-linked service acceptance; standalone curl is diagnostic only. The toolkit cannot infer a production datasource or provider credentials, and must never substitute a demo server for the application. For Maven Spring Boot on POSIX, the Lead adds or reuses a reviewed **test-source launcher** that starts the actual application with isolated disposable PostgreSQL (for a persistence-dependent service), a `gaston-e2e` profile, test-only keys and provider stubs. Pass arguments through to Spring Boot; honor the runner's dynamically selected loopback port. The launcher must run real application code and migrations; never register test fixtures in production or use production data. App-specific configuration and protocol drivers belong to the project, not the toolkit.

Create `gaston-e2e.json` at the Maven project root. Example (names and paths are illustrative; use actual project contracts):

```json
{
  "main_class": "org.example.E2eLauncher",
  "suite": "src/test/e2e/http-cases.json",
  "readiness_path": "/actuator/health",
  "readiness_status": 200,
  "scenario_driver": "src/test/e2e/identity_scenarios.py",
  "scenario_driver_timeout_seconds": 600
}
```

The optional `scenario_driver_timeout_seconds` sets a bounded driver-only timeout (1–600 seconds). The default remains 240 seconds; the declarative HTTP suite is unchanged. No scenario, assertion, or polite external request delay may be removed to satisfy the budget.

The main class must exist under `src/test/java`. The JSON cases use `path`, `method`, `expected_status`, `expect_json`, `json_body`, and `allow_local_mutation` for mutations of disposable state. `capture_json` maps a variable name to a JSON path (e.g. `{"access":"accessToken"}`); use `${access}` in a later test authorization header. Assertions can compare captured values. Never put credentials in URLs, case names or output. The optional Python `scenario_driver` under `src/test/` uses the provided `AGENTIC_TEST_API_BASE_URL` for real stateful HTTP assertions (e.g. dynamic signatures or TOTP), exits nonzero on any failed test, and must be reviewed for coverage and isolation. No hardcoded real user data. The Lead reviews test assertions and calls `gaston_verify.run_task_acceptance_check` with `kind=api` and the project path, after executing the relevant backend suite.

Managed API and browser launches share a default 240-second HTTP readiness budget, separate from the browser suite timeout. Readiness evidence records elapsed startup, last HTTP status, launcher exit and probe timeout counts before cleanup. A failed readiness or cleanup remains blocked.

The runner selects an installed compatible JDK, runs Maven `test-compile spring-boot:test-run` with the reviewed test main and profile, waits for curl readiness, executes the actual curl suite and optional driver, then terminates its own application process group. The launched Java test fixture is responsible for application fixture cleanup. Inherited application secret environment variables are excluded. Offline workers cannot access the host Docker socket. Approved online launchers may use local Testcontainers, but online approval is not a workaround for offline database tests. This is a trusted-workspace test runner, not a security sandbox against project code or Maven plugins. Failed launch diagnostics are retained privately under `.gaston/local/managed-backend-failures`, not printed to the MCP response; they must contain synthetic fixtures only. The Lead inspects failures and corrects the fixture or directs scoped application corrections as appropriate. A missing fixture, unavailable runtime, readiness failure, scenario failure, or unconfirmed cleanup does not pass. The declarative suite must include JSON assertions and use actual endpoints; readiness or a toy response alone does not establish business coverage.

`task_acceptance_report` distinguishes planned gates from executed current-revision passes. Finalization refuses missing checks or documentation review. For complex checkpoints the Lead must demonstrate the actual business workflow, not just HTTP reachability. After upgrading, earlier test records remain historical; reopen security-sensitive checkpoints for the new checks if acceptance was incomplete. Do not retroactively fabricate evidence.


## Existing Testcontainers fixtures in offline verification

Linux Docker Engine 28+ supports the scoped Docker gateway for existing
Testcontainers PostgreSQL, SMTP and other cached disposable TCP services.
Request `allow_docker=true` on `run_backend_tests`, `run_project_web_tests`
or task-linked backend, API or browser verification. An enrolled Lead may use
this constrained local capability directly for authorized project development,
including retries and other relevant tests. No separate Docker approval or
machine-formatted sentence is required. The gateway still denies image pulls,
raw daemon access and Internet egress. Internet permission is independent.
Maven/Gradle stays offline.

Use a local Docker Unix socket and already cached test images plus
`python:3.12-alpine` (the trusted relay). Prepare missing images separately
with approval. No image pulls or builds occur during verification. Tests
receive private loopback Docker API and test ports, not the host socket.
The gateway creates a unique internal isolated Docker bridge without host
published ports or a host bridge address. It rejects host mounts, privileged
containers, custom networks, host namespaces and unsupported daemon calls.
The broker owns cleanup; Testcontainers Ryuk and startup probes are disabled
only for this scoped run. Only random TCP ports are supported; noninteractive, nonprivileged exec is scoped to owned containers. Archive, custom networks and mounts remain unsupported and block. Use trusted cached
images; not a general malicious-code or filesystem sandbox. Results record
Docker permission, immutable image IDs and cleanup separately. Docker-backed
results are not reused across tasks. Relevant local retries require no separate consent.

Do not combine this mode with `gaston-postgres.json` or online approval.
Windows/macOS still fail closed when native isolation is unavailable. On native Windows, a task-linked backend, API or browser check can run without isolation after the developer approves it, see below.
Ordinary unit tests and compile-only gates require no Docker grant.

## Disposable PostgreSQL inside offline verification

For Linux and macOS backend, managed API and managed browser checks, a reviewed backend-root
`gaston-postgres.json` can opt into a fresh native PostgreSQL server on the
worker's isolated loopback:

```json
{"major": 16}
```

The specified major's PostgreSQL server tools (`postgres`, `initdb`, `psql`)
must already be installed in a supported system directory (e.g.
`/usr/lib/postgresql/16/bin`, or Homebrew `postgresql@16` on macOS). Use an ordinary non-root developer account.
Gaston does not install packages, pull images, touch host databases or grant
access to Docker. Each check creates its own temporary cluster and database,
uses a random test password, shuts down the owned process and removes its data.
Compile-only checks do not start a database. Missing prerequisites block, not pass.

Both the project's test classes and its managed E2E launcher must select this
fixture **before constructing or starting any Testcontainers container** when
`GASTON_TEST_DB_MODE=isolated_postgres`. Use the provided
`GASTON_TEST_JDBC_URL`, `GASTON_TEST_DB_USER`, `GASTON_TEST_DB_PASSWORD`
for test-only datasource configuration. The associated host, port and database
name are available as `GASTON_TEST_DB_HOST`, `GASTON_TEST_DB_PORT`, `GASTON_TEST_DB_NAME`.
Keep the original Testcontainers path for ordinary non-Gaston runs if needed.
Do not skip tests, change assertions, reuse the host database, or edit production
configuration. This is an explicit project adapter, not transparent emulation
of Docker or Testcontainers. Existing hard-wired Docker launchers should instead use the separately
approved scoped Docker gateway above; do not enable Internet access to bypass
that restriction.
The result reports the real PostgreSQL version, fresh fixture and cleanup;
`network_enforced` still refers to the original isolation boundary.

## Database inspection versus acceptance

A Docker availability check only identifies a possible prerequisite. During interactive setup, Gaston offers approved package installation for missing `psql` and other host tools on supported systems. It does not install a host PostgreSQL server. A separately approved disposable `docker.io/library/postgres:16` smoke check starts a container without exposed ports or app data, waits for PostgreSQL, executes `SELECT 1`, and verifies cleanup. Cached success is identified by the local daemon and image ID and is historical evidence only. This smoke test does not prove application integration coverage. Use the project's real disposable PostgreSQL tests for migrations, constraints, transactional invariants and persisted-state assertions before fixture teardown. `workspace_database` provides bounded read-only `psql` diagnostics on an explicitly configured local development/test connection; opt-in synthetic data actions include row count, duplicate groups and a small projected sample. It does not automatically attach to arbitrary Testcontainers instances. The graphical pgAdmin client is not needed. See `docs/LEAD_WORKSPACE_OPERATIONS.md` for setup and boundaries.


**Optional Builder compile preflight:** `python3 .agentic/builder_compile.py <project>` records an offline compile-only receipt. Builders may also run native scoped offline self-tests and repair defects; Lead independently verifies actual behavior. Missing dependencies are diagnosed rather than bypassing provider/network restrictions. Only the Lead can authorize online dependency preparation after genuine developer consent. A preflight receipt is not a functional test pass.


## Compact acceptance and evidence reuse

`run_task_acceptance_check` returns compact backend summaries, not raw Maven console output. Full backend output is kept in ignored, access-restricted `.gaston/local/backend-logs/` files. `acceptance_evidence_detail(task_id, check_id, include_logs=true)` returns a bounded diagnostic excerpt on explicit request. A failed check never becomes a pass by hiding its logs.

Changed existing JUnit test classes can supply an exact selector for planned slice checks, with a conservative maximum of eight classes. No test-class guess is inferred from production code. Checks remain full when the selector cannot be established. Evidence is shared across tasks only for real passing backend runs with an identical committed/uncommitted workspace, project, test selector, and available toolchain/environment signature within 30 minutes; source task/check provenance is retained. Missing Git, environment or executed-test proof disables cross-task caching. Full integrated checkpoint backend checks and managed live HTTP checks are always fresh, even if earlier slices passed. Tool-result size and elapsed time telemetry is recorded without storing prompt arguments or source text.

Focused browser checks can use `test_filter` and `browser_project` in `run_project_web_tests`; task-linked browser checks support both `test_filter` and `browser_project`. The offline task alias is Java backend/API only; use the ordinary task runner for web and mobile. Follow `task_acceptance_report.pending_calls` rather than reconstructing invocations. Backend test timeouts are configurable up to 1200 seconds; standalone and task-linked browser test timeouts up to 3600 seconds. Focused browser evidence does not satisfy a full-suite gate.

For `visible=true` on Linux, Gaston uses a private Xvfb display and streams raw pixels over a one-way inherited pipe into a host ffplay window. Install Xvfb, ffmpeg and ffplay separately if missing, and use a graphical host session. The isolated browser never receives the host display socket, Wayland runtime directory or Xauthority configuration. The viewer is observation-only (no keyboard or mouse forwarding); unavailable or interrupted capture is reported as blocked, not silently converted to headless.

For a scoped Docker browser run with a managed backend, set `"container_backend": true` in `gaston-web-e2e.json`. Gaston then supplies `GASTON_CONTAINER_API_BASE_URL` to the Playwright process and its project-owned launch scripts. Pass that URL into the disposable container if its frontend must call the managed API. The URL addresses the run's private Docker bridge relay, which forwards only to the selected worker-local HTTP port; it does not publish a host port or enable host networking. Existing native frontend and browser loopback URLs are unchanged.

For read-only Docker fixture folders, declare `gaston-docker-fixtures.json` in the selected project (or its explicitly associated managed backend), for example `{"folders":[{"source":"fixtures/web","target":"/app/fixture"}]}`. Use an exact absolute source with `-v /project/fixtures/web:/app/fixture:ro` or equivalent read-only bind syntax. By default, Gaston snapshots ordinary files before execution into a disposable Docker-owned local volume and substitutes a read-only volume mount; the original host path is never mounted. This is a static snapshot, not live or writable folder sharing. Linked files, special files, private paths, undeclared folders and custom mount options are rejected. Never declare credentials or other secrets. Owned volumes are removed and verified during normal cleanup.

For hosted web tests that mount individual configuration or asset files, the same descriptor accepts a `files` list alongside `folders`, for example `{"folders":[{"source":"dist","target":"/usr/share/nginx/html"}],"files":[{"source":"fixtures/default.conf","target":"/etc/nginx/conf.d/default.conf"},{"source":"fixtures/settings.json","target":"/app/settings.json"}]}`. Use exact declared, read-only source/target pairs. Each single file is snapshotted separately into an owned volume and mounted via a read-only volume subpath (no copy-up); no parent directory is shared. Ordinary nonlinked files only, with combined size and count limits. `/etc` remains blocked except explicitly declared read-only files at `/etc/nginx/nginx.conf`, `conf.d/*.conf`, `snippets/*.conf` or `templates/*.template`, and exact directory snapshots at `/etc/nginx/conf.d` or `/etc/nginx/templates`; directory-to-file mounts and the whole Nginx configuration tree remain blocked; sockets, runtime paths, secrets, writable or undeclared mounts are refused. A daemon that cannot mount the file subpath fails closed. Foreground noninteractive `docker run` supports an owned-container TCP attach upgrade for stdout/stderr, without forwarding stdin or client bytes to the daemon. Wait preserves the next-exit condition; foreground `--rm` waits for exit while the gateway retains responsibility for owned cleanup. Diagnostic traces record sanitized HTTP method, endpoint, action and status on denied requests, never raw paths, query values or container output. Do not use `--network host`: publish only the required virtual test port using `-p 127.0.0.2:30100:80`, point Playwright readiness at `http://127.0.0.2:30100`, and use `GASTON_CONTAINER_API_BASE_URL` for a managed backend rather than a host address. These ports are worker-local; nothing is published on the actual host. Existing scripts with literal host networking normally need adaptation to this isolated contract. No production or actual host-network fallback.

For a reviewed legacy hosted launcher that must retain its existing `--network host` argument and loopback URLs, the selected frontend's `gaston-docker-fixtures.json` may include one optional compatibility contract alongside the exact read-only fixture declarations:

```json
{
  "files": [
    {"source": "config/default.conf", "target": "/etc/nginx/conf.d/default.conf"},
    {"source": "config/settings.json", "target": "/app/settings.json"}
  ],
  "hosted_compatibility": {
    "image": "nginx:stable-alpine",
    "web_port": 4173,
    "backend_port": 8080
  }
}
```

These are illustrative values; review the actual image, mounted files and loopback TCP ports before adding the descriptor. The gateway accepts exactly one matching legacy hosted container per isolated browser run, translates host mode to the network namespace of its own disposable private relay, and forwards the specified frontend port on worker-local `127.0.0.1`. For a dynamically selected unprivileged IPv4 port, explicitly set `web_port` to `"auto"`: after the owned container starts, Gaston discovers a single private loopback/wildcard listener, excluding its managed-backend relays, and registers the worker-local forwarding port. Missing or ambiguous listeners are rejected. An explicit distinct integer backend port connects only to the selected ready managed backend; it is not the actual host's backend. If a managed backend is selected and the field is omitted (or explicitly set to `"auto"`), Gaston binds the actual allocated backend port inside the private hosted namespace after readiness and before launching Playwright. The alias is excluded from automatic web listener discovery. Use an integer for a genuinely fixed upstream alias, or explicit `null` to disable the hosted alias. Both ports must be unprivileged. No backend is guessed when none is selected. The result reports `docker_hosted_backend_port` for the registered alias. The container cannot select another namespace, expose real host ports, mount undeclared files or access the actual host network. The original script and URLs need not change when they match this bounded contract. Arbitrary host services, multiple legacy containers, multiple dynamic listeners, IPv6-only loopback and non-loopback upstreams are not covered. Without an exact declaration, the old denial still applies. No automatic approval or rewriting occurs.

For an existing hosted launcher, the Lead may instead supply the same reviewed object as `docker_fixture_contract` on `run_project_web_tests` or the task-linked `web` check with `allow_docker=true`. No project file is written. Inspect the actual launcher for the image, read-only source/target pairs and port selection; never guess or include credentials. An invocation fixture item can explicitly use `"source_root":"workspace"` to identify a real workspace-relative source outside the gate. An invocation item can also use `"snapshot_at":"container_create"` when the actual launcher produces that source during startup: only the matching read-only mount request triggers a bounded no-follow snapshot into an owned volume. The source need not exist before execution. The first successful snapshot is reused for that run. Persistent descriptors and associated backend descriptors keep their existing project-relative, pre-run snapshot scope. Example: `{"folders":[{"source_root":"workspace","source":"admin/dist","target":"/usr/share/nginx/html","snapshot_at":"container_create"}],"files":[{"source_root":"workspace","source":"deploy/nginx/default.conf.template","target":"/etc/nginx/templates/default.conf.template"}],"hosted_compatibility":{"image":"nginx:stable-alpine","web_port":"auto"}}`. These are illustrative paths, not project-specific defaults. Existing project declarations are reused, and a conflicting invocation is rejected rather than silently replacing one. Snapshot limits, cached images, private relay and cleanup remain unchanged. If a container-create request asks for a host mount without a matching declaration and host networking, Gaston returns both observed blockers together. The verification result includes `docker_fixture_count` (declared count), `docker_fixture_staged_count` (successfully snapshotted count), the actual hosted port when registered, and bounded `docker_contract_denials` with fixed codes and messages, without recording requested host paths, credentials or arguments. These observations are not a static scan or proof that all failed assertions stem from the denied request. An unrun suite is not a test pass or failure. Review the actual launcher and propose project-owned changes before a retry; Gaston does not automatically grant mounts or rewrite project scripts.

`run_native_project_tests` is an optional Lead tool for existing trusted native test commands (for example pytest or Gradle with JUnit XML output). Pass the [reports](#native-project-acceptance-contracts) as in the descriptor; zero exit without fresh executed cases is not a pass. The tool is not preapproved by Gaston, and uses the same Linux offline isolation and optional scoped cached Docker. Task linkage is supported for backend evidence; web unit commands are standalone diagnostics and cannot replace the aggregate local-checks gate. Managed API/browser/mobile gates remain independent. Confirm full-suite coverage before setting `full_suite=true`. The runner does not inherit production credentials or provider tokens, but is not a filesystem sandbox.


### Exclusive development database environment

During interactive Java backend setup, choose PostgreSQL, MySQL or no database. Existing workspaces default to PostgreSQL unless a different choice is saved. The selection controls setup and automatic database diagnostics, not application configuration. Changing it preserves all existing containers, named volumes and private credentials. MySQL uses the official MySQL 8.4 Docker image and a host MySQL-compatible client. Optional persistent MySQL credentials are separate in `.gaston/local/mysql-dev-db/credentials.json`; the published port is IPv4 loopback only and the read-only account has database-scoped SELECT privileges. MySQL Workbench is optional. Test fixtures are separate: project-owned cached MySQL containers may be used through the existing approved Linux scoped Docker gateway; no host Docker socket, host network, unrestricted fallback or persistent development database is supplied to isolated tests. No database skips database-specific setup; it does not disable project-owned tests. Native PostgreSQL fixture descriptors remain PostgreSQL-specific.

### Hosted and browser failure diagnostics

Scoped Docker runs include a bounded, timestamped `docker_trace` timeline (contract preflight, private relay readiness, fixture staging, daemon operation/status, container startup, port registration and cleanup). The full bounded timeline is retained in a private verification log when possible; the result includes a short tail and the last recorded failure. No command arguments, request bodies, environment values or raw daemon output are recorded in that timeline. Isolated Playwright runs retain a trace on failed tests in a unique private `local/browser-traces` directory, with the directory and trace count in `browser_diagnostics`. Open a retained `trace.zip` with the project's installed Playwright trace viewer to inspect actions, DOM snapshots, requests and screenshots. These files may contain sensitive test data; keep them local. A startup failure before tests run can produce no browser trace: inspect Docker events, managed-backend readiness and the subprocess log instead. Neither trace collection nor a successful synthetic test is evidence that a downstream layout assertion has passed.

## On-demand performance and capacity engineering

Ask the Lead for load, stress, spike, soak, scalability or deployment-sizing
analysis. This is not an automatic acceptance gate and does not generate load
during normal development checks. The Claude and Codex native
`gaston-performance` skills are installed/reconciled by the existing init,
update/launch lifecycle; existing customized skill files are preserved.

- `performance_environment` discovers local tooling and the configured
  database. PostgreSQL and MySQL diagnostics follow their own native tooling.
- `estimate_capacity_workload` converts peak active users, actions per minute
  (expressed as requests), and explicit headroom into a target request rate.
  Registered users, concurrent sessions, and active users are distinct.
- `prepare_performance_tools` reuses an installed k6, or requests explicit
  developer approval to download a pinned, SHA-256-verified Grafana k6 asset
  privately on supported platforms. No global install, automatic download,
  or change to project dependency files.
- `run_performance_benchmark` runs a generated k6 HTTP workload against an
  explicitly confirmed isolated local origin and downstream integrations. Set
  route weights and expected statuses, request-rate stages, p95/p99 and error
  objectives, VU limit and request budget. Redirects and inherited k6 output
  configuration are disabled. The tool supports GET/HEAD only, a literal
  HTTP loopback address, up to 2,000 RPS/VUs, 30 minutes and one million
  requests per run. Use project-owned scenarios for authenticated, write,
  non-HTTP or larger/longer workloads, with separately authorized fixtures.
- `compare_performance_benchmarks` compares saved benchmarks with matching
  scenarios, generator hardware and k6 versions, and explicitly declared
  environment, workload and dataset; build labels are recorded separately.
  Local evidence is stored under Gaston's private project state.

Interpret throughput, p50/p95/p99, errors, dropped iterations, per-route
thresholds, and optional CPU/RSS measurements of explicitly selected target
processes. Process samples do not measure entire hosts or database I/O.
Inspect actual target observability and database diagnostics (PostgreSQL:
pg_stat_statements, locks and plans; MySQL: Performance Schema, InnoDB and
plans), rather than treating microbenchmarks as application capacity. Native
project-specific instruments and benchmarks remain necessary for storage IOPS,
network, GC, pool contention, background jobs, scaling and failover.

Recommend vCPU, RAM, storage/IOPS, network, pools and replica count only from
repeated representative stable-load runs, actual target limits and explicit
headroom. Ramp aggregates alone are not a sustainable capacity measurement;
do not infer that a local test proves a production deployment can serve
100,000 users. Distinguish measurements, estimates and missing evidence.
No cost estimates or cloud-provider selection. No production load or paid
external integrations.
