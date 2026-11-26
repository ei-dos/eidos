# M5 Moonphase exploration prototype

This single-screen prototype uses only the approved synthetic M4 source fixture and synthetic ULM registry. It displays a dark, empty universal reference sphere with the synthetic personal observation overlaid. Selecting the concept opens its source message, exact evidence span, unknown event time, and separate evidence and mapping confidence details.

Run it locally from the repository root:

```sh
python3 -m http.server 8000
```

Open `http://localhost:8000/prototypes/m5/`. The state selector demonstrates mapped, empty, unmapped, unobserved, loading, failure, and reset states. The page fetches the two local JSON fixtures only; it does not call a backend, submit content, persist state, or request real deletion. Reset affects this demo view only. All content is synthetic and is not a user assessment.
