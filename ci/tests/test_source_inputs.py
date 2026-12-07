import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location(
    'source_inputs', Path(__file__).resolve().parents[1] / 'check-source-inputs.py',
)
source_inputs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(source_inputs)


class SourceInputTests(unittest.TestCase):
    def test_runtime_inputs_and_source_paths(self):
        for path in ('media/dive.mov', 'runs/experiment/result.csv', 'models/weights.pt',
                     'model.safetensors', 'frontend/.env.local', 'ops/sync.env', '.env'):
            with self.subTest(path=path):
                self.assertTrue(source_inputs.is_runtime_input(path))
        for path in ('frontend/.env.example', 'ops/sync.env.example', 'backend/app/media.py',
                     'backend/app/services/runs/state.py'):
            with self.subTest(path=path):
                self.assertFalse(source_inputs.is_runtime_input(path))
