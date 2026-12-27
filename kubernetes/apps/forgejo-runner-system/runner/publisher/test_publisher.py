"""Run with python3 -B -m unittest discover -s <publisher directory>."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

import publisher


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.registry = "registry.example"
        self.repo = "example/demo"
        self.sum = "b" * 64
        self.sha = "a" * 40
        self.version = "v1.0.0-rc.1"
        self.source = "https://" + self.registry + "/" + self.repo
        self.workflow = self.repo + "/.forgejo/workflows/check.yaml"
        self.rule = dict(workflow=self.workflow, actor="owner", image=self.repo)
        self.claims = dict(iss="https://" + self.registry + "/api/actions", exp=time.time() + 60,
                           sub=f"repo:{self.repo}:ref:refs/heads/main", repository=self.repo,
                           ref="refs/heads/main", ref_type="branch", sha=self.sha,
                           workflow_ref=self.workflow + "@refs/heads/main",
                           event_name="workflow_dispatch", actor="owner", aud="publish-" + self.sum)

    def test_mapping_and_release_events(self):
        result = (self.registry + "/" + self.repo, self.sha, self.source)
        for diff in ({}, {"event_name": "schedule", "actor": "scheduler"}):
            self.assertEqual(result, publisher.authorize({**self.claims, **diff}, [self.rule],
                                                        self.registry, self.sum))
        for key in self.claims:
            with self.subTest(key=key), self.assertRaises(PermissionError):
                publisher.authorize({**self.claims, key: 0 if key == "exp" else "other"},
                                    [self.rule], self.registry, self.sum)
        for change in (dict(image="other.example/owner/project"), dict(workflow="unlisted")):
            with self.assertRaises(PermissionError):
                publisher.authorize(self.claims, [{**self.rule, **change}], self.registry, self.sum)
        with self.assertRaises(PermissionError):
            publisher.authorize(self.claims, [self.rule], self.registry, "c" * 64)

    def test_only_bound_image_metadata_and_regular_files(self):
        labels = {"org.opencontainers.image.version": self.version,
                  "org.opencontainers.image.source": self.source,
                  "org.opencontainers.image.revision": self.sha}

        def check(change=None, extra=None):
            files = {"oci-layout": b'{"imageLayoutVersion":"1.0.0"}'}

            def blob(data, kind):
                raw = json.dumps(data).encode()
                digest = hashlib.sha256(raw).hexdigest()
                files["blobs/sha256/" + digest] = raw
                return dict(mediaType=publisher.MEDIA + kind, digest="sha256:" + digest, size=len(raw))

            config = dict(architecture="amd64", os="linux", config={"Labels": {**labels, **(change or {})}})
            manifest = blob(dict(schemaVersion=2, mediaType=publisher.MEDIA + "manifest.v1+json",
                                 config=blob(config, "config.v1+json"),
                                 layers=[blob("fixture", "layer.v1.tar+gzip")]), "manifest.v1+json")
            files["index.json"] = json.dumps({"manifests": [manifest]}).encode()
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "image.tar"
                with tarfile.open(path, "w") as archive:
                    for name, data in files.items():
                        entry = tarfile.TarInfo(name)
                        entry.size = len(data)
                        archive.addfile(entry, io.BytesIO(data))
                    if extra:
                        archive.addfile(extra)
                self.assertEqual(publisher.read_image(path, Path(tmp) / "layout", self.sha, self.source),
                                 (manifest["digest"], self.version))

        check()
        for label in labels:
            with self.assertRaises(ValueError):
                check({label: "other"})
        link = tarfile.TarInfo("blobs/sha256/" + "d" * 64)
        link.type = tarfile.SYMTYPE
        for entry in (link, tarfile.TarInfo("../bad"), tarfile.TarInfo("index.json")):
            with self.assertRaises(ValueError):
                check(extra=entry)

    def test_no_replacement_and_safe_repeat(self):
        digest = "sha256:" + self.sum
        args = (Path("layout"), "registry.example/example/demo", self.sha, self.version, digest)
        for lookups in (["other"], [None, "other"], [None, digest, digest, "", "other"],
                        [None, digest, digest, RuntimeError()]):
            with patch("publisher.crane", side_effect=lookups) as tool:
                with self.assertRaises((publisher.Conflict, RuntimeError)):
                    publisher.promote(*args)
                self.assertFalse({"push", "tag"}.intersection(c.args[0] for c in tool.call_args_list))
        with patch("publisher.crane", return_value=digest) as tool:
            self.assertEqual(publisher.promote(*args)["digest"], digest)
            self.assertEqual(set(c.args[0] for c in tool.call_args_list), {"validate", "digest"})

    def test_only_a_confirmed_miss_permits_creation(self):
        with patch("publisher.subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stderr = "MANIFEST_UNKNOWN"
            self.assertIsNone(publisher.crane("digest", "example", lookup=True))
            for message in ("connection failed", "DENIED MANIFEST_UNKNOWN", "TOOMANYREQUESTS"):
                run.return_value.stderr = message
                with self.assertRaises(RuntimeError):
                    publisher.crane("digest", "example", lookup=True)
