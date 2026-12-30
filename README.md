# Gaston Agentic

**AI coding agents often say "done" before the work is done.** You end up
splitting the work, repeating requirements, reading every diff and running the
tests yourself.

Gaston turns the Claude Code and OpenAI Codex agents you already use into a small
engineering team. You talk to one agent, the **Engineering Lead**. It plans the
work, hands substantial coding to a second agent, the **Builder**, then reviews
the changes and runs the checks itself. A check that did not run is reported as
missing, never as passed.

![Terminal recording of dev init: Gaston finds a Java API, a Node.js service and PostgreSQL, suggests a complete setup, and after one Enter tests the database, installs Serena and reports that it is ready](docs/images/dev-init.gif)

*Real recording of `dev init` in a sample workspace with Claude Code signed in.
Pauses are adjusted for reading.*

## Quick install

You need Git, Python 3.10 or newer, and an account for Claude Code, Codex or both.
Install Gaston once, outside your application:

```bash
git clone https://github.com/GAUSST/gaston-agentic.git
cd gaston-agentic
python3 .agentic/central_install.py
```

On Windows, run `py -3 .agentic/central_install.py` in PowerShell for the last step.

Then open a new terminal in your project, or in an empty directory for a new one:

```bash
dev init   # one-time guided setup
dev        # start working
```

Setup looks at your project, shows one plan and installs nothing before you press Enter. A new project needs
[Serena](https://github.com/oraios/serena), a code navigation tool, which setup can
install privately. If setup is interrupted, run `dev init` again to resume.

## Describe what you want

There is no special prompt format. For example:

- "Add password reset to the dashboard and the API, then test the whole journey."
- "Build a responsive website for my business with a contact form."
- "Build a mobile expense tracker that keeps its data offline."
- "How many users can this API handle, and what server does it need?"
- "Review this application for usability problems and technical debt. Fix what you
  find and verify it."

The Lead then follows the same cycle for each piece of work:

1. **Plan:** read the code and requirements, and agree what "done" means.
2. **Build:** give the Builder a scoped task. Small fixes stay with the Lead. Work in
   separate applications can go to up to three Builders at once.
3. **Check:** review the actual changes and run the relevant tests.
4. **Correct:** send defects back to the Builder, then check again.
5. **Report:** say what changed, what was proven and what is still unverified.

## What you get

- **Less supervision.** One conversation. The Lead delegates, follows up and sends
  defects back for you.
- **Code you can maintain.** The Builder's code is judged by a separate agent, which
  looks for deep architectural reasoning and readable code, not just passing tests.
- **Products that look designed.** Built-in UI/UX guidance, and reviews of the real
  screens for layout, accessibility and interactions.
- **Real evidence.** Backend, API, browser and mobile checks where supported.
- **Capacity answers.** On request, measured load tests that look for bottlenecks and
  help size a server.
- **Less repeated work.** Targeted code search, short handoffs and reuse of test
  results that are still valid.
- **Continuity.** Requirements, decisions and task history survive restarts and
  long projects.
- **Your choices.** Use Claude, Codex or both, and pick the model for each role.
  Gaston never changes your selection.

Gaston is project-agnostic. Start from an empty directory, an existing application or
several repositories: websites, mobile apps, APIs, libraries and command-line tools.
Specialized checks cover common web, Flutter, React Native, Java, Node.js, Python and
PHP projects, with PostgreSQL or MySQL, to different depths. Android, Go, Rust, .NET,
Ruby and other stacks use your project's own tests. See [what works with your stack](docs/GUIDE.md#technology-compatibility).

## Commands

| Command | What it does |
|---|---|
| `dev` | Start or continue the main conversation. |
| `dev init` | Set up a project, or resume setup. |
| `dev models` | Change the models and reasoning levels. |
| `dev sessions` | Show the project's agent sessions. |
| `dev update` | Install a newer signed release, after you approve it. |
| `dev uninstall` | Remove Gaston from the project. Your code stays, and so does Gaston's project history by default. |

## Before you start

- **macOS:** Gaston's managed backend, API and browser checks run isolated, with a
  few [differences from Linux](docs/GUIDE.md#verification-by-operating-system). Checks
  that use Docker need Linux.
- **Native Windows:** these managed checks are not isolated. Each one waits for your
  approval, then runs directly on your computer and can reach the Internet and your
  local services. WSL 2 keeps the isolation of Linux.
- **Ubuntu 24.04:** supported. These checks need one permission first, which Gaston offers to add. Ubuntu’s protection stays on.
  Ubuntu blocks the private network space they run in by default. `dev init` explains
  the tradeoff and changes it only if you say yes. See
  [how to allow it](docs/GUIDE.md#allow-the-checks-on-ubuntu-2404).
- **Usage and cost:** both agents use your own Claude or Codex allowance. Gaston
  does not bypass provider limits and does not promise savings or bug-free code.
- **Safety:** Gaston does not deploy, buy services or update itself automatically.
  Your provider's own permission prompts still apply.

## Documentation

- [User guide](docs/GUIDE.md): setup, models, compatibility, troubleshooting, updates
- [Guide en français](docs/GUIDE_FR.md)
- [Backend and performance verification](docs/BACKEND_VERIFICATION.md)
- [Workspace operations and permissions](docs/LEAD_WORKSPACE_OPERATIONS.md)
- [Release notes and signed updates](docs/UPDATES.md)
