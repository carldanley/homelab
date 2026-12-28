# Back up and restore Forgejo

Run these commands in a private terminal. Keep credentials, hostnames, storage locations, snapshot IDs and command output out of Git.

## Check the last backup

Confirm the Kubernetes context, then locate the backup CronJob. The watchdog only checks for expired pauses.

```sh
kubectl config current-context
kubectl get cronjobs -A \
  -o custom-columns='NAMESPACE:.metadata.namespace,NAME:.metadata.name,ACTIVE:.status.active[*].name,LAST_SUCCESS:.status.lastSuccessfulTime'
```

Set `NS` to the namespace and `BACKUP` to the backup CronJob name. Check recent Jobs for failures. If a backup failed, inspect its logs privately and check database connectivity, storage access and free space.

## Take a backup before a change

Check the live schedule and the [backup script](../kubernetes/apps/forgejo-system/forgejo/backup/backup.py). A manual run can also trigger maintenance or pause Forgejo during the configured hours. Choose a time outside those windows and allow enough time before the next scheduled run.

```sh
kubectl -n "$NS" get cronjob "$BACKUP"
kubectl -n "$NS" get jobs
```

Once you confirm no backup or maintenance Job is active, start one and wait for completion.

```sh
JOB="manual-backup-$(date +%s)"
kubectl -n "$NS" create job "$JOB" --from="cronjob/$BACKUP"
kubectl -n "$NS" wait --for=condition=complete "job/$JOB" --timeout=30m
```

A timeout leaves the Job running. Check its status before retrying. After confirming backup verification succeeded, remove the manual Job with `kubectl -n "$NS" delete job "$JOB"`.

## Restore a recovery point

Use a single verified snapshot for the database, repositories, packages and configuration. Prefer one taken while writes were stopped. An online backup can capture the database and files at slightly different times.

### Recover files into private scratch storage

Mount the backup repository read-only in a trusted, disposable environment. Set these variables locally.

| Variable | Value |
| --- | --- |
| `REPO` | Path to the mounted Kopia repository |
| `IDENTITY` | Path to the separately stored age identity |
| `ENVELOPE` | Path to the encrypted repository password |
| `WORK` | New, empty, private directory on encrypted storage |

Select a snapshot when prompted. Verification reads the entire selected backup. If any step fails, stop and investigate before continuing.

```sh
(
  set +x
  set -eu
  umask 077
  : "${WORK:?}" "${REPO:?}" "${IDENTITY:?}" "${ENVELOPE:?}"
  test -d "$WORK" && test ! -e "$WORK/restored" || exit 1
  export KOPIA_CONFIG_PATH="$WORK/repository.config"
  export KOPIA_CACHE_DIRECTORY="$WORK/cache"
  export KOPIA_LOG_DIR="$WORK/logs"
  KOPIA_PASSWORD="$(age --decrypt -i "$IDENTITY" "$ENVELOPE")"
  export KOPIA_PASSWORD
  kopia repository connect filesystem --path="$REPO" --readonly --no-enable-actions --no-check-for-updates
  trap 'kopia repository disconnect' EXIT
  kopia snapshot list --all
  printf 'Enter the selected snapshot ID > '
  read -r ID
  test -n "$ID"
  kopia snapshot verify --verify-files-percent=100 "$ID"
  kopia snapshot restore "$ID" "$WORK/restored" --skip-owners --no-ignore-errors
)
```

### Start an isolated copy

1. Block public access and production connections. Disable runners, webhooks and email. Provision two empty volumes and a new PostgreSQL database owned by a non-administrative test role.
2. Confirm the database client targets the isolated server. Set `EMPTY_DB` to the new database name and restore only a trusted dump.

   ```sh
   pg_restore --exit-on-error --no-owner --no-privileges \
     --dbname="${EMPTY_DB:?}" "${WORK:?}/restored/database.pgdump"
   ```

3. Copy the contents of `data/` and `packages/` to their respective volumes. Preserve file modes, assign ownership to the application user and restrict access to the SSH private key.
4. Treat `app.ini` as a secret. Preserve encryption keys and substitute isolated endpoints and credentials before starting the same Forgejo version used at backup time.

## Verify the restore

Connect through a local port-forward. Check readiness, private repository visibility and the SSH host key. Clone a private repository, run `git fsck --full`, and compare branches and tags with a trusted record from the backup time. Check representative large files and packages if present.

After a drill, remove the test workloads, volumes, database and decrypted scratch data. For a live cutover, stop the previous writer first. Keep the original volumes and a matching database backup for rollback. Verify a fresh backup after the switch.

## Verify the Rust job images

The `forgejo-runner-settings` item supplies `FORGEJO_RUST_CI_REPOSITORY`
as an owner and repository path. [Runner settings](../kubernetes/apps/forgejo-runner-system/settings.yaml)
add the verified tag and digest. Keep `FORGEJO_BUILD_IMAGE` intact while
the game runtime derives its registry owner from that field.

1. Before changing the pin, confirm the revision and version tags point
   to the same manifest and that its smoke test passed. Check the private
   digest with the pull identities for both job namespaces.
2. Wait for the settings ExternalSecret and the runner Kustomization to
   reconcile. During the transition, a job template that still sees the
   old settings uses the previous repository **and** its matching digest.
3. Check the three active Rust job templates against the Git pin. This
   prints only the deployment names and digests.

   ```sh
   ns=forgejo-runner-system
   for runner in forgejo-runner forgejo-runner-extended forgejo-runner-general; do
     config=$(kubectl -n "$ns" get deployment "$runner" -o json |
       jq -er '.spec.template.spec.volumes[] | select(.configMap) | .configMap.name')
     kubectl -n "$ns" get configmap "$config" -o json |
       jq -r '.data["job.yaml"]' |
       yq -e '.containers[] | select(.name == "main") | .image' |
       awk -F@ -v runner="$runner" '{print runner, $NF}'
   done
   ```

4. Confirm the three runners are online and use validation jobs to
   verify private pulls. The image publisher and package runner keep
   their own images.

If a pull fails, keep the previous manifest available and revert the pin
change through Git. For a repository migration, revert the settings and
job templates together. Leave the runtime owner and pull credentials in place.
