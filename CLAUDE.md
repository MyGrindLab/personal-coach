# Personal Coach

Invite-only Telegram bot (RU/EN) that coaches each user toward their training goals using how they say they feel, their Garmin data (Personal API + uploaded FIT/GPX/TCX/CSV files), and their medical documents. Each user brings their own OpenAI and Garmin Personal API keys. Every reply is concrete and to the point, with a short "why".

Jira project: see `.claude/docs/project.md` (key + label not set yet). Full spec: `README.md`.

## Repo layout — fixed
| path | what lives there | owner agent |
|------|------------------|-------------|
| `frontend/` | Telegram Mini App — keys, goals, settings, progress charts | `frontend-react` |
| `backend/` | Telegram bot, API for the Mini App, Garmin sync, file parsing, coach (LLM) logic, scheduler | `backend-python` |
| `infrastructure/` | docker-compose + Dockerfiles; each component runs separately | `devops` |
| `Makefile` | the one entry point for everything (root) | `devops` |
| `CHANGELOG.md` | one line per feature/fix, added before the PR | whoever runs the skill |

**Nothing is scaffolded yet.** When a component is built, its stack and make targets go in its own `<component>/CLAUDE.md`, never here. Until then, `<...>` placeholders stay placeholders.

## Conventions — Docker only
- **Nothing runs on the host.** Every build, test, lint, and migration goes through the root `Makefile`, which shells into containers. If a command isn't a make target, ask `devops` to add one.
- `make help` lists the interface · `make up` runs the stack · `make check` is the pre-PR gate (lint + test). Bodies are `$(TODO)` until `devops` fills them in.
- `infrastructure/` and the `Makefile` are `devops`-owned — other agents request changes, they don't edit them.
- User secrets (OpenAI key, Garmin key) and health data are per-user, encrypted at rest, never logged, never committed.
- Every feature/fix adds a `CHANGELOG.md` line and posts an agent trace to the PR — see `.claude/docs/run-report.md`.
- Never commit directly to `master` — always a PR.

## Agents (`.claude/agents/`)
`architect` (design + task split) · `backend-python` · `frontend-react` · `qa-tester` (tests, bug repro → report to implementer; Playwright MCP) · `devops` (`Makefile`, `infrastructure/`, CI/CD)

## Workflows (`.claude/skills/`)
`/feature` and `/fix` take a **Jira key or free text** and run unattended to an open PR (100% green + changelog + agent trace); questions become Jira comments. Merge is human-only.
- `/feature` — architect-led: design → split → build → test · `/fix` — qa-led: reproduce → diagnose → patch
- `/jira-task` (format: `.claude/docs/jira-task-format.md`) · `/analyze-project` · `/docs-update` · `/prod-check`

Jira/Confluence are shared across repos — project key, label, Confluence root, prod URL live in `.claude/docs/project.md`; every issue gets the label, every search is scoped by it.

## MCP servers (`.mcp.json`)
**atlassian** (Jira/Confluence, `/mcp` to auth) · **playwright** (E2E)
