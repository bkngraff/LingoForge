# -*- coding: utf-8 -*-
import socket
import unittest
import urllib.error
from unittest.mock import patch

from fake_ollama_server import FakeHttpError, FakeOllama
import ollama_client as oc


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ClientTests(unittest.TestCase):
    def test_generate_sends_expected_request_and_parses_response(self):
        with FakeOllama(lambda prompt, payload: "Hola mundo") as server:
            client = oc.OllamaClient(server.base_url, "translategemma:4b", timeout=5)
            result = client.generate("PROMPT", temperature=0.3, num_predict=77, seed=5)
            self.assertEqual(result.text, "Hola mundo")
            self.assertEqual(result.done_reason, "stop")
            sent = server.requests[0]
            self.assertEqual(sent["model"], "translategemma:4b")
            self.assertEqual(sent["prompt"], "PROMPT")
            self.assertIs(sent["stream"], False)          # sin streaming: respuesta única
            self.assertEqual(sent["options"]["temperature"], 0.3)
            self.assertEqual(sent["options"]["num_predict"], 77)
            self.assertEqual(sent["options"]["seed"], 5)

    def test_truncated_response_is_flagged(self):
        with FakeOllama(lambda p, pl: ("Hola cor", "length")) as server:
            client = oc.OllamaClient(server.base_url, "translategemma:4b", timeout=5)
            self.assertEqual(client.generate("x").done_reason, "length")

    def test_check_ok_when_model_installed(self):
        with FakeOllama(lambda p, pl: "x", models=["translategemma:4b", "llama3:8b"]) as server:
            oc.OllamaClient(server.base_url, "translategemma:4b").check()

    def test_check_accepts_latest_tag_normalisation(self):
        with FakeOllama(lambda p, pl: "x", models=["translategemma:latest"]) as server:
            oc.OllamaClient(server.base_url, "translategemma").check()

    def test_check_model_missing(self):
        with FakeOllama(lambda p, pl: "x", models=["llama3:8b"]) as server:
            with self.assertRaises(oc.OllamaModelNotFoundError) as ctx:
                oc.OllamaClient(server.base_url, "translategemma:4b").check()
            self.assertIn("ollama pull translategemma:4b", str(ctx.exception))

    def test_generate_model_missing_maps_to_model_error(self):
        with FakeOllama(lambda p, pl: "x", models=["llama3:8b"]) as server:
            client = oc.OllamaClient(server.base_url, "translategemma:4b")
            with self.assertRaises(oc.OllamaModelNotFoundError):
                client.generate("hi")

    def test_ollama_not_running(self):
        # Determinista: simula "conexión rechazada" sin depender de cuánto tarde cada sistema
        # operativo en rechazar un puerto cerrado (Windows tarda ~2 s; Linux es inmediato).
        client = oc.OllamaClient("http://127.0.0.1:11434", "translategemma:4b", timeout=2)

        def refuse(*args, **kwargs):
            raise urllib.error.URLError(ConnectionRefusedError(10061, "conexión rechazada"))
        client._opener.open = refuse
        with self.assertRaises(oc.OllamaNotStartedError) as ctx:
            client.check()
        self.assertIn("Ollama", str(ctx.exception))
        with self.assertRaises(oc.OllamaUnavailableError):
            client.generate("hi")

    def test_remote_refusal_is_not_offered_a_local_start(self):
        client = oc.OllamaClient("http://192.0.2.1:11434")
        with patch.object(client._opener, "open",
                          side_effect=urllib.error.URLError(ConnectionRefusedError())):
            with self.assertRaises(oc.OllamaUnavailableError) as error:
                client.check()
        self.assertNotIsInstance(error.exception, oc.OllamaNotStartedError)

    def test_start_local_waits_for_the_api(self):
        client = oc.OllamaClient()
        with patch.object(oc.shutil, "which", return_value="ollama"), \
                patch.dict(oc.os.environ, {"LOCALAPPDATA": ""}), \
                patch.object(oc.subprocess, "Popen") as launch, \
                patch.object(oc, "sleep"), \
                patch.object(client, "_request_json", side_effect=[oc.OllamaNotStartedError(), {"models": []}]) as request:
            launch.return_value.poll.return_value = None
            self.assertTrue(client.start_local(lambda: False))
        self.assertEqual(launch.call_args.args[0], ["ollama", "serve"])
        self.assertEqual(launch.call_args.kwargs["env"]["OLLAMA_HOST"], "127.0.0.1:11434")
        self.assertEqual(request.call_count, 2)

    def test_connection_dropped_midway_is_unavailable(self):
        client = oc.OllamaClient("http://127.0.0.1:11434", "translategemma:4b", timeout=2)

        def drop(*args, **kwargs):
            raise ConnectionResetError(10054, "conexión cerrada por el host remoto")
        client._opener.open = drop
        with self.assertRaises(oc.OllamaUnavailableError):
            client.generate("hi")

    def test_closed_port_fails_with_a_clear_ollama_error_and_never_hangs(self):
        # Puerto realmente cerrado. Según el sistema llega como "rechazada" (rápido) o como
        # "sin respuesta" (Windows puede tardar); en ambos casos debe ser un error claro de Ollama.
        client = oc.OllamaClient("http://127.0.0.1:%d" % free_port(), "translategemma:4b", timeout=10)
        with self.assertRaises((oc.OllamaUnavailableError, oc.OllamaTimeoutError)):
            client.check()

    def test_timeout(self):
        with FakeOllama(lambda p, pl: "tarde", delay=0.8) as server:
            client = oc.OllamaClient(server.base_url, "translategemma:4b", timeout=0.2)
            with self.assertRaises(oc.OllamaTimeoutError):
                client.generate("hi")

    def test_http_error_with_message(self):
        def boom(prompt, payload):
            raise FakeHttpError(500, "out of memory")
        with FakeOllama(boom) as server:
            client = oc.OllamaClient(server.base_url, "translategemma:4b")
            with self.assertRaises(oc.OllamaResponseError) as ctx:
                client.generate("hi")
            self.assertIn("out of memory", str(ctx.exception))

    def test_invalid_url_scheme_rejected(self):
        with self.assertRaises(ValueError):
            oc.OllamaClient("file:///etc/passwd", "m")
        with self.assertRaises(ValueError):
            oc.OllamaClient("localhost:11434", "m")

    def test_trailing_slash_is_normalised(self):
        with FakeOllama(lambda p, pl: "ok") as server:
            client = oc.OllamaClient(server.base_url + "/", "translategemma:4b")
            self.assertEqual(client.generate("x").text, "ok")


if __name__ == "__main__":
    unittest.main()
