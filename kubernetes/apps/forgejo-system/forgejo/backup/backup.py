"""One Kopia recovery point for both read-only volumes, config and PostgreSQL."""

import datetime as dt
import json
import os
from pathlib import Path
import shutil
import signal
import ssl
import subprocess
import sys
import time
from urllib.request import Request, urlopen


SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
SOURCE = Path("/source")
KOPIA = "/tmp/kopia"
LEASE = "coordination.k8s.io/v1", "leases/forgejo-backup"
SCALE = "apps/v1", "deployments/forgejo/scale"
PODS = "v1", "pods?labelSelector=app.kubernetes.io%2Finstance%3Dforgejo"


def now():
    return dt.datetime.now(dt.timezone.utc)


def api(resource, patch=None):
    group, path = resource
    prefix = "api" if group == "v1" else "apis"
    namespace = (SA / "namespace").read_text().strip()
    url = f"https://kubernetes.default.svc/{prefix}/{group}/namespaces/{namespace}/{path}"
    headers = {"Authorization": "Bearer " + (SA / "token").read_text().strip()}
    request = Request(url, headers=headers)
    if patch is not None:
        request.method = "PATCH"
        request.add_header("Content-Type", "application/merge-patch+json")
        request.data = json.dumps(patch).encode()
    with urlopen(request, context=ssl.create_default_context(cafile=SA / "ca.crt"), timeout=4) as response:
        return json.load(response)


def update(resource, obj, **changes):
    # Do not overwrite a concurrent administrative change.
    version = obj["metadata"]["resourceVersion"]
    api(resource, {"metadata": {"resourceVersion": version}, "spec": changes})


def replicas(scale):
    # Kubernetes omits the zero-valued field in the Scale subresource.
    return scale["spec"].get("replicas", 0)


def resume(owner):
    for attempt in range(5):
        try:
            lease = api(LEASE)
            if lease["spec"].get("holderIdentity") != owner:
                return
            scale = api(SCALE)
            if replicas(scale) == 0:
                update(SCALE, scale, replicas=1)
            update(LEASE, lease, holderIdentity=None, renewTime=None)
            print("Released backup pause")
            return
        except Exception:
            if attempt == 4:
                raise
            time.sleep(2)


def watchdog():
    lease = api(LEASE)["spec"]
    owner = lease.get("holderIdentity")
    if owner:
        started = dt.datetime.fromisoformat(lease["renewTime"])
        if (now() - started).total_seconds() >= lease["leaseDurationSeconds"]:
            print("Recovering from an expired backup pause")
            resume(owner)


def kopia(*args, timeout=60):
    # Do not pass the application database password to the repository tool.
    env = {
        "HOME": "/tmp",
        "KOPIA_CONFIG_PATH": "/tmp/repository.config",
        "KOPIA_CACHE_DIRECTORY": "/tmp/cache",
        "KOPIA_LOG_DIR": "/tmp/logs",
        "KOPIA_CHECK_FOR_UPDATES": "false",
        "KOPIA_PASSWORD": Path("/credentials/KOPIA_PASSWORD").read_text().strip(),
    }
    return subprocess.check_output(
        [KOPIA, *args, "--no-auto-maintenance", "--no-progress"], env=env, timeout=timeout
    )


def capture(offline=False):
    started = time.monotonic()
    # A nonzero exit from either tool must fail the Job.
    sql = str(SOURCE / "database.pgdump")
    timeout = 15 if offline else 180
    subprocess.run(
        ["pg_dump", "--format=custom", "--no-owner", "--no-privileges", "--file", sql],
        check=True, timeout=timeout,
    )
    subprocess.run(
        ["pg_restore", "--file=-", sql], stdout=subprocess.DEVNULL, check=True, timeout=timeout,
    )
    mode = "offline" if offline else "online"
    result = json.loads(kopia(
        "snapshot", "create", str(SOURCE), "--fail-fast", "--json",
        "--description=Forgejo " + mode, timeout=40 if offline else 1200,
    ))
    print(f"{mode} capture {result['id']} finished in {time.monotonic() - started:.2f}s")
    return result["id"]


def verify(snapshot):
    # The create response has a flat summary. Read error counts from the stored manifest.
    catalog = json.loads(kopia("snapshot", "list", "--all", "--json"))
    manifest = next(m for m in catalog if m["id"] == snapshot)
    stats = manifest["stats"]
    if manifest.get("incomplete") or stats["errorCount"] or stats["ignoredErrorCount"]:
        raise RuntimeError("Incomplete Kopia recovery point")
    kopia("snapshot", "verify", snapshot, "--parallel=2", timeout=300)
    print("Verified repository structure")


def nightly():
    # A normal run already warmed the Kopia cache and tested the NAS and database.
    # Bound the start window so the independent watchdog always covers the pause.
    stamp = now()
    if stamp.hour != 7 or stamp.minute >= 45:
        raise RuntimeError("Outside the maintenance window")
    scale, lease = api(SCALE), api(LEASE)
    if replicas(scale) != 1 or lease["spec"].get("holderIdentity"):
        raise RuntimeError("Expected one replica and no outstanding pause")
    owner = os.environ["HOSTNAME"]
    try:
        update(LEASE, lease, holderIdentity=owner, renewTime=stamp.strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
        update(SCALE, scale, replicas=0)
        deadline = time.monotonic() + 40
        # Scale status alone can report zero while the old process is still writing.
        while api(PODS)["items"]:
            if time.monotonic() >= deadline:
                raise TimeoutError("Forgejo did not stop in time")
            time.sleep(0.5)
        recovery_id = capture(offline=True)
        if replicas(api(SCALE)) != 0 or api(PODS)["items"]:
            raise RuntimeError("Forgejo restarted during backup")
        return recovery_id
    finally:
        resume(owner)


def backup():
    os.umask(0o077)
    started = now()
    for path in ["app.ini", "data/ssh/forgejo.ed25519", "data/git/repositories", "packages"]:
        if not os.access(SOURCE / path, os.R_OK):
            raise RuntimeError("Missing or unreadable backup input: " + path)
    if not Path("/backups/kopia-recovery.age").is_file():
        raise RuntimeError("Missing encrypted recovery material")
    shutil.copyfile("/tools/usr/local/bin/kopia", KOPIA)
    os.chmod(KOPIA, 0o700)
    # Explicit connect only. A missing export must never create a new repository.
    kopia("repository", "connect", "filesystem", "--path=/backups/kopia",
          "--override-username=forgejo", "--override-hostname=truenas",
          "--no-enable-actions", "--no-check-for-updates",
          # Soft targets alone let monthly verification fill the 768 MiB tmpfs.
          "--content-cache-size-mb=64", "--content-cache-size-limit-mb=128",
          "--metadata-cache-size-mb=128", "--metadata-cache-size-limit-mb=192")
    verify(capture())
    if started.hour == 7:
        verify(nightly())
    if started.hour == 4:
        percent = 100 if started.day == 1 else 1
        kopia("snapshot", "verify", f"--verify-files-percent={percent}", "--parallel=2", timeout=1800)
        kopia("snapshot", "expire", "--all", "--delete", timeout=120)
        kopia("maintenance", "run", "--full", timeout=900)
        print(f"Verified {percent}% of file contents and ran retention and maintenance")


def terminate(*_):
    raise SystemExit(1)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    {"backup": backup, "watchdog": watchdog}[sys.argv[1]]()
