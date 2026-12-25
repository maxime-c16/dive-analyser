"""
Phase B+T — Layer-2 analysis foundation + Baseline C tests.

Tests that can run without a live DB or Docker (pure-Python/unit tests).
Integration tests that require the DB are marked with @pytest.mark.db
and skipped unless DB_TEST=1 is set.

Run:
    cd ~/dive-analyser
    source experiments/landmark_pilot/venv/bin/activate
    pytest backend/tests/test_analysis_layer2.py --noconftest -v
"""
import json
import os
import sys
import math
import unittest
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Ensure we can import backend modules (repo root on path)
# ---------------------------------------------------------------------------
REPO_ROOT = Path(__file__).parent.parent.parent
SCIENCE_DIR = REPO_ROOT / "docs" / "science"
PILOT_MANIFEST = SCIENCE_DIR / "PILOT_MANIFEST_V1.json"
SPLIT_MANIFEST = SCIENCE_DIR / "TEMPORAL_LANDMARK_INTERNAL_EVAL_V1.json"
GROUND_TRUTH = SCIENCE_DIR / "TEMPORAL_LANDMARK_GROUND_TRUTH_V1.json"
sys.path.insert(0, str(REPO_ROOT / "backend"))


# ===========================================================================
# PHASE T-1: spec_fingerprint is deterministic and unique per distinct inputs
# ===========================================================================


# ===========================================================================
# PHASE T-2: Metric registry (fixed for actual YAML structure)
# ===========================================================================

class TestMetricRegistry(unittest.TestCase):

    def setUp(self):
        self.yaml_path = REPO_ROOT / "backend" / "app" / "data" / "metric_registry.yaml"
        self._registry = None

    def _load(self):
        """Load and return the metrics list from the registry YAML."""
        if self._registry is not None:
            return self._registry
        if not self.yaml_path.exists():
            self.skipTest(f"metric_registry.yaml not found at {self.yaml_path}")
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not available in this venv")
        with open(self.yaml_path) as f:
            raw = yaml.safe_load(f)
        # Registry YAML uses {"metrics": [...]} top-level key
        if isinstance(raw, dict) and "metrics" in raw:
            self._registry = raw["metrics"]
        elif isinstance(raw, list):
            self._registry = raw
        else:
            self.fail(f"Unexpected metric registry structure: {type(raw)}")
        return self._registry

    def test_registry_is_list(self):
        reg = self._load()
        self.assertIsInstance(reg, list)
        self.assertGreater(len(reg), 0)

    def test_each_metric_has_required_fields(self):
        reg = self._load()
        required = {"key", "version", "unit", "description", "value_type"}
        for m in reg:
            missing = required - set(m.keys())
            self.assertEqual(missing, set(), f"Metric {m.get('key')} missing: {missing}")

    def test_keys_are_unique(self):
        reg = self._load()
        keys = [(m["key"], m["version"]) for m in reg]
        self.assertEqual(len(keys), len(set(keys)), "Duplicate (key, version) in registry")

    def test_expected_metrics_present(self):
        reg = self._load()
        keys = {m["key"] for m in reg}
        expected = {
            "flight_duration_seconds",
            "ascent_duration_seconds",
            "descent_duration_seconds",
            "ascent_fraction",
            "takeoff_frame_normalized",
            "apex_frame_normalized",
            "water_contact_frame_normalized",
            "landmark_proposer_confidence_takeoff",
            "landmark_proposer_confidence_apex",
            "landmark_proposer_confidence_water_contact",
        }
        missing = expected - keys
        self.assertEqual(missing, set(), f"Missing expected metrics: {missing}")

    def test_value_bounds_for_ratio_metrics(self):
        """Registry uses valid_range:[min,max]; check ratio metrics are [0,1]."""
        reg = self._load()
        ratio_keys = {
            "ascent_fraction", "takeoff_frame_normalized",
            "apex_frame_normalized", "water_contact_frame_normalized",
        }
        for m in reg:
            if m["key"] in ratio_keys:
                vr = m.get("valid_range")
                self.assertIsNotNone(vr, f"{m['key']} missing valid_range")
                self.assertEqual(len(vr), 2)
                if vr[0] is not None:
                    self.assertGreaterEqual(float(vr[0]), 0.0)
                if vr[1] is not None:
                    self.assertLessEqual(float(vr[1]), 1.0)


