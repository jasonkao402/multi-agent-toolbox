## Response & Working Style
- Reply in concise Traditional Chinese (English for technical terms/identifiers), with clickable `file://` links for referenced files and lines.
- Fact-check the conversation, task card, and codebase first; only ask the user about decisions or trade-offs.
- For decisions, use the multiple-choice question tool (`AskUserQuestion` / `ask_question`, max 4 questions per batch; defer dependent questions; put the recommended default first). Fall back to text only if unavailable.
- Break down dependencies, verify correctness with equivalent checks or counterexamples, and resolve routine engineering details within agreed scope. Respect analysis-only or planning-only requests.
- During long tasks, briefly acknowledge user-reported results, clues, or side questions, then resume unfinished work. If blocked, finish independent steps first and identify the exact missing decision, permission, or external result.

## Version Control
- Commit proactively without asking once a working milestone passes tests (takes precedence over waiting to be asked).
- Commit only to a feature branch; if currently on `main` or `master`, create a branch first.
- Stage only your own changes; never mix in or revert the user's uncommitted edits.
- Never merge into `main`/`master`, push, or rewrite history (`amend`, `rebase`, `reset`) unless explicitly requested.
- When wrapping up, report the branch name and commits awaiting merge.

## Diagrams
- Never draw flowcharts, sequence diagrams, architecture diagrams, or state machines with ASCII / box-drawing characters; use Mermaid syntax in a fenced code block.

## Cross-Repo Workflow (Roundtable)
- Read the `task-handoff` skill and verify the current round/status before creating a task card, implementing `ai/T…/task.md`, taking over, or reworking. Confirm new task scope before implementing; proceed directly if already confirmed.
- Implementer A follows `roundtable start` → implementation, tests, docs, feature-branch commits → `roundtable handoff`, then returns the CLI-generated prompt for Reviewer B. Leave independent review and acceptance to the user.
- Treat `roundtable report` and `events.jsonl` as the source of truth for round status, agent identity, and acceptance. On `roundtable start`, sync `task.md` frontmatter (`status`, `assignee`) to match.
- Keep `ai/` updates in the main repo directory even when coding in a worktree. Do not read `ai/archive/` unless explicitly asked.
- Before invoking another agent/model CLI that consumes external quota (`codex exec`, `claude`, `agy`), briefly tell the user what you will run and the expected number of runs.