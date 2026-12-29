# Namespace operations

Flux applies the common namespace component with restricted pod admission.
The foundation reconciles a default deny policy for both traffic directions
and the existing private registry pull credential through External Secrets.
Kubernetes pulls images for workloads that explicitly reference the secret.
Do not mount the registry credential into a container.

After the merge, verify the source revision, namespace labels, foundation
readiness, ExternalSecret condition and both default deny directions. Verify
resource metadata only. Keep rendered secrets, host values and connection
details out of Git, workflow logs and review notes.

The namespace is protected from pruning. Removing a workload must leave
the isolation policy in place until all pods have terminated. Keep external
routing and application workloads separate from the foundation.
