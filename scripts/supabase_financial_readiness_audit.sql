-- Learn2Play — Read-Only PostgreSQL Financial & Payment Readiness Audit
-- Safe to run in Supabase SQL Editor: performs SELECT queries only (no writes, no DDL, no role changes).
-- Does not print secrets, receipt storage paths, transaction references, or user PII.
--
-- IMPORTANT ROLE DISTINCTION:
-- Supabase SQL Editor typically runs as `postgres` (high privilege), whereas your Render
-- Flask backend runs as the role inside Render's `DATABASE_URL`. Always inspect BOTH
-- the executing role checks and Section 8 (Runtime Role Effective Privileges) below.

-- ============================================================================
-- 1. Session Context, Isolation & Readiness Function Check
-- ============================================================================
SELECT
    current_database() AS database_name,
    current_user AS sql_editor_executing_role,
    session_user AS sql_editor_session_role,
    current_setting('transaction_isolation') AS current_isolation,
    current_setting('default_transaction_isolation') AS default_isolation,
    current_setting('session_replication_role') AS replication_role,
    to_regprocedure('public.phase2_approval_ready()') IS NOT NULL AS phase2_approval_ready_exists,
    CASE
        WHEN to_regprocedure('public.phase2_approval_ready()') IS NOT NULL
        THEN public.phase2_approval_ready()
        ELSE false
    END AS phase2_approval_ready_result;

-- ============================================================================
-- 2. Alembic Revision Check (Expected Head: 8c5d2e71a903)
-- ============================================================================
SELECT
    version_num AS current_alembic_revision,
    (version_num = '8c5d2e71a903') AS matches_expected_head_8c5d2e71a903
FROM public.alembic_version;

-- ============================================================================
-- 3. Required Financial & Payment Tables + Column + RLS Status
-- ============================================================================
SELECT
    expected.table_name,
    (c.oid IS NOT NULL) AS table_exists,
    pg_catalog.pg_get_userbyid(c.relowner) AS owner_role,
    c.relrowsecurity AS rls_enabled,
    c.relforcerowsecurity AS rls_forced,
    (
        SELECT count(*)
        FROM pg_catalog.pg_policy pol
        WHERE pol.polrelid = c.oid
    ) AS policy_count
FROM (
    VALUES
        ('users'),
        ('appointments'),
        ('payments'),
        ('payment_events'),
        ('admin_audit_events'),
        ('ledger_accounts'),
        ('ledger_transactions'),
        ('ledger_lines')
) AS expected(table_name)
LEFT JOIN pg_catalog.pg_namespace n
    ON n.nspname = 'public'
LEFT JOIN pg_catalog.pg_class c
    ON c.relnamespace = n.oid
   AND c.relname = expected.table_name
   AND c.relkind IN ('r', 'p')
ORDER BY expected.table_name;

SELECT
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_attribute a
        JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = 'payments'
          AND a.attname = 'ledger_verification_xid'
          AND NOT a.attisdropped
    ) AS payments_has_ledger_verification_xid,
    EXISTS (
        SELECT 1
        FROM pg_catalog.pg_attribute a
        JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = 'admin_audit_events'
          AND a.attname = 'verification_event_id'
          AND NOT a.attisdropped
    ) AS admin_audit_has_verification_event_id;

-- ============================================================================
-- 4. Required Database Functions, Signatures, Volatility & Owners
-- ============================================================================
SELECT
    expected.signature,
    (p.oid IS NOT NULL) AS function_exists,
    pg_catalog.pg_get_userbyid(p.proowner) AS owner_role,
    p.prosecdef AS security_definer,
    pg_catalog.pg_get_function_result(p.oid) AS return_type
FROM (
    VALUES
        ('public.phase2_approval_ready()'),
        ('public.phase2_allocation_complete(integer, integer)'),
        ('public.phase2_payment_marker()'),
        ('public.phase2_appointment_scope()'),
        ('public.phase2_audit_link()'),
        ('public.phase2_check_allocation()'),
        ('public.phase2_require_allocation()'),
        ('public.seal_ledger_transaction(bigint)'),
        ('public.guard_ledger_transaction()'),
        ('public.require_sealed_ledger_transaction()'),
        ('public.guard_ledger_line_insert()'),
        ('public.prevent_financial_history_mutation()'),
        ('public.require_compensation_decision()'),
        ('public.require_related_audit_target()'),
        ('public.prevent_payment_event_mutation()')
) AS expected(signature)
LEFT JOIN pg_catalog.pg_proc p
    ON p.oid = to_regprocedure(expected.signature)
ORDER BY expected.signature;

-- ============================================================================
-- 5. Required Triggers & Activation State ('O' = origin enabled, 'A' = always)
-- ============================================================================
SELECT
    expected.table_name,
    expected.trigger_name,
    (tg.oid IS NOT NULL) AS trigger_exists,
    tg.tgenabled AS enabled_mode,
    (tg.tgenabled IN ('O', 'A')) AS is_active,
    pg_catalog.pg_get_triggerdef(tg.oid) AS trigger_definition
