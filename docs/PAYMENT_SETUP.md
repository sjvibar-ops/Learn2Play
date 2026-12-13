# Payment System Setup & Operations

Learn2Play uses a manual QR + receipt-upload verification workflow backed by private Supabase Storage buckets and an append-only audit/ledger architecture.

---

## Why Demo Mode Suppresses the Payment QR

By default, `PAYMENT_DEMO` is **`true`** whenever the variable is unset (fail-safe default to prevent accidental real-money collection).

When `PAYMENT_DEMO=true`:
- `/payments/bookings/<id>` displays `DEMO / TEST ONLY` and `Payment QR unavailable while payment demo is enabled.`
- `/payments/bookings/<id>/qr` returns `404` without touching Supabase Storage and logs `payment_diagnostic category=demo_mode_enabled`.
- Synthetic receipt submission remains functional so teams can test upload/review workflows safely.
- Paid bookings are blocked from creating Discord voice rooms.

To serve the configured centralized private GCash QR image in staging/production, explicitly set:
- `PAYMENT_DEMO=false`
- `PAYMENT_QR_BUCKET=payment-qr` (must be **private** and distinct from `PAYMENT_RECEIPTS_BUCKET`)
- `PAYMENT_QR_OBJECT=gcash-learn2play.png` (one shared platform QR for all educators; flat filename inside `PAYMENT_QR_BUCKET`, no slashes)
- `PAYMENT_RECEIPTS_BUCKET=payment-receipts` (default, private)
- `PAYMENT_RECEIPTS_LOCAL_ENABLED=false`
- `PAYMENT_LEDGER_APPROVAL_ENABLED=false` (keep `false` until PostgreSQL `c83d9f2a71e4` prerequisites are verified)
- `SUPABASE_URL=https://<project-ref>.supabase.co`
- `SUPABASE_SERVICE_ROLE_KEY=<server-only-service-role-key>`

---

## Centralized Admin-Managed Workflow & Role Permissions

1. Student requests a booking (`pending`) — payment QR and receipt submission are blocked until educator acceptance.
2. Educator accepts or declines the booking (`accepted` / `rejected`).
3. Accepted bookings become eligible for payment using **one centralized GCash QR** (`payment-qr/gcash-learn2play.png`) with the authoritative booking amount and unique payment reference.
4. Student submits receipt (`SUBMITTED`) -> Administrator reviews receipt privately and approves or rejects.
5. Approved payment (`VERIFIED`) unlocks session eligibility; Administrator manages educator payouts via `/admin/payments/finance`.

| Action | Student | Educator | Administrator |
| --- | --- | --- | --- |
| Request booking | Yes | Yes (as student) | Yes |
| Accept / decline booking | No | Yes (assigned approved educator) | Via admin booking end |
| View centralized QR, amount, reference | Own eligible bookings only | No (`404`) | No (student endpoint `404`) |
| Submit / resubmit receipt | Own accepted/scheduled `PENDING`/`REJECTED` bookings | No (`404`) | No |
| Download receipt | Own receipt only | No (`404`) | Yes (all receipts) |
| View booking payment satisfaction | Own bookings (full status) | Own bookings (`payment_required`, `payment_satisfied` only) | Yes |
| Access `/admin/payments` & approve/reject | No (`403`) | No (`403`) | Yes (`approve` gated by `PAYMENT_LEDGER_APPROVAL_ENABLED`) |
| View educator earnings (`/provider/earnings`) | Own only (empty if no payouts) | Yes (read-only) | Yes |
| Manage payouts & ledger (`/admin/payments/finance`) | No (`403`) | No (`403`) | Yes (requires ledger readiness) |

---

## Supabase Storage Bucket Requirements

| Bucket | Visibility | Max Size | Allowed MIME Types | Usage |
| --- | --- | --- | --- | --- |
| `payment-qr` | **Private (enforced)** | 2 MB | `image/jpeg`, `image/png` | Static receiving QR image served through authenticated `/payments/bookings/<id>/qr` |
| `payment-receipts` | **Private (enforced)** | 5 MB | `image/jpeg`, `image/png`, `image/webp` (app enforces static PNG/JPEG) | Student-uploaded payment receipts (`<student_id>/<payment_id>/<uuid>.<ext>`) |

