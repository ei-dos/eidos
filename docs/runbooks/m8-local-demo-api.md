# M8 local demo API

Start the Python standard-library server with `PYTHONPATH=src python -m eidos.demo.local_backend`, then open `http://127.0.0.1:8765/`. It listens only on `127.0.0.1:8765`; non-loopback binds are rejected. It serves only the fixed M5 assets (`index.html`, `app.js`, and `styles.css`) and the two checked-in M4/ULM synthetic fixtures alongside the API. It does not log request paths, bodies, questions, or source text. Browser origins are allowed only for HTTP loopback hosts (`127.0.0.1`, `localhost`, or `::1`); non-loopback `Host` and `Origin` values are rejected.

State is stored as synthetic fixture-derived JSON at `${TMPDIR}/eidos-m8-local-demo/state.json`. Set `EIDOS_M8_DEMO_STATE_PATH` to select another local state file. The state survives server restarts; `POST /api/reset` removes it.

## Endpoints

- `GET /api/state` returns `{ "status": "ready" | "empty", "journey": <journey> | null }`. A ready journey has `fixture_id`, `user_id`, `source_import_id`, `source` (`message_id`, `content_part_id`, `role`, `text`), `pdm_observation`, `ulm_mapping`, `moonphase`, and `registry_version`.
- `POST /api/initialize` runs the checked-in M4 synthetic source and ULM registry fixtures and persists the result.
- `POST /api/reset` clears local state and returns the empty state.
- `POST /api/answer` accepts `{ "question": "..." }` and returns the raw M6 grounded-answer result for the single synthetic source import, including exact evidence or a stable abstention.

This is a local synthetic demo only. It is not an authenticated service and does not connect to canonical storage or external models.
