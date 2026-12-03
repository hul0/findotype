"""Unit tests for symptom parsing, HPO importing, and phenotype-to-disease matching."""

import tempfile
import unittest
from pathlib import Path

from findotype.services.ontology_service import Findotype


class TestPhenotypeMatching(unittest.TestCase):
    """Test suite for clinical symptom parsing and disease matching."""

    @classmethod
    def setUpClass(cls):
        cls.doid_fixture = Path(__file__).parent / "fixtures" / "sample_doid.json"
        cls.temp_db_file = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        cls.db_path = Path(cls.temp_db_file.name)

        cls.engine = Findotype(db_path=cls.db_path)
        cls.engine.import_doid(cls.doid_fixture, include_obsolete=False)

    @classmethod
    def tearDownClass(cls):
        cls.engine.close()
        if cls.db_path.exists():
            cls.db_path.unlink()
            for extra in [f"{cls.db_path}-wal", f"{cls.db_path}-shm"]:
                if Path(extra).exists():
                    Path(extra).unlink()

    def test_extract_symptoms_natural_language(self):
        query = "I have fever, cough, nausea"
        symptoms = self.engine.extract_symptoms(query)
        # Note: in sample_doid, we have terms or we parse candidate tokens
        self.assertIsInstance(symptoms, list)

    def test_match_phenotypes_query(self):
        # In sample fixture: DOID:399 (tuberculosis) has definition mentioning Mycobacterium tuberculosis
        # and DOID:0001816 (angiosarcoma) has relationship to CHEBI:15365
        results = self.engine.match_phenotypes("Mycobacterium tuberculosis", limit=5)
        self.assertIsInstance(results, list)
        if results:
            self.assertGreater(results[0].match_percentage, 0.0)
            self.assertLessEqual(results[0].match_percentage, 100.0)
            self.assertEqual(results[0].disease_id, "DOID:399")

    def test_empty_symptom_match(self):
        results = self.engine.match_phenotypes("")
        self.assertEqual(results, [])

    def test_negated_symptom_parsing_and_penalization(self):
        # Insert two synthetic HP symptom terms and two diseases to verify negation penalization
        conn = self.engine.connection
        conn.executemany(
            "INSERT OR IGNORE INTO entities (id, uri, name, namespace, entity_type, is_obsolete) VALUES (?, ?, ?, ?, 'CLASS', 0);",
            [
                ("HP:9990001", "http://purl.obolibrary.org/obo/HP_9990001", "testfever", "HP"),
                ("HP:9990002", "http://purl.obolibrary.org/obo/HP_9990002", "testrash", "HP"),
                ("DOID:9990001", "http://purl.obolibrary.org/obo/DOID_9990001", "test disease clean", "DOID"),
                ("DOID:9990002", "http://purl.obolibrary.org/obo/DOID_9990002", "test disease rashy", "DOID"),
            ],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO relationships (subject_id, predicate_id, predicate_label, object_id) VALUES (?, 'has_symptom', 'has_symptom', ?);",
            [
                ("DOID:9990001", "HP:9990001"),
                ("DOID:9990002", "HP:9990001"),
                ("DOID:9990002", "HP:9990002"),
            ],
        )
        conn.commit()
        self.engine._symptom_parser = None

        extracted = self.engine.extract_symptoms("testfever, no testrash")
        self.assertEqual(len(extracted), 2)
        by_name = {s.matched_term_name: s for s in extracted}
        self.assertFalse(by_name["testfever"].negated)
        self.assertTrue(by_name["testrash"].negated)

        results = self.engine.match_phenotypes("testfever, no testrash", limit=5)
        self.assertGreaterEqual(len(results), 2)
        self.assertEqual(results[0].disease_id, "DOID:9990001")
        self.assertEqual(results[0].excluded_phenotypes, [])
        rashy = next(r for r in results if r.disease_id == "DOID:9990002")
        self.assertEqual(len(rashy.excluded_phenotypes), 1)
        self.assertLess(rashy.score, results[0].score)


if __name__ == "__main__":
    unittest.main()
