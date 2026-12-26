# Gaston Agentic

**Your AI coding agents, working as an engineering team.**

Build, improve and maintain real software with less repetitive supervision.
Gaston coordinates the Claude Code and OpenAI Codex agents you already use,
gives them additional engineering capabilities, and helps turn working code
into a deliverable you can actually review, test and maintain.

Gaston is project-agnostic. Start with an empty workspace, a small website, an
existing application, or a collection of frontend, mobile and backend projects.
It works with your chosen architecture rather than imposing a framework.

## Why Gaston?

| What developers need | What Gaston provides |
|---|---|
| Less time micromanaging AI | One main conversation; scoped implementation delegation, progress tracking and corrections. |
| Better code | Readable implementation, deep architectural reasoning, independent review and real acceptance tests. |
| Better product quality | Shared UI/UX and website skills, responsive inspection, browser evidence and review of actual user journeys. |
| More efficient AI usage | Targeted semantic code retrieval with Serena, compact handoffs, private test receipts and reuse of eligible evidence. |
| Continuity across long projects | Persistent task history, approved requirements, decisions and resumable provider sessions. |
| Confidence before deployment | Backend, API, browser and mobile verification where supported; on-demand load testing and capacity analysis. |

These mechanisms are designed to reduce avoidable rework and token waste. Actual
savings depend on the models, tasks, project and provider usage; Gaston does not
promise a fixed reduction or guarantee bug-free code.

## How it works

You talk to the **Engineering Lead**, which understands the product, plans work,
delegates substantial implementation, reviews the Builder's work, and checks the
result independently. The **Builder** is a separate focused coding session that
implements changes, runs useful development checks and repairs its own defects.
You keep control of the requirements and release decisions.

Both roles can use Claude Code, Codex, or a combination. Pick the exact models
and reasoning levels available to your own account, and change them later with
`dev models`. Gaston is not a model subscription and does not replace or bypass
provider permissions, usage limits or billing.

Serena provides semantic code navigation to both roles. It is required in a
fresh interactive project setup. If unavailable later, the agents can still use
native tools while the issue is diagnosed.

## Get started

### 1. Install Gaston once

Prerequisites: Python 3.10 or newer, at least one supported AI provider CLI and
an account with access to the selected models. Setup can help prepare missing
tools with your consent. The central installer uses a per-user environment;
Gaston itself does not need to be copied into each project.

