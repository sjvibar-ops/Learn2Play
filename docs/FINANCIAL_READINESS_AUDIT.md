# Financial & Payment Readiness Audit Guide (Supabase PostgreSQL)

This document accompanies [supabase_financial_readiness_audit.sql](../scripts/supabase_financial_readiness_audit.sql) and explains how to verify whether your Supabase database is ready for safe administrator payment **approval** (`PAYMENT_LEDGER_APPROVAL_ENABLED=true`) and **rejection**.

> **Important:** Do **not** execute any write/remediation SQL remotely without reviewing the audit output first. Never disable RLS, drop triggers, or use broad `GRANT ALL` shortcuts.

---

## 1. Role Distinctions (Why SQL Editor Success Is Not Enough)

1. **Supabase SQL Editor Role (`postgres`):** Runs with elevated/owner privileges and typically bypasses RLS (`rolbypassrls = true`). A query succeeding in the SQL Editor does **not** prove the Render app can execute it.
2. **Application Runtime Role (Render `DATABASE_URL`):** The database login used by Flask/Gunicorn on Render. If this is a dedicated least-privilege login (not `postgres`), it needs:
   - Existing `SELECT`/`INSERT`/`UPDATE` access (and RLS permissions) on `users`, `appointments`, `payments`, and `payment_events` (needed for both rejection and approval).
   - Membership in the `NOLOGIN` role `learn2play_financial_runtime` (or equivalent owner-verified privileges) for `ledger_accounts`, `ledger_transactions`, `ledger_lines`, `admin_audit_events`, `UPDATE (sealed)` on `ledger_transactions`, and `EXECUTE` on `phase2_approval_ready()`, `phase2_allocation_complete(integer, integer)`, and `seal_ledger_transaction(bigint)`.
3. **Migration Owner Role:** The role that ran `flask db upgrade` (owns tables, triggers, and functions).
4. **Supabase Storage Service Role (`SUPABASE_SERVICE_ROLE_KEY`):** Backend-only HTTP API key for private `payment-qr` and `payment-receipts` buckets; unrelated to PostgreSQL SQL role permissions.

*(You can also run the existing read-only Python preflight tool locally with an explicit read-only prompt: `python scripts/supabase_development_preflight.py`.)*

---

## 2. Expected Results for `supabase_financial_readiness_audit.sql`

| Section | Check | Expected Healthy Value |
| --- | --- | --- |
| **1. Context** | `current_isolation` / `default_isolation` | `read committed` |
| **1. Context** | `replication_role` | `origin` |
| **1. Context** | `phase2_approval_ready_exists` & `phase2_approval_ready_result` | `true` and `true` |
| **2. Alembic** | `current_alembic_revision` | `8c5d2e71a903` (`matches_expected_head_8c5d2e71a903 = true`) |
| **3. Tables** | All 8 listed tables (`users`, `appointments`, `payments`, `payment_events`, `admin_audit_events`, `ledger_accounts`, `ledger_transactions`, `ledger_lines`) | `table_exists = true`; `rls_enabled = true` on `payment_events`, `admin_audit_events`, and `ledger_*` |
| **3. Columns** | `payments_has_ledger_verification_xid`, `admin_audit_has_verification_event_id` | Both `true` |
| **4. Functions** | All 15 listed `public.*` functions | `function_exists = true` |
| **5. Triggers** | All 19 listed triggers (`phase2_payment_marker`, `phase2_require_allocation`, `phase2_appointment_scope`, `phase2_audit_link`, `phase2_check_allocation`, `ledger_transaction_*`, `*_no_mutation`, `*_no_truncate`, `payment_events_no_*`) | `trigger_exists = true`, `is_active = true` (`O` or `A`) |
| **6. Indexes** | `uq_payments_verified_transfer` (`WHERE status = 'VERIFIED'`), `uq_ledger_initial_allocation` (`WHERE kind = 'allocation'`), etc. | Present and unique where expected |
| **7. Roles** | `learn2play_financial_runtime` | Exists (`rolcanlogin = false`, `rolsuper = false`), granted to the runtime login |
| **8. Privileges** | `anon` and `authenticated` | All `false` on `payment_events`, `admin_audit_events`, `ledger_*` |
| **8. Privileges** | Runtime role / `learn2play_financial_runtime` | `SELECT, INSERT` on `ledger_accounts`, `ledger_transactions`, `ledger_lines`, `admin_audit_events`; `UPDATE (sealed)` on `ledger_transactions`; `USAGE` on sequences; `EXECUTE` on `phase2_approval_ready()`, `phase2_allocation_complete(integer, integer)`, `seal_ledger_transaction(bigint)`; `SELECT, INSERT, UPDATE` on `payments` and `SELECT, INSERT` on `payment_events` |
| **10. Integrity** | `duplicate_verified_transfer_groups` | `0` |