- **Fail-Closed Privacy Check**: `private_payment_bucket()` inspects bucket metadata via `storage.get_bucket(name)` and raises `PaymentStoragePrivacyError` if `public` is not explicitly `False`. Never make `payment-qr` or `payment-receipts` public.
- **No Frontend Credentials**: `SUPABASE_SERVICE_ROLE_KEY` stays strictly on the Flask backend. Students and admins fetch QR and receipt bytes only through authenticated, ownership-checked Flask routes with `Cache-Control: no-store, private` and `X-Content-Type-Options: nosniff`.
- **Image Integrity**: Both QR downloads and receipt uploads undergo full Pillow decode + dimension/pixel-count validation (`<= 8192px` per side, `<= 16,000,000` pixels, static single-frame PNG/JPEG, `<= 5 MB`).

---

## Payment Approval & Ledger Prerequisites (`c83d9f2a71e4`)

Keep `PAYMENT_LEDGER_APPROVAL_ENABLED` unset (`false`) until all Phase 2 PostgreSQL prerequisites are verified:

1. Database is PostgreSQL running `READ COMMITTED` transaction isolation.
2. Migration `c83d9f2a71e4_atomic_payment_allocation.py` (and full Alembic chain through head `8c5d2e71a903`) is applied under the migration owner role.
3. Database role `learn2play_financial_runtime` exists and its grants/triggers (`public.phase2_approval_ready()`, `public.seal_ledger_transaction()`) are verified.

When `PAYMENT_LEDGER_APPROVAL_ENABLED` is `false` (or prerequisites fail), `POST /api/admin/payments/<id>/approve` fails closed with HTTP `503` and logs `payment_diagnostic category=payment_ledger_prerequisite_failure`. See [Payment Ledger Activation](payment-ledger-activation.md) for the full rollout checklist.

---

## Sanitized Payment Diagnostics

Server logs emit `payment_diagnostic category=<category> outcome=<outcome> exception=<ClassName> correlation_id=<id>` distinguishing:

| Category | Meaning |
| --- | --- |
| `demo_mode_enabled` | `PAYMENT_DEMO=true` intentionally suppressed QR retrieval |
| `missing_qr_configuration` | `PAYMENT_QR_BUCKET` or `PAYMENT_QR_OBJECT` is empty |
| `invalid_bucket_configuration` | Bucket name invalid or `PAYMENT_QR_BUCKET == PAYMENT_RECEIPTS_BUCKET` |
| `invalid_qr_filename` | `PAYMENT_QR_OBJECT` contains path separators or unsupported extension |
| `public_bucket_rejected` | Supabase bucket metadata reported `public != False` |
| `storage_auth_failure` | Missing/invalid Supabase credentials or HTTP 401/403 from storage |
| `storage_connectivity_failure` | Timeout, network error, or HTTP 5xx from storage |
| `missing_qr_object` | Configured QR filename not found (HTTP 404) in `PAYMENT_QR_BUCKET` |
| `invalid_image` | Corrupt, mismatched MIME/container, animated, or oversized PNG/JPEG |
| `receipt_upload_failure` | Receipt upload to private storage failed |
| `database_persistence_failure` | SQLAlchemy failure during receipt submission or review commit |
| `payment_ledger_prerequisite_failure` | Ledger approval flag disabled or PostgreSQL Phase 2 guards not ready |

No service role keys, raw storage error bodies, or user PII are ever logged.

---

## Safe Staging Verification

- Never initiate real-money transfers during staging tests.
- Upload synthetic 1x1 or test-card PNG/JPEG images for both the staging QR object and test receipts.
- Verify:
  1. Eligible owner receives `200` with `image/png` or `image/jpeg` on `/payments/bookings/<id>/qr` when `PAYMENT_DEMO=false`.
  2. Unauthenticated users receive `302` to `/auth`; non-owners receive `404`.
  3. Receipt submission transitions `PENDING` -> `SUBMITTED`, prevents duplicates (`409`), and allows admin download via `/payments/<id>/receipt`.
