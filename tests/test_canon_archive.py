import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from scripts.canon_archive import CanonArchive


class CanonArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "archive.json"
        self.archive = CanonArchive(self.path)
        self.archive.import_classification({"skills": [
            {
                "skill_name": "pixel-art",
                "category": "creative",
                "librarian_layer": "archive",
                "description": "Create pixel art and sprites",
                "triggers": ["pixel art", "sprite", "像素画"],
                "uniqueness_score": 0.9,
                "potential_value": 0.8,
            },
            {
                "skill_name": "plan",
                "category": "software-development",
                "librarian_layer": "hot",
                "description": "Plan software work",
                "triggers": ["plan", "roadmap"],
            },
        ]})

    def tearDown(self):
        self.tempdir.cleanup()

    def test_recall_searches_archive_without_loading_it(self):
        result = self.archive.recall("make a pixel art sprite")
        self.assertEqual(result[0]["skill"], "pixel-art")
        self.assertEqual(result[0]["action"], "resurrect")
        self.assertEqual(self.archive.data["skills"]["pixel-art"]["layer"], "archive")

    def test_resurrection_is_observed_and_persisted(self):
        self.archive.resurrect("pixel-art", "make a pixel art sprite")
        record = self.archive.data["skills"]["pixel-art"]
        self.assertEqual(record["layer"], "normal")
        self.assertEqual(record["archive"]["previous_layer"], "archive")
        self.archive.save()
        reloaded = CanonArchive(self.path)
        self.assertEqual(reloaded.data["skills"]["pixel-art"]["layer"], "normal")
        self.assertTrue(any(e["type"] == "resurrect" for e in reloaded.data["events"]))

    def test_missed_opportunity_is_recorded(self):
        missed = self.archive.observe("make a pixel art sprite", selected=[])
        self.assertEqual(missed[0]["skill"], "pixel-art")
        self.assertEqual(self.archive.data["skills"]["pixel-art"]["stats"]["missed_opportunities"], 1)

    def test_preflight_revives_high_confidence_candidate(self):
        result = self.archive.preflight("make a pixel art sprite")
        self.assertIn("pixel-art", result["revived"])
        self.assertEqual(result["candidates"][0]["action"], "load")
        self.assertEqual(self.archive.data["skills"]["pixel-art"]["layer"], "normal")

    def test_isolation_never_resurrects_without_authorization(self):
        self.archive.data["skills"]["plan"]["layer"] = "isolation"
        with self.assertRaises(PermissionError):
            self.archive.resurrect("plan")
        with self.assertRaises(PermissionError):
            self.archive.borrow("plan", "security test")
        self.archive.borrow("plan", "security test", authorized=True)

    def test_reimport_preserves_usage_statistics(self):
        self.archive.borrow("plan", "planning")
        self.archive.import_classification({"skills": [{
            "skill_name": "plan", "librarian_layer": "hot", "description": "updated"
        }]})
        self.assertEqual(self.archive.data["skills"]["plan"]["stats"]["use_count"], 1)

    def test_reimport_does_not_cancel_active_revival(self):
        self.archive.resurrect("pixel-art", "sprite task")
        self.archive.import_classification({"skills": [{
            "skill_name": "pixel-art", "librarian_layer": "archive", "description": "refreshed"
        }]})
        self.assertEqual(self.archive.data["skills"]["pixel-art"]["layer"], "normal")
        self.assertEqual(self.archive.data["skills"]["pixel-art"]["metadata"]["description"], "refreshed")


if __name__ == "__main__":
    unittest.main()
