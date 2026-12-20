# -*- coding: utf-8 -*-
"""Traducción de un texto con variables protegidas, validación y reintentos."""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import List, Optional, Sequence

import ollama_client as oc
import variable_protection as vp
from google_translation import DeepLTranslation, GoogleTranslation
from provider_errors import ProviderRateLimitError, ProviderResponseError
from translator_config import Config


def build_prompt(text: str, config: Config, tokens: Sequence[str] = (), strict: bool = False) -> str:
    """Prompt en el formato publicado para TranslateGemma.

    En los reintentos (strict=True) se agrega una instrucción más estricta sobre los marcadores.
    """
    sl, sc = config.source_lang, config.source_lang_code
    tl, tc = config.target_lang, config.target_lang_code
    header = (
        "You are a professional %s (%s) to %s (%s) translator. Your goal is to accurately convey "
        "the meaning and nuances of the original %s text while adhering to %s grammar, vocabulary, "
        "and cultural sensitivities.\n"
        "Produce only the %s translation, without any additional explanations or commentary. "
        % (sl, sc, tl, tc, sl, tl, tl)
    )
    strict_block = ""
    if strict:
        if tokens:
            strict_block = (
                "IMPORTANT: The text contains %d placeholder code(s): %s. A placeholder code is a fixed "
                "identifier, not a word. Copy every placeholder code exactly as written, character by "
                "character, in the translation. Never translate, change, split, repeat or remove a "
                "placeholder code, and never add new ones. Output only the translation. "
                % (len(tokens), ", ".join(tokens)))
        else:
            strict_block = "IMPORTANT: Output only the translation of the text itself, nothing else. "
    return header + strict_block + "Please translate the following %s text into %s:\n\n\n%s" % (sl, tl, text)


@dataclass
class AttemptRecord:
    attempt: int
    problems: List[str]
    codes: List[str]
    raw: Optional[str] = None


@dataclass
class TextOutcome:
    status: str                      # "ok" | "copied" | "pending"
    text: Optional[str]              # traducción válida (None si está pendiente)
    attempts: int = 0
    problems: List[str] = field(default_factory=list)   # problemas del último intento
    codes: List[str] = field(default_factory=list)
    history: List[AttemptRecord] = field(default_factory=list)   # intentos fallidos
    last_raw: Optional[str] = None
    infra_failure: bool = False      # todos los intentos fallaron sin que el modelo respondiera texto


