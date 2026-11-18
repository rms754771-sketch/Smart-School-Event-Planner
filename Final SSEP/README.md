# Smart School Event Planner — merged UI + backend

This package combines the approved UI supplied by the UI designer with the current FastAPI backend source.

## Run on Windows

1. Open PowerShell in this project folder.
2. Create a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

3. Install backend dependencies:

   ```powershell
   python -m pip install -r backend\requirements.txt
   ```

4. Create your private environment file:

   ```powershell
   Copy-Item backend\.env.example backend\.env
   ```

   Add your own Gemini and WeatherAPI keys to `backend\.env`. Never share that file.

5. Start the server:

   ```powershell
   cd backend
   python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
   ```

6. Open `http://127.0.0.1:8000`. API documentation: `http://127.0.0.1:8000/docs`.

## Important integration notes

- The UI design is taken from the designer's `Final.html` and `Final.css`; the stylesheet path has been corrected for FastAPI's `/static` mount.
- The timetable image analyser is connected to `POST /api/timetable/analyze`. Its multipart schedule payload has been aligned with the backend's required `days` object and seven periods per day.
- Timetable AI analysis remains a preview until the user chooses the UI's separate timetable save action. The current UI stores manually saved timetable grids in that browser's local storage; it does not persist those grids to SQLite.
- The designer's UI contains a prototype-only client-side login. It is not real authentication and must not be treated as a security boundary. The current backend does not implement `/api/auth/login`. Keep this app on localhost only; do not expose it to a network or deploy it publicly until real authentication and authorization are implemented.
- Several designer UI areas use browser local storage rather than the backend API. This package is a merged local prototype, not a claim that every screen is backed by SQLite.
- The SQLite database is intentionally not bundled. The current backend still contains its own temporary SQLAlchemy models and calls `Base.metadata.create_all()` at startup. These models have NOT been reconciled with the database design being prepared by the database teammate.
- Until the database teammate supplies the approved schema and integration instructions, treat this backend database as a local prototype only. Do not point it at the teammate's database, and do not copy/overwrite database files. Database integration remains pending.
- No `.env`, API keys, database files, virtual environments, caches, or backup files are included.

## Validation

Static checks are performed on the merged source before packaging. A successful static check does not guarantee every browser interaction or external API call works on every machine.

## Staff accounts and administrator approval

See [`AUTH_SETUP.md`](AUTH_SETUP.md) for the one-time additive authentication migration, first-administrator bootstrap, and verification steps. The application now uses database-backed staff accounts; new registrations remain pending until an administrator approves them.
