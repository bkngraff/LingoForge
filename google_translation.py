"""Clientes de traducción HTTP para Google Cloud Translation y DeepL."""
from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil


from provider_errors import ProviderRateLimitError, ProviderResponseError, ProviderUnavailableError


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class CloudTranslation:
    def __init__(self, config, api_key=None):
        self.source = self._language_code(config.source_lang_code)
        self.target = self._language_code(config.target_lang_code)
        self.timeout = config.timeout_seconds
        if api_key is None:
            api_key = os.environ.get(self.key_env, "")
        self._api_key = api_key.strip()
        self._opener = urllib.request.build_opener(_NoRedirect())

    def check(self):
        if not self._api_key:
            raise ProviderUnavailableError(
                f"Configurá {self.key_env} para usar {self.name}."
            )
        if not re.fullmatch(r"[A-Za-z0-9_:-]+", self._api_key):
            raise ProviderUnavailableError(f"La clave de {self.name} tiene un formato inválido.")
        if self.source.casefold() == self.target.casefold():
            raise ProviderUnavailableError(f"{self.name} requiere idiomas de origen y destino distintos.")

    def translate_protected(self, text: str) -> str:
        # Se conserva una cadena simple para el modo de una fila.
        return self._translate(text)[0]

    def translate_batch(self, texts: list[str]) -> list[str]:
        return self._translate(texts)

    def _read_texts(self, data, field, count):
        try:
            translations = [item[field] for item in data["translations"]]
        except (KeyError, TypeError):
            raise ProviderResponseError(f"{self.name} devolvió un formato inesperado.") from None
        if len(translations) != count or not all(isinstance(text, str) for text in translations):
            raise ProviderResponseError(f"{self.name} devolvió una cantidad de traducciones inesperada.")
        return translations

    def _post(self, endpoint, headers, payload):
        self.check()
        request = urllib.request.Request(
            endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", **headers},
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            code = exc.code
            retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
            exc.close()
            message = f"{self.name} respondió con HTTP {code}."
            if code == 429:
                delay = None
                try:
                    if retry_after.isascii() and retry_after.isdigit():
                        delay = int(retry_after) if len(retry_after) < 5 else 9999
                    elif retry_after:
                        until = parsedate_to_datetime(retry_after).astimezone(timezone.utc)
                        delay = max(0, ceil((until - datetime.now(timezone.utc)).total_seconds()))
                except (ValueError, TypeError, OverflowError):
                    pass
                raise ProviderRateLimitError(
                    message + " Revisá la clave, los permisos y la cuota.", delay
                ) from None
            if code in (401, 403, 456):
                raise ProviderUnavailableError(
                    message + " Revisá la clave, los permisos y la cuota."
                ) from None
            if 300 <= code < 400:
                raise ProviderUnavailableError(message + " La API intentó redirigir la solicitud.") from None
            raise ProviderResponseError(message) from None
        except (TimeoutError, http.client.HTTPException):
            raise ProviderResponseError(f"{self.name} no completó la respuesta a tiempo.") from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise ProviderResponseError(f"{self.name} no respondió a tiempo.") from None
            raise ProviderUnavailableError(f"No pude conectarme a {self.name}.") from None
        except OSError:
            raise ProviderUnavailableError(f"Se cortó la conexión con {self.name}.") from None

        try:
            data = json.loads(body)
        except (UnicodeError, ValueError):
            raise ProviderResponseError(f"{self.name} devolvió una respuesta con formato inesperado.") from None
        if not isinstance(data, dict):
            raise ProviderResponseError(f"{self.name} devolvió una respuesta con formato inesperado.")
        return data


class GoogleTranslation(CloudTranslation):
    endpoint = "https://translation.googleapis.com/language/translate/v2"
    name = "Google Cloud Translation"
    key_env = "LINGOFORGE_GOOGLE_API_KEY"
    batch_size = 32

    @staticmethod
    def _language_code(code: str) -> str:
        code = code.strip().replace("_", "-")
        # Cloud Translation Basic ofrece español como "es".
        return "es" if code.casefold().startswith("es-") else code

    def _translate(self, texts: str | list[str]) -> list[str]:
        payload = {"q": texts, "source": self.source, "target": self.target, "format": "text"}
        data = self._post(self.endpoint, {"X-Goog-Api-Key": self._api_key}, payload)
        count = 1 if isinstance(texts, str) else len(texts)
        return self._read_texts(data.get("data", {}), "translatedText", count)


class DeepLTranslation(CloudTranslation):
    name = "DeepL"
    key_env = "LINGOFORGE_DEEPL_API_KEY"
    batch_size = 48

    @staticmethod
    def _language_code(code: str) -> str:
        code = code.strip().replace("_", "-").upper()
        return "ES" if code.startswith("ES-") else code

    def _translate(self, texts: str | list[str]) -> list[str]:
        texts = [texts] if isinstance(texts, str) else texts
        host = "api-free.deepl.com" if self._api_key.endswith(":fx") else "api.deepl.com"
        payload = {"text": texts, "source_lang": self.source.split("-", 1)[0], "target_lang": self.target}
        data = self._post(f"https://{host}/v2/translate",
                          {"Authorization": f"DeepL-Auth-Key {self._api_key}"}, payload)
        return self._read_texts(data, "text", len(texts))
