# -*- coding: utf-8 -*-
"""Pruebas de la configuración y del traductor seguro (protección + reintentos)."""
import json
import tempfile
import unittest
from pathlib import Path

import ollama_client as oc
import text_translator as tt
import translator_config as tc


class ScriptedBackend:
    """Backend falso: devuelve respuestas guionadas, una por intento."""

    def __init__(self, script):
        self.script = list(script)
        self.prompts = []
        self.calls = []

    def generate(self, prompt, temperature=0.0, num_predict=None, seed=None):
        self.prompts.append(prompt)
        self.calls.append({"temperature": temperature, "num_predict": num_predict, "seed": seed})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            return oc.GenerationResult(item[0], item[1])
        return oc.GenerationResult(item, "stop")


def make_translator(script, **overrides):
    cfg = tc.Config(retry_delay_seconds=0.0, **overrides)
    backend = ScriptedBackend(script)
    return tt.SafeTranslator(backend, cfg, sleep=lambda s: None), backend


class ConfigTests(unittest.TestCase):
    def test_defaults_match_spec(self):
        cfg = tc.Config()
        self.assertEqual(cfg.model, "translategemma:4b")
        self.assertEqual(cfg.ollama_url, "http://localhost:11434")

    def test_load_from_file_with_spanish_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"modelo": "otro:1b", "reintentos_maximos": 5,
                                        "url_ollama": "http://127.0.0.1:9999"}), encoding="utf-8")
            cfg = tc.load_config(path)
            self.assertEqual(cfg.model, "otro:1b")
            self.assertEqual(cfg.max_retries, 5)
            self.assertEqual(cfg.ollama_url, "http://127.0.0.1:9999")
            self.assertEqual(cfg.target_lang_code, "es-MX")     # lo no indicado usa el valor predeterminado

    def test_missing_file_gives_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(tc.load_config(Path(tmp) / "nope.json").model, "translategemma:4b")

    def test_invalid_values_are_rejected_with_clear_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            for bad in ({"reintentos_maximos": -1}, {"reintentos_maximos": "tres"},
                        {"modelo": ""}, {"patrones_extra_a_proteger": ["("]},
                        {"url_ollama": "localhost"}, {"tiempo_espera_segundos": 0}):
                with self.subTest(bad=bad):
                    path.write_text(json.dumps(bad), encoding="utf-8")
                    with self.assertRaises(tc.ConfigError):
                        tc.load_config(path)

    def test_broken_json_is_a_config_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("{ no es json", encoding="utf-8")
            with self.assertRaises(tc.ConfigError):
                tc.load_config(path)

    def test_unknown_keys_are_reported_not_silently_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"modelito": "x"}), encoding="utf-8")
            with self.assertRaises(tc.ConfigError) as ctx:
                tc.load_config(path)
            self.assertIn("modelito", str(ctx.exception))


class PromptTests(unittest.TestCase):
    def test_prompt_follows_translategemma_format(self):
        cfg = tc.Config()
        prompt = tt.build_prompt("Hello", cfg, tokens=[], strict=False)
        self.assertTrue(prompt.startswith("You are a professional English (en) to Spanish (es-MX) translator."))
        self.assertIn("Produce only the Spanish translation, without any additional explanations or commentary.", prompt)
        self.assertTrue(prompt.endswith("Please translate the following English text into Spanish:\n\n\nHello"))

    def test_strict_prompt_lists_the_exact_tokens(self):
        cfg = tc.Config()
        prompt = tt.build_prompt("Hi ZXQPH0001QXZ", cfg, tokens=["ZXQPH0001QXZ"], strict=True)
        self.assertIn("IMPORTANT", prompt)
        self.assertIn("ZXQPH0001QXZ", prompt.split("Please translate")[0])
        self.assertTrue(prompt.endswith("Hi ZXQPH0001QXZ"))