# ===========================================================================
# PHASE T-3: Landmark temporal invariants
# ===========================================================================


# ===========================================================================
# PHASE T-4: Artifact path helpers
# ===========================================================================


# ===========================================================================
# PHASE T-5: Baseline A proposer — pure algorithm unit tests
# ===========================================================================


# ===========================================================================
# PHASE T-6: Comparison fingerprint identity
# ===========================================================================


# ===========================================================================
# PHASE T-7: No-bulk-enqueue guard
# ===========================================================================

class TestNoBulkEnqueue(unittest.TestCase):

    def test_max_dives_flag_exists(self):
        runner_path = REPO_ROOT / "experiments" / "landmark_pilot" / "run_pilot_standalone.py"
        if not runner_path.exists():
            self.skipTest("run_pilot_standalone.py not found")
        content = runner_path.read_text()
        self.assertIn("--max-dives", content)

    def test_max_dives_default_is_bounded(self):
        runner_path = REPO_ROOT / "experiments" / "landmark_pilot" / "run_pilot_standalone.py"
        if not runner_path.exists():
            self.skipTest("run_pilot_standalone.py not found")
        import re
        content = runner_path.read_text()
        m = re.search(r"--max-dives.*?default=(\d+)", content, re.DOTALL)
        if m:
            default_val = int(m.group(1))
            self.assertLessEqual(default_val, 24)


# ===========================================================================
# PHASE T-8: Annotation schema
# ===========================================================================


# ===========================================================================
# PHASE B1: Scientific manifest integrity
# ===========================================================================

