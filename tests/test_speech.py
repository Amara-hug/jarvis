import unittest
from unittest.mock import MagicMock

from jarvis.speech import LocalSpeechSession, local_speech_status


class SpeechRuntimeTests(unittest.TestCase):
    def test_status_has_safe_fallback(self):
        status = local_speech_status()
        self.assertEqual(status["engine"], "sherpa-onnx")
        self.assertEqual(status["sample_rate"], 16000)
        self.assertEqual(status["fallback"], "web-speech")
        self.assertEqual(status["available"],
                         status["package_ready"] and status["models_ready"])

    def test_empty_final_does_not_promote_interim_transcript(self):
        engine = MagicMock()
        engine.create_vad.return_value = (MagicMock(), 512)
        engine.recognizer.is_ready.return_value = False
        engine.recognizer.get_result_all.return_value = ""
        session = LocalSpeechSession(engine, "command")
        session.last_partial = "打开浏览器"
        self.assertEqual(session.finish(), [{"type": "final", "text": ""}])
        self.assertEqual(session.finish(), [])

    def test_rejects_unknown_session_mode_before_loading_models(self):
        with self.assertRaisesRegex(ValueError, "wake or command"):
            LocalSpeechSession(object(), "invalid")


if __name__ == "__main__":
    unittest.main()
