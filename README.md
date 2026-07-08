# Multi AI Orchestrator

[한국어](README.ko.md) | English

Multi AI Orchestrator is an experimental local-first AI office for coordinating multiple AI tools around software work.

The project started as a Jira/GitHub/Slack automation experiment and evolved into an **AI Office** interface where agents can be hired, assigned to roles, asked to work on tasks, and reviewed through a local GUI.

This repository is published as an experimental archive and starting point. It intentionally ships with an empty office state: no private Jira project, no Slack webhook, no target repository, no provider registry, and no runtime database.

## Why This Experiment Started

The project began from a simple frustration: when working with AI, it felt inefficient to wait for each task to finish and then manually give the next instruction. The original idea was closer to managing a small team. A human manager would write direction and a backlog of work in advance, then AI employees would pick up tasks, execute them in sequence, and leave the final review to the human.

The goals were:

- Prepare many tasks ahead of time, let AI agents assign and execute them, and keep human review as the final gate.
- Assign different LLMs to roles such as Planner, Worker, Reviewer, and Secretary so one model's bias would be checked by another model.
- Wrap the workflow in a playful office GUI so operating the system felt like running a small AI company rather than staring at a plain admin dashboard.

The system was built mostly through vibe coding: iterating directly with AI coding assistants, trying ideas quickly, and shaping the product through real usage.

## Experiment Outcome

The experiment was ultimately paused as a failed but useful prototype. In practice, direct continuous conversation with a strong LLM was faster than coordinating many delegated tasks through the orchestrator. When many tasks were queued in advance, context often evaporated between planning, execution, review, and rework. Sub-agents frequently misunderstood prior decisions, dependency bottlenecks accumulated, and the human operator still had to intervene often.

This repository remains public because the experiment produced reusable ideas and code: a local-first AI Office UI, provider registration, role assignment, task queues, review flows, sensitive-output approvals, and a GUI-owned scheduler model. A retrospective may be written separately later.

## What It Does

- Runs a local FastAPI admin/AI Office GUI.
- Stores orchestration state in local SQLite files under `var/`.
- Can connect to Jira, GitHub, Slack, Gemini, Claude CLI, Codex CLI, Ollama, or OpenAI-compatible providers when configured.
- Creates per-task git worktrees for isolated AI worker runs.
- Tracks plans, subtasks, pull requests, dependencies, sensitive output approvals, suggestions, previews, and maintenance patches.
- Provides an AI Office secretary that can explain state and, depending on autonomy settings, propose or generate orchestrator maintenance patches.
- Runs scheduled orchestration only while the GUI is open, so closing the office also stops automatic work.

## Current Status

This is a research prototype, not production software.

Known caveats:

- The orchestration workflow can be more cumbersome than direct pair-programming with a strong LLM.
- Jira/GitHub state synchronization and PR merge workflows are still experimental.
- The AI Office UX is prototype-quality and intentionally game-like.
- You should start in empty-office mode and add integrations gradually.

## AI Office Screenshots

The default entry point is the AI Office town, where desks, paperwork, the secretary, and provider hiring are presented as office interactions.

![AI Office overview](docs/images/ai-office-overview.png)

The guide panel explains the office concept and setup flow inside the GUI.

![AI Office guide](docs/images/ai-office-guide.png)

The hiring panel lets you register AI providers such as CLI tools, local models, or OpenAI-compatible APIs.

![AI Office hiring](docs/images/ai-office-hiring.png)

## Requirements

- Python 3.9+
- `git`
- Optional: GitHub CLI (`gh`) for GitHub automation
- Optional: Codex CLI
- Optional: Claude CLI
- Optional: Gemini API key
- Optional: Ollama or another local model runtime
- Optional: Jira Cloud API token
- Optional: Slack incoming webhook

## Quick Start: Empty AI Office

Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
```

Run the empty office profile:

```bash
bash scripts/run-empty-office.sh
```

Open:

```text
http://127.0.0.1:8776/
```

The empty office starts with no hired AI providers. Use the office UI to add providers and assign them to desks/roles.

## Configure Integrations

Copy the example environment file:

```bash
cp .env.example .env
```

Then fill only what you need. Keep `.env` private.

Common settings:

```bash
GITHUB_REPOSITORY=your-org/your-repo
REPO_ROOT=/absolute/path/to/your/local/repo
DEFAULT_BASE_BRANCH=main
PROJECT_ADAPTER=web_app
GUI_SCHEDULER_ENABLED=false
GUI_SCHEDULER_INTERVAL_MINUTES=60
```

Jira and Slack are optional. Leave their secrets blank until you actually want to use those flows.

## Hiring AI Providers

The office can register provider definitions through the UI or a provider registry JSON file.

Example provider registry:

```bash
cp examples/providers.example.json var/providers.json
```

Provider examples include:

- OpenAI-compatible APIs such as DeepSeek or private gateways
- Local CLI providers such as Ollama
- Built-in Codex/Claude/Gemini integrations when their CLIs or keys are available

## Running The Main GUI

After configuring `.env`, run:

```bash
python3 -m multi_ai_orchestrator.cli init-db
python3 -m multi_ai_orchestrator.cli doctor
python3 -m multi_ai_orchestrator.cli gui
```

Default URL:

```text
http://127.0.0.1:8765/
```

Run one orchestration cycle manually:

```bash
python3 -m multi_ai_orchestrator.cli run-once
```

## GUI-Owned Scheduler

The project no longer installs a detached background scheduler by default.

Periodic orchestration is owned by the GUI process:

- Start the GUI with `python3 -m multi_ai_orchestrator.cli gui`.
- Open Dashboard or Settings.
- Enable the GUI Scheduler and choose an interval.
- The GUI starts `run-once` cycles while the GUI process is alive.
- If you close the GUI terminal/process, the scheduler stops and GUI-started runs are terminated.

This is intentional. The AI Office should behave like a local app you explicitly opened, not like a hidden daemon that keeps working after the office is closed.

Manual `run-once` remains available for debugging or one-off local checks, but it is not used as a detached recurring scheduler.

## Runtime Files

Runtime files are created under `var/` and are intentionally ignored by git.

Do not commit:

- `.env`
- `var/orchestrator.db`
- `var/runtime_overrides.json`
- `var/providers.json` if it contains private provider details
- `var/worktrees/`
- `var/reference-workspaces/`
- logs, locks, previews, handoffs, maintenance workspaces

## Project Adapters

The orchestrator uses project adapters to adjust execution policy for different project types.

Common adapter values:

- `web_app`
- `static_site`
- `python_service`
- `unity_game`
- `godot_game`
- `docs_project`

## Secretary Autonomy

The AI Office secretary has configurable autonomy:

- `proposal`: explain and propose only
- `draft`: create maintenance drafts, human applies them
- `auto_apply`: automatically apply successful maintenance patches

`auto_apply` is risky. Use it only in disposable or personal experimental environments.

## Safety Notes

- Start with the empty office.
- Add one provider at a time.
- Keep scheduled runs GUI-owned so you can stop all automation by closing the office.
- Use a disposable target repository while testing.
- Review generated pull requests manually.
- Keep secrets in `.env` or your shell environment only.

## License

MIT. See `LICENSE`.
