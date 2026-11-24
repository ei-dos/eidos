# PostgreSQL backup and restore runbook

## Status and scope

This runbook describes a manual, reviewable procedure for backing up and validating a PostgreSQL database. It does not authorize production data processing or define a production recovery service. The owner has confirmed that the current provider/configuration meets the immediate physical purge requirement, so provider selection is closed. The actual provider/service/resource configuration, purge API/contract scope, and purge-plus-restore rehearsal evidence have not been recorded here. The example commands are documentation only and have not been run against a database.

Until the service/resource configuration and full purge/restore rehearsal are recorded and verified, treat this runbook as a draft for non-production recovery exercises. Do not store EIDOS source messages, claims, annotations, credentials, or other personal data in a backup destination whose encryption, privacy, and access controls have not been approved.

## Destination and prerequisites

- Use only an organization-approved private destination with encryption at rest enabled before the backup is written. The destination must not be public or shared with unauthorized users. Prefer an approved encrypted volume or private object-storage location with server-side encryption.
- Confirm the encryption key is available to the authorized restore operator. Do not put passphrases, cloud credentials, or database passwords in command history, this document, or the backup directory.
- Set `BACKUP_FILE` to a path on that approved encrypted destination. Do not create an intermediate plaintext copy on a workstation, temporary directory, or unencrypted volume.
- Set `EIDOS_NONPROD_BACKUP_DSN` to a reviewed, non-production PostgreSQL connection target. Before dumping, use the same target to verify database name, server address, and role with a read-only identity query. Stop if the result is not the expected non-production system.
- Set `EIDOS_RESTORE_VALIDATION_DSN` to a separate, isolated restore-validation database. Verify its identity before restoring. It must not point to the source database or any production database.
- Use a PostgreSQL client version compatible with the server. Record client and server versions in the recovery evidence.
- Ensure only the backup operator and approved recovery roles can read, write, or delete backup artifacts. Apply least privilege to the destination and audit access where supported.

Example shell variables (replace placeholders only after verifying the targets above):

```sh
umask 077
export EIDOS_NONPROD_BACKUP_DSN='host=<approved-nonprod-host> dbname=<nonprod-database> user=<backup-role> sslmode=verify-full'
export EIDOS_RESTORE_VALIDATION_DSN='host=<isolated-restore-host> dbname=<empty-validation-database> user=<restore-role> sslmode=verify-full'
export BACKUP_FILE='/mnt/approved-encrypted-backup/eidos-<environment>-<UTC-timestamp>.dump'
```

Use the approved secret manager or PostgreSQL password file for credentials; do not add a password to either DSN. `umask` limits local file permissions but does not provide encryption. The mounted destination must already be encrypted and private.

## Create a backup

1. Verify the source target:

   ```sh
   psql "$EIDOS_NONPROD_BACKUP_DSN" -X -v ON_ERROR_STOP=1 \
     -c 'SELECT current_database(), current_user, inet_server_addr(), version();'
   ```

   Compare the output with the approved non-production inventory. Do not proceed on an unexpected host, database, or role.

2. Create a custom-format dump directly on the encrypted destination:

   ```sh
   pg_dump --format=custom --verbose \
     --file="$BACKUP_FILE" \
     "$EIDOS_NONPROD_BACKUP_DSN"
   ```

   Require a successful exit status. A failed or interrupted dump is not a recovery point; remove it only under the destination's approved cleanup procedure.

3. Record a SHA-256 checksum next to the dump and verify it immediately:

   ```sh
   shasum -a 256 "$BACKUP_FILE" > "$BACKUP_FILE.sha256"
   shasum -a 256 --check "$BACKUP_FILE.sha256"
   ```

   Keep the checksum file in the same protected destination. A checksum detects accidental changes but does not prove who created the dump. If authenticity is required, use an approved signing/manifest mechanism once the key and ownership policy are defined.

4. Confirm the dump is readable by PostgreSQL tooling:

   ```sh
   pg_restore --list "$BACKUP_FILE" > "$BACKUP_FILE.contents.txt"
   ```

   Protect the listing as backup metadata. Review it for expected schemas and tables. Do not treat a readable archive as proof of a successful restore.