---

## 3. Common Failed Prerequisites & What They Mean

1. **`current_alembic_revision` != `8c5d2e71a903` (or `c83d9f2a71e4` missing):**
   - **Cause:** Pending Alembic migrations were not applied to Supabase.
   - **Impact:** `phase2_approval_ready()` or `payments.ledger_verification_xid` is missing, so `approval_ready()` returns `False` or raises SQL errors.
2. **`learn2play_financial_runtime` missing OR runtime login not a member:**
   - **Cause:** `f78b2c01d4e6` and `c83d9f2a71e4` only grant ledger/function privileges to `learn2play_financial_runtime` *if* that `NOLOGIN` role already existed when the migration ran.
   - **Impact:** If the Render runtime login is non-superuser and not a member of `learn2play_financial_runtime`, approval fails at runtime with `permission denied` on `ledger_transactions`, `admin_audit_events`, or `phase2_approval_ready()`.
3. **`default_isolation` != `read committed`:**
   - **Cause:** Pooler or role configured with `REPEATABLE READ` or `SERIALIZABLE`.
   - **Impact:** `Backend/finance/financial_ledger.py::approval_ready()` intentionally fails closed (`return False`) because `_allocation_account()` relies on `READ COMMITTED` visibility after `ON CONFLICT DO NOTHING`.
