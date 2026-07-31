import unittest

from jarvis.speech import LocalSpeechSession, local_speech_status


class SpeechRuntimeTests(unittest.TestCase):
    def test_status_has_safe_fallback(self):
        status = local_speech_status()
        self.assertEqual(status["engine"], "sherpa-onnx")
        self.assertEqual(status["sample_rate"], 16000)
        self.assertEqual(status["fallback"], "web-speech")
        self.assertEqual(status["available"],
                         status["package_ready"] and status["models_ready"])

    def test_rejects_unknown_session_mode_before_loading_models(self):
        with self.assertRaisesRegex(ValueError, "wake or command"):
            LocalSpeechSession(object(), "invalid")


if __name__ == "__main__":
    unittest.main()