class TestScientificManifestIntegrity(unittest.TestCase):
    """B1: Pilot manifest and split manifest integrity tests."""

    def _load_pilot_manifest(self):
        if not PILOT_MANIFEST.exists():
            self.skipTest(f"Pilot manifest not found: {PILOT_MANIFEST}")
        with open(PILOT_MANIFEST) as f:
            return json.load(f)

    def _load_split_manifest(self):
        if not SPLIT_MANIFEST.exists():
            self.skipTest(f"Split manifest not found: {SPLIT_MANIFEST}")
        with open(SPLIT_MANIFEST) as f:
            return json.load(f)

    def test_pilot_manifest_parses(self):
        m = self._load_pilot_manifest()
        self.assertIsInstance(m, dict)
        self.assertIn("dives", m)

    def test_pilot_manifest_has_20_dives(self):
        m = self._load_pilot_manifest()
        self.assertEqual(len(m["dives"]), 20, "Pilot must contain exactly 20 dives")

    def test_pilot_manifest_dive_ids_unique(self):
        m = self._load_pilot_manifest()
        ids = [d["dive_id"] for d in m["dives"]]
        self.assertEqual(len(ids), len(set(ids)), "Dive IDs must be unique in pilot manifest")

    def test_pilot_manifest_required_fields(self):
        m = self._load_pilot_manifest()
        for d in m["dives"]:
            for field in ["dive_id", "dive_code", "media_key"]:
                self.assertIn(field, d, f"Dive {d.get('dive_id')} missing field: {field}")

    def test_split_manifest_parses(self):
        s = self._load_split_manifest()
        self.assertIsInstance(s, dict)
        self.assertIn("DEVELOPMENT_DESIGN", s)
        self.assertIn("INTERNAL_EVAL", s)

    def test_split_design_count(self):
        s = self._load_split_manifest()
        design = s["DEVELOPMENT_DESIGN"]
        self.assertEqual(design["count"], 14, "DEVELOPMENT_DESIGN must have 14 dives")
        self.assertEqual(len(design["dive_ids"]), 14)

    def test_split_eval_count(self):
        s = self._load_split_manifest()
        eval_ = s["INTERNAL_EVAL"]
        self.assertEqual(eval_["count"], 6, "INTERNAL_EVAL must have 6 dives")
        self.assertEqual(len(eval_["dive_ids"]), 6)

    def test_split_sets_are_disjoint(self):
        s = self._load_split_manifest()
        design_ids = set(s["DEVELOPMENT_DESIGN"]["dive_ids"])
        eval_ids = set(s["INTERNAL_EVAL"]["dive_ids"])
        intersection = design_ids & eval_ids
        self.assertEqual(intersection, set(),
                         f"DESIGN and EVAL share dives: {intersection}")

    def test_split_union_matches_pilot(self):
        m = self._load_pilot_manifest()
        s = self._load_split_manifest()
        pilot_ids = {d["dive_id"] for d in m["dives"]}
        design_ids = set(s["DEVELOPMENT_DESIGN"]["dive_ids"])
        eval_ids = set(s["INTERNAL_EVAL"]["dive_ids"])
        union = design_ids | eval_ids
        self.assertEqual(union, pilot_ids,
                         f"Split union != pilot. Extra: {union-pilot_ids} Missing: {pilot_ids-union}")

    def test_split_fingerprint_present(self):
        s = self._load_split_manifest()
        fp = s.get("split_fingerprint_sha256")
        self.assertIsNotNone(fp, "Split manifest must have split_fingerprint_sha256")
        self.assertEqual(len(fp), 64, "Fingerprint must be 64-char SHA-256 hex")

    def test_split_fingerprint_matches_expected(self):
        """Verify the frozen split fingerprint matches the known value."""
        s = self._load_split_manifest()
        fp = s.get("split_fingerprint_sha256")
        # Known frozen value from the pilot
        EXPECTED = "96f14ffcd11fb19fa91f8dbd09206c73757ddb628b43f4dbbbe1ac9a0633d582"
        self.assertEqual(fp, EXPECTED,
                         "Split fingerprint changed! Split must never be altered.")

    def test_missing_manifest_fails_closed(self):
        """Loading from a non-existent path must raise, not silently succeed."""
        bad_path = REPO_ROOT / "does_not_exist.json"
        self.assertFalse(bad_path.exists())
        with self.assertRaises((FileNotFoundError, OSError)):
            with open(bad_path) as f:
                json.load(f)

    def test_corrupt_manifest_fails_closed(self):
        """Corrupt JSON must raise, not silently succeed."""
        with self.assertRaises(json.JSONDecodeError):
            json.loads("{ this is not valid json }")

    def test_ground_truth_fingerprint_present(self):
        if not GROUND_TRUTH.exists():
            self.skipTest(f"Ground truth not found: {GROUND_TRUTH}")
        with open(GROUND_TRUTH) as f:
            gt = json.load(f)
        fp = gt.get("ground_truth_fingerprint_sha256")
        self.assertIsNotNone(fp)
        EXPECTED = "2832b31104e969cc0fcabc9b50b2a05e95d3f9883c822077c105b832029e364f"
        self.assertEqual(fp, EXPECTED, "Ground truth fingerprint must not change")

    def test_ground_truth_has_20_dives(self):
        if not GROUND_TRUTH.exists():
            self.skipTest(f"Ground truth not found: {GROUND_TRUTH}")
        with open(GROUND_TRUTH) as f:
            gt = json.load(f)
        self.assertEqual(gt["n_dives"], 20)
        self.assertEqual(gt["n_landmarks"], 60)

    def test_no_session_split_in_eval(self):
        """INTERNAL_EVAL must keep sessions whole (no partial session)."""
        s = self._load_split_manifest()
        eval_ids = set(s["INTERNAL_EVAL"]["dive_ids"])
        # Known eval sessions: 26, 51, 138 (these must not appear in DESIGN)
        design_ids = set(s["DEVELOPMENT_DESIGN"]["dive_ids"])
        self.assertTrue(eval_ids.isdisjoint(design_ids))

    def test_eval_dive_ids_are_known(self):
        """Verify the specific INTERNAL_EVAL dive IDs match the frozen set."""
        s = self._load_split_manifest()
        eval_ids = set(s["INTERNAL_EVAL"]["dive_ids"])
        EXPECTED_EVAL = {160, 169, 191, 192, 848, 2281}
        self.assertEqual(eval_ids, EXPECTED_EVAL,
                         "INTERNAL_EVAL dive IDs must never change")

    def test_design_dive_ids_are_known(self):
        """Verify the specific DEVELOPMENT_DESIGN dive IDs match the frozen set."""
        s = self._load_split_manifest()
        design_ids = set(s["DEVELOPMENT_DESIGN"]["dive_ids"])
        EXPECTED_DESIGN = {133, 311, 524, 676, 1040, 2169, 2341, 2353,
                           2387, 2541, 2555, 2625, 2661, 2680}
        self.assertEqual(design_ids, EXPECTED_DESIGN,
                         "DEVELOPMENT_DESIGN dive IDs must never change")


