# Rollback Procedures

## 1. Local Git Rollback (Before Merge/Push)

All changes live on working branch `refactor/staging-organization-integrations` branched from `release/staging-routing` at commit `3fd90083796dfe07f1a58eae0f9d483b942a9851`.

To inspect or discard local working changes safely:

```powershell
# Switch back to the untouched staging base branch (only after reviewing/stashing or committing)
git status --short --branch
git checkout release/staging-routing
```

If already committed on the refactor branch and you need to undo after merging into `release/staging-routing`, create a clean revert commit instead of force-pushing:

```powershell
git revert -m 1 <merge-commit-sha>
```

---

## 2. Hosted Staging Rollback (Render & Vercel)

### Immediate Feature-Flag Mitigation (No Code Redeploy Needed)
If an external integration behaves unexpectedly on staging, disable only the affected feature flag in Render Environment Variables and redeploy/restart:
- Disable Discord voice rooms: set `DISCORD_SESSIONS_ENABLED=false`
- Disable Discord account linking: set `DISCORD_LINKING_ENABLED=false`
- Suppress live payment QR: set `PAYMENT_DEMO=true`
- Block ledger payment approvals: set `PAYMENT_LEDGER_APPROVAL_ENABLED=false`

### Application Code Rollback
1. In Render, roll back to the previous healthy deployment (commit `3fd90083796dfe07f1a58eae0f9d483b942a9851`).
2. In Vercel, promote the corresponding previous deployment (ensuring `public/static` matches the rolled-back build).
3. Verify `GET /healthz` returns `200 {"status": "ok"}`.

---

## 3. Database Safety Policy

- **This refactor introduces NO database schema changes and NO new migrations.** All existing Alembic revisions (head `8c5d2e71a903`) remain untouched.
- Never run destructive `flask db downgrade` commands against staging or production databases.
- Always preserve payment audit events, financial ledger entries, reconciliation records, and Discord room audit records; resolve anomalies forward rather than deleting history.
