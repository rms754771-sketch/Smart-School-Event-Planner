# Smart School Event Planner — Netlify hosting preparation

## Architecture

Netlify serves only the static frontend in `frontend/`. The FastAPI backend must be deployed separately to a Python-capable host. The frontend calls that backend using the `ssep-api-base` meta tag in `frontend/index.html`.

## Before deploying the frontend

1. Deploy the backend first and obtain its HTTPS base URL, for example `https://your-api-service.example.com` (no trailing slash).
2. Open `frontend/index.html` and replace `https://YOUR-BACKEND-DOMAIN` in the `ssep-api-base` meta tag with the real backend URL.
3. Set backend environment variable `SSEP_CORS_ORIGINS` to the exact Netlify site origin, for example `https://your-site.netlify.app`. For a custom domain, include that origin too, comma-separated. Do not use `*`.
4. Set backend `SSEP_AUTH_SECRET` to a new random secret of at least 32 characters and `SSEP_AUTH_REQUIRED=true`. Set `GEMINI_API_KEY`, `WEATHERAPI_KEY`, `SCHOOL_LOCATION` as needed. Never commit or upload `.env`.
5. Deploy the repository/site to Netlify. The included `netlify.toml` publishes `frontend/`.

## Critical database requirement

Do not deploy the bundled SQLite database as the production school database. Container filesystems on many app hosts are ephemeral, and a local SQLite file is not a safe multi-instance production database. Use the approved persistent PostgreSQL database and set `DATABASE_URL` on the backend host. Confirm the schema and migrate/seed accounts against that production database before opening the site to staff. Do not copy the ZIP's sample DB over an existing school database.

## Admin accounts

The four administrator accounts are records in the database used during local testing; they are not automatically provisioned in a separate production database. Create or migrate the production accounts securely using the project's bootstrap process or an approved one-time database operation. Never put administrator passwords in frontend files, Netlify environment variables, or Git.

## Backend start command

Install `backend/requirements.txt`, then run from the `backend` directory:

```bash
uvicorn main:app --host 0.0.0.0 --port $PORT
```

Configure all backend secrets and database settings in the backend host's environment-variable settings.

## Security before public launch

- The uploaded archive contained `backend/.env`. Treat every credential in that file as exposed: rotate Gemini/WeatherAPI keys and the authentication secret before hosting. The clean hosting package intentionally excludes `.env`, databases, backups, and virtual environments.
- Confirm HTTPS is enabled for both frontend and backend.
- Set exact CORS origins.
- Use persistent managed PostgreSQL with backups.
- Test login, registration, approval/rejection, event CRUD, timetable upload, AI calls, weather, and chat against production services.
- The frontend currently keeps its bearer token in page memory, so a page refresh requires signing in again. This is safer than persistent browser storage but should be accepted as a known UX limitation for launch.

## Current validation scope

This package is a Netlify frontend deployment preparation, not proof of a completed production deployment. No production backend URL, PostgreSQL URL, Netlify site, or production credentials were supplied, so end-to-end hosted checks cannot yet be performed.