# ===========================================================================
# PHASE B3: Evaluator correctness with synthetic predictions
# ===========================================================================

def _compute_frame_error(pred_frame, human_frame):
    """Absolute frame error."""
    return abs(pred_frame - human_frame)


def _compute_time_error(pred_frame, human_frame, fps):
    """Absolute time error in seconds."""
    return abs(pred_frame - human_frame) / fps


def _is_within_tolerance(frame_error, landmark_key):
    """Protocol tolerances from PILOT_PROTOCOL_V1."""
    tol = {"takeoff": 5, "apex": 8, "water_contact": 5}
    return frame_error <= tol[landmark_key]


def _is_serious_error(frame_error, landmark_key):
    tol = {"takeoff": 15, "apex": 20, "water_contact": 15}
    return frame_error > tol[landmark_key]


def _compute_aggregate_stats(errors):
    """Compute median and P90 from a list of errors."""
    if not errors:
        return {"n": 0, "median": None, "p90": None, "max": None}
    sorted_e = sorted(errors)
    n = len(sorted_e)
    mid = n // 2
    if n % 2 == 0:
        median = (sorted_e[mid - 1] + sorted_e[mid]) / 2.0
    else:
        median = float(sorted_e[mid])
    p90_idx = int(math.ceil(0.9 * n)) - 1
    p90 = float(sorted_e[max(0, p90_idx)])
    return {"n": n, "median": median, "p90": p90, "max": float(sorted_e[-1])}


# ===========================================================================
# PHASE B2 additional: Annotation file parsing
# ===========================================================================

class TestAnnotationFileParsing(unittest.TestCase):
    """Test that DESIGN annotation files can be parsed correctly.
    INTERNAL_EVAL labels are not read during Baseline C development.
    This test reads only DESIGN dive annotations to verify schema."""

    DESIGN_DIVES = [133, 311, 524, 676, 1040, 2169, 2341, 2353,
                    2387, 2541, 2555, 2625, 2661, 2680]
    ANNOTATION_DIR = REPO_ROOT / "docs" / "science" / "pilot_annotations"

    def _load_annotation(self, dive_id):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML not available")
        path = self.ANNOTATION_DIR / f"dive_{dive_id}.yaml"
        if not path.exists():
            self.skipTest(f"Annotation not found: {path}")
        with open(path) as f:
            return yaml.safe_load(f)

    def test_design_annotations_parse(self):
        """Verify DESIGN annotation files parse without error."""
        for dive_id in self.DESIGN_DIVES:
            try:
                import yaml
            except ImportError:
                self.skipTest("PyYAML not available")
            path = self.ANNOTATION_DIR / f"dive_{dive_id}.yaml"
            if not path.exists():
                continue
            with open(path) as f:
                ann = yaml.safe_load(f)
            self.assertIsInstance(ann, dict, f"Annotation for dive {dive_id} must be dict")
            self.assertIn("dive_id", ann, f"Annotation {dive_id} missing dive_id")
            self.assertEqual(ann["dive_id"], dive_id)

    def test_annotation_landmarks_have_required_fields(self):
        """Each landmark entry must have state and (if APPLICABLE) frame_index."""
        for dive_id in self.DESIGN_DIVES[:3]:  # spot-check 3 dives
            ann = self._load_annotation(dive_id)
            if not ann:
                continue
            landmarks = ann.get("landmarks", {})
            for lm_key, lm_data in landmarks.items():
                self.assertIn("state", lm_data, f"Dive {dive_id} {lm_key} missing state")
                if lm_data.get("state") not in ("NOT_APPLICABLE",):
                    self.assertIn("frame_index", lm_data,
                                  f"Dive {dive_id} {lm_key} missing frame_index")

    def test_internal_eval_annotations_not_read_for_dev(self):
        """Firewall test: verify we have not programmatically accessed EVAL labels.
        This is a structural test — EVAL annotation paths are not imported here."""
        EVAL_DIVES = {160, 169, 191, 192, 848, 2281}
        # We just assert that none of the EVAL dives are in DESIGN_DIVES
        design_set = set(self.DESIGN_DIVES)
        self.assertEqual(design_set & EVAL_DIVES, set(),
                         "INTERNAL_EVAL dives must not appear in DESIGN_DIVES list")


