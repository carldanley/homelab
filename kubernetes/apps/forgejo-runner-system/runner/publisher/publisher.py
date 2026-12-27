"""Local backend for the authenticated gateway. Jobs never receive registry credentials."""
import base64
import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import time

MAX_ARCHIVE = 256 * 1024**2
MEDIA = "application/vnd.oci.image."
BRANCH = "refs/heads/main"


class Conflict(Exception):
    pass


def authorize(claims, rules, registry, checksum):
    """Envoy checks the signature. Bind the audience to this exact upload."""
    repo = claims["repository"]
    sha = claims["sha"]
    if not (claims["iss"] == f"https://{registry}/api/actions"
            and claims["aud"] == "publish-" + checksum
            and claims["exp"] > time.time()
            and claims["ref"] == BRANCH and claims["ref_type"] == "branch"
            and claims["sub"] == f"repo:{repo}:ref:{BRANCH}"
            and re.fullmatch("[0-9a-f]{40}", sha)):
        raise PermissionError
    for rule in rules:
        workflow = rule["workflow"]
        image = rule["image"]
        if (claims["workflow_ref"] == f"{workflow}@{BRANCH}"
                and workflow.startswith(repo + "/.forgejo/workflows/")
                and re.fullmatch(r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*", image)
                and (claims["event_name"] == "schedule" or
                     (claims["event_name"] == "workflow_dispatch" and claims["actor"] == rule["actor"]))):
            return f"{registry}/{image}", sha, f"https://{registry}/{repo}"
    raise PermissionError


def read_image(archive, layout, sha, source):
    # Accept only local, regular files in a flat OCI layout. No tar extraction,
    # layer unpacking, user-selected registry, external URLs or executable hooks.
    blobs = layout / "blobs/sha256"
    blobs.mkdir(parents=True)
    seen = set()
    with tarfile.open(archive, "r:") as tar:
        for entry in tar:
            name = entry.name
            if (not entry.isfile() or entry.sparse is not None or name in seen or len(seen) >= 36
                    or not re.fullmatch(r"index\.json|oci-layout|blobs/sha256/[0-9a-f]{64}", name)
                    or not 0 < entry.size <= MAX_ARCHIVE):
                raise ValueError
            seen.add(name)
            content = tar.extractfile(entry).read()
            if name.startswith("blobs/") and name != "blobs/sha256/" + hashlib.sha256(content).hexdigest():
                raise ValueError
            (layout / name).write_bytes(content)

    def blob(desc, kind):
        digest = desc["digest"]
        if (desc["mediaType"] != MEDIA + kind or not re.fullmatch("sha256:[0-9a-f]{64}", digest)
                or "urls" in desc or "data" in desc):
            raise ValueError
        path = blobs / digest[7:]
        if not path.is_file() or path.stat().st_size != desc["size"]:
            raise ValueError
        return path

    if json.loads((layout / "oci-layout").read_bytes()) != {"imageLayoutVersion": "1.0.0"}:
        raise ValueError
    descriptor, = json.loads((layout / "index.json").read_bytes())["manifests"]
    manifest = json.loads(blob(descriptor, "manifest.v1+json").read_bytes())
    if (manifest["schemaVersion"] != 2 or manifest["mediaType"] != MEDIA + "manifest.v1+json"
            or "subject" in manifest or not 1 <= len(manifest["layers"]) <= 32):
        raise ValueError
    for layer in manifest["layers"]:
        blob(layer, "layer.v1.tar+gzip")
    config = json.loads(blob(manifest["config"], "config.v1+json").read_bytes())
    labels = config["config"]["Labels"]
    version = labels["org.opencontainers.image.version"]
    if (config["os"] != "linux" or config["architecture"] != "amd64"
            or labels["org.opencontainers.image.revision"] != sha
            or labels["org.opencontainers.image.source"] != source
            or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+", version) or len(version) > 128):
        raise ValueError
    return descriptor["digest"], version


def crane(*args, lookup=False):
    result = subprocess.run(["crane", *args], capture_output=True, text=True, timeout=150)
    if result.returncode:
        if (lookup and re.search(r"\b(MANIFEST_UNKNOWN|NAME_UNKNOWN)\b", result.stderr)
                and not re.search(r"UNAUTHORIZED|DENIED|TOOMANYREQUESTS", result.stderr)):
            return None
        raise RuntimeError(args[0])
    return result.stdout.strip()


def promote(layout, repo, sha, version, digest):
    revision = f"{repo}:sha-{sha}"
    candidate = f"{repo}:{version}"
    pinned = f"{repo}@{digest}"

    def exists(tag):
        current = crane("digest", tag, lookup=True)
        if current is not None and current != digest:
            raise Conflict
        return current is not None

    # Refuse a conflicting candidate before writing either tag. The single
    # serialized publisher also rechecks immediately before each write.
    exists(candidate)
    if not exists(revision):
        crane("push", str(layout), revision)
    if crane("digest", revision) != digest:
        raise Conflict
    crane("validate", "--remote", pinned)
    if not exists(candidate):
        crane("tag", pinned, version)
    if crane("digest", candidate) != digest or crane("digest", revision) != digest:
        raise Conflict
    return {"digest": digest, "version": version, "revision": sha}


class Upload(BaseHTTPRequestHandler):
    timeout = 60

    def log_message(self, *args):
        pass

    def do_POST(self):
        status = 400
        result = {}
        try:
            if self.path != "/v1/publish" or self.headers.get("Transfer-Encoding"):
                raise ValueError
            encoded, = self.headers.get_all("x-verified-claims") or []
            claims = json.loads(base64.urlsafe_b64decode(encoded + "==="))
            checksum, = self.headers.get_all("x-archive-sha256") or []
            length = int(self.headers["Content-Length"])
            if not re.fullmatch("[0-9a-f]{64}", checksum) or not 0 < length <= MAX_ARCHIVE:
                raise ValueError
            repo, sha, source = authorize(claims, self.server.rules, self.server.registry, checksum)
            with tempfile.TemporaryDirectory() as tmp:
                archive = Path(tmp) / "upload.tar"
                layout = Path(tmp) / "layout"
                body = self.rfile.read(length)
                if len(body) != length or hashlib.sha256(body).hexdigest() != checksum:
                    raise ValueError
                archive.write_bytes(body)
                del body
                digest, version = read_image(archive, layout, sha, source)
                result = promote(layout, repo, sha, version, digest)
                status = 200
        except PermissionError:
            status = 403
        except Conflict:
            status = 409
        except (ValueError, TypeError, KeyError, AttributeError, tarfile.TarError, FileNotFoundError):
            status = 400
        except (RuntimeError, OSError, subprocess.SubprocessError):
            status = 502
        print(f"publication status {status}", flush=True)
        response = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)


if __name__ == "__main__":
    # Listen only behind the JWT verifier. Serialize the complete check/push/tag
    # transaction, including concurrent retries for the same version.
    with HTTPServer(("127.0.0.1", 9001), Upload) as service:
        service.registry = os.environ["REGISTRY"]
        service.rules = json.loads(Path("/auth/rules.json").read_bytes())
        if not service.rules:
            raise ValueError("Missing workflow policy")
        service.serve_forever()
