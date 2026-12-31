---
name: docs-index
description: Create a task-based repository docs index, migrate or slim a monolithic guide, or sync an index and its topic pages after changes. Skip one-off code comments, API docstrings, and unrequested rewrites.
---

## Before writing

- Read the repository rules, operational README, and existing documentation.
- Verify claims against live code, configs, exact symbol names, Git commits,
  and the authoritative task status before drafting or updating text.
- Label historical or unverified measurements with their date and conditions.
  Mark missing details as unknown. Never present old results as current.
- Identify the managed topic pages independently of the index so you can
  detect missing routes. Leave unrelated documents intact.

## Keep three tiers

1. **Rules file** (e.g., `AGENTS.md`) — Keep always-on guardrails, required
   commands, and safety boundaries here.
2. **Slim index** — State the current handoff focus and link to the rules
   and operational README. Route readers with a `Task or question | Read first`
   table. Default to at most 2 KiB and 30 lines unless local needs differ.
3. **Topic directory** (e.g., `docs/`) — Cover one subject per page and link
   back to the index. Give dates, conditions, and evidence for measurements
   and decisions. Explain why each decision was made.

## Bootstrap

1. List the first questions a contributor needs answered. Group them by topic.
2. Create the initial topic pages and index together. Link each question to
   the best starting page and use specific headings for deeper routes.
3. Keep the first version within budget. Resolve every orphan and dead link.

## Migrate / Slim

1. Map each section of the monolith to a destination. Check for uncommitted
   material that the last committed version would miss.
2. Move always-on rules and safety boundaries to tier 1. If the rules file
   is outside scope, preserve those rules in place and flag the pending move.
3. Move details into topic pages. Compare against the original section by
   section to preserve facts, measurements, conditions, and decision rationale.
4. Slim the original into the index. Repair incoming links to moved
   sections and adjust relative links for each new location.
5. Record a working `git show <commit>:<path>` pointer using the pre-split
   commit and repository-relative path. Verify it opens the original guide.
   Avoid duplicating archive prose.

## Update / Sync

Trace the change or rename through inbound links and edit only affected docs.

- Reconcile dates for the same event across the index and topic pages.
  Keep measurement dates distinct from page revision dates.
- Remove completed TODOs from open lists, including those in decision records.
  Preserve relevant outcomes with evidence.
- Find references to old headings and paths. Repair every affected `#anchor`,
  including same-page links in the README.
- Compare inline formulas and code snippets with the implementation. Check
  inputs, units, and operation order against a concrete example.

## Verify every mode

Run a lightweight local check (e.g., inline Python). Keep it out of the commit.

- Stage only intended changes, including new pages, before checking Git
  tracking and the staged diff. Respect any restrictions on staging.
- Ignore link examples inside fenced code blocks and inline code. Skip
  external URLs (e.g., `http://`, `https://`, `mailto:`) in local checks.
- Resolve local links from each source file, following symlinks. Require
  existing targets inside the repository and Git tracking where applicable.
- Match each `#anchor` to an actual heading using the renderer's slug rules.
- Check that the index links directly to every managed topic page and that
  each page links back to the index.
- Measure index bytes and lines against the chosen budget. Check for balanced
  fenced code blocks in each page.
- Resolve every cited commit with `git cat-file -e <hash>^{commit}`.
- Verify documented commands and expected results in a clean environment.
  For sensitive local state, use an isolated temporary clone without real
  configs, credentials, or databases. Report any commands unsafe to run.
- Review `git diff --cached` against the intended documentation scope and run
  `git diff --cached --check`. Fix failures and rerun the checks.
