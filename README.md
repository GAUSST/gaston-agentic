# Gaston Agentic

**AI coding agents often say "done" before the work is done.** You end up
splitting the work, repeating requirements, reading every diff and running the
tests yourself.

Gaston turns the Claude Code and OpenAI Codex agents you already use into a small
engineering team. You talk to one agent, the **Engineering Lead**. It plans the
work, hands substantial coding to a second agent, the **Builder**, then reviews
the changes and runs the checks itself. A check that did not run is reported as
missing, never as passed.

![Terminal recording of dev init: Gaston detects a Node.js backend and a web frontend, shows its setup plan, waits for GO, then checks prerequisites and asks which AI agents to use](docs/images/dev-init.gif)

*Real recording of `dev init` in a sample workspace, up to the AI sign-in step.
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

Setup shows its plan first and asks before it installs anything. A new project needs
[Serena](https://github.com/oraios/serena), a code navigation tool, which setup can
install privately. If setup is interrupted, run `dev init` again to resume.

## Describe what you want

There is no special prompt format. For example:

- "Add password reset to the dashboard and the API, then test the whole journey."
- "Build a responsive website for my business with a contact form."
- "Review this application for usability problems and technical debt. Fix what you
  find and verify it."

The Lead then follows the same cycle for each piece of work:

1. **Plan:** read the code and requirements, and agree what "done" means.
2. **Build:** give the Builder a scoped task. Small fixes stay with the Lead.
3. **Check:** review the actual changes and run the relevant tests.
4. **Correct:** send defects back to the Builder, then check again.
5. **Report:** say what changed, what was proven and what is still unverified.

## What you get

- **One conversation.** The Lead delegates, follows up and corrects for you.
- **Independent review.** The Builder's code is judged by a separate agent, which
  looks for deep architectural reasoning, not just passing tests.
- **Real evidence.** Backend, API, browser and mobile checks where supported, plus
  load tests on request.
- **Continuity.** Requirements, decisions and task history survive restarts and
  long projects.
- **Your choices.** Use Claude, Codex or both, and pick the model for each role.

Gaston is project-agnostic: new or existing products, one repository or several,
any language. Automated checks go deeper for some stacks than others. See
[what works with your stack](docs/GUIDE.md#technology-compatibility).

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

- **macOS and native Windows:** planning, coding and review work, but Gaston's
  managed backend, API and browser checks need Linux or WSL 2. A task that requires
  one of them cannot be completed there. See
  [verification by operating system](docs/GUIDE.md#verification-by-operating-system).
- **Ubuntu 24.04:** supported, but these checks need one administrator setting first.
  Ubuntu blocks the private network space they run in by default. See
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
