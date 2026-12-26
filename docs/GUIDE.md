# Gaston user guide

New to Gaston? Start with the [README](../README.md). This guide holds the details.
Lire en français : [guide d’installation et d’utilisation](GUIDE_FR.md).

- [Choose the workspace](#choose-the-workspace)
- [What the setup wizard does](#what-the-setup-wizard-does)
- [Agents and models](#agents-and-models)
- [Work with a project](#work-with-a-project)
- [Verification and product quality](#verification-and-product-quality)
- [Technology compatibility](#technology-compatibility)
- [Verification by operating system](#verification-by-operating-system)
- [Troubleshooting](#troubleshooting)
- [Update, migrate or uninstall](#update-migrate-or-uninstall)
- [Trust and scope](#trust-and-scope)

## Choose the workspace

Use the root of a single product or a common parent directory containing several
related repositories. You can start before any application exists. Existing
uncommitted work and Git repositories are preserved; Git is not mandatory.
Gaston maintains a private baseline for unversioned workspaces.

Install the engine once outside your application, as described in the
[quick install](../README.md#quick-install). It uses a per-user environment and does not
need to be copied into each project. On Unix, ensure `~/.local/bin` is on your PATH.
On Windows, the installer adds one folder to your user PATH, and it holds only `dev`.
Run `dev init` interactively inside each workspace. Non-interactive initialization
creates the adapter only; run interactive setup before starting the agents.

## What the setup wizard does

`dev init` looks at the project and the machine first, then shows one plan:

- the applications, Git repositories and AI assistants it found;
- the suggested language, assistants, models, database, test tools and extras;
- everything it would install or download, and why.

On a machine without Claude Code or Codex, setup first asks which one you have an
account for, offers its official installer and opens its own sign-in. One is enough.

Press Enter to accept the whole plan, type a number to change one line, or `q` to
leave without saving anything. Saved models and reasoning levels are never changed
for you: one that is no longer available has to be chosen again.

After Enter, Gaston first asks what only you can answer: a missing system package, a
system setting, or your review of its hooks in Codex. Then it works through the plan
without questions. The output of each command goes to `.gaston/local/setup.log`.

If a test tool cannot be installed, for example because a company network refuses the
download, setup names the cause and Gaston still opens. The checks that need the tool
are reported as blocked, never as passed, until you run `dev init` again.

Extras are off unless you add them: a local development database, pgAdmin or MySQL
Workbench, and accessibility checks. Running `dev init` again on a project that is
ready lists only what is new, or lets you start with one Enter.

A fresh setup cannot be marked ready without a compatible Serena executable.
Gaston reuses a compatible installation or offers to install Serena in
`.gaston/local/serena-venv`, using uv and Python 3.13. If uv is absent, an isolated
bootstrap environment can be prepared; if the required Python is missing, uv
may download it privately. No global package installation is needed for this
path. The plan lists the download before you accept it. A failed installation
leaves a fresh setup incomplete; rerun `dev init` to resume. An existing previously
completed installation remains usable if Serena is absent; a later tool outage
does not disable Builder delegation. Language-server availability depends on
the programming language and its installed tooling. A compatible CLI check is
not proof of successful MCP startup or semantic calls.

The setup wizard does not require a Java backend, Flutter project or database
for a website-only workspace. Newly added code is discovered during work. More
specialized test tooling may be needed later. Do not install an unrelated SDK
merely because another Gaston project uses it.

## Agents and models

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

Gaston no longer uses Claude Code's Advisor, which Anthropic turns off on
January 5, 2027 for most accounts. For harder work, choose a stronger Lead model
in `dev models`. You can also ask your Lead for a second opinion on one
decision, for example "ask a subagent on Opus to challenge this design". Its
tokens are extra usage. To keep the Advisor while Anthropic still allows it, set
`CLAUDE_CODE_ENABLE_DEPRECATED_ADVISOR=1`, restart `dev`, and choose a model with
`/advisor` in the Lead conversation.

Provider account access, supported models and billing
remain the developer's responsibility. Gaston does not opt into extra charges.

The wizard reuses registered role sessions; it does not require you to copy
session IDs from another application. Only registered sessions take part in
Gaston automation. Native hook trust is approved through the provider UI.
Ordinary Claude Code and Codex sessions can stay open in the same folder, but
they can edit the same files as Gaston. Do not open Gaston's own conversation
outside Gaston: `dev` refuses to open while another process runs it.

## Work with a project

Describe the requirements, what must be preserved, and how you will accept the
result. If you have existing authoritative requirements or design references,
ask the Lead to register them as project context. Gaston preserves the original
files and uses their approved references in continuity records. No special
roadmap filename is imposed. Automatic Lead rotation requires appropriate
approved context and a safe checkpoint.

## Verification and product quality

The Lead reviews the actual implementation and runs the relevant project-native
checks. Passing unit tests alone do not certify HTTP, browser or device behavior.
Use the managed UI/UX skill for significant interface changes: establish design
direction, verify current rendered screens in the real browser or device, inspect
responsive layout, accessibility and interactions, and correct material findings.
Evidence is tied to the current code; missing prerequisites or untested journeys
must remain visible. See [backend and native test configuration](BACKEND_VERIFICATION.md)
for executable contracts and evidence rules. The [compatibility table](#technology-compatibility)
explains which test adapters are built in.

For capacity questions, tell the Lead your expected users, peak load and response time
goals. Load tests run only on request, against a local test service, never
production. Results apply to the measured workload; Gaston states its assumptions and
does not estimate hosting prices. See
[performance and capacity engineering](BACKEND_VERIFICATION.md#on-demand-performance-and-capacity-engineering).

## Technology compatibility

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

See the [native project acceptance contracts](BACKEND_VERIFICATION.md#native-project-acceptance-contracts) for project-owned test configuration and Android device acceptance.

## Verification by operating system

Task-linked backend, API and browser checks run isolated: no outside network, no
access to services already running on your machine, and no process left behind.
Each system needs its own way to do this. Where it is missing or its test fails,
the check is reported as blocked. It never runs unprotected without your approval.

| System | Conversations, planning, delegation | Task-linked backend, API and browser checks |
|---|---|---|
| Linux | Available | Available. Ubuntu 24.04 needs [one setting](#allow-the-checks-on-ubuntu-2404) first. |
| Windows with WSL 2 | Available inside WSL | As on Linux |
| macOS | Available | Available, with the differences below. Checks that use Docker need Linux. |
| Native Windows | Available | Not isolated. Each check waits for your approval, then runs directly on your computer |

macOS has no private network space, so a check shares local ports with the rest of
your Mac. Services already running are out of reach. A service that another
program starts during a check is not: Gaston stops the check when it sees it
connect to one, but can miss a very short connection. Visible browser runs need Linux.
See [isolation on macOS](BACKEND_VERIFICATION.md#isolation-on-macos) for the details.

On native Windows, the Lead asks before it runs one of these checks. An approved
check can reach the Internet and any service running on your computer, such as a
local database, so use test accounts and test data only. Its result can complete a
task and is always marked as not isolated. Without your approval it stays blocked.
Native unit and integration suites that must run isolated stay blocked; use WSL 2 for those.

`dev init` tests this on your machine and shows the result as
"Offline managed verification". It never changes a system security setting unless
you say yes to that exact change.

### Allow the checks on Ubuntu 24.04

The checks run without Internet access, in a private space that Gaston creates
without administrator rights. The Linux feature behind this is called unprivileged
user namespaces. Ubuntu 24.04 blocks it for most programs, because attackers have
used it to exploit kernel bugs. Everything else in Gaston works without it.

When this restriction stops the checks, `dev init` explains it and offers to turn it
off. After an update, the next `dev` makes the same offer once. The default answer is
no, and a run without a terminal never changes it. If you
say yes and the checks still do not work, setup restores the protection.

To do it yourself, an administrator runs:

```bash
echo 'kernel.apparmor_restrict_unprivileged_userns = 0' | sudo tee /etc/sysctl.d/60-gaston-userns.conf
sudo sysctl -p /etc/sysctl.d/60-gaston-userns.conf
```

This applies to every program on the machine, not only Gaston, and removes one of
Ubuntu's protections. Do it on a development machine you control, not on a shared
or production server. To restore the protection, delete that file and run
`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=1`.

If you leave the restriction on, the checks are reported as blocked and a task that
requires one of them cannot be completed on that machine.

## Troubleshooting

| Symptom | What Gaston checks or what to do |
|---|---|
| Setup interrupted | If the project already worked, plain `dev` rechecks the saved setup, opens, and names what is still not installed. Otherwise run `dev init` again: accepted choices are saved, and only what is missing is listed. |
| A tool could not be installed | Setup names the cause; details are in `.gaston/local/setup.log`. Choose "try again", or run `dev init` later. |
| Missing provider or unsupported model | Sign in through the relevant native CLI; select an accessible exact model with `dev models`. |
| Serena missing on a fresh setup | Run `dev init` again to retry the private installation, or provide an existing compatible CLI, then resume setup. |
| Serena stops responding during work | Diagnose its actual MCP startup/call evidence; use native source tools while it is unavailable. Do not treat this as a Builder failure. |
| Builder does not implement changes | Lead checks actual attempt evidence, provider outcome, and scoped edits; only genuine implementation/review advances acceptance. |
| Tests cannot run | Resolve the actual SDK, project dependency, fixture, network or device issue. Discovery is not a pass. |
| Power loss, or Gaston reports damaged records | Close Gaston, Claude, Codex and any test processes, restart the machine, then run `dev`. Gaston asks before it repairs a task and keeps the original files. The task resumes as unfinished, so its checks run again. Do not edit or delete internal records. |
| An update is available | Run `dev update`, review and approve the signed release. Do not uninstall just to update. |

## Update, migrate or uninstall

An update brings existing projects to the same state as a new one. When something new
needs your answer, `dev update` names it and the next `dev` asks about it once:

- the Ubuntu setting for isolated checks;
- your approval of Gaston's hooks in Codex, once for each project;
- Serena, if the project was set up before it became standard.

Nothing changes without a yes, and Gaston keeps working after a no. Run `dev init` to
be asked again.

Gaston's hooks are small safety scripts that Codex runs, for example to refuse edits to
`.env`. Codex skips them until you approve them. Your approval covers later signed
Gaston updates: they can change what the hooks do without Codex asking again. Codex
asks again only if the hook command itself changes, or after `dev update --rollback` to
v2.7.0 or older.

`dev update` activates a verified signed release after approval. Legacy engine
workspaces can be consolidated into the central integration with backups;
developer context is retained. `dev update --rollback` restores a retained
previous version when available. See [release details](UPDATES.md).

`dev uninstall` previews the operation. Keeping project context is the default;
explicit erase requires additional confirmation. It does not delete unrelated
application source, independently installed tools, or persistent database data.
Close managed sessions before uninstalling.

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
