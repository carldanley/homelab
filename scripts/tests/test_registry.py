"""Verify private image discovery without real network access or credentials."""

import hashlib
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch


SOURCE = Path(__file__).resolve().parents[2] / ".github/scripts/registry.py"
spec = importlib.util.spec_from_file_location("registry", SOURCE)
registry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registry)


def index(*platforms):
    body = json.dumps({
        "mediaType": registry.INDEX,
        "manifests": [{"platform": {"os": "linux", "architecture": arch}} for arch in platforms],
    }).encode()
    return body, {"Docker-Content-Digest": "sha256:" + hashlib.sha256(body).hexdigest()}


class TestRegistry(unittest.TestCase):
    def test_only_verified_stable_pin_crosses_into_renovate(self):
        data, headers = index("amd64", "arm64")
        pages = {
            "tags/list?n=100": (
                b'{"tags":["v0.4.9","v0.4.17-preview.1","latest"]}',
                {"Link": '<https://other.invalid/private>; rel="next"'},
            ),
            "tags/list?n=100&last=latest": (
                b'{"tags":["v0.4.10","v0.4.12+secret","v0.4.99\\n"]}', {}
            ),
            "manifests/v0.4.10": (data, headers),
        }
        with patch.object(registry, "read", side_effect=pages.__getitem__):
            pin = registry.latest()
        self.assertEqual(pin, {"version": "v0.4.10", "digest": headers["Docker-Content-Digest"]})
        config = json.dumps(registry.config(pin))
        self.assertNotIn("private", config)
        self.assertNotIn("secret", config)

    def test_preview_only(self):
        with patch.object(registry, "read", return_value=(b'{"tags":["v0.4.1-preview.1"]}', {})):
            self.assertIsNone(registry.latest())

    def test_reject_incomplete_and_mismatched_indexes(self):
        data, _ = index("amd64", "arm64")
        for manifest in (index("amd64"), (data, {"Docker-Content-Digest": "sha256:" + "0" * 64})):
            with patch.object(registry, "read", side_effect=[(b'{"tags":["v1.0.0"]}', {}), manifest]):
                with self.assertRaises(ValueError):
                    registry.latest()


if __name__ == "__main__":
    unittest.main()
