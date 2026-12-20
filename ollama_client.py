# -*- coding: utf-8 -*-
"""Cliente mínimo de la API oficial de Ollama (solo biblioteca estándar).

Usa únicamente el servicio local (por defecto http://localhost:11434):
  GET  /api/tags      -> modelos instalados
  POST /api/generate  -> generación (sin streaming)
No hay servicios externos ni APIs de pago.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import shutil
import socket
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from typing import List, Optional
from urllib.parse import urlsplit


class OllamaError(Exception):
    """Error genérico al hablar con Ollama."""


class OllamaUnavailableError(OllamaError):
    """Ollama no está iniciado o no se puede conectar."""


class OllamaNotStartedError(OllamaUnavailableError):
    """El servidor local rechazó la conexión y se puede iniciar desde LingoForge."""


class OllamaTimeoutError(OllamaError):
    """Ollama no respondió dentro del tiempo configurado."""


class OllamaModelNotFoundError(OllamaError):
    """El modelo pedido no está instalado en Ollama."""


class OllamaResponseError(OllamaError):
    """Ollama respondió con un error o con datos inválidos."""


@dataclass
class GenerationResult:
    text: str
    done_reason: Optional[str] = None   # "stop" normal; "length" = respuesta cortada


def _normalise_model_name(name: str) -> str:
    name = (name or "").strip()
    return name[:-len(":latest")] if name.endswith(":latest") else name


class OllamaClient:
    def __init__(self, base_url: str = "http://localhost:11434", model: str = "translategemma:4b",
                 timeout: float = 120.0, keep_alive: str = "30m"):
        base_url = (base_url or "").strip().rstrip("/")
        if not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise ValueError("La dirección de Ollama debe empezar con http:// o https:// (recibí %r)." % base_url)
        self.base_url = base_url
        self.model = model
        self.timeout = float(timeout)
        self.keep_alive = keep_alive
        self._release_candidate = None
        # ProxyHandler({}) = ignorar proxies del sistema: el servicio es local.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # ------------------------------------------------------------------ HTTP
    def _local_host(self) -> Optional[str]:
        try:
            url = urlsplit(self.base_url)
            port = url.port
        except ValueError:
            return None
        if (url.scheme == "http" and port == 11434 and not url.path
                and url.username is None and not url.query and not url.fragment):
            if url.hostname in ("localhost", "127.0.0.1"):
                return "127.0.0.1:11434"
            if url.hostname == "::1":
                return "[::1]:11434"
        return None

    @staticmethod
    def _error_detail(exc: urllib.error.HTTPError) -> str:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
            if isinstance(data, dict) and data.get("error"):
                return str(data["error"])
            return raw[:300]
        except Exception:
            return str(exc.reason or "")

    def _request_json(self, path: str, payload: Optional[dict] = None, *, timeout=None) -> dict:
        timeout = self.timeout if timeout is None else timeout
        data = None
        headers = {"Accept": "application/json"}
        method = "GET"
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
            method = "POST"
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with self._opener.open(request, timeout=timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                detail = self._error_detail(exc)
            lowered = detail.lower()
            if exc.code == 404 and "model" in lowered and "not found" in lowered:
                raise OllamaModelNotFoundError(
                    "El modelo '%s' no está instalado en Ollama. Instalalo con:  ollama pull %s"
                    % (self.model, self.model))
            raise OllamaResponseError("Ollama respondió con error HTTP %d: %s" % (exc.code, detail))
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise OllamaTimeoutError("Ollama no respondió en %.0f segundos." % timeout)
            if isinstance(exc.reason, ConnectionRefusedError) and self._local_host():
                raise OllamaNotStartedError("El traductor Ollama no está iniciado.") from exc
            raise OllamaUnavailableError(
                "No pude conectarme a Ollama en %s. ¿Está iniciado? (%s)" % (self.base_url, exc.reason))
        except (socket.timeout, TimeoutError):
            raise OllamaTimeoutError("Ollama no respondió en %.0f segundos." % timeout)
        except ConnectionError as exc:
            raise OllamaUnavailableError(
                "Se cortó la conexión con Ollama en %s (%s). ¿Sigue iniciado?" % (self.base_url, exc))
        except http.client.HTTPException as exc:
            raise OllamaResponseError("Respuesta HTTP incompleta de Ollama: %s" % exc)
        except OSError as exc:
            raise OllamaUnavailableError("No pude conectarme a Ollama en %s (%s)." % (self.base_url, exc))
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OllamaResponseError("Ollama devolvió datos que no son JSON válido: %s" % exc)
        if not isinstance(parsed, dict):
            raise OllamaResponseError("Ollama devolvió una respuesta con formato inesperado.")
        return parsed

    # ------------------------------------------------------------------ API
    def start_local(self, cancelled) -> bool:
        """Inicia Ollama y espera su API. Devuelve False si se pausa la corrida."""
        host = self._local_host()
        if not host:
            raise OllamaUnavailableError("Solo se puede iniciar Ollama en la dirección local predeterminada.")
        if cancelled():
            return False
        if os.name == "nt":
            local = os.environ.get("LOCALAPPDATA")
            installed = Path(local) / "Programs" / "Ollama" / "ollama.exe" if local else None
            executable = str(installed) if installed and installed.is_file() else shutil.which("ollama.exe")
        else:
            executable = shutil.which("ollama")
        if not executable:
            raise OllamaUnavailableError("No encontré Ollama en este equipo. Instalalo desde ollama.com y volvé a intentar.")
        # DETACHED_PROCESS lets Ollama's child processes open visible consoles.
        options = ({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt"
                   else {"start_new_session": True})
        try:
            server = subprocess.Popen(
                [executable, "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, env={**os.environ, "OLLAMA_HOST": host}, **options,
            )
        except OSError as exc:
            raise OllamaUnavailableError(f"No pude iniciar Ollama. Abrilo desde el menú Inicio y volvé a intentar. ({exc})") from exc

        deadline = monotonic() + 20
        while not cancelled():
            try:
                self._request_json("/api/tags", timeout=1)
                return True
            except (OllamaUnavailableError, OllamaTimeoutError):
                if server.poll() is not None or monotonic() >= deadline:
                    raise OllamaUnavailableError(
                        "Ollama no quedó listo. Abrilo desde el menú Inicio y volvé a intentar."
                    ) from None
                sleep(0.25)
        return False

    def installed_models(self) -> List[str]:
        data = self._request_json("/api/tags")
        names = []
        for item in data.get("models", []) or []:
            if isinstance(item, dict):
                name = item.get("name") or item.get("model")
                if name:
                    names.append(str(name))
        return names

    def check(self) -> None:
        """Verifica que Ollama esté activo y que el modelo esté instalado."""
        installed = self.installed_models()
        wanted = _normalise_model_name(self.model)
        if wanted not in {_normalise_model_name(n) for n in installed}:
            shown = ", ".join(installed[:10]) if installed else "(ninguno)"
            raise OllamaModelNotFoundError(
                "El modelo '%s' no está instalado en Ollama. Modelos instalados: %s. "
                "Instalalo con:  ollama pull %s" % (self.model, shown, self.model))

    def install_model(self, name: str) -> None:
        """Descarga el modelo solicitado en el servidor Ollama configurado."""
        name = name.strip()
        if not name:
            raise ValueError("Indicá el nombre o la etiqueta del modelo de Ollama.")
        data = self._request_json("/api/pull", {"model": name, "stream": False},
                                  timeout=max(self.timeout, 1800))
        if data.get("status") != "success":
            raise OllamaResponseError("Ollama no confirmó la instalación del modelo.")

    def release(self) -> None:
        """Request unload only for a model found initially unloaded."""
        candidate = self._release_candidate
        self._release_candidate = None
        if candidate is not True:
            return
        try:
            self._request_json("/api/generate", {"model": self.model, "keep_alive": 0, "stream": False},
                               timeout=min(self.timeout, 5))
        except OllamaError:
            logging.getLogger(__name__).warning("Ollama did not confirm model unload; keep_alive still applies.")

    def _check_release_candidate(self) -> None:
        if self._release_candidate is not None:
            return
        self._release_candidate = False
        if not self._local_host():
            return
        try:
            items = self._request_json("/api/ps", timeout=min(self.timeout, 3)).get("models")
        except OllamaError:
            return
        if not isinstance(items, list):
            return
        names = [(item.get("name") or item.get("model")) if isinstance(item, dict) else None for item in items]
        if not all(isinstance(name, str) and name for name in names):
            return
        self._release_candidate = _normalise_model_name(self.model) not in {
            _normalise_model_name(name) for name in names
        }

    def generate(self, prompt: str, temperature: float = 0.0, num_predict: Optional[int] = None,
                 seed: Optional[int] = None) -> GenerationResult:
        options = {"temperature": float(temperature)}
        if num_predict:
            options["num_predict"] = int(num_predict)
        if seed is not None:
            options["seed"] = int(seed)
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,                 # una sola respuesta, sin salida parcial
            "keep_alive": self.keep_alive,   # mantiene el modelo cargado entre textos
            "options": options,
        }
        self._check_release_candidate()
        data = self._request_json("/api/generate", payload)
        if data.get("error"):
            raise OllamaResponseError("Ollama informó un error: %s" % data["error"])
        text = data.get("response")
        if not isinstance(text, str):
            raise OllamaResponseError("La respuesta de Ollama no trae el campo 'response'.")
        return GenerationResult(text=text, done_reason=data.get("done_reason"))
