# Agent skills

## Issue tracker

Issues and specs live as markdown files under `.scratch/<feature-slug>/`. See `docs/agents/issue-tracker.md`.

## Triage labels

Use the five default canonical labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

## Domain docs

Single-context repo: read `CONTEXT.md` at the repo root and ADRs in `docs/adr/` before exploring. See `docs/agents/domain.md`.

## Working standards

These rules override default behavior. Follow them on every change.

### Before writing code

- **Read `CONTEXT.md` first.** It records the module boundaries, data flow, and the seams you may change vs. the ones you must not. If a change would cross a seam or reverse a recorded decision, stop and surface it — don't silently patch around it.
- **Check `docs/adr/` for relevant decisions.** If your change contradicts an ADR, say so explicitly (`Contradicts ADR-000N — but worth reopening because…`) and get the user's call before proceeding. Never silently override an ADR.
- **Plan before code for anything non-trivial.** If a change touches 2+ files or changes behavior, present the approach and get sign-off first (plan mode). One-line fixes and obvious refactors don't need this.

### While writing code

- **No monkey-patching.** Change the code at the right seam (the module that owns the concern), not at the call site. If the clean fix requires refactoring a boundary, do the refactor — don't wedge a conditional into a caller to avoid touching the owner. A patch that "works" but ignores the design is a defect even if tests pass.
- **Match the surrounding code.** Naming, idiom, comment density, async style. Don't introduce a new pattern where an existing one fits.
- **Config-driven, not hardcoded.** Countries, disciplines, sources, and thresholds come from `config/*.yaml`. Don't add hardcoded values or new DB constraints that duplicate config.
- **Respect the privacy stance.** Web app binds 127.0.0.1; no republishing third-party data (jobs.ac.uk ToS); supervisor emails are personal-use-only and never go in public artifacts. See `CONTEXT.md` Privacy.

### Before declaring done (definition of done)

A change is not complete until **all** of these pass — run them and show the output, don't assert it:

- `.venv/bin/python -m pytest` — full suite green. (Note: use `.venv/bin/python`, not `python` or `venv/bin/python`.)
- `.venv/bin/ruff check .` — clean. (Or `./check.sh` to run both.)
- If you added/changed a behavior, you added or updated a test for it. Untested behavior is incomplete.
- If you changed `config/disciplines.yaml`, you ran `python -m phd_search.cli load-seed` so new discipline names are actually loaded (otherwise rows silently appear untagged).

### After the change

- Run `/code-review` on non-trivial changes (standards + spec axes). For features built test-first, use `/tdd`. For bugs, `/diagnosing-bugs`.
- If the change settles a non-obvious design decision, record it as an ADR in `docs/adr/` (next number) so a future session doesn't reverse it.
