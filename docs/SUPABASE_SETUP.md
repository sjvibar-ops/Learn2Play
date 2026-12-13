# Supabase Database & Storage Setup

Learn2Play integrates with Supabase for both **PostgreSQL database hosting** and **server-side object Storage**. All Supabase secrets remain strictly on the Flask backend.

---

## 1. PostgreSQL Database Connection (`DATABASE_URL`)

- **Driver**: `Backend/config.py` normalizes `postgres://`, `postgresql://`, and `postgresql+psycopg2://` URLs to `postgresql+psycopg://` (Psycopg 3).
- **Render IPv4 / Pooler Compatibility**: Use the Supabase **Session pooler** connection string (`*.pooler.supabase.com:5432`) if direct IPv6 connections are unreachable from Render. URL-encode special characters (`@`, `:`, `/`, `#`) in passwords.
- **Connection Pooling**: For PostgreSQL URLs, `Backend/config.py` configures:
  - `pool_pre_ping=True`
  - `pool_size=3`, `max_overflow=2`, `pool_recycle=1800`
  - `connect_args={"sslmode": "require", "prepare_threshold": None}` (compatible with both direct connections and Supabase's shared pooler; 2 Gunicorn workers × 5 max connections = 10 total connections).
- **Production Startup Guard**: When `APP_ENV=production`, `RENDER=true`, or `VERCEL=1`, startup fails closed if `DATABASE_URL` is unset or invalid without connecting or printing the URL.

## 2. Database Roles, RLS, and Migrations

- Keep DDL migrations on a separate **migration owner** connection; run the web app on the scoped runtime login.
- Do **not** run live migrations automatically on app startup.
- Migration `c83d9f2a71e4_atomic_payment_allocation.py` requires the `learn2play_financial_runtime` NOLOGIN role and verified Phase 1/2 grants before enabling `PAYMENT_LEDGER_APPROVAL_ENABLED=true`.
- Verify that Supabase browser-facing roles (`anon`, `authenticated`) have no direct access to backend-only tables (`discord_accounts`, `discord_rooms`, `xp_events`, `attendance_events`, `payments`, `payment_events`, `ledger_*`, `admin_audit_events`).
- See [Database Security Diagnostic](database-security-diagnostic.md) and [Payment Ledger Activation](payment-ledger-activation.md).

## 3. Supabase Storage Buckets

| Bucket Name | Visibility | Limit | Allowed MIME Types | Code Reference |
| --- | --- | --- | --- | --- |
| `payment-qr` | **Private** | 2 MB | `image/jpeg`, `image/png` | `Backend/finance/payments.py` (`PAYMENT_QR_BUCKET`) |
| `payment-receipts` | **Private** | 5 MB | `image/jpeg`, `image/png`, `image/webp` | `Backend/finance/payments.py` (`PAYMENT_RECEIPTS_BUCKET`) |
| `credentials` | **Private** | 5 MB / file | PDF/image provider proofs | `Backend/routes/routes.py` (`credentials_bucket()`) |
| `avatars` | **Public** | Per bucket config | Avatar images | `Backend/routes/routes.py` (`avatars_bucket()`) |

### Strict Storage Security Rules

1. **Never make `payment-qr`, `payment-receipts`, or `credentials` public.** The backend calls `storage.get_bucket(name)` and rejects the operation if `public` is not explicitly `False`.
2. **Never expose `SUPABASE_SERVICE_ROLE_KEY` to templates, JavaScript, or logs.**
3. **Keep QR and receipt buckets distinct.** `Backend/finance/payments.py` refuses QR serving if `PAYMENT_QR_BUCKET` matches `PAYMENT_RECEIPTS_BUCKET`.
4. **Verify object filename.** Ensure the exact QR image filename uploaded into `payment-qr` (for example `staging-qr.png`) matches `PAYMENT_QR_OBJECT` with no leading slash or subdirectory.
