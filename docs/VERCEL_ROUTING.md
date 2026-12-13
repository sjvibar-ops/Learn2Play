# Vercel Routing & Static Asset Build

## Edge Routing (`vercel.mjs`)

`vercel.mjs` proxies all application paths to the Render staging backend:

```js
export const config = {
  version: 2,
  rewrites: [{
    source: '/:path*',
    destination: 'https://learn2play-staging.onrender.com/:path*',
  }],
};
```

This routing configuration is preserved unchanged and verified by `tests/vercel_routing.cjs`.

---

## Static Asset Build (`build.py` & `pyproject.toml`)

`pyproject.toml` defines:

```toml
[tool.vercel.scripts]
build = "python build.py"
```

After moving `static/` to `Frontend/static/`, `build.py` was updated to copy `Frontend/static` into `public/static` via `copy_static_assets()`:
- Source: `<repo-root>/Frontend/static`
- Output: `<repo-root>/public/static` (excluded from Git via `.gitignore`)
- All public URLs remain `/static/...` (`static_url_path="/static"`).

To test the static build locally without committing generated files:

```powershell
python -c "import tempfile, pathlib, shutil, build; d = pathlib.Path(tempfile.mkdtemp()); build.copy_static_assets(destination=d / 'public' / 'static'); print('OK:', (d / 'public' / 'static' / 'js' / 'payments.js').exists()); shutil.rmtree(d)"
```

---

## OAuth Redirect URI & Session Cookie Consistency

Because Vercel rewrites requests from `https://<vercel-domain>` to `https://learn2play-staging.onrender.com`:

1. **Same-Origin Requirement**: Session cookies issued when a user logs in on `https://<vercel-domain>` are scoped to `<vercel-domain>` by the browser.
2. **If `DISCORD_REDIRECT_URI` (or `GOOGLE_REDIRECT_URI`) points to `learn2play-staging.onrender.com`** while the user starts OAuth from `<vercel-domain>`, the browser will **not** send the Vercel session cookie on callback -> session loss!
3. **Recommended Alignment**:
   - Choose one canonical public origin for staging users (either the Vercel staging URL OR the direct Render staging URL).
   - Set `DISCORD_REDIRECT_URI` to `<canonical-origin>/api/me/discord/callback` and `GOOGLE_REDIRECT_URI` to `<canonical-origin>/api/auth/google/callback`.
   - Register the exact same URI in Discord Developer Portal / Google Cloud Console.
   - Watch Render logs for `discord_diagnostic stage=oauth_configuration outcome=warning error_code=redirect_host_mismatch` if a user initiates Discord linking from a mismatched hostname.