FROM (
    VALUES
        ('payments', 'phase2_payment_marker'),
        ('payments', 'phase2_require_allocation'),
        ('appointments', 'phase2_appointment_scope'),
        ('admin_audit_events', 'phase2_audit_link'),
        ('admin_audit_events', 'admin_audit_related_target'),
        ('admin_audit_events', 'admin_audit_events_no_mutation'),
        ('admin_audit_events', 'admin_audit_events_no_truncate'),
        ('ledger_transactions', 'phase2_check_allocation'),
        ('ledger_transactions', 'ledger_transaction_seal_guard'),
        ('ledger_transactions', 'ledger_transaction_requires_seal'),
        ('ledger_transactions', 'ledger_transactions_no_mutation'),
        ('ledger_transactions', 'ledger_transactions_no_truncate'),
        ('ledger_lines', 'ledger_line_insert_guard'),
        ('ledger_lines', 'ledger_lines_no_mutation'),
        ('ledger_lines', 'ledger_lines_no_truncate'),
        ('ledger_accounts', 'ledger_accounts_no_mutation'),
        ('ledger_accounts', 'ledger_accounts_no_truncate'),
        ('payment_events', 'payment_events_no_mutation'),
        ('payment_events', 'payment_events_no_truncate')
) AS expected(table_name, trigger_name)
LEFT JOIN pg_catalog.pg_namespace n
    ON n.nspname = 'public'
LEFT JOIN pg_catalog.pg_class c
    ON c.relnamespace = n.oid
   AND c.relname = expected.table_name
LEFT JOIN pg_catalog.pg_trigger tg
    ON tg.tgrelid = c.oid
   AND tg.tgname = expected.trigger_name
   AND NOT tg.tgisinternal
ORDER BY expected.table_name, expected.trigger_name;

-- ============================================================================
-- 6. Financial Ledger Constraints & Transfer Unique Indexes
-- ============================================================================
SELECT
    c.relname AS table_name,
    con.conname AS constraint_name,
    con.contype AS constraint_type
FROM pg_catalog.pg_constraint con
JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relname IN ('payments', 'payment_events', 'admin_audit_events', 'ledger_accounts', 'ledger_transactions', 'ledger_lines')
ORDER BY c.relname, con.conname;

SELECT
    t.relname AS table_name,
    i.relname AS index_name,
    ix.indisunique AS is_unique,
    pg_catalog.pg_get_expr(ix.indpred, t.oid) AS partial_predicate
FROM pg_catalog.pg_index ix
JOIN pg_catalog.pg_class t ON t.oid = ix.indrelid
JOIN pg_catalog.pg_class i ON i.oid = ix.indexrelid
JOIN pg_catalog.pg_namespace n ON n.oid = t.relnamespace
WHERE n.nspname = 'public'
  AND i.relname IN (
      'uq_payments_verified_transfer',
      'ix_payments_transfer_claim',
      'uq_ledger_initial_allocation',
      'uq_ledger_platform_account',
      'uq_ledger_provider_account',
      'uq_ledger_payment_event_kind',
      'uq_admin_audit_verification_event'
  )
ORDER BY t.relname, i.relname;

-- ============================================================================
-- 7. Roles, `learn2play_financial_runtime`, and Role Memberships
-- ============================================================================
SELECT
    r.rolname,
    r.rolcanlogin,
    r.rolsuper,
    r.rolbypassrls,
    r.rolinherit
FROM pg_catalog.pg_roles r
WHERE r.rolname IN ('postgres', 'service_role', 'anon', 'authenticated', 'learn2play_financial_runtime')
   OR r.rolname LIKE 'learn2play%'
ORDER BY r.rolname;

SELECT
    parent.rolname AS parent_role,
    member.rolname AS member_role,
    m.admin_option
FROM pg_catalog.pg_auth_members m
JOIN pg_catalog.pg_roles parent ON parent.oid = m.roleid
JOIN pg_catalog.pg_roles member ON member.oid = m.member
WHERE parent.rolname = 'learn2play_financial_runtime'
   OR member.rolname LIKE 'learn2play%'
ORDER BY parent.rolname, member.rolname;

