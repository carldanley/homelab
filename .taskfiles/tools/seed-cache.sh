#!/usr/bin/env bash
# Select the exact pod from an independently verified dispatch on protected main.
# A checkout marker prevents accidental mismatches. It cannot authenticate a job.
set -euo pipefail
[[ $POD =~ ^forgejo-runner-task-[a-z0-9-]+$ && $REVISION =~ ^[a-f0-9]{40}$ ]] || exit 2
pod=$(kubectl -n forgejo-jobs get pod "$POD" -o json)
labels=$(jq -ce '
  select(.status.phase == "Running" and .metadata.deletionTimestamp == null)
  | .metadata.labels
  | select(."app.kubernetes.io/component" == "build" or ."app.kubernetes.io/component" == "extended")
  | select(."app.kubernetes.io/managed-by" == "forgejo-runner")
  | select(."batch.kubernetes.io/job-name" | startswith("forgejo-runner-task-"))
  | select(."forgejo-runner/environment-id" | test("^[a-f0-9-]{36}$"))
  | {
      "k8s:io.kubernetes.pod.namespace": "forgejo-jobs",
      "k8s:app.kubernetes.io/component": ."app.kubernetes.io/component",
      "k8s:batch.kubernetes.io/job-name": ."batch.kubernetes.io/job-name",
      "k8s:forgejo-runner/environment-id": ."forgejo-runner/environment-id"
    }' <<<"$pod")
case $(jq -r '."k8s:app.kubernetes.io/component"' <<<"$labels") in
  build) gateway=forgejo-build-cache ;;
  extended) gateway=forgejo-build-cache-extended ;;
  *) exit 2 ;;
esac
if [[ $(kubectl -n forgejo-jobs exec "$POD" -c main -- cat /shared/home/cache-seed) != "$REVISION" ]]; then
  echo "This pod is not waiting to seed the requested revision." >&2
  exit 1
fi

# Never grant a whole namespace or reuse the grant for a subsequent build.
policy=$(jq -n --arg gateway "$gateway" --argjson labels "$labels" '{
  apiVersion: "cilium.io/v2", kind: "CiliumNetworkPolicy",
  metadata: {generateName: "cache-seed-", namespace: "forgejo-runner-system"},
  spec: {
    endpointSelector: {matchLabels: {"app.kubernetes.io/name": $gateway}},
    ingress: [{
      fromEndpoints: [{matchLabels: $labels}],
      toPorts: [{
        ports: [{port: "9000", protocol: "TCP"}],
        rules: {http: [{method: "PUT", path: ("^/" + $gateway + "/.*$")}]}
      }]
    }]
  }
}' | kubectl create -f - -o name)
trap 'kubectl -n forgejo-runner-system delete "$policy" --ignore-not-found' EXIT
trap 'exit 1' INT TERM HUP
echo "Write access granted to $POD. Keep this task running until the build exits."
kubectl -n forgejo-jobs wait --for=delete "pod/$POD" --timeout=75m
