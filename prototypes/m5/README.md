# M5 exploration prototype

This static prototype uses the repository's synthetic example content only. It demonstrates dimension filters, a timeline, keyword search, source/evidence visibility, and the accept/edit/hold/reject review controls.

Run it locally from the repository root:

```sh
python3 -m http.server 8000
```

Open `http://localhost:8000/prototypes/m5/`. The prototype does not call the EIDOS backend, submit requests, or persist changes. Review actions update the current page session only. The deletion and privacy dialogs explain the production flow but do not initiate deletion.
