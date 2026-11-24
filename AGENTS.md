# Engineering Writing and Coding Rules

These rules apply to all contributors and coding agents working in this repository.

## Language

- Write source code, identifiers, comments, docstrings, test names, fixtures, schema fields, API fields, log messages, and error codes in English.
- Write engineering documentation, task briefs, architecture decisions, and commit messages in English.
- Use clear, idiomatic English. Prefer precise names over abbreviations; use established domain terms consistently.
- User-facing product content may be localized. Keep localization text in the designated resource files and keep its keys and surrounding code in English.
- Do not translate user-provided source records or evidence when storing or processing them. Preserve their original language and content as data.

## Code quality

- Follow the formatter, linter, type checker, and naming conventions configured for the language and module. Do not introduce a second style convention without an agreed decision.
- Prefer small, focused modules and explicit interfaces. Keep module ownership boundaries described in `docs/parallel-work.md`.
- Add type annotations and input validation at public boundaries where supported by the language.
- Handle expected failures explicitly. Do not silently discard invalid data, evidence, or errors.
- Keep generated and user-authored interpretations separate, and preserve provenance for derived data.
- Never add personal raw records, credentials, tokens, or secrets to source code, logs, tests, fixtures, or version control.

## Changes and review

- Keep each change focused on its task and avoid unrelated reformatting.
- Update the relevant contract, documentation, and evaluation cases when behavior or interfaces change.
- Do not change shared schemas or security boundaries unilaterally; follow the review process in `docs/parallel-work.md`.
- Use English for branch names and commit messages. Prefer imperative, specific commit subjects.

## Verification economy

- Keep evaluation, verification, and testing to the minimum needed to make the requested change reliable. Prefer implementation progress over broad test suites, exhaustive audits, or repeated checks that add little evidence.
- Do not add tests, benchmarks, evaluation datasets, or validation infrastructure unless the user requests them or they are necessary to prevent a concrete correctness, data-loss, privacy, security, or compatibility risk introduced by the change.
- For routine changes, run at most the narrowest relevant check, and only when it is likely to catch a material regression. Avoid rerunning checks whose inputs and affected code have not changed.
- Do not run the full test suite by default. Run it only when the user asks, a repository rule requires it, or the change has broad impact that a focused check cannot cover; state the reason briefly.
- When checks are skipped or unavailable, report that plainly and continue with the implementation. Do not expand the task to install tools, create test scaffolding, or investigate unrelated failures unless requested or necessary for the change.
- Preserve mandatory security and privacy safeguards. This rule limits verification effort; it does not permit weakening production safety gates or claiming unverified behavior as verified.
