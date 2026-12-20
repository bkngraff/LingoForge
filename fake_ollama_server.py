# -*- coding: utf-8 -*-
"""Servidor HTTP que imita la API de Ollama (/api/tags y /api/generate).

SOLO para pruebas automáticas: permite probar el cliente, los reintentos y el
flujo completo sin tener Ollama instalado. No es el modelo real.
"""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class FakeHttpError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class _QuietServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        pass  # el cliente puede cortar a propósito (timeouts); no ensuciar la consola


class FakeOllama:
    def __init__(self, responder, models=("translategemma:4b",), delay=0.0):
        """responder(prompt, payload) -> str | (str, done_reason); puede lanzar FakeHttpError."""
        self.responder = responder
        self.models = list(models)
        self.delay = delay
        self.requests = []          # payloads de /api/generate recibidos
        self.tags_requests = 0
        self._server = None
        self._thread = None

    @property
    def base_url(self):
        return "http://127.0.0.1:%d" % self._server.server_address[1]

    def start(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/tags":
                    outer.tags_requests += 1
                    self._send(200, {"models": [{"name": m, "model": m} for m in outer.models]})
                else:
                    self._send(404, {"error": "not found"})

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path != "/api/generate":
                    self._send(404, {"error": "not found"})
                    return
                outer.requests.append(payload)
                if payload.get("model") not in outer.models:
                    self._send(404, {"error": "model '%s' not found" % payload.get("model")})
                    return
                if outer.delay:
                    time.sleep(outer.delay)
                try:
                    out = outer.responder(payload.get("prompt", ""), payload)
                except FakeHttpError as exc:
                    self._send(exc.code, {"error": exc.message})
                    return
                if isinstance(out, tuple):
                    text, reason = out
                else:
                    text, reason = out, "stop"
                self._send(200, {"model": payload.get("model"), "response": text,
                                 "done": True, "done_reason": reason})

        self._server = _QuietServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._thread.join(timeout=5)
            self._server = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()
