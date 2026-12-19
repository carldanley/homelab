# Forgejo recovery

The `selfhosted/forgejo-backup` CronJob uses the Kopia binary from the pinned Kopiur mover image. Each recovery point contains `data/`, `packages/`, `app.ini` and a PostgreSQL custom-format `database.pgdump`. The database and both read-only Ceph claims are captured under one source, `forgejo@truenas:/source`. The repository is encrypted before data reaches NFS. No ZFS snapshots are needed.

## Schedule and safeguards

- At 01:17, 04:17, 07:17, 10:17, 13:17, 16:17, 19:17 and 22:17 UTC the job creates and verifies an online recovery point. Writes can span the capture. Prefer a verified offline point when consistency matters.
- After a successful 07:17 UTC online run the job records its ownership in the `forgejo-backup` Lease, scales only Forgejo to zero, waits for the pod to disappear and makes a second incremental backup. It requests one replica again even on failure. A separate watchdog checks for an expired pause every three minutes from 07:20 through 07:59 UTC. It leaves intentional shutdowns without a backup marker alone.
- A failed Job, a backup older than four hours and prolonged service unavailability trigger alerts. Check the latest successful job and the application before assuming a recovery point is usable. A stopped service with a stuck pause requires checking the Lease and restoring one replica after confirming no one is doing maintenance.
- At 04:17 UTC the job verifies 1% of stored files daily and 100% on the first of the month, applies expiration and runs full maintenance. The repository policy keeps 63 latest points, 30 daily, 12 weekly and 12 monthly. Normal application data stays on Ceph.
- To request a manual online backup outside the 07:00 UTC hour, run `kubectl -n selfhosted create job --from=cronjob/forgejo-backup forgejo-backup-manual-$(date +%s)` using the homelab context. Check that no other backup is running first. Delete the manual Job when finished.

## Recover on an isolated system

1. Mount the dedicated TrueNAS export read-only on an authorized node. The repository is `kopia/` and the encrypted repository password is `kopia-recovery.age` at the export root. Use the independent age identity from the private 1Password recovery item. The cluster has only the operational Kopia password. Changing it requires rekeying Kopia, replacing the encrypted recovery copy and testing recovery again.
2. In a trusted, disposable environment with no shell tracing, connect read-only with Kopia 0.23.1 or a compatible release. Keep the configuration, credentials, cache and restored files on protected storage. Use an empty destination. Choose a complete recovery point by ID and check its timestamp and description.

   ```sh
   # Set EXPORT, IDENTITY and WORK to the read-only mount, age identity file
   # and a new private scratch directory before running these commands.
   set -eu
   umask 077
   export KOPIA_CONFIG_PATH="$WORK/repository.config"
   export KOPIA_CACHE_DIRECTORY="$WORK/cache"
   export KOPIA_LOG_DIR="$WORK/logs"
   KOPIA_PASSWORD="$(age --decrypt -i "$IDENTITY" "$EXPORT/kopia-recovery.age")"
   export KOPIA_PASSWORD
   kopia repository connect filesystem --path="$EXPORT/kopia" --readonly --no-enable-actions --no-check-for-updates
   kopia snapshot list --all --json
   # Set ID to the chosen snapshot ID.
   kopia snapshot verify --verify-files-percent=100 "$ID"
   kopia snapshot restore "$ID" "$WORK/restored" --skip-owners --no-ignore-errors
   kopia repository disconnect
   unset KOPIA_PASSWORD
   ```

3. Create an isolated namespace with ingress and egress denied. Provision two empty volumes and an empty PostgreSQL database owned by a non-administrative Forgejo role. Restore into that database with `pg_restore --exit-on-error --single-transaction --no-owner --no-privileges`. Use the PostgreSQL archive, since Forgejo's generated SQL has failed against a fresh database.
4. Restore `data/` to `/var/lib/gitea` and `packages/` to `/var/lib/forgejo-packages`. Preserve permissions and ensure the application UID 1000 can read them. Protect the SSH private key with mode 0600. Keep the original encryption and signing keys from the protected configuration. For tests replace the database connection entirely, redirect URLs and listeners to loopback, and disable mail, Actions and scheduled tasks **before** starting Forgejo. Keep the test instance off public routes and use the same Forgejo release as the backup.
5. Verify health, private visibility, SSH fingerprint and a full clone using a loopback port-forward. Compare branch tips, tags and reachable object IDs with the source at capture time. Run `git fsck --full`. Test LFS and package downloads when those contain data. Remove the test namespace, transient credentials and local checkout after verification.

## Repository lifecycle

The CronJob never initializes an empty repository. For a new destination, create a separate strong repository password in the cluster vault and encrypt a recovery copy with the independent age public recipient. Test decryption before switching storage. Use `kopia repository create filesystem` on the empty destination with `--override-username=forgejo --override-hostname=truenas`, then `kopia repository validate-provider`. Configure the dedicated repository with the following global policy.

```sh
kopia policy set --global --keep-latest=63 --keep-hourly=0 --keep-daily=30 \
  --keep-weekly=12 --keep-monthly=12 --keep-annual=0 --one-file-system=false \
  --ignore-identical-snapshots=false --ignore-file-errors=false --ignore-dir-errors=false \
  --ignore-unknown-types=false --ignore-cache-dirs=false --compression=zstd-fastest \
  --remove-dot-ignore=.kopiaignore --add-dot-ignore=.forgejo-backup-ignore \
  --add-ignore=/data/lost+found --add-ignore=/packages/lost+found
```
