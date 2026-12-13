# Account Settings Path Persistence Investigation (Priority 6)

This document summarizes the verified code behavior for the `"Your saved path choices aren’t available in this browser"` / `"Activation is saved in this browser only"` notices observed in Account Settings (`/settings`).

---

## Findings

1. **Do selected academic/gaming paths persist server-side?**
   - **No.** In `Frontend/static/js/register.js` (`showDone`), the selected paths (`academic` / `gaming`) are stored only in `localStorage` under `l2_participation_<encodeURIComponent(email)>` (and cached inside `l2_user`).
   - `POST /api/auth/register` in `Backend/routes/routes.py` does not read or store path choices; `Backend/database/models.py::User` has no `participation` column.
2. **Does activation survive browser changes?**
   - **No.** Because `Frontend/static/js/settings.js` (`setupPathActivation`) reads and writes `localStorage.getItem("l2_participation_<email>")`, signing in from a different browser, incognito session, or cleared storage results in `"Your saved path choices aren’t available in this browser."`
3. **Do account settings synchronize across devices?**
   - **Yes for profile/roles/credentials/social accounts** (stored in PostgreSQL via `/api/me`, `/api/profile`, `RoleApplication`, `DiscordAccount`, `SocialAccount`).
   - **No for the local learning path activation card** (`academicPathActivationText` / `gamingPathActivationText`), which is strictly browser-local.
4. **Is the local-only behavior intentional right now?**
   - **Yes (for the current release).**
   - `Frontend/templates/shared/settings.html` explicitly informs the user: *"Activation is saved in this browser only. Teaching and coaching services require approval, and connected account-wide activation still needs backend support."*
   - `Frontend/static/js/settings.js` states: `// Path activation uses the locked choices saved at registration and stays browser-local.`
   - `tests/settings_local_paths.cjs` enforces this exact `localStorage` behavior and copy.
5. **Does the backend already support persistence?**
   - **No.** Adding server-side path persistence requires:
     1. A new Alembic migration adding a JSON/text column (e.g. `users.participation_json`) with a safe server default so existing rows remain valid.
     2. Accepting initial path choices in `POST /api/auth/register` and exposing/updating them in `GET /api/me` and a new `POST /api/me/participation` endpoint (preserving `RoleApplication` approval rules so learners cannot self-enable `teach`/`coach` privileges).
     3. Updating `Frontend/static/js/register.js`, `Frontend/static/js/settings.js`, and `tests/settings_local_paths.cjs`.

---

## Recommendation

Do **not** add an unreviewed `users` table migration before the presentation unless you coordinate deploying that migration to Supabase Development at the same time (otherwise Render Staging queries on `User` will fail on a missing column). Keep the current browser-local implementation intact for now, and schedule server-side path persistence as a dedicated post-presentation Alembic migration + API PR.