class SafeTranslatorTests(unittest.TestCase):
    def test_variables_never_reach_the_model(self):
        tr, backend = make_translator(["¡Hola, ZXQPH0001QXZ! Bienvenido a ZXQPH0002QXZ."])
        out = tr.translate("Hello @BREEDER_NAME@, welcome to @WORLD_NAME@!")
        self.assertEqual(out.status, "ok")
        self.assertEqual(out.text, "¡Hola, @BREEDER_NAME@! Bienvenido a @WORLD_NAME@.")
        self.assertNotIn("@BREEDER_NAME@", backend.prompts[0])
        self.assertNotIn("@WORLD_NAME@", backend.prompts[0])
        self.assertIn("Hello ZXQPH0001QXZ, welcome to ZXQPH0002QXZ!", backend.prompts[0])
        self.assertEqual(out.attempts, 1)

    def test_retries_with_stricter_instruction_then_succeeds(self):
        tr, backend = make_translator(["Hola @NOMBRE_DEL_CRÍA@", "Hola ZXQPH0001QXZ"])
        out = tr.translate("Hello @BREEDER_NAME@")
        self.assertEqual(out.status, "ok")
        self.assertEqual(out.text, "Hola @BREEDER_NAME@")
        self.assertEqual(out.attempts, 2)
        self.assertNotIn("IMPORTANT", backend.prompts[0])
        self.assertIn("IMPORTANT", backend.prompts[1])
        self.assertGreater(backend.calls[1]["temperature"], backend.calls[0]["temperature"])
        self.assertNotEqual(backend.calls[1]["seed"], backend.calls[0]["seed"])
        self.assertEqual(len(out.history), 1)    # el intento fallido quedó registrado

    def test_gives_up_after_configured_retries_and_marks_pending(self):
        tr, backend = make_translator(["malo"] * 3, max_retries=2)
        out = tr.translate("Hello @BREEDER_NAME@")
        self.assertEqual(out.status, "pending")
        self.assertIsNone(out.text)                       # jamás se devuelve una traducción dañada
        self.assertEqual(out.attempts, 3)
        self.assertEqual(len(backend.prompts), 3)
        self.assertTrue(out.problems)
        self.assertEqual(out.last_raw, "malo")
        self.assertFalse(out.infra_failure)

    def test_zero_retries_means_single_attempt(self):
        tr, backend = make_translator(["malo"], max_retries=0)
        out = tr.translate("Hello @BREEDER_NAME@")
        self.assertEqual((out.status, out.attempts), ("pending", 1))

    def test_empty_response_is_rejected(self):
        tr, _ = make_translator(["", "  ", ""], max_retries=2)
        out = tr.translate("Hello there")
        self.assertEqual(out.status, "pending")
        self.assertIsNone(out.text)

    def test_truncated_response_is_rejected_even_if_markers_are_fine(self):
        tr, _ = make_translator([("Hola ZXQPH0001QXZ y", "length"), "Hola ZXQPH0001QXZ"], max_retries=1)
        out = tr.translate("Hello @BREEDER_NAME@ and")
        self.assertEqual(out.status, "ok")
        self.assertEqual(out.attempts, 2)
        self.assertIn("respuesta_cortada", out.history[0].codes)

    def test_text_without_letters_is_copied_without_calling_the_model(self):
        tr, backend = make_translator([])
        for text in ("@BREEDER_NAME@", "@A@ / @B@", "123 - 45%", "..."):
            with self.subTest(text=text):
                out = tr.translate(text)
                self.assertEqual(out.status, "copied")
                self.assertEqual(out.text, text)
        self.assertEqual(backend.prompts, [])

    def test_skip_can_be_disabled(self):
        tr, backend = make_translator(["ZXQPH0001QXZ"], skip_untranslatable_text=False)
        out = tr.translate("@BREEDER_NAME@")
        self.assertEqual(out.status, "ok")
        self.assertEqual(out.text, "@BREEDER_NAME@")
        self.assertEqual(len(backend.prompts), 1)

    def test_plain_text_is_returned_as_the_model_said(self):
        tr, _ = make_translator(["Pulsa cualquier tecla."])
        out = tr.translate("Press any key.")
        self.assertEqual((out.status, out.text), ("ok", "Pulsa cualquier tecla."))

    def test_outer_whitespace_of_the_original_is_kept(self):
        tr, _ = make_translator(["Hola"])
        out = tr.translate("  Hello\n")
        self.assertEqual(out.text, "  Hola\n")

    def test_timeouts_every_attempt_is_infrastructure_failure(self):
        tr, _ = make_translator([oc.OllamaTimeoutError("lento")] * 2, max_retries=1)
        out = tr.translate("Hello there")
        self.assertEqual(out.status, "pending")
        self.assertTrue(out.infra_failure)
        self.assertIsNone(out.text)

    def test_timeout_then_good_answer_is_ok(self):
        tr, _ = make_translator([oc.OllamaTimeoutError("lento"), "Hola"], max_retries=1)
        out = tr.translate("Hello")
        self.assertEqual((out.status, out.text), ("ok", "Hola"))

    def test_ollama_down_propagates_so_the_run_can_stop(self):
        tr, _ = make_translator([oc.OllamaUnavailableError("apagado")])
        with self.assertRaises(oc.OllamaUnavailableError):
            tr.translate("Hello")

    def test_model_missing_propagates(self):
        tr, _ = make_translator([oc.OllamaModelNotFoundError("falta")])
        with self.assertRaises(oc.OllamaModelNotFoundError):
            tr.translate("Hello")

    def test_extra_patterns_from_config_are_protected(self):
        tr, backend = make_translator(["Inflige ZXQPH0001QXZ de daño"], extra_protect_patterns=[r"\{[0-9]+\}"])
        out = tr.translate("Deal {0} damage")
        self.assertEqual(out.text, "Inflige {0} de daño")
        self.assertNotIn("{0}", backend.prompts[0])

    def test_marker_collision_in_source_text_still_roundtrips(self):
        tr, backend = make_translator([None])
        text = "Debug ZXQPH0001QXZ for @BREEDER_NAME@"
        # el modelo ve otro prefijo; simulamos que devuelve el texto protegido tal cual
        tr.backend.script = [None]
        prompt_holder = {}

        def echo(prompt, temperature=0.0, num_predict=None, seed=None):
            prompt_holder["p"] = prompt
            return oc.GenerationResult(prompt.split("\n\n\n", 1)[1], "stop")
        tr.backend.generate = echo
        out = tr.translate(text)
        self.assertEqual(out.status, "ok")
        self.assertEqual(out.text, text)


if __name__ == "__main__":
    unittest.main()
