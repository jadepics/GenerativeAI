"""Test di contratti e scrittura isolata (senza API esterne)."""
import json
import tempfile
import unittest
from pathlib import Path

from aippunti.app.foundation import Policy, RunStore, execute, load_request, RequestError


class FoundationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app_dir = Path(self.temp.name) / "aippunti"
        self.materials = self.app_dir / "materials"
        self.results = self.app_dir / "results"
        self.materials.mkdir(parents=True)
        self.material = self.materials / "lezione.mp3"
        self.material.write_bytes(b"mock-only-audio")
        self.policy = Policy(self.app_dir, (self.materials.resolve(),),
                             (self.results.resolve(),), frozenset({".mp3", ".pdf"}))
        self.request_file = self.app_dir / "richiesta.json"

    def write_request(self, **overrides):
        data = {"message": "Genera appunti", "attachments": ["materials/lezione.mp3"],
                "output_dir": "results"}
        data.update(overrides)
        self.request_file.write_text(json.dumps(data), encoding="utf-8")

    def test_request_validates_and_keeps_source_unmodified(self):
        self.write_request()
        original = self.material.read_bytes()
        req = load_request(self.request_file, self.policy)
        self.assertEqual(req.attachments[0].kind, "audio")
        self.assertEqual(self.material.read_bytes(), original)

    def test_rejects_attachment_outside_allowlist(self):
        outside = self.app_dir / "ground_truth.mp3"
        outside.write_bytes(b"private")
        self.write_request(attachments=[str(outside)])
        with self.assertRaises(RequestError):
            load_request(self.request_file, self.policy)

    def test_rejects_output_traversal(self):
        self.write_request(output_dir="../worldbench")
        with self.assertRaises(RequestError):
            load_request(self.request_file, self.policy)

    def test_rejects_missing_sources(self):
        self.write_request(attachments=["materials/non_esistente.mp3"])
        with self.assertRaises(RequestError):
            load_request(self.request_file, self.policy)

    def test_artifacts_never_overwrite(self):
        run = RunStore(self.results)
        artifact = run.save_text("sample.json", "{}", "example")
        self.assertTrue(artifact.exists())
        with self.assertRaises(FileExistsError):
            run.save_text("sample.json", "modified", "example")
        run.finish("failed", {"type": "Test", "message": "Intenzionale"})
        data = json.loads(run.manifest_path.read_text())
        self.assertEqual(len(data["artifacts"]), 1)

    def test_invalid_json_produces_failure_manifest(self):
        self.request_file.write_text("{invalid json", encoding="utf-8")
        manifest, status = execute(self.request_file, self.policy)
        self.assertEqual(status, "failed")
        self.assertTrue(manifest.exists())
        self.assertEqual(json.loads(manifest.read_text())["error"]["type"], "RequestError")

    def test_missing_api_key_is_logged(self):
        self.write_request()
        # Senza config/ e chiave non ci sarà successo; MA la run è tracciata.
        manifest, status = execute(self.request_file, self.policy)
        self.assertEqual(status, "failed")
        self.assertTrue(manifest.exists())
        events = [json.loads(line) for line in (manifest.parent / "events.jsonl").read_text().splitlines()]
        self.assertIn("engine_failed", [event["event"] for event in events])


if __name__ == "__main__":
    unittest.main()
