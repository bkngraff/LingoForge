import io
import json
import os
import unittest
import urllib.error
from dataclasses import replace
from unittest.mock import patch

import nephelym_translator as app
import ollama_client as oc
from provider_errors import ProviderUnavailableError
from text_translator import create_translator
from translator_config import Config


class GoogleTranslationTests(unittest.TestCase):
    def setUp(self):
        self.config = Config(provider="google", max_retries=1, retry_delay_seconds=0)

    def test_translates_only_protected_text_and_retries_a_missing_marker(self):
        with patch.dict(os.environ, {"LINGOFORGE_GOOGLE_API_KEY": "sample-key"}):
            translator = create_translator(self.config)
        requests = []

        def respond(request, timeout):
            payload = json.loads(request.data)
            requests.append(payload)
            self.assertEqual(request.full_url, "https://translation.googleapis.com/language/translate/v2")
            self.assertEqual(request.get_header("X-goog-api-key"), "sample-key")
            self.assertEqual(requests[0]["q"], "Hello ZXQPH0001QXZ")
            text = "Hola" if len(requests) == 1 else "Hola ZXQPH0001QXZ"
            return io.BytesIO(json.dumps({"data": {"translations": [{"translatedText": text}]}}).encode())

        with patch.object(translator.backend._opener, "open", side_effect=respond):
            outcome = translator.translate("Hello @BREEDER_NAME@")

        self.assertEqual(outcome.text, "Hola @BREEDER_NAME@")
        self.assertEqual(outcome.attempts, 2)
        self.assertEqual(requests, [{"q": "Hello ZXQPH0001QXZ", "source": "en",
                                    "target": "es", "format": "text"}] * 2)

    def test_missing_credential_is_detected_before_sending_any_text(self):
        with patch.dict(os.environ, {"LINGOFORGE_GOOGLE_API_KEY": ""}):
            translator = create_translator(self.config)
        with patch.object(translator.backend._opener, "open") as send:
            with self.assertRaisesRegex(ProviderUnavailableError, "LINGOFORGE_GOOGLE_API_KEY"):
                translator.check()
        send.assert_not_called()

    def test_quota_error_stops_without_logging_response_or_retrying(self):
        with patch.dict(os.environ, {"LINGOFORGE_GOOGLE_API_KEY": "sample-key"}):
            translator = create_translator(self.config)
        error = urllib.error.HTTPError("https://translation.googleapis.com", 429, "quota", {},
                                       io.BytesIO(b"untrusted provider response"))
        with patch.object(translator.backend._opener, "open", side_effect=error) as send:
            with self.assertRaisesRegex(ProviderUnavailableError, "HTTP 429") as raised:
                translator.translate("Hello")
        self.assertNotIn("untrusted provider response", str(raised.exception))
        self.assertNotIn("sample-key", str(raised.exception))
        send.assert_called_once()


class EngineSelectionTests(unittest.TestCase):
    def test_can_select_google_or_another_installed_model(self):
        config = Config()
        with patch("builtins.input", return_value="2"):
            self.assertEqual(app.choose_translation_engine(config), replace(config, provider="google"))
        with patch("builtins.input", side_effect=["3", "2"]), patch("text_translator.ollama_client") as client:
            client.return_value.installed_models.return_value = ["translategemma:4b", "qwen2.5:3b"]
            self.assertEqual(app.choose_translation_engine(config), replace(config, model="qwen2.5:3b"))

    def test_install_calls_ollama_pull_with_explicit_model(self):
        client = oc.OllamaClient()
        with patch.object(client, "_request_json", return_value={"status": "success"}) as request:
            client.install_model("qwen2.5:3b")
        request.assert_called_once_with("/api/pull", {"model": "qwen2.5:3b", "stream": False}, timeout=1800)


class CloudBatchTests(unittest.TestCase):
    def test_google_batches_unique_texts_and_restores_placeholders(self):
        translator = create_translator(Config(provider="google"), google_api_key="sample-key")
        with patch.object(translator.backend, "_post", return_value={"data": {"translations": [
            {"translatedText": "Hola ZXQPH0001QXZ"}, {"translatedText": "Adiós"},
        ]}}) as send:
            first = "Hello @BREEDER_NAME@"
            self.assertEqual(translator.prefetch([first, first, "Bye"], lambda _: False), 3)
            self.assertEqual(translator.translate(first).text, "Hola @BREEDER_NAME@")
            self.assertEqual(translator.translate("Bye").text, "Adiós")
        send.assert_called_once()
        self.assertEqual(send.call_args.args[2]["q"], ["Hello ZXQPH0001QXZ", "Bye"])

    def test_deepl_free_key_uses_official_endpoint_and_batch_payload(self):
        translator = create_translator(Config(provider="deepl"), deepl_api_key="sample-key:fx")
        with patch.object(translator.backend, "_post", return_value={"translations": [
            {"text": "Hola"}, {"text": "Adiós"},
        ]}) as send:
            translator.prefetch(["Hello", "Bye"], lambda _: False)
            self.assertEqual(translator.translate("Hello").text, "Hola")
            self.assertEqual(translator.translate("Bye").text, "Adiós")
        send.assert_called_once_with(
            "https://api-free.deepl.com/v2/translate",
            {"Authorization": "DeepL-Auth-Key sample-key:fx"},
            {"text": ["Hello", "Bye"], "source_lang": "EN", "target_lang": "ES"},
        )