class SafeTranslator:
    def __init__(self, backend, config: Config, sleep=time.sleep):
        self.backend = backend
        self.config = config
        self._sleep = sleep
        self.batch_size = getattr(backend, "batch_size", 0)
        self.cloud_parallel = False
        self.requests = 0
        self.batch_retries = 0
        self._prefetched = {}

    def prefetch(self, texts, skip):
        """Envía un lote conservador y devuelve la cantidad de filas que abarcó."""
        self._prefetched.clear()
        texts = list(texts)
        first, consumed = self._collect_batch(texts, skip)
        batches = [first]
        if self.cloud_parallel and len(first) > 1:
            # Only back-to-back completed batches may run in parallel.
            second, more = self._collect_batch(texts[consumed:], lambda text: text in first or skip(text))
            if len(second) > 1:
                batches.append(second)
                consumed += more
            elif not second:
                consumed += more
        if len(batches) == 1:
            self._prefetched.update(self._send_batch(first))
        else:
            self.requests += 2
            throttled = []
            with ThreadPoolExecutor(max_workers=2) as pool:
                pending = [pool.submit(self._request_batch, batch) for batch in batches]
                for batch, future in zip(batches, pending):
                    try:
                        self._prefetched.update(future.result())
                    except ProviderRateLimitError as exc:
                        throttled.append((batch, exc))
            if throttled:
                self.cloud_parallel = False
                delay = max(exc.retry_after if exc.retry_after is not None else 1 for _, exc in throttled)
                if delay > 5:
                    raise max((exc for _, exc in throttled), key=lambda exc: exc.retry_after or 0)
                self._sleep(delay)
                for batch, _ in throttled:
                    self.batch_retries += 1
                    self._prefetched.update(self._send_batch(batch))
        return max(1, consumed)

    def _collect_batch(self, texts, skip):
        requests = {}
        size = 0
        consumed = 0
        for text in texts:
            if text in requests or skip(text):
                consumed += 1
                continue
            protected = vp.protect(text, self.config.extra_protect_patterns)
            if self._should_copy(protected):
                consumed += 1
                continue
            length = len(protected.protected)
            if length > 5000:
                if not consumed:
                    consumed = 1
                break
            if size + length > 5000 or len(requests) == self.batch_size:
                break
            size += length
            consumed += 1
            requests[text] = protected.protected
        return requests, consumed

    def _send_batch(self, requests):
        if len(requests) > 1:
            self.requests += 1
            return self._request_batch(requests)
        return {}

    def _request_batch(self, requests):
        try:
            result = self.backend.translate_batch(list(requests.values()))
        except ProviderResponseError:
            return {}
        return dict(zip(requests, result))

    def _should_copy(self, protected):
        return (self.config.skip_untranslatable_text
                and not any(ch.isalpha() for ch in protected.text_without_variables))

    def check(self):
        self.backend.check()

    def _request_translation(self, protected, index: int):
        direct_translation = getattr(self.backend, "translate_protected", None)
        self.requests += 1
        if direct_translation is not None:
            return direct_translation(protected.protected), None
        strict = index > 0 or self.config.strict_from_first_attempt
        if self.config.model.split("/")[-1].split(":")[0].casefold() == "translategemma":
            prompt = build_prompt(protected.protected, self.config, protected.tokens, strict)
        else:
            cfg = self.config
            markers = " ".join(protected.tokens)
            prompt = (
                f"Translate the text from {cfg.source_lang} ({cfg.source_lang_code}) to "
                f"{cfg.target_lang} ({cfg.target_lang_code}). Return only the translation. "
                "Preserve line breaks and every placeholder exactly.\n"
                + (f"Required placeholders: {markers}\n" if strict and markers else "")
                + f"\nText:\n{protected.protected}"
            )
        temperature, num_predict, seed = self._generate_params(protected.protected, index)
        generated = self.backend.generate(prompt, temperature=temperature, num_predict=num_predict, seed=seed)
        return generated.text, generated.done_reason

    def _generate_params(self, protected_text: str, attempt_index: int):
        cfg = self.config
        temperature = min(0.8, cfg.temperature + 0.25 * attempt_index)
        num_predict = min(8192, max(128 * (attempt_index + 1), len(protected_text) * 2))
        return temperature, num_predict, cfg.seed + attempt_index

    def release(self) -> None:
        if isinstance(self.backend, oc.OllamaClient):
            self.backend.release()

    def translate(self, text: str) -> TextOutcome:
        cfg = self.config
        protected = vp.protect(text, cfg.extra_protect_patterns)

        if self._should_copy(protected):
            return TextOutcome(status="copied", text=text)

        total_attempts = cfg.max_retries + 1
        history: List[AttemptRecord] = []
        produced_text = False
        last_raw: Optional[str] = None

        for index in range(total_attempts):
            try:
                if index == 0 and text in self._prefetched:
                    raw, done_reason = self._prefetched.pop(text), None
                else:
                    raw, done_reason = self._request_translation(protected, index)
            except oc.OllamaTimeoutError as exc:
                history.append(AttemptRecord(index + 1, [str(exc)], ["tiempo_agotado"]))
            except (oc.OllamaUnavailableError, oc.OllamaModelNotFoundError):
                raise    # no tiene sentido reintentar fila por fila: se corta la corrida
            except oc.OllamaResponseError as exc:
                history.append(AttemptRecord(index + 1, [str(exc)], ["error_ollama"]))
            except ProviderResponseError as exc:
                history.append(AttemptRecord(index + 1, [str(exc)], ["error_proveedor"]))
            else:
                produced_text = True
                last_raw = raw
                result = vp.validate_and_restore(protected, raw.strip() if isinstance(raw, str) else raw,
                                                 cfg.max_length_ratio)
                problems = list(result.problems)
                codes = list(result.codes)
                if done_reason == "length":
                    problems.append("la respuesta se cortó por el límite de longitud")
                    codes.append("respuesta_cortada")
                if not problems:
                    final = self._with_original_outer_whitespace(text, result.text)
                    if vp.same_variables(text, final, cfg.extra_protect_patterns):
                        return TextOutcome(status="ok", text=final, attempts=index + 1,
                                           history=history, last_raw=raw)
                    problems.append("las variables finales no coinciden con las del original")
                    codes.append("variables_distintas")
                history.append(AttemptRecord(index + 1, problems, codes, raw))
            if index < total_attempts - 1 and cfg.retry_delay_seconds > 0:
                self._sleep(cfg.retry_delay_seconds)

        last = history[-1]
        return TextOutcome(status="pending", text=None, attempts=total_attempts,
                           problems=last.problems, codes=last.codes, history=history,
                           last_raw=last_raw, infra_failure=not produced_text)

    @staticmethod
    def _with_original_outer_whitespace(original: str, translated: str) -> str:
        leading = original[:len(original) - len(original.lstrip())]
        trailing = original[len(original.rstrip()):]
        return leading + translated.strip() + trailing


def ollama_client(config: Config) -> oc.OllamaClient:
    return oc.OllamaClient(config.ollama_url, config.model, config.timeout_seconds, config.keep_alive)


def create_translator(config: Config, *, google_api_key=None, deepl_api_key=None) -> SafeTranslator:
    """Punto de entrada compartido por la consola y el front."""
    if config.provider == "ollama":
        return SafeTranslator(ollama_client(config), config)
    if config.provider == "google":
        return SafeTranslator(GoogleTranslation(config, api_key=google_api_key), config)
    if config.provider == "deepl":
        return SafeTranslator(DeepLTranslation(config, api_key=deepl_api_key), config)
    raise ValueError(f"Proveedor de traducción desconocido: {config.provider}")
