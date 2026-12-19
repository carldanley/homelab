# Forgejo Actions pilot

The runner accepts jobs from the private `unbound/testing-actions` repository only. Use the **Actions** tab to run `rust.yaml` on `main`. Check that the manual hold option is off for a normal run. The test crate is disposable and cannot be published with Cargo.

## Execution and trust

Flux deploys one persistent Forgejo Runner with one job slot. The [Kubernetes plugin](https://github.com/eleboucher/runner-k8s-plugin) runs as a native sidecar. It creates a fresh Job and runs steps in the same container. Keep the runner and plugin pinned and test their [experimental interface](https://forgejo.org/2026-09-runner-release-v131/) together before upgrading either.

- `forgejo-runner-system` holds the runner credential and configuration. Only the plugin mounts a Kubernetes API token. Its Role is confined to `forgejo-jobs`.
- `forgejo-jobs` enforces restricted Pod Security and denies API tokens, Secret references and existing storage mounts. This matters because the cluster reflects shared Secrets into new namespaces.
- Jobs can use cluster DNS, Forgejo, the runner cache proxy and the Rust download endpoints. They cannot publish using any separate registry or deployment credential. Treat repository writers as trusted. Pin third-party actions to reviewed commits.
- `rust-amd64` selects a stock Rust image. A stock Node image supplies the JavaScript runtime at startup. Build pods run on `w02` or `w03`. They request four CPUs and 16 GiB of memory with a 20 GiB memory limit. Cargo defaults to six build jobs. No CPU limits apply.
- Each build requests a fresh 64 GiB generic ephemeral PVC from `openebs-hostpath`. This is a sizing request. Monitor node free space because Hostpath does not guarantee a hard per-volume quota. Deleting the pod releases its claim.
- The cache lives in the runner pod's disposable storage. Only Cargo downloads are cached. Runner replacement causes a cold build. Artifacts and logs are stored by Forgejo, with default retention of seven and thirty days respectively.

## Registration and recovery

Enable the Actions unit in the test repository's settings. The runner identity lives in the cluster vault in the `forgejo-runner-testing-actions` item. External Secrets reads `RUNNER_UUID` and `RUNNER_TOKEN`. Do not give a workflow access to either value.

If the Forgejo database was restored, first check **Settings → Actions → Runners** for the existing repository registration. Keep its matching UUID and token when possible. To rebuild a missing registration, supply the existing 40-character hexadecimal runner secret through standard input with no trailing newline. Scope the registration to this repository.

```sh
op read --no-newline 'op://Homelab Kubernetes/forgejo-runner-testing-actions/RUNNER_TOKEN' |
  kubectl -n selfhosted exec -i deployment/forgejo -c app -- \
    forgejo forgejo-cli actions register --config /etc/forgejo/app.ini \
      --name kubernetes-pilot --scope unbound/testing-actions --secret-stdin
```

Check the resulting repository runner UUID against the vault item. If the UUID changed, update the item, allow External Secrets to sync and confirm that the runner reports online. Avoid duplicate registrations.

## Verification and rollback

1. Run the test workflow twice. Verify the exact checkout, private Git dependency, locked Cargo download, lint, tests, artifact round trip and offline cache hit.
2. Start a manual run with the hold option, cancel it and check that its Job, pod and claim disappear. Allow for pod termination and volume cleanup.
3. In a maintenance window, test a held run across a short Forgejo interruption. Check the final status and complete logs after the runner reconnects. A checkout or upload in progress during the interruption may need a retry.
4. To stop accepting work, disable Actions on the test repository and remove its runner registration. Revert the runner resources through Git after builds drain. Only disable instance-wide Actions if no other repository relies on it.

Gitea, Woodpecker, their caches and the existing client release process are independent of this pilot.