-- ============================================================================
-- 8. Effective Table, Sequence, Column & Function Privileges
--    Inspect `learn2play_financial_runtime` plus any `learn2play%` / `postgres` roles,
--    and verify `anon` / `authenticated` have NO access to financial/audit tables.
-- ============================================================================
WITH checked_roles AS (
    SELECT oid, rolname
    FROM pg_catalog.pg_roles
    WHERE rolname IN ('anon', 'authenticated', 'learn2play_financial_runtime', current_user)
       OR (rolname LIKE 'learn2play%' AND rolcanlogin)
),
checked_tables AS (
    SELECT c.oid, n.nspname, c.relname
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relkind IN ('r', 'p')
      AND c.relname IN (
          'users', 'appointments', 'payments', 'payment_events',
          'admin_audit_events', 'ledger_accounts', 'ledger_transactions', 'ledger_lines'
      )
)
SELECT
    t.relname AS table_name,
    r.rolname AS role_name,
    pg_catalog.has_table_privilege(r.oid, t.oid, 'SELECT') AS can_select,
    pg_catalog.has_table_privilege(r.oid, t.oid, 'INSERT') AS can_insert,
    pg_catalog.has_table_privilege(r.oid, t.oid, 'UPDATE') AS can_update,
    pg_catalog.has_table_privilege(r.oid, t.oid, 'DELETE') AS can_delete
FROM checked_tables t
CROSS JOIN checked_roles r
ORDER BY t.relname, r.rolname;

SELECT
    r.rolname AS role_name,
    pg_catalog.has_column_privilege(r.oid, 'public.ledger_transactions'::regclass, 'sealed', 'UPDATE') AS can_update_ledger_sealed
FROM pg_catalog.pg_roles r
WHERE r.rolname IN ('learn2play_financial_runtime', current_user)
   OR (r.rolname LIKE 'learn2play%' AND r.rolcanlogin)
ORDER BY r.rolname;

SELECT
    s.relname AS sequence_name,
    r.rolname AS role_name,
    pg_catalog.has_sequence_privilege(r.oid, s.oid, 'USAGE') AS can_use_sequence
FROM pg_catalog.pg_class s
JOIN pg_catalog.pg_namespace n ON n.oid = s.relnamespace
CROSS JOIN pg_catalog.pg_roles r
WHERE n.nspname = 'public'
  AND s.relkind = 'S'
  AND s.relname IN (
      'payments_id_seq',
      'payment_events_id_seq',
      'admin_audit_events_id_seq',
      'ledger_accounts_id_seq',
      'ledger_transactions_id_seq'
  )
  AND (
      r.rolname IN ('anon', 'authenticated', 'learn2play_financial_runtime', current_user)
      OR (r.rolname LIKE 'learn2play%' AND r.rolcanlogin)
  )
ORDER BY s.relname, r.rolname;

SELECT
    fn.signature,
    r.rolname AS role_name,
    CASE
        WHEN to_regprocedure(fn.signature) IS NOT NULL
        THEN pg_catalog.has_function_privilege(r.oid, to_regprocedure(fn.signature), 'EXECUTE')
        ELSE NULL
    END AS can_execute
FROM (
    VALUES
        ('public.phase2_approval_ready()'),
        ('public.phase2_allocation_complete(integer, integer)'),
        ('public.seal_ledger_transaction(bigint)')
) AS fn(signature)
CROSS JOIN pg_catalog.pg_roles r
WHERE r.rolname IN ('anon', 'authenticated', 'learn2play_financial_runtime', current_user)
   OR (r.rolname LIKE 'learn2play%' AND r.rolcanlogin)
ORDER BY fn.signature, r.rolname;

-- ============================================================================
-- 9. RLS Policies on Financial & Payment History Tables
-- ============================================================================
SELECT
    c.relname AS table_name,
    pol.polname AS policy_name,
    pol.polcmd AS command,
    pol.polpermissive AS permissive,
    ARRAY(
        SELECT CASE WHEN role_oid = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(role_oid) END
        FROM pg_catalog.unnest(pol.polroles) AS u(role_oid)
    ) AS roles
FROM pg_catalog.pg_policy pol
JOIN pg_catalog.pg_class c ON c.oid = pol.polrelid
JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relname IN ('payments', 'payment_events', 'admin_audit_events', 'ledger_accounts', 'ledger_transactions', 'ledger_lines')
ORDER BY c.relname, pol.polname;

-- ============================================================================
-- 10. Aggregate Data Integrity & Queue Summary (No PII / No Raw References)
-- ============================================================================
SELECT
    status,
    count(*) AS payment_count
FROM public.payments
GROUP BY status
ORDER BY status;

SELECT
    count(*) AS duplicate_verified_transfer_groups
FROM (
    SELECT 1
    FROM public.payments
    WHERE status = 'VERIFIED'
      AND method IS NOT NULL
      AND transaction_reference IS NOT NULL
    GROUP BY lower(trim(method)), lower(trim(transaction_reference))
    HAVING count(*) > 1
) AS dup;

SELECT
    count(*) AS duplicate_submitted_transfer_groups
FROM (
    SELECT 1
    FROM public.payments
    WHERE status IN ('SUBMITTED', 'VERIFIED')
      AND method IS NOT NULL
      AND transaction_reference IS NOT NULL
    GROUP BY lower(trim(method)), lower(trim(transaction_reference))
    HAVING count(*) > 1
) AS active_dup;
