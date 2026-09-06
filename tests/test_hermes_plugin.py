import importlib.util
import tempfile
import unittest
from pathlib import Path

from scripts.canon_archive import CanonArchive


def load_plugin():
    path = Path(__file__).parents[1] / "__init__.py"
    spec = importlib.util.spec_from_file_location("canon_plugin", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeContext:
    def __init__(self, state_path):
        self.state_path = state_path
        self.hooks = {}

    def get_config(self, key, default=None):
        return str(self.state_path) if key == "state_path" else default

    def register_hook(self, name, callback):
        self.hooks[name] = callback


class HermesPluginTests(unittest.TestCase):
    def test_pre_tool_gate_requires_skill_view(self):
        with tempfile.TemporaryDirectory() as tempdir:
            state = Path(tempdir) / "archive.json"
            archive = CanonArchive(state)
            archive.import_classification({"skills": [{
                "skill_name": "pixel-art",
                "librarian_layer": "seed_bank",
                "description": "Create pixel art sprites",
                "triggers": ["pixel art", "sprite"],
            }]})
            archive.save()

            ctx = FakeContext(state)
            load_plugin().register(ctx)
            preflight = ctx.hooks["pre_llm_call"](
                user_message="make a pixel art sprite", task_id="task-1", session_id="session-1"
            )
            self.assertIn("pixel-art", preflight["context"])

            blocked = ctx.hooks["pre_tool_call"]("terminal", {}, task_id="task-1")
            self.assertEqual(blocked["action"], "block")

            ctx.hooks["post_tool_call"](
                "skill_view", {"name": "pixel-art"}, '{"success": true}', task_id="task-1"
            )
            self.assertIsNone(ctx.hooks["pre_tool_call"]("terminal", {}, task_id="task-1"))


if __name__ == "__main__":
    unittest.main()