Download the [official repository](https://github.com/GAUSST/gaston-agentic)
into a **separate tools directory** (not inside your application), and run:

```bash
python3 .agentic/central_install.py
```

On Windows, use PowerShell:

```powershell
py -3 .agentic/central_install.py
```

Open a new terminal. On Unix, ensure `~/.local/bin` is on your PATH.

### 2. Initialize your workspace

Enter the directory where you develop your product (or the common parent of its
repositories):

```bash
dev init
dev
```

The interactive wizard previews setup, asks for approval, detects technologies,
configures your agents and prepares relevant testing tools. It reuses installed
tools and previously completed configuration. Fresh setup includes Serena; if
uv or Python 3.13 is missing, Gaston can prepare a private environment after
approval. Application SDKs and testing tools are selected as needed, not imposed
on every workspace. If setup is interrupted, run `dev init` again to resume.

### 3. Describe the outcome you want

Use natural language in your main agent conversation. For example:

- "Build a responsive website for my business with a contact form, SEO basics
  and accessible interactions."
- "Implement this feature across my existing dashboard and backend, then test
  the affected journeys."
- "Build a mobile application and its API in this workspace. Use the product
  requirements and preserve the existing architecture."
- "Review this application for usability, visual inconsistencies and avoidable
  technical debt. Implement corrections and verify them."
- "Determine what infrastructure this API needs to support our expected peak
  workload. Measure throughput, latency, resource usage and database contention."

You don't need to write a special Gaston prompt or manually open a second agent
for every task.

## What can I build?

Gaston coordinates native agents across technology stacks. Specialized automated
verification is broader for some stacks than others; detection is not the same
as certified end-to-end acceptance.

| Product or technology | Current workflow |
|---|---|
| Static websites, React, Vue, Angular, Svelte, Next.js and other browser apps | Browser-oriented discovery, UI/UX and website guidance, Playwright verification using existing project tests. |
| Java / Spring Boot, Maven, Gradle | Dedicated build/test integration; managed Maven Spring Boot API fixtures where configured. |
| Flutter mobile apps | Dedicated Flutter analysis/tests and supported Android Maestro acceptance; other device workflows need project-native verification. |
| React Native / Expo | Managed native unit test evidence plus declared Android APK + Maestro device path; iOS needs project-native tooling. |
| Node.js backend (Express, NestJS, Fastify and others) | Managed project-native unit and integration gates with JUnit evidence. The project owns the actual test/API startup. |
| Python / Django / FastAPI / Flask | Managed project-native unit/integration gates with JUnit; the project owns framework startup and test fixtures. |
| PHP / Laravel / Symfony | Managed project-native unit/integration gates with JUnit; the project owns PHP runtime and test fixtures. |
| PostgreSQL and MySQL | Supported database tooling and isolated fixtures where configured; application-specific migrations and behavior still require tests. |
| Other languages, libraries, CLIs and mixed products | Native agent workflow; use the project's real toolchain and test contracts. Not all adapters are automated. |

See the [native project acceptance contracts](docs/BACKEND_VERIFICATION.md#native-project-acceptance-contracts) for project-owned test configuration and Android device acceptance.

## Everyday commands

| Command | What it does |
|---|---|
| `dev init` | Initialize or resume project setup. |
| `dev` | Start the main engineering conversation. |
| `dev models` | Change role models, reasoning and supported Advisor configuration. |
| `dev sessions` | Inspect the registered provider sessions. |
| `dev update` | Check for and explicitly approve a verified signed engine update. |
| `dev update --rollback` | Restore an available previous central engine version. |
| `dev uninstall` | Remove the project integration, keeping context by default. |

The centrally installed engine lives outside the application. Project-local
configuration, context and evidence live under `.gaston/`. Updates are not
automatic. Existing provider sessions, unrelated application files and
developer-owned documents are preserved by the normal workflow; inspect the
preview and consent prompts for sensitive operations.

## Documentation

- [Setup and configuration](#setup-and-configuration): installation details,
  prerequisites, roles, models, Serena, troubleshooting and migration.
- [Technology and product compatibility](#what-can-i-build): native and managed
  workflows, framework boundaries and mixed products.
- [Verification and product quality](#verification-and-product-quality): independent review,
  browser and mobile acceptance, evidence and UI/UX.
- [Backend and performance verification](docs/BACKEND_VERIFICATION.md): real
  API and database checks, load tests, resource sizing.
- [Workspace operations](docs/LEAD_WORKSPACE_OPERATIONS.md): local inspection and
  permission boundaries.
- [Updates and releases](docs/UPDATES.md): signed updates, rollback and change history.

## Trust and scope

Gaston works with your local development environment and the provider-native
permissions you approve. It does not automatically deploy, buy services, send
production traffic or change the selected models. Production operations require
separate authorization. Complete verification evidence stays in private project
state; provider interactions remain subject to your provider's policies.

Linux, macOS and Windows have automated CLI regression coverage. This is not
proof that every authenticated provider combination, installed SDK or device
works on every machine. Gaston reports missing or failing evidence rather than
calling an unexecuted check successful.

### Verification by operating system

Task-linked backend, API and browser checks run isolated: no outside network, no
access to services already running on your machine, and no process left behind.
Each system needs its own way to do this. Where it is missing or its test fails,
the check is reported as blocked and never runs unprotected.

| System | Conversations, planning, delegation | Task-linked backend, API and browser checks |
|---|---|---|
| Linux | Available | Available when private user namespaces are allowed. Ubuntu 24.04 restricts them by default. |
| Windows with WSL 2 | Available inside WSL | As on Linux |
| macOS | Available | Available, with the differences below. Checks that use Docker need Linux. |
| Native Windows | Available | Reported as blocked, so a task that requires one of them cannot be finalized there |

macOS has no private network space, so a check shares local ports with the rest of
your Mac. Services already running are out of reach. If another program opens a
new local port during a check, Gaston stops the check, reports it as blocked and
names the port. Gaston looks twice a second, so a port opened and closed between
two looks can be missed. Visible browser runs need Linux.

`dev init` tests this on your machine and shows the result as
"Offline managed verification". It never changes system security settings.

## Setup and configuration

### Choose the workspace

Use the root of a single product or a common parent directory containing several
related repositories. You can start before any application exists. Existing
uncommitted work and Git repositories are preserved; Git is not mandatory.
Gaston maintains a private baseline for unversioned workspaces.

Install the engine once outside your application as described in the installation section above.
Run `dev init` interactively inside each workspace. Non-interactive initialization
creates the adapter only; run interactive setup before starting the agents.

### What the setup wizard does

1. Preview the current workspace and ask for `GO`.
2. Choose English or French, discover project technologies, and inspect prerequisites.
3. Select Claude Code, Codex, or both; choose exact role models and reasoning levels.
4. Prepare needed project testing tools with consent and configure native sessions.
5. Check Serena and summarize what is actually ready or missing.

A fresh setup cannot be marked ready without a compatible Serena executable.
Gaston reuses a compatible installation or offers to install Serena in
`.gaston/local/serena-venv`, using uv and Python 3.13. If uv is absent, an isolated
bootstrap environment can be prepared; if the required Python is missing, uv
may download it privately. No global package installation is needed for this
path. The network download requires approval. Declining or failed installation
leaves fresh setup incomplete; rerun `dev init` to resume. An existing previously
completed installation remains usable if Serena is absent; a later tool outage
does not disable Builder delegation. Language-server availability depends on
the programming language and its installed tooling. A compatible CLI check is
not proof of successful MCP startup or semantic calls.

The setup wizard does not require a Java backend, Flutter project or database
for a website-only workspace. Newly added code is discovered during work. More
specialized test tooling may be needed later. Do not install an unrelated SDK
merely because another Gaston project uses it.

### Agents and models

- Lead: main discussion, requirements, architecture, planning, reviews,
  independent verification and integration.
- Builder: scoped implementation, self-review, focused development tests
  and revisions; substantial implementation is delegated by default.

Use `dev models` to modify the selected role models and reasoning effort later.
Gaston uses exact model IDs, not a hardcoded Codex family name. Codex catalog
metadata determines supported choices when available; an undocumented model
and effort combination can require one isolated compatibility turn, which uses
provider allowance. Failed checks are not saved as successful. Claude
model/effort availability depends on your installed CLI and account. Gaston
does not silently downgrade a selected model or effort.

When Claude is Lead, the native Advisor configuration can be reviewed and
changed in the same menu. Provider account access, supported models and billing
remain the developer's responsibility. Gaston does not opt into extra charges.

The wizard reuses registered role sessions; it does not require you to copy
session IDs from another application. Only registered sessions take part in
Gaston automation. Native hook trust is approved through the provider UI.
Avoid simultaneously opening the same managed session outside Gaston.

### Work with a project

Describe the requirements, what must be preserved, and how you will accept the
result. If you have existing authoritative requirements or design references,
ask the Lead to register them as project context. Gaston preserves the original
files and uses their approved references in continuity records. No special
roadmap filename is imposed. Automatic Lead rotation requires appropriate
approved context and a safe checkpoint.

### Verification and product quality

The Lead reviews the actual implementation and runs the relevant project-native
checks. Passing unit tests alone do not certify HTTP, browser or device behavior.
Use the managed UI/UX skill for significant interface changes: establish design
direction, verify current rendered screens in the real browser or device, inspect
responsive layout, accessibility and interactions, and correct material findings.
Evidence is tied to the current code; missing prerequisites or untested journeys
must remain visible. See [backend and native test configuration](docs/BACKEND_VERIFICATION.md)
for executable contracts and evidence rules. The [compatibility table](#what-can-i-build)
explains which test adapters are built in.

### Troubleshooting

| Symptom | What Gaston checks or what to do |
|---|---|
| Setup interrupted | Run `dev init` again; completed choices are saved and readiness is rechecked. |
| Missing provider or unsupported model | Sign in through the relevant native CLI; select an accessible exact model with `dev models`. |
| Serena missing on a fresh setup | Approve the private installation or provide an existing compatible CLI, then resume setup. |
| Serena stops responding during work | Diagnose its actual MCP startup/call evidence; use native source tools while it is unavailable. Do not treat this as a Builder failure. |
| Builder does not implement changes | Lead checks actual attempt evidence, provider outcome, and scoped edits; only genuine implementation/review advances acceptance. |
| Tests cannot run | Resolve the actual SDK, project dependency, fixture, network or device issue. Discovery is not a pass. |
| An update is available | Run `dev update`, review and approve the signed release. Do not uninstall just to update. |

### Update, migrate or uninstall

`dev update` activates a verified signed release after approval. Legacy engine
workspaces can be consolidated into the central integration with backups;
developer context is retained. `dev update --rollback` restores a retained
previous version when available. See [release details](docs/UPDATES.md).

`dev uninstall` previews the operation. Keeping project context is the default;
explicit erase requires additional confirmation. It does not delete unrelated
application source, independently installed tools, or persistent database data.
Close managed sessions before uninstalling.
