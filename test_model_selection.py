import unittest
from types import SimpleNamespace

from brain import (
    LIVE_MODEL_CANDIDATES,
    discover_live_models,
    live_session_config,
    pick_model,
)
from persona import load_persona


class ModelSelectionTests(unittest.TestCase):
    def test_discovery_filters_for_live_capable_model_names(self):
        client = SimpleNamespace(models=SimpleNamespace(list=lambda: [
            SimpleNamespace(name="models/gemini-3.8-flash"),
            SimpleNamespace(name="models/gemini-3.8-live"),
            SimpleNamespace(name="publishers/google/models/gemini-live-custom"),
            SimpleNamespace(name="models/gemini-4-live-translate"),
            SimpleNamespace(name="models/gemini-3.5-transcribe-live"),
        ]))

        self.assertEqual(
            discover_live_models(client),
            ["gemini-3.8-live", "gemini-live-custom"],
        )

    def test_selection_prefers_current_live_candidate(self):
        self.assertEqual(
            pick_model(["gemini-2.5-flash", "models/gemini-3.8-live",
                        "gemini-4-live"]),
            "gemini-4-live",
        )

    def test_selection_never_chooses_regular_flash_model(self):
        self.assertIsNone(pick_model(["gemini-2.5-flash", "gemini-3.8-flash"]))
        self.assertEqual(pick_model(LIVE_MODEL_CANDIDATES), "gemini-4-live")

    def test_current_live_config_uses_english_male_voice(self):
        config = live_session_config("gemini-4-live", load_persona())

        self.assertEqual(config["speech_config"]["language_code"], "en-US")
        self.assertEqual(
            config["speech_config"]["voice_config"]["prebuilt_voice_config"]["voice_name"],
            "Achird",
        )

    def test_legacy_live_config_omits_unsupported_language_code(self):
        config = live_session_config(
            "gemini-2.5-flash-native-audio-latest", load_persona())

        self.assertNotIn("language_code", config["speech_config"])


if __name__ == "__main__":
    unittest.main()
