"""Export only a stable version and verified OCI digest to Renovate."""

import hashlib
import http.client
import json
import os
import re
import sys
from urllib.parse import quote

MANIFEST = "kubernetes/apps/identity/portal/app/helmrelease.yaml"
INDEX = "application/vnd.oci.image.index.v1+json"
VERSION = re.compile(r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", re.ASCII)


def read(endpoint):
    host = os.environ["REGISTRY_HOST"]
    name = os.environ["REGISTRY_PATH"]
    if not re.fullmatch(r"[a-z0-9.-]+", host) or not re.fullmatch(r"[\w./-]+", name):
        raise ValueError("invalid registry coordinates")
    headers = {"Authorization": "Basic " + os.environ["REGISTRY_AUTH"], "Accept": INDEX}
    conn = http.client.HTTPSConnection(host, timeout=20)
    try:
        # Do not forward credentials through redirects or server-supplied URLs.
        conn.request("GET", f"/v2/{name}/{endpoint}", headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("registry lookup failed")
        body = response.read(2**20 + 1)
        if len(body) > 2**20:
            raise ValueError("oversized response")
        return body, response.headers
    finally:
        conn.close()


def latest():
    versions = {}
    cursor = ""
    for _ in range(100):
        body, headers = read("tags/list?n=100" + cursor)
        tags = json.loads(body)["tags"]
        for tag in tags:
            if VERSION.fullmatch(tag):
                versions[tuple(map(int, tag[1:].split(".")))] = tag
        if 'rel="next"' not in headers.get("Link", ""):
            break
        cursor = "&last=" + quote(tags[-1], safe="")
    else:
        raise ValueError("too many pages")
    if not versions:
        return None
    tag = versions[max(versions)]
    body, headers = read("manifests/" + tag)
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    index = json.loads(body)
    if digest != headers.get("Docker-Content-Digest") or index["mediaType"] != INDEX:
        raise ValueError("unverified index")
    architectures = {
        item["platform"]["architecture"]
        for item in index["manifests"]
        if item.get("platform", {}).get("os") == "linux"
    }
    if not {"amd64", "arm64"} <= architectures:
        raise ValueError("incomplete index")
    return {"version": tag, "digest": digest}


def config(release):
    # Include the checked-out pin so the existing release remains resolvable
    # even after registry retention. The private registry never enters Renovate.
    pins = ['{"version":$pin[0],"digest":$pin[1]}']
    if release:
        pins.append(json.dumps(release))
    transform = (
        '($pin:=$split(spec.values.controllers.app.containers.app.image.tag,"@");'
        '{"releases":[' + ",".join(pins) + ']})'
    )
    return {"customDatasources": {"portal": {
        "format": "yaml", "defaultRegistryUrlTemplate": "file://" + MANIFEST,
        "transformTemplates": [transform],
    }}}


if __name__ == "__main__":
    try:
        release = latest()
    except Exception:
        # HTTP errors and exception details can contain confidential names.
        print("::error::Private image lookup failed", file=sys.stderr)
        sys.exit(1)
    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as output:
        print("RENOVATE_CONFIG=" + json.dumps(config(release)), file=output)
