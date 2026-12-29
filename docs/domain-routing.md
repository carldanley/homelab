# Domain routing and wildcard certificates

Each project has a wildcard certificate and a pair of [Cilium ListenerSets](https://docs.cilium.io/en/stable/network/servicemesh/gateway-api/listenerset/). The personal domains stay on the parent Gateways because each Gateway needs at least one listener of its own. All these resources live in `kube-system`.

| Domain keys | Parent kind | Public parent | LAN parent | Certificate |
| --- | --- | --- | --- | --- |
| `DOMAIN_1`–`DOMAIN_9` | `Gateway` | `external` | `internal` | `wildcard-certificate` |
| `DOMAIN_10`–`DOMAIN_14`, `DOMAIN_18`, `DOMAIN_19` | `ListenerSet` | `external-10-14` | `internal-10-14` | `wildcard-certificate-10-14` |
| `DOMAIN_15`–`DOMAIN_17` | `ListenerSet` | `external-15-17` | `internal-15-17` | `wildcard-certificate-15-17` |

The `10-14` suffix identifies the original project group. Its certificate and ListenerSets also cover `DOMAIN_18` and `DOMAIN_19`. Keep the existing resource names when adding related domains to a group.

## Route an application

Point each `HTTPRoute` at the resource that owns its listener. Set `kind: ListenerSet` explicitly for project domains. Omitting the kind defaults to `Gateway`.

For a public subdomain on `DOMAIN_10`, use the following fields in the route spec.

```yaml
parentRefs:
  - group: gateway.networking.k8s.io
    kind: ListenerSet
    name: external-10-14
    namespace: kube-system
    sectionName: domain-10-subdomain-https
hostnames:
  - "api.${DOMAIN_10}"
```

Use `domain-10-root-https` for the apex. Publish a matching `DNSEndpoint` for each app hostname. Public records target `external.${DOMAIN_10}` with `dns.homelab/external: "true"`. LAN records target `internal.${DOMAIN_10}` with the label set to `"false"` and use the LAN parent. Wildcard listeners accept matching subdomains without creating DNS records for them.

## Add a project

1. Add new `domain-N` fields to the 1Password `domains` item. Map them to `DOMAIN_N` in the [ExternalSecret](../kubernetes/apps/cert-manager/cert-manager/secrets/domains.yaml). Deploy the mapping first and verify that `domains-secret` has the new keys in `cert-manager`, `kube-system`, and `network`.
2. Check Cloudflare zone access for cert-manager and ExternalDNS. Update both [issuer selectors](../kubernetes/apps/cert-manager/cert-manager/issuers), both [ExternalDNS filters](../kubernetes/apps/network/external-dns), the [tunnel rules and CNAMEs](../kubernetes/apps/network/cloudflared/http), and both Gateways’ DNS annotations.
3. Add a separate [certificate and ListenerSet pair](../kubernetes/apps/kube-system/cilium/gateway) for the project. Register all three resources in the gateway kustomization. Include the apex and wildcard for each domain on the certificate. Names on the same certificate appear together in public Certificate Transparency logs.
4. Run `task validate`. After Flux applies the changes, check the certificate and each listener’s `Accepted`, `ResolvedRefs`, and `Programmed` conditions on both ListenerSets.

Each Gateway and ListenerSet accepts up to 64 listeners in this cluster. With HTTP and HTTPS for the apex and wildcard, each domain uses four listeners on each side. A pair of ListenerSets can serve 16 domains. Additional application hostnames can reuse the wildcard listener.
