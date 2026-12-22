# Deploying the backends safely

Why: on 2026-12-22 a deploy made courses/subjects/chapters/topics need a login. The app asks for them right after sign-in, before it has a token, so every app showed empty lists.

| Command (from the be repo, on Develop) | What it does |
|---|---|
| `scripts/deploy/deploy.sh plan` | Route gate + how far behind each server is. Changes nothing. |
| `scripts/deploy/deploy.sh check [app]` | App-style check of the servers as they are (44 checks each). Changes nothing. |
| `scripts/deploy/deploy.sh deploy neet-backend` | Pull, restart, health, app-style check, watch real app traffic (WATCH=120 seconds), roll back by itself on failure. One server at a time; stops at the first failure. |

- **Route gate** (`route_auth_report.py`, also a pytest): compares every route with `auth_baseline.json`. A route that disappeared or now needs a login fails. If that is intended, run `route_auth_report.py update` and commit the baseline, so the change shows up in review.
- **Live check** (`live_check.py`): routes the app calls before it has a token must answer 200 without login; demo sign-in works; login-only routes answer with the token and still refuse without it. Keep its two lists in step with `mobile/src/services`.
- **Traffic watch** (`traffic_watch.py`): real iOS/Android requests since the restart. Fails on any 5xx, a 401/403 on a public route, or a 404 on `/api`. The nginx log is shared, so it watches all apps.
- `mhtcetpcm`/`mhtcetpcb` pull from the `mpscgs` folder: deploy `mpscgs-backend` first.
- A server with local edits to tracked files is refused, not overwritten.
- After a deploy the apps keep the lists they loaded: a failed load stays until the app is reopened.
