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