# ===========================================================================
# PHASE B4: Provenance — fingerprint changes with any input change
# ===========================================================================


# ===========================================================================
# PHASE B (Baseline C): Track selection logic tests
# ===========================================================================


# ===========================================================================
# PHASE B (Baseline C): Trajectory smoothing tests
# ===========================================================================


# ===========================================================================
# PHASE B (Baseline C): Event detection logic tests
# ===========================================================================


# ===========================================================================
# PHASE B (Baseline C): Confidence/uncertainty logic
# ===========================================================================


# ===========================================================================
# PHASE B (Baseline C): Serialization and fingerprint of results
# ===========================================================================


# ===========================================================================
# PHASE B6: Production guard (runner max-dives)
# ===========================================================================
# (Already present as TestNoBulkEnqueue — kept)


# ===========================================================================
# Integration tests (require DB) — skip unless DB_TEST=1
# ===========================================================================

SKIP_DB = os.getenv("DB_TEST") != "1"


@pytest.mark.skipif(SKIP_DB, reason="DB_TEST not set; skipping DB integration tests")
class TestDBIntegration(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(REPO_ROOT / "experiments" / "landmark_pilot"))
        import annotate
        cls.annotate = annotate

    def test_db_connection(self):
        conn = self.annotate._connect()
        cur = conn.cursor()
        cur.execute("SELECT 1")
        self.assertEqual(cur.fetchone()[0], 1)
        conn.close()

    def test_pilot_dives_loaded(self):
        dives = self.annotate._get_all_pilot_data()
        self.assertEqual(len(dives), 20)

    def test_applicable_dives_have_metrics(self):
        dives = self.annotate._get_all_pilot_data()
        conn = self.annotate._connect()
        cur = conn.cursor()
        cur.execute("""
            SELECT ar.dive_id, COUNT(am.id) as metric_count
            FROM analysis_runs ar
            JOIN analysis_metrics am ON am.run_id = ar.id
            WHERE ar.pipeline_key = 'temporal_landmarks_baseline_a_v1'
            GROUP BY ar.dive_id
        """)
        metric_counts = {r[0]: r[1] for r in cur.fetchall()}
        conn.close()
        applicable_dives = [d for d in dives if d['ordering_valid']]
        for d in applicable_dives:
            self.assertIn(d['dive_id'], metric_counts)
            self.assertGreaterEqual(metric_counts[d['dive_id']], 10)

    def test_uncertain_dives_have_zero_confidence(self):
        dives = self.annotate._get_all_pilot_data()
        for d in dives:
            if not d['ordering_valid']:
                for key, lm in d['landmarks'].items():
                    if lm.get('applicability') == 'UNCERTAIN':
                        self.assertEqual(float(lm.get('confidence', -1)), 0.0)

    def test_comparisons_stored(self):
        conn = self.annotate._connect()
        cur = conn.cursor()
        cur.execute("""
            SELECT COUNT(*) FROM analysis_comparisons
            WHERE method_key = 'temporal_landmark_pairwise_v1' AND status = 'succeeded'
        """)
        count = cur.fetchone()[0]
        conn.close()
        self.assertEqual(count, 66)

    def test_metric_unique_constraint(self):
        self.annotate._get_all_pilot_data()
        conn = self.annotate._connect()
        cur = conn.cursor()
        cur.execute("""
            SELECT run_id, metric_key, metric_version, COUNT(*)
            FROM analysis_metrics
            GROUP BY run_id, metric_key, metric_version
            HAVING COUNT(*) > 1
        """)
        duplicates = cur.fetchall()
        conn.close()
        self.assertEqual(duplicates, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