## Restore and validate

Restore only into a fresh, isolated validation database. Do not run the restore command against the source database. First verify that the restore DSN identifies the intended empty validation database and that its role has only the permissions needed for that restore.

1. Verify the artifact checksum and archive listing:

   ```sh
   shasum -a 256 --check "$BACKUP_FILE.sha256"
   pg_restore --list "$BACKUP_FILE" >/dev/null
   ```

2. Restore in one transaction so an error does not leave a partly restored database:

   ```sh
   pg_restore --exit-on-error --single-transaction --verbose \
     --dbname="$EIDOS_RESTORE_VALIDATION_DSN" \
     "$BACKUP_FILE"
   ```

   If the archive contains role ownership or grants unavailable in the validation environment, stop and resolve the role-mapping plan before restoring. Do not silently discard ownership or access-control metadata.

3. Validate the restored database:

   - Confirm database identity, PostgreSQL version, expected schemas, and migration state.
   - Compare expected table and index inventories with the source recovery record.
   - Run the repository's approved migration/schema checks and focused storage integrity checks against the isolated validation database.
   - Check representative row counts and foreign-key integrity. Use synthetic data for routine exercises. For personal-data backups, use only explicitly authorized validation data and access procedures.
   - Exercise a tenant-scoped read and confirm the restored role cannot access another tenant's records through the application repository boundary.
   - Record any restore warnings, missing extensions/roles, schema differences, and validation failures. A restore is accepted only when required checks pass or an owner explicitly records an exception.

## Access control and handling

- Grant destination access only to named backup and recovery roles. Separate backup-write and restore-read permissions when the platform supports it.
- Require MFA and audited administrative access for cloud consoles and key-management systems. Review access logs after each recovery exercise.
- Keep backup archives, checksums, content listings, validation logs, and recovery records under the same confidentiality classification as the database. Do not include source text or secrets in tickets or chat.
- Do not email, attach, or copy backups to personal storage. Transfer artifacts only through an approved encrypted channel and verify their checksum after transfer.
- Remove temporary validation databases and local metadata only under the approved cleanup and retention procedures; record completion where required.

## Recovery evidence

For each backup and restore exercise, retain a protected record containing:

- Exercise identifier, operator, reviewer, and UTC start/end times.
- Environment and database identifiers, verified server identity, source/restore PostgreSQL versions, and `pg_dump`/`pg_restore` client versions. Do not record passwords or full secret-bearing connection strings.
- Artifact path or opaque object identifier, byte size, SHA-256 digest, dump exit status, and archive-listing result.
- Encryption destination and key identifier/version (never key material), access-control review, and confirmation that destination access was private.
- Restore target identity, restore exit status, validation checks performed and their results, exceptions, and cleanup status.
- Recovery-point timestamp and measured restore duration, if these are being used to assess recovery objectives.

Store evidence in the approved restricted operations record system, not alongside application data in a broadly readable location.

## Policy blockers

This runbook does not choose the following policies. Production backups and production restore exercises remain blocked until their owners approve and document them:

1. **Retention and deletion evidence:** apply the approved one-year per-import retention and immediate physical deletion on request. Immutable/PITR backup and crypto-erasure are prohibited. Record purge semantics for every copy and restore path, then prove them in rehearsal; do not mark deletion complete before receipts exist.
2. **Provider/resource inventory:** provider selection is complete by owner confirmation, but the actual service, account, resource, configuration identifiers, purge API/contract scope, and access owner must be recorded and verified before a production acceptance claim.
3. **KMS and encryption-key policy:** record the key owner, KMS, key creation/access controls, rotation, recovery access, audit requirements, and restore behavior. Provider confirmation does not by itself prove these controls.
4. **Recovery objectives and authorization:** approve production RPO/RTO targets, who can authorize a restore, incident escalation, acceptable validation data, and criteria for declaring recovery complete.
5. **Backup coverage:** record coverage for PostgreSQL, extensions, roles/grants, configuration, and any separately stored source artifacts. Do not use immutable snapshots or point-in-time recovery that prevent immediate physical purge.

Document these decisions with their owners before marking this runbook production-ready.
