# Publishing and updating Gaston

## Next release

- When the Lead forgets a field in one of Gaston's tools, the answer now names the field. Before, five tools answered with a Python error and recorded it as a defect of Gaston to investigate.
- Every release is now tried the way a developer uses it, on Linux, macOS and Windows, before and after it is published.

## v3.1.0

Work is accepted only when nothing is left open, Gaston uses your finished web app like a person before it says done, and up to three Builders can work at once. Your commands, saved models and reasoning levels stay the same.

### After you update

- **Close any open Gaston conversation and start `dev` again** to use the new version. You do not need a new `dev init`.
- **Expect tasks to take longer.** More is checked before the Lead says that work is done, and several Builders at once use your allowance faster.
- **Tasks that were already running** keep the acceptance rules they started with.
- **If your web app has an API,** let its Playwright configuration start both with test data. Then Gaston can also try saving, changing and deleting. See [the guide](GUIDE.md).

If you update from v2.7.0 or older, also read the steps under [v2.8.0](#v280). On Ubuntu 24.04 and later, read [v2.9.1](#v291) too.

### Everything that changed

- Nothing stays open without a decision. What the Builder reports as a risk, unfinished code, skipped tests, switched-off checks, comments that excuse a shortcut and "known limits" sections must be finished first. The Lead names to you what truly has to stay open, with the reason.
- Each requirement needs proof: a test that passed and shows the change. The Lead tells you which ones it could only inspect.
- Each correction leaves a lasting check behind, such as a test or a lint rule, so that the same mistake cannot return.
- The linting, type, unit test and build checks of every changed project must pass at the end. Until now, those of a web app could be missing without anyone saying so. Problems from before the work are reported, not blamed on it.
- Loosened rules, tests that check less than before, and new projects without lint or type rules are open points.
- Gaston uses a changed web app the way people do: it opens pages, clicks, types unusual values, goes back and reloads. Each problem comes with its steps and a picture, and the next run repeats those steps first. It finds problems; it does not prove that there are none.
- This works for Vite and static sites, and for any site that its Playwright configuration starts with `webServer`. Changes are only sent when Gaston manages the backend or `gaston-web-e2e.json` contains `"disposable_data": true`, so your data stays untouched. An app that could never save anything during the check is an open point.
- The pages and controls found this way become a map for the Builder, so that it knows which part of the app you mean.
- The result names checks that ran only in part or not at all, what could not be compared with the state before the work, and code that only the Lead reviewed. It links pictures of the finished screens.
- The Lead can give work to up to three Builders at once, each in its own application, such as the API, the website and the mobile app. Work in the same application, or in one built from it, waits its turn.
- Gaston no longer writes a `SUMMARY.md` for each task. The old ones and old browser recordings in its private folder are removed at the next `dev`. Your own documents are never touched.
- A `gaston-native-tests.json` that cannot be read is named with the reason and the expected format, instead of being ignored.
- A command that stopped before any test ran is no longer described as failing tests.
- When a web app does not start for an inspection, the answer quotes the error.

## v3.0.0

Gaston now aims for premium design on every project, with motion that means something, terminal questions are arrow-key menus, and projects that start empty get their test tools. Your commands, saved models and reasoning levels stay the same.

### After you update

- **Close any open Gaston conversation and start `dev` again** to use the new version. You do not need a new `dev init`.
- **If a project lacks test tools,** the next `dev` names them and offers to install them, once.
- **For the best design,** tell the Lead whose level you want to reach: products you like, screenshots, your brand and your own photographs. Your words decide the taste.
- **Tasks that were already running** keep the design rules they started with.

If you update from v2.7.0 or older, also read the steps under [v2.8.0](#v280). On Ubuntu 24.04 and later, read [v2.9.1](#v291) too.

### Everything that changed

- Questions in the terminal are now menus: move with the up and down arrow keys, press Enter to choose, Esc to go back. This covers `dev init`, `dev models`, `dev update`, `dev uninstall` and the questions `dev` asks when it starts. Deleting data still needs the typed confirmation. Terminals without cursor control keep typed answers.
- On Ubuntu, `dev uninstall` now removes Gaston's permission for isolated checks itself, after a yes, instead of printing the commands. It does so only when no other project of your account uses Gaston, and otherwise names the project that still does.
- A project that was empty when you ran `dev init` now gets its browser, database and mobile test tools when the applications appear. Until now they were never installed and nothing said so, and the Lead worked without its browser. They are installed in the background if you accept the setup plan, and the Lead tells you the result.
- Existing projects need no new `dev init`. After the update, the next `dev` names the test tools a project is missing and offers to install them, once.
- A failed or interrupted installation is reported with its cause, and the next `dev` offers to finish it. Browser checks do not start while the browser is still being installed.
- `dev` looks for new applications before it checks what is missing. The question about isolated checks on Ubuntu came one start late.
- In a project without Git, Gaston now follows your `.gitignore` files. Test reports, build output and other ignored files are no longer listed as changes to review. A file that was there from the start stays visible, even if a rule covers it later. Existing projects follow the new rules the next time you start `dev`.
- Packages installed by Composer, Bundler, CocoaPods, Go or Elixir are no longer treated as the Builder's own code. Until now, one Laravel project could ask the Lead to review 7,000 files, and the task could never be closed. Such a task can now be finished. Packages that you commit to Git are still shown when they change.
- Hard-linked files, which a normal Android build, pnpm and uv create, no longer stop the Builder. A socket, a pipe or a file that another program is writing no longer does either.
- Logs that other programs write into the project no longer pause a task. The Lead's own report is recognized, and a decision about a note or a picture is asked only once.
- When a review is refused, the answer names everything that is still missing, instead of one thing at a time.
- Source files kept in a folder named `build` are now reviewed when the Builder says it wrote them, and the editing tools accept them unless `.gitignore` covers them. `.mjs`, `.cjs` and similar files are reviewed like other source.
- When Gaston cannot compare the files before and after a run, it now says why.
- The work plan says whether the combined result is certified, and what is left to do if it is not.
- Very long lists of files are shortened, so that a result stays readable, and a correction no longer sends thousands of file names to the Builder.
- `public/index.php` is no longer counted as a second PHP project beside the application it belongs to.
- Design: every project now gets Gaston's design workflow at the next `dev`, also a new empty folder, a backend and a React Native app. Before, a project that started empty never got it.
- Design: for a new product, the Lead records a design direction before any code and has one key screen built first. It shows you the screenshots and keeps working; tell it if you want something else.
- Design: when a task changes screens, the Lead must judge how good they look, apart from defects, and name the three weakest points. Screens that look basic go back to the Builder. The task summary gives design its own line, and says so when nobody could see the real screens. This applies to tasks started after the update.
- Design: the direction must now fit your product and not just look current. The Lead weighs three different directions, looks at real leading products when it can, and settles one memorable element taken from your product's own subject. Websites, working screens and phone apps each get their own rules.
- Design: web screenshots come with measured signs of a basic look, such as arrows typed as icons, unstyled dropdowns, enlarged pictures or cut-off text. The Lead fixes each one or explains it.
- Design: each new product gets its own starting points for the opening, story, type, light and main action, dealt by chance, so that your projects do not all begin from the same page. The Lead drops a point that does not suit the product.
- Design: motion is now part of the plan. A website gets a rehearsed opening and one to three moments where scrolling shows something about your product. A working screen gets quick, quiet answers. People who ask their system for less motion get short fades instead.
- Design: web inspections also film the page while it opens and while it scrolls. They report what moves, late frames, jumping layout, text that never appears and what still moves with reduced motion. An inspection takes some seconds longer.
- Design: full-page screenshots now include content that only appears on scroll.

## v2.10.0

Work in many more kinds of projects can now be accepted, tests that already failed no longer block new work, and a Builder that stops without changing anything says why. Your commands, saved models and reasoning levels stay the same.

### After you update

- **There is nothing you must do.** Close any open Gaston conversation and start `dev` again to use the new version.
- **If your Codex Builder uses a Luna model** and stops without changing files, choose a Sol model with `dev models`. An update never changes a model you chose.
- **For newer Claude models,** run `claude update`. The menu now follows your installed Claude Code.

If you update from v2.7.0 or older, also read the steps under [v2.8.0](#v280). On Ubuntu 24.04 and later, read [v2.9.1](#v291) too.

### Everything that changed

- Work in Go, Rust, .NET, Ruby, Swift packages, native Android, and JavaScript or component libraries can now be accepted. Gaston uses the test command your project already has. For anything else, declare one in `gaston-native-tests.json`. Until now such work could never be completed, even when its tests passed.
- Native Android projects in Kotlin or Java are no longer treated as Java backends.
- A folder that only holds Playwright tests is no longer counted as one more web application. Its tests count for the application around it.
- Gaston compares each test with a run from before the work. A test that already failed is named and no longer blocks the work. A test that passed before and is now skipped or gone does, until it is restored or the reason is recorded. To compare, Gaston may run your tests for up to three minutes before the Builder starts.
- When a check cannot be done, such as browser tests for a component library, the Lead can ask whether you accept the work without it. Only your own answer counts, and the summary keeps naming that check.
- The task summary shows the checks that ran, with the number of tests, instead of saying that there is no test evidence.
- While the Builder works, you see what it is doing and how many files it changed, for example "running npm test, 3 files changed so far".
- When the Builder stops without changing anything, Gaston now says so, counts the empty commands it ran, and suggests another model where that may help. Codex users report such stops with Luna models on long instructions.
- The Builder is told from the start when the project folder is not itself a Git repository, where the repositories are, and that it can work without Serena.
- A Codex Builder can write ordinary progress messages while it works. Gaston reads its report from the last message, and asks for it once more only if it is missing or incomplete. Until now, the report format applied to every message.
- New projects suggest a Sol model for a Codex Builder instead of Luna. A model you already chose stays.
- The Claude model menu now comes from your installed Claude Code, as the Codex menu already comes from Codex. New Claude models appear when you update Claude Code, without a new Gaston version. If Claude Code does not answer, Gaston shows the models it knew at its own release. Your saved models never change by themselves.

## v2.9.2

The Claude model menu is up to date, and the menus say which model you use now. Your commands, saved models and reasoning levels stay the same.

### After you update

There is nothing to do. To move to a newer model, run `dev models`. Opus 5.6 and Sonnet 5.6 need Claude Code 2.1.354 or later: run `claude update` if they are not in the menu.

If you update from v2.7.0 or older, also read the steps under [v2.8.0](#v280). On Ubuntu 24.04 and later, read [v2.9.1](#v291) too.

### Everything that changed

- The Claude menu offers Sonnet 5.6, Opus 5.6, Haiku 5.5 and Fable 5.2. With a Claude Code older than 2.1.354, it offers Sonnet 5.5 and Opus 5.5 instead. Run `claude update` to get the newer ones. New projects start with the newest Sonnet your Claude Code supports.
- The model menu marks your current model, and lists it even when it is an older one. `dev models` and `dev init` say when a newer model of the same family exists. Your saved models never change by themselves.

## v2.9.1

On Ubuntu 24.04 and later, Gaston now runs its isolated checks with Ubuntu's protection on. Your commands, models and reasoning levels stay the same.

### After you update

- **On Ubuntu 24.04 and later,** run `dev` once in a project. If something is missing, Gaston asks one question, and `sudo` may ask for your password. This also turns the protection back on if you let v2.8.0 or v2.9.0 turn it off.
- **On other systems,** there is nothing to do.

If you update from v2.7.0 or older, also read the steps under [v2.8.0](#v280). What they say about Ubuntu is replaced by the above.

### Everything that changed

- On Ubuntu 24.04 and later, isolated backend, API and browser checks no longer need Ubuntu's protection turned off. Gaston adds a permission for itself only, after a yes, and the protection stays on for the rest of the machine. Where Ubuntu already includes such a permission, installing the standard `bubblewrap` package is enough, and Gaston asks nothing if it is there.
- If you let v2.8.0 or v2.9.0 turn that protection off, the next `dev` offers to turn it back on. The checks keep working.
- An earlier no to turning the protection off does not count as a no to this permission, so `dev` asks once more. See [Allow the checks on Ubuntu 24.04](GUIDE.md#allow-the-checks-on-ubuntu-2404).

## v2.9.0

Setting up a project with `dev init` is now one screen, and one Enter accepts the suggested setup. Your commands, models and reasoning levels stay the same.

Projects that already work need nothing after the update. If you update from v2.7.0 or older, also read the steps under [v2.8.0](#v280).

### Everything that changed

- `dev init` is one screen instead of about 15 questions. It looks at the project first, suggests a complete setup and lists every download. Enter accepts it, a number changes one line, and nothing is saved before that. Work then runs without questions, with command output in `.gaston/local/setup.log`. A project that is ready starts with one Enter. Projects that already work need nothing after the update.
- On a machine without Claude Code or Codex, setup asks which one you have an account for, offers its official installer and opens its own sign-in. One is enough. If Docker is missing, stopped or in the wrong mode, setup says which.
- A test tool that cannot be installed no longer keeps Gaston closed. Setup names the cause, and the checks that need the tool stay blocked, never passed. The development database, pgAdmin, MySQL Workbench and accessibility checks are installed only if you add them.
- When `dev init` was stopped partway in a project that already worked, plain `dev` opens it and names what was accepted but is not installed yet, instead of staying closed until it is.
- The first setup screen no longer waits for the check for a newer release, which could leave the terminal empty for 10 seconds or more.

## v2.8.0

Gaston opens faster, no longer refuses to open beside your other Claude Code and Codex sessions, fixes the 25 bugs found in a full review, and recovers when `dev init` was stopped partway. Most of its test checks now work on macOS and Windows too. Your commands, models and reasoning levels stay the same.

### After you update

- **Run `dev` once in each project.** It asks about anything an update cannot decide for you. You don't need `dev init`.
- **If you use Codex, approve Gaston's hooks one more time.** Hooks are small safety scripts, for example to refuse edits to `.env`, and Codex skips them until you approve them. This approval lasts: later signed Gaston updates can change the scripts without Codex asking again.
- **If you use Claude as Lead with an Advisor,** `dev` tells you once that it is now off. Anthropic turns the Advisor off on January 5, 2027 for most accounts.
- **On Windows, open a new terminal.** Gaston no longer puts its private `python` and `pip` on your PATH, where they could run instead of yours.

### What to know about test checks

- **Windows:** these checks run directly on your computer, without isolation. Gaston asks each time, runs nothing without your yes, and marks the result as not isolated. Unit and integration checks for Node.js, Python, PHP and React Native stay blocked there; use WSL 2 for those.
- **macOS:** these checks now run isolated, with one gap. If another program starts a local service during a check, Gaston stops the check when it sees the check connect to it, but a very short connection can be missed. Checks that use Docker still need Linux.
- **Ubuntu 24.04:** the checks need one administrator setting. Gaston explains it and changes it only if you say yes.

### Everything that changed

- Acceptance: count tests that Gradle ran; report a failing test as failed even when its message mentions a denied or missing resource; stop requiring a Java API test for frontend routes; accept changes to documents under folders such as `.github`; find Playwright and Vite in npm, pnpm and Yarn workspaces; run build wrappers that lost their executable mode; stop reading "10 tests passed" as zero.
- Evidence: large new files, nested repositories and links no longer make the workspace fingerprint unavailable. Untracked test and server caches are ignored, and a moved file reports both paths. Source named after secrets, or stored in a folder named build, dist or target, can be edited and is reviewed. Evidence recorded before the update may need to be produced again.
- Conversations: deliver the Lead's checkpoint and plan at Claude session start; keep hook protections active after the working folder changes; bound Claude Builder work by its deadline, not by 24 turns; recover a killed Builder while the Lead is open.
- Git: `git_commit` accepts renames, leaves the staging area as it was when it refuses, and reports trailing spaces instead of refusing them. Unresolved conflict markers still stop it.
- Setup: `dev init` recovers a moved, renamed or copied project, can continue without a tool that could not be installed, tests whether offline managed verification works on the machine, and ends with a message when input closes. Help and init options work before a project exists. `dev uninstall` finishes and removes Gaston's hooks.
- Fewer model calls: a Codex Lead (0.148.0 or later) stays in one call while the Builder works, instead of being asked again about every 10 seconds, and a new Codex Lead conversation no longer needs a setup call. `wait_for_builder` lists the files to review and `review_work_slice` accepts the source review through `code_review`, with the same required evidence; `task_code_review` and `record_code_review` still work.
- Less repeated context: routine plan results shorten a long request (final acceptance and `work_plan_status(detailed=true)` keep it whole), the Builder receives its role guidance once, and the wait result omits fields that were not measured (recorded zeros stay).
- Claude Lead sessions use the 1-hour prompt cache, because a Builder often works longer than the 5-minute default. This matters mainly with API billing, where storing costs 2 times the input price instead of 1.25. To keep the short cache, set `FORCE_PROMPT_CACHING_5M=1` before starting `dev`. Builder sessions are unchanged.
- The Claude Lead no longer uses Claude Code's Advisor, which Anthropic turns off on January 5, 2027 for most accounts. The choice is gone from `dev models` and `dev init`. If your project had one, `dev` says so once and keeps your Lead model and reasoning. `CLAUDE_CODE_DISABLE_ADVISOR_TOOL=1` no longer stops the Lead from opening. See [the guide](GUIDE.md) to choose a stronger Lead or keep the Advisor for now.
- Installed Java versions are looked up once per run instead of before every Java check.
- `dev` opens quickly in projects that contain hundreds of Flutter packages or HTML folders, such as a Flutter SDK copy or generated reports. Every folder was compared with all of them, which took minutes without a message in v2.7.0. A step of `dev` or `dev init` that takes more than 3 seconds now says what it is doing.
- `dev` opens while ordinary Claude Code or Codex sessions, IDE extensions or their background services run in the project folder, and says that they share the files. It still refuses when Gaston's own conversation is open somewhere else, and names that process. If a session does not show which conversation it runs, `dev` asks you; without a terminal it refuses.
- Downloaded SDKs and package caches kept inside a project (Flutter and Android SDKs, pub, Gradle and Go caches, Python environments, folders tagged `CACHEDIR.TAG`) no longer count as its applications. They are recognised by their layout, not by their name. A cloned SDK is no longer listed or checked as one of the project's Git repositories; submodules and nested repositories still are. The first `dev` after the update removes the checks Gaston had generated for them, says how many, and keeps every check you wrote or edited. A project opened directly inside an SDK works as before.
- Setup no longer stays incomplete because you skipped the choice of a main Java or Flutter project; Gaston works with every detected application. If that was the only open point, plain `dev` finishes the setup, without another `dev init`.
- A slow first Java start, mostly seen on Windows, no longer makes an installed JDK look missing.
- Stopping `dev init` partway no longer locks a project that already worked. Plain `dev` runs the setup checks again with your saved choices, without questions or installations, and opens when they pass. Otherwise it names what is missing. A first setup still has to be finished with `dev init`.
- A first Codex start no longer stops with "native chat is active" when a Codex helper process takes a moment to close.
- macOS: run task-linked backend, API, native test and headless browser checks in isolation. Outside connections and services that were already running are denied by the system sandbox, every process of a check is stopped, and a check is stopped when Gaston sees it connect to a service that another program started meanwhile. A very short connection of that kind can be missed. The native PostgreSQL fixture also finds Homebrew and Postgres.app servers. Scoped Docker and visible browser checks still need Linux.
- Windows: task-linked browser checks can run directly on the computer after the developer approves the exact check, as backend and API checks already could. The approval question now says that these runs are not isolated and can reach local services, and their results are marked as not isolated. Without approval they stay blocked; see [Verification by operating system](GUIDE.md#verification-by-operating-system).
- On Ubuntu 24.04, which refuses the private space offline checks need, `dev init` explains the setting and its tradeoff and offers to change it. The default answer is no, noninteractive runs never change the system, and a change that does not help is undone. A blocked check names the setting and the fix.
- An update now gives existing projects what a new project gets. `dev update` names each setup step that is still open, and the next `dev` asks about it once: the Ubuntu 24.04 setting, the approval of Gaston's hooks in Codex, and Serena. A no is remembered; `dev init` asks again. This also works when v2.6.0 or v2.7.0 performs the update.
- Codex asks you to approve Gaston's hooks once for each project instead of after every update. The hook command now names one fixed file, which checks the installed release against its signed manifest and then runs that release's hooks. Later signed updates can therefore change the hook scripts without a new Codex approval. An open conversation keeps the hooks of the release it started with.
- On Windows, Gaston no longer puts its private `python` and `pip` on your PATH, where typing `python` could run them instead of yours. Only `dev` is offered. `dev update`, or the next `dev`, replaces the entry that an older installer added and leaves the rest of your PATH unchanged; open a new terminal to use it. macOS and Linux were not affected.
- The "accessibility diagnostics" line says what is missing, that it is optional and how to add it, instead of `missing_optional`. `dev init` offers it again after an earlier no.
- The release check refuses a release whose file list lost a runtime file, for example in a merge.

## v2.7.0

- Add project-owned native unit/integration acceptance contracts for React Native, Node.js, Python and PHP; explicit Android APK/Maestro contract for React Native/Expo; relevant init dependency and database setup. No inferred device or framework-specific service startup proof.

- Add opt-in performance and capacity engineering for Claude and Codex, including workload modeling, bounded local k6 scenarios, measured benchmark evidence and comparisons, PostgreSQL/MySQL diagnostics and provider-independent resource sizing. No automatic load, hosting prices, production traffic or global dependency installation. Optional pinned k6 installation requires explicit approval.

- Refresh public documentation around developer outcomes, supported product types and verified compatibility. Add read-only technology inventory for React Native/Expo, Node.js, Python and PHP alongside existing managed stacks. Avoid treating React Native Android builds as separate Java services. Require Serena at fresh interactive setup, with consent-gated private uv/Python preparation and unchanged runtime delegation fallback.

- Select Serena's individual semantic tools explicitly when the installed CLI supports that option. Serena 2.x otherwise starts a Python REPL interface, which left agents with no usable semantic tools although setup reported Serena ready. Earlier compatible Serena versions start unchanged. A server that offers no semantic tools is now recorded as an outage in the startup diagnostic.

- Accept official updates only when the release is signed by a Gaston release key, not by any key GitHub can verify. The check protects updates installed after this release. See [Release keys](#release-keys).

- Let `dev update` return to a version left by `dev update --rollback` when its installed files still match the signed release. Changed files are refused, not overwritten.

## v2.4.2

- Add an end-to-end deadline to managed verification MCP calls, separate from the subprocess test budget. On expiry, request cancellation, report a single blocked outcome, and retain local timeout diagnostics even when the original worker or transport stalls. Do not release a live verification reservation prematurely or accept a cancelled result. Isolated worker output is file-backed and cancellation stops its owned process group.
- Bound Docker broker result and cleanup lock waits and cumulative cleanup request budgets. Preserve metadata-only phase traces before worker launch and cleanup. Unconfirmed cleanup is not a passing result.
- Reuse eligible actual isolated non-Docker browser receipts from previous checkpoints in the same plan only when runtime and workspace identity, selection, freshness and cleanup evidence match. Force, later failures, uncertain inputs and Docker still require fresh verification.
- Include project-independent guidance to preserve developer-authored authoritative requirements and acceptance documents in initial Builder handoffs and targeted revisions. Allow explicitly authorized reference edits and ordinary implementation documentation. No new filesystem, tool or provider permissions.

## v2.4.1

- Distinguish repairs to Builder-authored implementation self-tests from independent Lead acceptance fixtures. Test-fixture corrections can be returned to the same Builder when explicit exact paths have prior reported and observed Builder attempt evidence, without rewriting the failure category or forcing a Lead repair. Preserve independent acceptance and actual verification. This does not establish the cause of provider no-op responses.

## v2.4.0

- Record the explicitly requested Codex model, reasoning effort, sandbox and approval policy, plus independently observed safe fields from a new native turn record when available. Missing native evidence remains unknown, not an inferred provider configuration. A blocked response with no claimed edits preserves concurrent in-scope observations separately from Builder implementation credit. A Lead-requested correction after a no-op can start one fresh task-scoped Codex context without changing models, automatically retrying, or dropping the original requirements.

- Distinguish each live Builder attempt's reported output from observed changes during that attempt. An empty structured response with no observed edits and no clarification no longer counts as completed implementation, even if earlier revisions changed files. Preserve private attempt records through correction and Lead takeover; expose no-op classifications and recognized native Codex event counts in the existing completion and task metrics APIs. Missing observations, out-of-scope changes and genuine clarifications remain distinct.
- Diagnose a no-change result from actual task and provider evidence. Do not blindly retry, infer a provider access failure, or stop delegating unrelated tasks because one task produced no edits. A verified already-satisfied requirement is not a fabricated implementation.

## v2.3.10

- Show configured Builder CLI and optional Serena executable discovery at Lead launch. Record bounded Serena proxy startup, initialization and early-exit outcomes so an executable that fails to start is distinguishable from a working semantic server. Extend the existing runtime recovery diagnostic with local Builder launch prerequisites and Serena CLI compatibility and usage evidence; none of these independently establish provider login, live MCP availability, or successful delegation.
- Make substantial implementation Builder-first in the live Lead and Builder contracts. Missing Serena is not a delegation blocker. A real failed operation and concrete diagnosis are required before justified native takeover; small Lead-owned edits and independent acceptance remain native.
- Recognize explicit continuation of a numbered step, remaining work and plain continuation, and common French unfinished-report headings. Reconcile a reported false Serena blocker under explicit continuation once per developer turn; respect explicit stops, real recorded blockers, and unrelated status-only messages.

## v2.3.9

- Share one native Builder completion subscription across duplicate requests. Each attached client request receives the real outcome; cancelling one does not cancel the others, and a replacement waits for the cancelled subscription to settle.
- Reuse an actual current task-linked isolated browser receipt only for the same selection, matching runtime and workspace inputs, within its original freshness window. Fingerprint the JDK actually selected by the managed runners, including both Java and Javac, rather than the unrelated PATH default. Force, later failures, input changes, unproven isolation and Docker continue to require fresh execution when a new check is requested.

- Preserve the planned item goal even when delegation narrows its implementation brief. For a single-item plan bind the original overall goal to its acceptance criteria and only reuse a complete slice as a checkpoint if that goal was included. This ensures structurally recorded requirements are retained; semantic review remains the Lead’s responsibility.

- Preserve native-only Lead continuation, standalone task bindings, and unfinished acceptance through completion notifications and verified progress boundaries. Honor real newer user instructions and explicit pauses; retain the same unfinished authorized scope when the developer explicitly extends or resumes that mission. repeated unchanged actions remain bounded. Missing optional roadmap registration no longer interrupts active work. No provider process is spawned by the guard. A one-shot reconciliation also catches explicit continue-until-complete directives followed by unfinished native-only reports without a checkpoint.
- Allow focused browser title regexes via the existing test_filter argument (title:<regex>), preserving file filters and exact evidence-selection identity. Avoid broad suite reruns for a single named test.
- Keep idle-workspace runtime items queued during managed verification; allow independent inspection. Distinguish live cancellation cleanup from a dead or unknown reservation owner so the Lead does not ask to clear a live lock.
- Reject unsupported Testcontainers receipt reuse before probing toolchains, retaining the offline safety guarantee.

## v2.3.8

- Prefer the existing GitHub CLI login on official release requests before consuming anonymous IP quota; keep anonymous public access when no login exists or the login is stale. Report exhausted quotas distinctly, keep credentials scoped to official HTTPS requests, and preserve signed-tag, archive-integrity and consent checks. A newer explicitly invoked installer can recover a stale bootstrap through the same signed updater without replacing the bootstrap, changing projects, or downgrading the engine. Same/older installers remain offline and idempotent. Already installed anonymous-only clients cannot receive this fix until a trusted new engine or installer reaches the machine.

- Preserve the original authorized deliverable independently of decomposed slice criteria in integrated checkpoint acceptance. Require Lead guidance to compare actual behavior to every requested feature and constraint, correct omissions and continue authorized work; preserve focused verification and existing valid receipts. Clarify recovery when the native client loses a Builder completion subscription. This does not change the subscription transport itself.

## v2.3.7

- Preserve anonymous public updates; retry official GitHub release metadata, signed-tag and archive requests with the user's existing GitHub CLI login on access or rate-limit errors. Credentials are not persisted by Gaston, passed in command arguments or forwarded on redirects. Preserve signature, package hash, consent and rollback checks. Windows native HTTPS fallback supports authenticated requests via stdin.
- Before privatizing the repository: accept collaborator invitations, install v2.3.7 while public (older compatible versions may update directly), authenticate GitHub CLI with an account that has repository access, and verify access. Use `gh auth login --hostname github.com` and `gh repo view GAUSST/gaston-agentic` locally. After the switch, verify `dev update` for each collaborator. Never share credentials. Keep the repository public until migration is complete; older anonymous-only updaters cannot download private releases.

## v2.3.6

- Link actual browser/backend executions directly to an existing acceptance task through the existing standalone tools, including scoped Docker. Reuse recent actual non-Docker isolated standalone receipts when workspace, known excluded runtime inputs, toolchain, selection and environment match; a later failure, cancellation, changed inputs or explicit force requires fresh evidence. No new mandatory verification stage. Unknown external services and Docker environments are not automatically transferred across tasks. Prepare the checkpoint before final runs so a Docker result is recorded once.
- Extend only implementation-role provider executions from 30 to 90 minutes, with a 100-minute completion subscription and an explicit resumable deadline diagnostic. Preserve native cancellation, Builder capabilities, partial edits and session identity; no automatic correction loop. Client-native completion behavior remains subject to provider limits.

## v2.3.5

- Deduplicate active Builder completion subscriptions for the same task in the live MCP server. A duplicate returns pending with the existing subscription active, not an error or completion. Independent tasks remain responsive; cancellation permits reattachment without stopping the Builder, and an old request cannot clear a replacement subscription. Report elapsed waiting time and state without an invented completion percentage. Builder implementation instructions, development checks, native tools and permissions remain unchanged.

## v2.3.4

- Remove mandatory test execution from provisional implementation slice review. Preserve source/document review and known current failures; defer required relevant verification to one combined acceptance. Preserve explicit source-task obligations in the checkpoint. Reuse identical actual backend receipts from the same plan where existing environment/workspace proof is valid. Return exact pending MCP invocations, omitting completed gates; explicitly label the backend/API-only offline alias without widening native approval permissions.

- Select and record exact existing project-local web scripts individually; every reviewed selection needs real passing evidence and a subset never counts as a full collection. Retain scoped receipts across changes limited to another proven standalone repository, with unchanged dependency fingerprints and task context; keep integrated execution reservations exclusive. Shared/root changes, changes within a read scope, missing proof and recovery remain conservative. Show expiration separately for each selected test or script. Reuse current scoped web-local receipts instead of executing identical checks again; force remains available.

- Accept reviewed, revision-bound focused test selections for affected managed backend and Playwright gates, including exact Playwright project names in task-linked execution. Require every planned selection or actual full coverage, retain unresolved failures, disclose unverified selections, and never count a filtered browser project as a full suite. Do not expand a narrow low-risk checkpoint merely because it is a checkpoint; preserve full high-risk backend, explicit and custom obligations and all live API requirements. Avoid accidental full runs when a focused selection is recorded.

## v2.3.3

- Remove mandatory Git initialization and initial commits. Use existing Git evidence where available and a private, bounded hash-only filesystem baseline for unversioned or mixed workspaces. Detect additions, modifications and deletions; bind current verification and scoped rollback proof to actual bytes without retaining original plaintext source or creating a hidden repository. Existing Git operations remain explicit and require actual Git repositories. Unsupported/unreadable or over-budget scans fail visibly; non-Git verification retains conservative workspace-exclusive coordination.

- Suppress native Claude commit/PR attribution and Git instructions in enrolled sessions using documented session-local settings, not edits to global or project settings. Preserve native permissions and author identity; the shared role contract rejects unsolicited provider trailers for either provider.
- Detect existing MySQL Workbench installations before prompting. Offer consented package installation on supported hosts using existing repositories, verify actual readiness, and keep the optional GUI non-blocking. Remove the information-only prompt; never add MySQL package sources or alter the server configuration.
- Continue a current, fully answered Builder clarification with the original task and correction count even after partial edits. Preserve unresolved scope, interruption and compilation blockers. Bind clarification answers to the current attempt and make the next action explicit. Do not ask for redundant authorization to continue ordinary authorized implementation.

## v2.3.2

- Separate inferred client ripple checks from direct and explicit acceptance obligations. Allow the enrolled Lead to record a task-specific, inspected non-impact rationale for an untouched discovered client through the existing verification planning tool. Bind the review to current workspace and task fingerprints; never exclude direct, explicit, custom or always-run gates, or mark unrun tests passed. Show excluded checks and reasons in the acceptance report. Preserve conservative defaults and all backend/live authorization requirements.

## v2.3.1

- Diagnose an existing file or broken link obstructing a selected provider's hook directory before writing either provider configuration. Preserve conflicting entries, give an actionable path-specific message, and verify successful hook installation after the obstruction is safely relocated.
- Fix initialization checking a retired Claude Playwright MCP registration instead of the installed private Lead MCP. Use the same readiness checks before and after setup, remove the obsolete registration probe, and report the specific provider, configuration file and missing hook events for native hook readiness failures without disclosing hook commands. Preserve native trust and session boundaries.
- Group each role's model and reasoning selection in setup before moving to the next role. Preserve per-choice resume checkpoints and avoid asking twice for directly checked Codex pairs. Distinguish saved AI architecture from an unselected first-run preview; use the existing terminal color layer for question headings and prompts without ANSI in redirected or NO_COLOR output. Remove the stale hardcoded README version heading.

## v2.3.0

- Automatically bridge the ready managed backend's actual loopback port into the declared legacy hosted container namespace when `backend_port` is omitted or `"auto"`. Explicit integer aliases remain supported; explicit null disables the alias. Bind before Playwright, exclude the alias from web port discovery, report the resolved port and fail closed on conflicts. Real managed-backend hosted browser regression covers both fixed and dynamic aliases without actual host networking.

## v2.2.10

- Support foreground noninteractive Docker runs through an owned, output-only HTTP upgrade for stdout/stderr; preserve multiplexed bytes, client half-close and foreground exit status. Keep daemon auto-removal under owned cleanup; never relay stdin or arbitrary upgraded requests. Report sanitized method, endpoint, action and status for gateway denials. Real Nginx hosted browser fixture now uses foreground `docker run --rm`; the real Docker CLI fixture verifies both stdout/stderr and a nonzero exit with and without `--rm`.

## v2.2.9

- Accept a single declared read-only Nginx snippets/*.conf file mount alongside existing template and conf.d fixtures. Keep whole-directory snippet mounts and unrelated /etc paths blocked. Extend the real nested hosted Nginx/Chromium regression to require the included snippet's HTTP header at desktop/mobile widths.
- Remove the extra transcript-bound local configuration approval ceremony. An enrolled Lead may attest actual prior authorization for the exact local entry without a second question, transcript replay, exact quote or implementation task. Accept an optional null before_sha256 from the shared edit schema. Keep ignored/untracked local file, no-overwrite, containment, private staging and concurrency checks. This trusts enrolled Lead attestation rather than independently proving consent from transcript events.

## v2.2.8

- Support reviewed hosted browser fixtures outside nested gates, including generated assets captured at container creation, narrow Nginx configuration mounts and automatic discovery of a single private web listener. Retain cached-image restrictions, private relay isolation and owned cleanup.
- Persist bounded Docker lifecycle diagnostics and retain private Playwright traces on isolated browser failures. Do not infer a layout defect's cause from host load or a passing focused rerun.
- Accept genuine natural-language consent for a previously supplied local configuration entry, without requesting the key again or requiring a dummy implementation task. Preserve ignored/untracked file requirements, no-overwrite behavior and secret-free task evidence.
- Enable ordinary native development network access for workspace-write Codex sessions; select Claude auto mode where supported with an acceptEdits fallback for older versions. Default routine Codex Lead permissions without a startup question; preserve saved choices and native managed restrictions. Managed offline verification remains isolated.
- Treat initial task scope as coordination rather than a native edit permission list. Central application root files remain application-owned; independently attributed changes extend scope during reconciliation. Dead verification owners do not permanently prevent ordinary editing. Preserve protected toolkit paths, real concurrency safeguards and independent acceptance.
- Bound hosted CI dependency preparation, probe actual browser startup before installing missing system dependencies, and reuse a verified offline Maven fixture cache. Keep real browser, database and scoped Docker integrations mandatory.

## v2.2.7

- Source-free application root README and Git ignore files use normal scoped edits rather than legacy toolkit filename protection. Engine/provider state, instruction files and unrelated task scopes remain protected.
- Existing Lead edit tool supports an explicitly authorized single-token local configuration entry in an ignored, untracked .env.local. No new CLI command, automatic overwrite, tracking, network change or project setup reset. Values already supplied in provider history may remain there; Gaston does not echo or persist them in task evidence.
- Exclude environment-file variants from Git inspection and commit selection; check the full staged index before adding unrelated ordinary files. Protect environment variants from operational log reads. Exact .env.example placeholder templates remain ordinary application source; do not put real credentials there.

## v2.2.6

- Restore the v2.2.3 engine and scoped Docker verification subsystem after the v2.2.4/v2.2.5 changes. Existing signed releases and user data remain untouched. Later native verification and Docker-removal changes are intentionally not carried forward.
- Retain only the reviewed per-run hosted fixture contract from the intervening work: exact selected cached image, read-only mounts and fixed private relay ports may be passed to browser verification without creating a project declaration. Existing declarations must match. Actual host networking remains prohibited.
- Record loaded engine release, host load samples, CPU count, elapsed time and browser selection/timeout in isolated browser results, preserving failure status. These are diagnostic observations, not a fix or proof of cause for application layout races.

## v2.2.3

- Explicit reviewed hosted compatibility contracts allow one matching cached legacy hosted container to retain its host-mode launcher argument while Gaston uses only its owned isolated relay network namespace. A declared worker-loopback web port and optional distinct managed backend port preserve compatible existing URLs. Actual host networking, host sockets, real host port publishing and undeclared mounts remain denied. Exact read-only fixture declarations and selected cached image remain required.
- Real Playwright webServer integration regression covers legacy launch, two read-only file mounts, backend connectivity, desktop/mobile viewport execution, host listener isolation and cleanup. Private application launcher compatibility and the repeated analyses-page overflow remain unverified.

## v2.2.2

- One saved, explicit Claude-style Codex Lead tool profile for routine Gaston coordination, scoped edits, testing, database diagnostics, semantic inspection, and ordinary visible/headless Playwright interactions. Existing Claude exclusions, protected actions, managed native requirements, and Internet consent remain enforced. Unrestricted code, uploads and arbitrary native commands are not preapproved. Native authenticated field behavior still requires verification.
- Hosted Docker checks report missing fixture declarations and prohibited host networking together when both are observed. No automatic fixture creation, network expansion or test-result substitution. Application launcher adaptations remain project work.

## v2.2.1

- Interactive Codex Leads can explicitly opt into a fixed, project-local routine MCP permission set once, rather than repeatedly approve ordinary planning, coordination and isolated checks. Native approval remains for excluded tools, network-capable operations and managed restrictions. Read-only metadata is expanded accurately, and dedicated offline backend/API entry points cannot accept network authorization. Existing sessions, provider configuration and noninteractive review policy are preserved. Actual authenticated Codex prompt behavior still requires field verification.
- Hosted browser fixtures support declared read-only single files alongside folders, including narrowly permitted Nginx configuration file destinations. Only disposable owned volume subpaths are mounted; original host files and sibling directories are not exposed. Host networking remains forbidden; use scoped virtual ports and the existing private managed-backend relay. Existing host-network launch scripts need adaptation. Real hosted desktop/mobile regression fixtures exercise file and folder mounts, read-only behavior and cleanup. Downstream hosted and responsive suite results remain unverified.
- The reported Linux main-browser startup regression was no longer observed by the downstream v2.2.0 validation; a full-suite browser failure that passed on focused rerun remains a stability concern, not a confirmed toolkit defect.

## v2.2.0

- Java backend setup offers exactly one workspace database environment: PostgreSQL, MySQL, or no database. Existing PostgreSQL data and credentials are preserved; changing the choice never deletes or migrates database data. Installation remains consent-gated.
- Optional persistent MySQL 8.4 runs in a workspace-owned Docker container with loopback-only publication, a separate named volume, private credentials, and a separately verified database-scoped read-only account. MySQL metadata diagnostics use fixed, bounded, read-only SQL; synthetic fixture data requires developer opt-in. MySQL tests use disposable cached images through the existing isolated Docker gateway, not the persistent development database.
- Real CI fixtures exercise MySQL setup, read-only privilege enforcement, restart, scoped native verification and Java JDBC. MySQL Workbench remains optional; unsupported client installation routes report manual setup. Existing PostgreSQL and offline verification restrictions remain unchanged.
- Includes the managed readiness improvements described in the v2.1.3 candidate below.

## v2.1.3

- Managed API and browser startup use a shared bounded 240-second readiness budget (previously 180 seconds), leaving teardown headroom in the browser worker. A transient curl subprocess timeout no longer aborts a live launcher immediately; deadline, launcher exit, last HTTP status, probe timeouts and elapsed startup are recorded before cleanup. This addresses slow local startup and improves diagnosis of the reported Linux browser readiness regression; downstream reproduction remains unconfirmed. No isolation, network approval or cleanup restrictions are relaxed.

## v2.1.2

- Honor the maintainer's bounded release-number decision at publication, without rejecting historical signed payloads during install or update.
- Distinguish noninteractive Codex bootstrap/review permissions from the developer-selected session-local interactive approval request. Existing sessions and provider restrictions remain intact; setup and session diagnostics report requested policy separately from observed native turns. No tool approvals, network permissions or native configuration are changed automatically.
- Require invocation-specific structured output from Codex instead of accepting a stale prior result. Native approval-enabled execution and visible browser capability still require real host evidence.

## v1.9.11

- Harden hosted Java fixture dependency preparation against changing Maven plugin defaults and cached missing-artifact results. Managed backend cleanup now verifies loopback endpoint closure after owned process termination, with bounded retries, Windows TCP listener-table evidence, and fail-closed diagnostics; no unrelated process is terminated.

- Remove explicit optional provider instruction filenames from Gaston-generated bootstrap, role, planning, build, generated context, registered-session refresh and independent-review guidance. Source-free projects need no additional instruction documents. Existing native provider instruction discovery and developer documents are unchanged; historical provider transcripts remain intact. Regression tests reject those filename references rather than merely checking that they are optional. The complete tracked-source audit also corrects the end-to-end feature skill, README, maintainer scope, source-free context registration and central/legacy context paths. Both providers receive refreshed guidance on registered startup/resume/compaction, and release integrity scans distributed operational code and skills for reintroduced filenames while retaining precise protection exceptions. Installed-engine and staged-update fixtures verify that application projects require no maintainer documents.

## v1.9.10

- Forward installed role-local headed/headless Playwright MCP servers to interactive Codex Leads as well as Claude, including central verifier context. Structured review and Builders retain their existing boundaries. Install the private browser MCP only during approved setup, separately from Playwright Test and without npm bin links; no implicit npm download on Lead startup.
- Report declared native never-approval settings without changing provider policy; add read-only Git inspection metadata and task-relevant browser and approval guidance to registered Lead sessions. Actual native approval and authenticated tool delivery remain host-dependent.
- Discover standalone HTML sites, inspect them with the managed loopback static server and real Playwright, and preserve desktop transport for explicitly visible inspection. Static inspection is not formal E2E acceptance; project-owned Playwright specs still require an installed project runner. Private paths and directory listings are not served.

## v1.9.9

- Recover cancelled and reverted Lead implementation tasks (including legacy records) through `abandon_empty_lead_task`, with scoped Git/index and recorded original-byte evidence, explicit developer confirmation for legacy or historical work, and preserved task history. Reopen the plan item without inventing edits, acceptance, or a replacement. Keep real remaining changes and active verification protected; report actionable recovery guidance for `workspace_not_idle`.
- Reject validation, revision and editing of abandoned tasks; retain their historical records. Capture scoped rollback evidence when starting new Lead work.

## v1.9.8

- Distinguish Codex provider quota exhaustion from Gaston setup failures, preserve the enrolled role and actual attempt log, and display provider-reported retry guidance without inferring a timezone or scheduling a retry.
- Permit complete local erase of the two exact internal Playwright npm executable links on platforms with symlink-safe recursive deletion. Unknown links and redirected targets remain blockers, with the offending relative path reported. Both erase confirmations and activity checks remain required.
- Clarify that developer-owned AGENTS.md and CLAUDE.md are optional in source-free central projects. Keep role instructions in the runtime, preserve existing project instruction files, and correct fresh bootstrap, planning, Builder and local-context guidance. Registered central Codex session-start hooks supply the correction on supported provider interfaces; live authenticated delivery remains a field check.

## v1.9.7

- Request normal automatic exit from a disposable native Codex hook-review chat on supported Linux terminals only after newly recorded exact provider evidence, observed native review/human input and the native idle composer. The second quit key is conditional on Codex's actual quit reminder. Never approve hooks automatically, write provider trust, terminate a daemon, or resume/close an enrolled engineering conversation. Unknown UI, unchanged decisions, non-Linux terminals and older CLI versions retain ordinary manual `/exit`; genuine authenticated approval remains a real-device acceptance check.

- Offer local Git initialization and a separate empty baseline commit during interactive setup, including a new project with no application stack or remote. Each action requires consent. No user files are staged, committed, uploaded or overwritten. Preserve existing staged changes and configured Git signing/identity; non-interactive setup does not create repositories or commits.
- Discover all selected application roots before checking Git readiness, and translate the missing-Git diagnostic into French.

## v1.9.6

- Recognize the exact installed Codex 0.172.0 managed Unix app-server command, including its `--managed-daemon` flag, without classifying it as an unmanaged interactive client. Preserve narrow executable, terminal and argument checks, unknown-client blocking and read-only diagnostics.
- Reproduce the field-reported command line with a real native-shaped Linux process fixture; keep the earlier marker-free command supported. Do not terminate services or alter existing sessions, credentials or Git state.

## v1.9.5

- Make `dev sessions` usable during incomplete setup, including missing configuration, without enrolling sessions, reconciling ownership records, launching providers or contacting databases.
- On Linux, recognize the dedicated Codex App Server and updater package by executable location, detached terminal identity and exact supported service arguments. A background service's working directory does not prove an active CLI chat. Unrecognized processes, actual clients and legacy orphan ownership checks remain conservative. Remote app-server thread activity is not verified; close any concurrent external workspace chats normally.
- Use the local Codex CLI's advertised `--no-daemon` option for Gaston-owned interactive review and role sessions, preserving their role-specific environment and process ancestry. Older CLI versions without the option retain their previous command.
- No change to native Windows/macOS offline isolation availability, provider trust or developer approval requirements.

## v1.9.4

- Restore terminal modes after Codex hook review and wait for normal provider exit; report the precise incomplete setup or role-model condition. Inspect read-only trust records from the selected `CODEX_HOME`, including Python 3.10, and match only the exact installed Gaston hook positions. Recorded decisions do not prove current hash validity or runtime activation.
- Normalize only harmless Docker CLI defaults, and support fixed readiness ports scoped to the isolated worker without publishing real host ports.
- Recognize quoted and unquoted Playwright webServer configuration properties; exercise Docker-hosted desktop and mobile layouts with an isolated fixture.
- Reuse the pinned Maven wrapper and project dependency cache for native Maven tests without online fallback. Recognize native Windows JDK executables and macOS installed JDK bundles; launch managed Windows Maven shims through the existing argument-safe native launcher and own their descendants in a private kill-on-close job. This launcher correction does not grant or establish offline network isolation.
- Allow longer browser suites up to 3600 seconds on both standalone and task-linked checks, preserving the 600-second default and 1200-second backend limit. Keep scoped Docker API streams alive for the bounded browser worker budget; ordinary fixture TCP idle limits remain unchanged.
- Relay the ready managed backend to owned Docker containers on the same private isolated bridge via `GASTON_CONTAINER_API_BASE_URL`, without host port publication or arbitrary target selection.
- Support explicitly declared read-only fixture folder snapshots in owned disposable Docker volumes, without forwarding host bind mounts. Live writable sharing remains unsupported.
- Support observation of headed Linux browser verification through a private Xvfb and one-way raw-pixel host viewer, without forwarding host display sockets or input.
- Preserve the existing Linux isolation checks and keep unsupported native Windows/macOS offline verification fail-closed. A hosted macOS Seatbelt capability probe distinguishes host-port filtering from private worker ownership; it does not enable a new offline worker or establish native parity.
- Reopen native Codex review when the local hook declarations or provider profile change, including version-pinned hook refreshes. Persist only completion of the review UI visit, never provider consent or trust hashes.

## v1.9.3

- Mount a PID-namespace-matched procfs for every isolated Linux worker so process discovery and the JVM Attach API use namespace-consistent PIDs, including the native PostgreSQL worker path.
- Apply one DAC-aware pathname-socket reachability rule during host-socket masking and final worker verification. Inaccessible system sockets (including Ubuntu Livepatch sockets) may remain visible but cannot be reached; reachable host sockets must still be masked.
- Add real Linux regressions for PID/procfs consistency, inaccessible system-owned sockets, and JVM Attach API behavior; install and verify a JDK in Linux CI so the attach test cannot silently skip.
- Create the private Docker Unix proxy socket with restrictive permissions at bind time, closing the brief exposure window before post-bind chmod.
- Keep Windows/macOS native offline verification fail-closed until those platforms have an equivalent enforceable network-isolation implementation; exercise those refusal paths in the cross-platform matrix.

## v1.9.2

- Keep JVM-created Unix-domain IPC available to isolated Java test processes while masking host Unix sockets from the worker.
- Route Docker-backed verification through a private worker-local socket proxy, including tools that use the default Docker endpoint and Playwright web-server subprocesses.
- Preserve the offline boundary for PostgreSQL, Docker, backend/API and browser verification; add regression coverage for host-socket isolation and the scoped Docker gateway.
- Retry transient Maven Central rate-limit responses while preparing disposable Docker test fixtures.
- Expose bounded verification timeout controls and clarify the scope of host socket masking.
- Pin macOS CI to the stable macOS 15 runner image.


## v1.7.8

- Make Maven/Gradle backend acceptance and managed API startup offline by default. On Linux, the managed worker uses a private network/PID namespace, loopback, and socket restrictions in addition to dependency-manager offline flags. Missing isolation prerequisites block execution; the current Windows/macOS candidate also blocks these offline operations until native isolation is available. This boundary is not a filesystem sandbox.
- Online verification requires a fresh, exact `Approve Gaston network once: ...` message matching the operation, project, task, goal and test selector, in the enrolled developer-facing provider session. The tool's `approval_prompt` supplies the exact message. The local grant receipt is consumed atomically; quoting or replaying an old approval cannot authorize another operation. Permission, isolation enforcement and observed dependency-manager activity are separate evidence fields. The local provider transcript is trusted developer-owned state, not protection from another process with the same OS privileges.
- Persist complete verification subprocess logs in private local files and compact nested success/failure output while preserving diagnostic excerpts and log paths.
- Reuse unchanged documentation reviews by per-file content hash and require a fresh cross-file integration review for each implementation revision.
- Add auditable work-item supersession with an explicit replacement, reason and safe dependency rewiring; superseded work is not treated as completed.
- Exclude ordinary documentation-only paths from backend/web verification gates while retaining API coverage for OpenAPI contracts.

## v1.7.7

- Fix verification path inference so Flutter/Dart widget and UI controllers are classified as mobile work, not backend API controllers.
- Preserve API integration coverage for Java/Kotlin controllers and server-side Python, Go, C#, Ruby, PHP, Rust, and backend-scoped JavaScript/TypeScript controllers.
- Add regression coverage for Flutter toast controllers and real backend controller paths across the native CI matrix.


## Central installations (v1.6+)

Run `dev update` from anywhere. It always updates the globally installed Gaston engine: it verifies the latest signed annotated release and exact-commit manifest, asks one yes/no question (default Yes), stages the verified engine in the global version store, and activates it through the version pointer.

When invoked inside a central project, `dev update` also refreshes only recognized Gaston hook commands in `.claude/settings.local.json` and `.codex/hooks.json` so they target the active engine. Current releases use one fixed hook path; a rollback to v2.7.0 or older restores the version-specific path of that release. Unrelated provider hooks and trust records are preserved. The updater does not scan project state or recursively inspect project folders. It reads only the central project marker and provider hook settings needed for that refresh. It never moves, migrates, archives, overwrites or deletes project files or folders. Existing `.agentic/` and `.gaston/` contents remain untouched. Running the command outside a project updates only the global engine. `dev update --rollback` restores a recorded previous version and refreshes managed hooks to that version. The version you left stays in the version store: a later `dev update` switches back to it if its files still match the signed release, and refuses to use or overwrite them if they do not. `dev migrate` is disabled. An ordinary Gaston launch never installs an update automatically. Explicit legacy mode retains its own updater and publisher trust configuration.

On Windows, a Python certificate-chain verification failure is retried using the operating system's own curl.exe with native certificate verification, a bounded HTTPS request and explicit GitHub-only redirects. This does not require pip or truststore. Certificate checks and the signed release/manifest verification remain mandatory. Existing versions without this transport fallback may require a one-time verified bootstrap update before the normal command can use it.

## Maintainer release process

1. Merge a release PR only after CI passes on the exact PR head commit.
2. Keep `.agentic/manifest.json` release/build, `pyproject.toml` version and
   release notes synchronized. Refresh every manifest SHA-256 entry for each
   changed manifest-owned file. Run `python .agentic/release_audit.py` and
   the full native CLI validation workflow.
3. Merge the release PR. The `Publish verified main release` workflow runs
   after successful validation of the current main commit. It checks that the
   manifest version is newer than the latest published release, signs the
   exact verified commit with the configured maintainer key, verifies the
   GitHub-verified annotated tag, and publishes the GitHub Release.
4. Confirm the publisher workflow succeeded and the new signed GitHub Release
   is visible before asking users to update. A merged PR or a green PR check
   alone does not make an update available.
5. On an existing central installation, close active Gaston sessions and run
   `dev update`. Approve the verified release, restart Gaston, and verify the
   loaded engine version and preserved project context.

The publisher workflow skips a release when the manifest version is not newer
than the latest published release. If signing configuration is missing, the
publisher fails rather than creating an unsigned release. Never replace or
force-move an existing release tag.

## Release keys

GitHub marks a tag as verified when it is signed by any key registered to any
account. For the official repository, `dev update` therefore also checks the
signature itself against `TRUSTED_RELEASE_KEYS` in `.agentic/updater.py`, and
reads the release name and commit from the signed text. A release signed by any
other key is refused before its archive is downloaded. Rollback uses versions
that are already installed and does not depend on the current key. A different
repository configured with `dev update --set-repo` keeps GitHub's verification
only, because it signs with its own key.

Engines released before this check accept any key GitHub verifies, so they can
update to a release that has it. The check protects the updates after that one.

The current key expires on 2028-11-22. GitHub does not verify tags signed after
that date, so extend its expiry on GitHub or change the key well before then.

To change the key, use two releases:

1. Create an Ed25519 signing key and register its public half with GitHub. Other
   key types are refused. Keep the current signing secret configured.
2. Add the new key's fingerprint, creation time and raw public key to
   `TRUSTED_RELEASE_KEYS`, next to the current one. Publish that release; the
   current key signs it.
3. Replace the signing secret, passphrase and fingerprint described in
   `docs/RELEASE_AUTOMATION.md`. The next release is signed by the new key.
4. Remove the old key from `TRUSTED_RELEASE_KEYS` in a later release. Keep its
   public half registered with GitHub so that older tags stay verified.

Both publishing workflows check a new tag against the keys that the latest
published release trusts, so a release signed too early by a new key fails before
users see it. Leave time between steps 2 and 3: an installation that skipped the
release from step 2 does not know the new key and refuses later updates.

An installation that is left behind, or every installation if the old key is lost
or stolen, has to trust the new key explicitly. Get a current checkout of the
official repository and run its installer again. It leaves the installed version
and projects in place and runs the ordinary signed update with the keys from that
checkout. If a key is stolen, also remove it from GitHub and from the repository
secrets immediately. The publishing workflows refuse a new key while the latest
release does not list it, so replacing a lost key also needs a reviewed change to
that check.

## Integrity

The updater uses GitHub's exact-commit source snapshot, never the moving main
branch. A checksum alone is not proof of publisher authenticity. Secure the
repository and its signing keys. No update may implicitly initialize projects,
overwrite application files or silently discard project context. Do not rename
or change the established CLI commands. Cross-platform CI does not establish
authenticated provider or application behavior; certify those separately.

### UI/UX quality and managed design tooling

- Gaston ships an original provider-neutral UI/UX skill for Claude and Codex. In
  every configured project, init and current-version update reconcile only the
  known Gaston-owned skill; preserve custom content, model/effort settings and
  other plugins. Updating from an engine predating reconciliation installs the
  skill at the next normal `dev` startup as the older updater cannot execute
  this release's new reconciliation feature. No additional initialization is
  needed to obtain the built-in guidance. Optional axe-core installation uses a
  separate private workspace, an exact version, disabled lifecycle scripts and
  explicitly saved opt-in (offered on first upgraded interactive launch or init);
  existing project installations are reused. Missing
  optional tooling is reported, not a reason to block ordinary development.
- Lead and Builder guidance covers design direction, approved project patterns,
  real rendering, interaction and accessibility. A task that changes screens
  needs a UI review with current local evidence, findings and, for new or
  redesigned screens, a quality judgement against the recorded direction. This
  is the Lead's attestation; no numerical visual quality score is inferred.
- Local web inspection supports up to eight widths, full-page screenshots,
  a project-owned readiness selector, a per-capture fixture hook, basic layout
  diagnostics, and axe scans when available. A successful screenshot is never
  evidence that visual quality or functional acceptance passed.
- Engineering quality applies across initial delegation, revisions, planning,
  independent review and registered session startup/resume/compaction. Lead owns
  architecture and independent human-verifiable quality, Builder owns scoped
  implementation and self-review. Review concrete complexity, naming, logic,
  test evidence and natural product copy; return material defects for correction
  rather than silently taking over. No new permissions, arbitrary style gates,
  model changes or blanket punctuation restrictions.
- Linux stale-session recovery now uses the same narrow Codex background
  daemon recognition as normal startup. Only verified detached packaged
  services are excluded; real clients, unknown ownership and live leases
  continue to block competing sessions. Session identity is preserved.
- This release does not automatically install third-party Claude or Codex
  plugins, require external design platforms, change model selection or
  introduce new provider permissions.
