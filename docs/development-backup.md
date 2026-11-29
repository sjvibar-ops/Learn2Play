# Development database backup

## Purpose and approval

Run this procedure only after receiving separate, explicit approval to export the confirmed Learn2Play Development database.

This procedure is for the Development project only. It must never be used against the Production project.

Use:
- Interactive Windows PowerShell
- The installed Learn2Play Python virtual environment
- PostgreSQL 18.4 command-line tools
- An approved Development database hostname, port, and SQL login role

The approved host must be either the Development project's direct database hostname or its exact Seoul **session pooler** hostname. The expected port is `5432`.

Use the underlying SQL login role without the project suffix in `-ExpectedBackupRole`. If using the session pooler, the hidden connection URL must contain the correct project-scoped login name, including the project suffix.

Never paste database URLs, passwords, or credentials into chat, command arguments, screenshots, or documentation.

## Run the backup

The current Development database checkpoint is `d2b7a4e9310c`.

From the repository root, run:

```powershell
.\scripts\supabase_development_backup.ps1 `
    -ExpectedHost (Read-Host 'Approved Development database host') `
    -ExpectedPort 5432 `
    -ExpectedBackupRole (Read-Host 'Approved SQL backup role') `
    -BackupName (Read-Host 'New local backup name') `
    -ExpectedRevision 'd2b7a4e9310c'
```

The launcher also defaults to `d2b7a4e9310c` if `-ExpectedRevision` is omitted. It supports only these checkpoint profiles:

| Revision | Expected inventory | PostgreSQL source |
|---|---|---|
| `d2b7a4e9310c` | Baseline tables plus `xp_events` and its sequence | PostgreSQL 17.x |
| `9e45f7e7aa32` | Legacy baseline tables and sequences | PostgreSQL 17.11 |

The selected revision must exactly match the database's actual Alembic revision. Do not select the legacy profile simply to bypass a failed current-checkpoint validation.

## Connection and credential handling

Use a terminal with approved CA trust. If necessary, set `PGSSLROOTCERT` to independently verified certificate trust material.

The connection requires hostname verification using `sslmode=verify-full`. The supplied URL may omit an explicit SSL mode or specify `verify-full`. Other ambient libpq connection overrides are rejected.

The script requests the Development database URL through a hidden Windows console prompt. Enter the complete URL there. Do not enter it into the PowerShell command itself.

When `pg_dump` prompts for a password, enter only the database password, not the URL.

Both prompts require an interactive Windows console. Run the procedure under your normal Windows user on a trusted workstation.

## Backup destination and protection

The script creates a new restricted backup directory under your local Windows user profile, outside the Git repository.

The destination must not already exist. The script restricts access to the Windows user SID of the running process.

These controls do not protect against inspection by the same Windows user or an administrator. Windows access controls are not encryption.

Keep the completed archive and manifest outside Git. Protect the archive at rest and retain it only according to an approved recovery and retention policy.

## What the database backup includes

The approved archive covers the public schema and the approved application tables and their data for the selected checkpoint.

The archive includes the relevant application metadata, including:
- Application sequences
- Constraints
- Indexes
- Functions
- Triggers
- Object ownership
- Access-control metadata

For the current Development checkpoint, the inventory includes `xp_events` and `xp_events_id_seq` in addition to the baseline tables and sequences.

The archive excludes:
- Supabase-managed schemas
- Supabase Storage bucket metadata and object bytes
- Cluster-global roles and role memberships
- Large objects
- Publications and subscriptions

The backup procedure does not export password verifiers or recreate Supabase-managed schemas in a plain PostgreSQL rehearsal.

## Validation and limitations

Before exporting, the script verifies the approved Development project identity, expected host and port, database identity, SQL role, PostgreSQL version, Alembic revision, expected table and sequence inventory, and required read access.

The current checkpoint profile accepts PostgreSQL 17.x. The legacy checkpoint profile requires PostgreSQL 17.11.

These checks do not certify that every column, default, constraint, index, or external dependency matches the intended application baseline. Investigate schema drift separately before migration rehearsal.

The script uses a read-only, repeatable-read transaction and an exported snapshot for the database dump. It does not pause application activity or coordinate database and Storage writers. Coordinate writers before a recovery capture so file references and sequence state are as consistent as possible.

## Archive completion and verification

Treat an archive as a backup candidate only when:
1. The archive was created successfully.
2. Its inventory matches the selected checkpoint.
3. PostgreSQL's archive verification pass can decode its payload.
4. A completed `manifest.json` exists and matches the archive.
5. The recorded SHA-256 checksum matches the archive bytes.

Before calculating SHA-256, the script checks the archive inventory and uses an unfiltered `pg_restore` script-output pass to decode the archive payload. It discards that output without connecting to a database or writing an extracted SQL file.

If the process fails, the archive remains named `development.dump.partial` and no completion manifest is published. Keep partial output private for investigation. Use a fresh backup name for any separately approved retry.

Archive verification confirms readability as reported by PostgreSQL's tools. A checksum detects subsequent changes to the verified bytes; it does not prove that the archive can be restored successfully.

## Restore rehearsal

A successful archive verification is not a successful restore test.

Restore verification requires a separate, explicitly approved rehearsal on an isolated local PostgreSQL 18 instance with no hosted database access.

Before restoring:
- Confirm the destination is the isolated rehearsal database.
- Confirm that no Production or Development connection can be selected accidentally.
- Review the archive and restore commands.
- Review restored SQL before executing it.
- Keep the original archive unchanged.

Separately inventory cluster roles, memberships, object owners, and dependencies outside the public schema. Do not recreate managed Supabase schemas in a plain PostgreSQL rehearsal.

PostgreSQL 18 tools can dump a PostgreSQL 17 source. Restoring the result onto PostgreSQL 17 is not guaranteed.

## Separate Storage backup

The database archive does not include Supabase Storage bucket metadata or object bytes.

Storage backup requires separate, explicit approval. Do not assume that a bucket exists or that its contents are included in the database archive.

An approved Storage backup should:
1. Inventory bucket names, visibility, allowed content types, size limits, and relevant policy metadata.
2. Create a restricted manifest of object keys, sizes, and checksums where available.
3. Copy object bytes through an approved read-only Development Storage method.
4. Include private provider evidence and payment receipts if they exist and are within the approved scope.
5. Validate copied byte counts and checksums.
6. Reconcile application file references against the copied-object manifest.

Keep credentials, signed URLs, and private object contents out of reports and chat.

Use separate secure retention and restore procedures for Storage backups.

## Approval boundaries

Completing this documentation does not authorize a backup, database migration, restore, Storage export, hosted configuration change, deployment, or Production operation.

Each of those actions requires its own explicit approval.
