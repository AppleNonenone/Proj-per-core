import json
import tempfile
import unittest
from pathlib import Path

from persona import load_persona, save_persona_model


class PersonaTests(unittest.TestCase):
    def test_loads_editable_agent_and_eye_settings(self):
        persona = load_persona()

        self.assertEqual(persona.name, "Wheatley")
        self.assertEqual(persona.model, "gemini-4-live")
        self.assertEqual(persona.eye_colors["wake"], (255, 190, 60))
        self.assertEqual(persona.named_eye_colors["blue"], (70, 110, 255))

    def test_saving_model_preserves_other_persona_settings(self):
        source = Path(__file__).with_name("persona.json")
        data = json.loads(source.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "persona.json"
            path.write_text(json.dumps(data), encoding="utf-8")

            save_persona_model("gemini-3.8-live", path)

            updated = load_persona(path)
        self.assertEqual(updated.model, "gemini-3.8-live")
        self.assertEqual(updated.personality_prompt, load_persona().personality_prompt)
        self.assertEqual(updated.eye_colors, load_persona().eye_colors)

    def test_rejects_out_of_range_rgb_values(self):
        data = json.loads(Path(__file__).with_name("persona.json").read_text(encoding="utf-8"))
        data["eye_colors"]["wake"] = [256, 0, 0]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.json"
            path.write_text(json.dumps(data), encoding="utf-8")

            with self.assertRaises(ValueError):
                load_persona(path)


if __name__ == "__main__":
    unittest.main()