4. **`duplicate_submitted_transfer_groups > 0` (e.g. Booking #9 and #11 sharing a test transaction reference):**
   - **Cause:** Duplicate `(method, lower(trim(transaction_reference)))` across `SUBMITTED`/`VERIFIED` rows.
   - **Impact:** Intentional duplicate protection blocks approval on `/admin/payments`. **Fix by rejecting the incorrect duplicate claim via the Admin UI** (never delete rows).

---

## 4. Proposed Least-Privilege Remediation SQL (Run ONLY After Auditing & Owner Approval)

If `learn2play_financial_runtime` was absent when `f78b2c01d4e6` / `c83d9f2a71e4` ran, have the **migration owner** review and run **only** the missing least-privilege statements below (replacing `<runtime_login_role>` with the actual login role from Render's `DATABASE_URL`):

```sql
-- 1. Create the NOLOGIN financial runtime role if missing
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'learn2play_financial_runtime') THEN
        CREATE ROLE learn2play_financial_runtime NOLOGIN;
    END IF;
END $$;

-- 2. Apply the exact least-privilege grants from migrations f78b2c01d4e6 & c83d9f2a71e4
GRANT USAGE ON SCHEMA public TO learn2play_financial_runtime;

REVOKE ALL ON TABLE public.ledger_accounts FROM learn2play_financial_runtime;
GRANT SELECT, INSERT ON TABLE public.ledger_accounts TO learn2play_financial_runtime;
REVOKE ALL ON SEQUENCE public.ledger_accounts_id_seq FROM learn2play_financial_runtime;
GRANT USAGE ON SEQUENCE public.ledger_accounts_id_seq TO learn2play_financial_runtime;

REVOKE ALL ON TABLE public.ledger_transactions FROM learn2play_financial_runtime;
GRANT SELECT, INSERT ON TABLE public.ledger_transactions TO learn2play_financial_runtime;
GRANT UPDATE (sealed) ON public.ledger_transactions TO learn2play_financial_runtime;
REVOKE ALL ON SEQUENCE public.ledger_transactions_id_seq FROM learn2play_financial_runtime;
GRANT USAGE ON SEQUENCE public.ledger_transactions_id_seq TO learn2play_financial_runtime;

REVOKE ALL ON TABLE public.ledger_lines FROM learn2play_financial_runtime;
GRANT SELECT, INSERT ON TABLE public.ledger_lines TO learn2play_financial_runtime;

REVOKE ALL ON TABLE public.admin_audit_events FROM learn2play_financial_runtime;
GRANT SELECT, INSERT ON TABLE public.admin_audit_events TO learn2play_financial_runtime;
REVOKE ALL ON SEQUENCE public.admin_audit_events_id_seq FROM learn2play_financial_runtime;
GRANT USAGE ON SEQUENCE public.admin_audit_events_id_seq TO learn2play_financial_runtime;

REVOKE EXECUTE ON FUNCTION public.seal_ledger_transaction(bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.seal_ledger_transaction(bigint) TO learn2play_financial_runtime;

REVOKE EXECUTE ON FUNCTION public.phase2_approval_ready() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.phase2_approval_ready() TO learn2play_financial_runtime;

REVOKE EXECUTE ON FUNCTION public.phase2_allocation_complete(integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.phase2_allocation_complete(integer, integer) TO learn2play_financial_runtime;

-- 3. Create RLS policies if they were skipped during f78b2c01d4e6
DO $$
DECLARE
    tbl text;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['ledger_accounts', 'ledger_transactions', 'ledger_lines', 'admin_audit_events'] LOOP
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies
            WHERE schemaname = 'public' AND tablename = tbl AND policyname = 'financial_runtime_read'
        ) THEN
            EXECUTE format('CREATE POLICY financial_runtime_read ON public.%I FOR SELECT TO learn2play_financial_runtime USING (true)', tbl);
        END IF;
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies
            WHERE schemaname = 'public' AND tablename = tbl AND policyname = 'financial_runtime_insert'
        ) THEN
            EXECUTE format('CREATE POLICY financial_runtime_insert ON public.%I FOR INSERT TO learn2play_financial_runtime WITH CHECK (true)', tbl);
        END IF;
    END LOOP;

    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'ledger_transactions' AND policyname = 'financial_runtime_seal'
    ) THEN
        CREATE POLICY financial_runtime_seal ON public.ledger_transactions
            FOR UPDATE TO learn2play_financial_runtime USING (true) WITH CHECK (true);
    END IF;
END $$;

-- 4. Grant membership ONLY to the trusted Flask runtime login role:
-- GRANT learn2play_financial_runtime TO <runtime_login_role>;
```

### Rollback Instructions for Proposed Grant Changes
To revert membership or pause approvals safely without dropping financial history:
1. Immediately set `PAYMENT_LEDGER_APPROVAL_ENABLED=false` in Render (pauses all approvals at the application boundary while keeping triggers active).
2. If role membership must be revoked:
   `REVOKE learn2play_financial_runtime FROM <runtime_login_role>;`

---

## 5. Verification Before Enabling `PAYMENT_LEDGER_APPROVAL_ENABLED=true`

Only set `PAYMENT_LEDGER_APPROVAL_ENABLED=true` in Render Staging after **all** of the following are confirmed:
1. Re-run `scripts/supabase_financial_readiness_audit.sql` and confirm Sections 1–10 all match Expected Results.
2. Run a read-only check under the **actual Render runtime role** confirming `SELECT public.phase2_approval_ready();` returns `true`, `current_setting('transaction_isolation')` is `read committed`, and `can_update_ledger_sealed = true`.
3. Reject any duplicate test claims (e.g. Booking #9 vs #11 if they share a reference) via `/admin/payments` first, then submit one fresh synthetic reference (e.g. `TESTGCASH202612130001`) and verify `Approve payment` succeeds and creates 1 `VERIFIED` `PaymentEvent`, 1 `AdminAuditEvent`, and 1 sealed `allocation` `LedgerTransaction` whose `ledger_lines` sum to `0`.
