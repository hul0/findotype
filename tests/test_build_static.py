import json
import sys
import tempfile
import unittest
from pathlib import Path

from findotype.services.ontology_service import Findotype

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from build_static import _shard_for_id, build_static_site


class TestBuildStatic(unittest.TestCase):
    """Verify static site export produces valid assets and JSON bundles."""

    def test_build_static_site_from_fixture(self):
        fixture_path = REPO_ROOT / "tests" / "fixtures" / "sample_doid.json"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "test.db"
            out_dir = tmp_path / "dist"

            with Findotype(db_path=db_path) as engine:
                engine.import_doid(fixture_path)

            summary = build_static_site(db_path=db_path, out_dir=out_dir)

            self.assertGreater(summary["diseases"], 0)
            self.assertTrue((out_dir / "index.html").is_file())
            self.assertTrue((out_dir / "static-api.js").is_file())
            self.assertTrue((out_dir / "openapi.json").is_file())
            self.assertTrue((out_dir / "docs" / "index.html").is_file())

            html = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn('<script src="static-api.js"></script>', html)

            static_js = (out_dir / "static-api.js").read_text(encoding="utf-8")
            self.assertIn("Object.hasOwn(", static_js)
            self.assertIn("NEGATION_PREFIX", static_js)

            stats = json.loads((out_dir / "data" / "stats.json").read_text(encoding="utf-8"))
            self.assertIn("counts", stats)
            self.assertGreater(stats["counts"]["diseases"], 0)

            search_index = json.loads(
                (out_dir / "data" / "search-index.json").read_text(encoding="utf-8")
            )
            self.assertEqual(len(search_index), summary["diseases"])

            first_id = search_index[0][0]
            shard_file = out_dir / "data" / "diseases" / f"{_shard_for_id(first_id)}.json"
            self.assertTrue(shard_file.is_file())
            shard_data = json.loads(shard_file.read_text(encoding="utf-8"))
            self.assertIn(first_id, shard_data)
            self.assertEqual(shard_data[first_id]["id"], first_id)

            pheno_index = json.loads(
                (out_dir / "data" / "phenotype-index.json").read_text(encoding="utf-8")
            )
            self.assertIn("symptoms", pheno_index)
            self.assertIn("diseases", pheno_index)


if __name__ == "__main__":
    unittest.main()
