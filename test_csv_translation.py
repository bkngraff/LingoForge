# -*- coding: utf-8 -*-
"""Pruebas del flujo CSV: 7 columnas, progreso, reanudación, informes y exportación."""
import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

import csv_translation as ct
import ollama_client as oc
import text_translator as tt
import translator_config as tc
from fake_ollama_server import FakeOllama

FIELDS = ["archivo", "ruta_json", "namespace", "key", "original", "localized_actual", "traduccion"]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def make_row(i, original, traduccion=None, localized=None):
    return {
        "archivo": "Dialogue/File%d.json" % (i // 3),
        "ruta_json": "$[1].Properties.Lines[%d]" % i,
        "namespace": "",
        "key": "KEY_%d" % i,
        "original": original,
        "localized_actual": original if localized is None else localized,
        "traduccion": original if traduccion is None else traduccion,
    }


def write_input_csv(path, rows, delimiter=","):
    with Path(path).open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=delimiter)
        w.writerow(FIELDS)
        for r in rows:
            w.writerow([r[c] for c in FIELDS])


def read_out(path):
    with Path(path).open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f)
        header = next(reader)
        return header, [dict(zip(header, rec)) for rec in reader]


class FakeTranslator:
    """Traduce con un diccionario; cuenta llamadas; puede fallar a pedido."""

    def __init__(self, mapping=None, pending_texts=(), raise_on_call=None, infra_texts=()):
        self.mapping = mapping or {}
        self.pending_texts = set(pending_texts)
        self.infra_texts = set(infra_texts)
        self.raise_on_call = raise_on_call or {}
        self.calls = []

    def translate(self, text):
        self.calls.append(text)
        n = len(self.calls)
        if n in self.raise_on_call:
            raise self.raise_on_call[n]
        if text in self.infra_texts:
            return tt.TextOutcome("pending", None, attempts=2, problems=["tiempo de espera agotado"],
                                  codes=["tiempo_agotado"], history=[tt.AttemptRecord(1, ["t"], ["tiempo_agotado"])],
                                  infra_failure=True)
        if text in self.pending_texts:
            return tt.TextOutcome("pending", None, attempts=4, problems=["falta el marcador ZXQPH0001QXZ (@X@)"],
                                  codes=["marcador_faltante"], last_raw="respuesta mala",
                                  history=[tt.AttemptRecord(1, ["falta el marcador"], ["marcador_faltante"], "respuesta mala")])
        return tt.TextOutcome("ok", self.mapping.get(text, "ES:" + text), attempts=1)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.csv = self.dir / "dialogos_para_traducir.csv"
        self.config = tc.Config(retry_delay_seconds=0.0)

    def tearDown(self):
        self.tmp.cleanup()

    def basic_rows(self):
        return [
            make_row(0, "Hello @BREEDER_NAME@!"),
            make_row(1, "Welcome to @WORLD_NAME@."),
            make_row(2, "Press any key."),
            make_row(3, "@MONSTER_RACE@ loves @MONSTER_RACE@."),
            make_row(4, "Goodbye"),
        ]


class CsvIoTests(Base):
    def test_reads_exact_seven_columns(self):
        write_input_csv(self.csv, self.basic_rows())
        rows = ct.read_csv_rows(self.csv)
        self.assertEqual(len(rows), 5)
        self.assertEqual(list(rows[0].data), FIELDS)
        self.assertEqual(rows[0].number, 2)

    def test_wrong_columns_are_refused(self):
        variants = {
            "seis": FIELDS[:-1],
            "ocho": FIELDS + ["extra"],
            "orden": FIELDS[1:] + FIELDS[:1],
        }
        for name, header in variants.items():
            with self.subTest(name):
                with self.csv.open("w", newline="", encoding="utf-8-sig") as f:
                    csv.writer(f).writerow(header)
                with self.assertRaises(ct.CsvFormatError):
                    ct.read_csv_rows(self.csv)

    def test_semicolon_delimiter_is_detected(self):
        write_input_csv(self.csv, self.basic_rows(), delimiter=";")
        self.assertEqual(len(ct.read_csv_rows(self.csv)), 5)

    def test_malformed_row_reports_row_number(self):
        with self.csv.open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(FIELDS)
            w.writerow(["a", "b", "c"])
        with self.assertRaises(ct.CsvFormatError) as ctx:
            ct.read_csv_rows(self.csv)
        self.assertIn("2", str(ctx.exception))

    def test_non_utf8_file_gives_clear_error(self):
        self.csv.write_bytes(",".join(FIELDS).encode("ascii") + b"\r\nx,x,x,x,ca\xf1on,x,x\r\n")
        with self.assertRaises(ct.CsvFormatError) as ctx:
            ct.read_csv_rows(self.csv)
        self.assertIn("UTF-8", str(ctx.exception))

    def test_write_roundtrip_keeps_cells_exact_with_bom(self):
        tricky = [make_row(0, 'Line1\nLine2 "quoted", comma; semi\r\nCRLF ñ Ñ á é í ó ú ü ¿ ¡ @A_B@')]
        out = self.dir / "out.csv"
        ct.write_csv_atomic(out, tricky)
        self.assertTrue(out.read_bytes().startswith(b"\xef\xbb\xbf"))
        header, rows = read_out(out)
        self.assertEqual(header, FIELDS)
        self.assertEqual(rows, tricky)


class NeedsTranslationTests(Base):
    def test_rules(self):
        cfg = self.config
        self.assertTrue(ct.needs_translation(make_row(0, "Hi", traduccion=""), cfg))
        self.assertTrue(ct.needs_translation(make_row(0, "Hi", traduccion="Hi"), cfg))
        self.assertTrue(ct.needs_translation(make_row(0, "Hi", traduccion="Loc", localized="Loc"), cfg))
        self.assertFalse(ct.needs_translation(make_row(0, "Hi", traduccion="Hola", localized="Hi"), cfg))
        self.assertFalse(ct.needs_translation(make_row(0, "  ", traduccion=""), cfg))
        forced = tc.Config(retranslate_existing=True)
        self.assertTrue(ct.needs_translation(make_row(0, "Hi", traduccion="Hola"), forced))


class RunAndExportTests(Base):
    def run_all(self, translator, **kw):
        return ct.run_translation(self.csv, translator, self.config, **kw)

    def test_switching_provider_keeps_finished_rows_and_uses_new_engine_for_remaining_rows(self):
        write_input_csv(self.csv, [make_row(0, "Hello"), make_row(1, "Hello"),
                                   make_row(2, "Already edited", traduccion="Ya editado")])
        self.run_all(FakeTranslator(), limit=1)

        config = tc.Config(provider="google")
        result = ct.run_translation(self.csv, FakeTranslator(), config)

        self.assertEqual(result.already_done, 1)
        self.assertEqual(result.skipped_manual, 1)
        self.assertEqual(result.translated, 1)
        self.assertEqual(result.reused, 0)
        state, _ = ct.ProgressStore(result.workdir).load()
        self.assertCountEqual(["ollama", "google"], [item["proveedor"] for item in state.values()])

    def test_full_run_and_export_keep_seven_columns_and_other_columns_identical(self):
        rows = self.basic_rows()
        write_input_csv(self.csv, rows)
        before = sha(self.csv)
        tr = FakeTranslator()
        result = self.run_all(tr)
        self.assertIsNone(result.stopped_reason)
        self.assertEqual((result.translated, result.pending), (5, 0))
        exp = ct.export_final(self.csv, self.config)
        header, out_rows = read_out(exp.path)
        self.assertEqual(header, FIELDS)                      # exactamente las 7 columnas
        self.assertEqual(len(out_rows), len(rows))
        for original_row, out_row in zip(rows, out_rows):
            for col in FIELDS[:-1]:                           # las otras seis, intactas
                self.assertEqual(out_row[col], original_row[col], col)
            self.assertEqual(out_row["traduccion"], "ES:" + original_row["original"])
        self.assertTrue(Path(exp.path).read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertEqual(sha(self.csv), before)               # el CSV de entrada nunca se toca
        self.assertTrue(result.input_unchanged)
        self.assertNotEqual(Path(exp.path).resolve(), self.csv.resolve())

    def test_pending_rows_keep_previous_value_and_are_reported(self):
        write_input_csv(self.csv, self.basic_rows())
        tr = FakeTranslator(pending_texts={"Welcome to @WORLD_NAME@."})
        result = self.run_all(tr)
        self.assertEqual((result.translated, result.pending), (4, 1))
        exp = ct.export_final(self.csv, self.config)
        _, out_rows = read_out(exp.path)
        self.assertEqual(out_rows[1]["traduccion"], "Welcome to @WORLD_NAME@.")   # sin tocar
        self.assertEqual(out_rows[0]["traduccion"], "ES:Hello @BREEDER_NAME@!")
        self.assertEqual(exp.pending, 1)
        # informe de errores
        log = (ct.default_workdir(self.csv) / ct.LOG_NAME).read_text(encoding="utf-8")
        self.assertIn("KEY_1", log)
        self.assertIn("PENDIENTE", log)
        self.assertIn("respuesta mala", log)
        # CSV de pendientes
        _, pend = read_out(ct.default_workdir(self.csv) / ct.PENDING_REPORT_NAME)
        self.assertEqual(len(pend), 1)
        self.assertEqual(pend[0]["key"], "KEY_1")
        self.assertIn("marcador", pend[0]["motivo"])

    def test_resume_does_not_retranslate_finished_rows(self):
        write_input_csv(self.csv, self.basic_rows())
        first = FakeTranslator()
        self.run_all(first, limit=2)
        self.assertEqual(len(first.calls), 2)
        second = FakeTranslator()
        result = self.run_all(second)
        self.assertEqual(len(second.calls), 3)                      # solo las 3 que faltaban
        self.assertEqual(result.already_done, 2)
        status = ct.compute_status(self.csv, self.config)
        self.assertEqual((status.done, status.pending, status.unprocessed), (5, 0, 0))

    def test_resume_after_ollama_goes_down(self):
        write_input_csv(self.csv, self.basic_rows())
        down = FakeTranslator(raise_on_call={3: oc.OllamaUnavailableError("Ollama apagado")})
        result = self.run_all(down)
        self.assertEqual(result.stopped_reason, "ollama_unavailable")
        self.assertIn("apagado", result.message)
        self.assertEqual(result.translated, 2)
        status = ct.compute_status(self.csv, self.config)
        self.assertEqual((status.done, status.unprocessed), (2, 3))
        back = FakeTranslator()
        self.run_all(back)
        self.assertEqual(back.calls[0], "Press any key.")           # sigue en la fila 3
        self.assertEqual(ct.compute_status(self.csv, self.config).done, 5)

    def test_ctrl_c_is_handled_and_progress_is_kept(self):
        write_input_csv(self.csv, self.basic_rows())
        tr = FakeTranslator(raise_on_call={2: KeyboardInterrupt()})
        result = self.run_all(tr)
        self.assertEqual(result.stopped_reason, "interrupted")
        self.assertEqual(ct.compute_status(self.csv, self.config).done, 1)

    def test_identical_texts_are_translated_once(self):
        rows = [make_row(0, "Yes"), make_row(1, "Yes"), make_row(2, "No"), make_row(3, "Yes")]
        write_input_csv(self.csv, rows)
        tr = FakeTranslator()
        result = self.run_all(tr)
        self.assertEqual(tr.calls, ["Yes", "No"])
        self.assertEqual((result.translated, result.reused), (2, 2))
        _, out_rows = read_out(ct.export_final(self.csv, self.config).path)
        self.assertEqual([r["traduccion"] for r in out_rows], ["ES:Yes", "ES:Yes", "ES:No", "ES:Yes"])

    def test_identical_failing_texts_are_not_retried_in_same_run(self):
        rows = [make_row(0, "Bad @X@"), make_row(1, "Bad @X@")]
        write_input_csv(self.csv, rows)
        tr = FakeTranslator(pending_texts={"Bad @X@"})
        result = self.run_all(tr)
        self.assertEqual(len(tr.calls), 1)
        self.assertEqual(result.pending, 2)

    def test_manual_translations_are_preserved_and_not_sent(self):
        rows = [make_row(0, "Hello", traduccion="Hola (manual)"), make_row(1, "Bye")]
        write_input_csv(self.csv, rows)
        tr = FakeTranslator()
        result = self.run_all(tr)
        self.assertEqual(tr.calls, ["Bye"])
        self.assertEqual(result.skipped_manual, 1)
        _, out_rows = read_out(ct.export_final(self.csv, self.config).path)
        self.assertEqual(out_rows[0]["traduccion"], "Hola (manual)")

    def test_rows_without_original_are_skipped(self):
        write_input_csv(self.csv, [make_row(0, ""), make_row(1, "Hi")])
        tr = FakeTranslator()
        result = self.run_all(tr)
        self.assertEqual(tr.calls, ["Hi"])
        self.assertEqual(result.skipped_empty, 1)

    def test_text_without_words_is_copied_and_counts_as_done(self):
        write_input_csv(self.csv, [make_row(0, "@BREEDER_NAME@")])
        real = tt.SafeTranslator(FakeTranslator(), self.config)
        result = self.run_all(real)
        self.assertEqual(result.copied, 1)
        _, out_rows = read_out(ct.export_final(self.csv, self.config).path)
        self.assertEqual(out_rows[0]["traduccion"], "@BREEDER_NAME@")

    def test_infra_failures_stop_the_run_and_are_retried_automatically_on_resume(self):
        rows = [make_row(i, "Text %d" % i) for i in range(6)]
        write_input_csv(self.csv, rows)
        infra = {r["original"] for r in rows[1:4]}
        tr = FakeTranslator(infra_texts=infra)
        result = self.run_all(tr)           # fallos_consecutivos_maximos = 3
        self.assertEqual(result.stopped_reason, "too_many_failures")
        self.assertEqual(len(tr.calls), 4)
        resumed = FakeTranslator()
        self.run_all(resumed)                # los fallos de infraestructura se reintentan solos
        self.assertEqual(resumed.calls, ["Text 1", "Text 2", "Text 3", "Text 4", "Text 5"])
        self.assertEqual(ct.compute_status(self.csv, self.config).done, 6)

    def test_text_problem_pending_is_only_retried_when_requested(self):
        write_input_csv(self.csv, [make_row(0, "Bad @X@"), make_row(1, "Good")])
        self.run_all(FakeTranslator(pending_texts={"Bad @X@"}))
        again = FakeTranslator()
        self.run_all(again)
        self.assertEqual(again.calls, [])
        retry = FakeTranslator()
        self.run_all(retry, retry_pending=True)
        self.assertEqual(retry.calls, ["Bad @X@"])
        self.assertEqual(ct.compute_status(self.csv, self.config).pending, 0)

    def test_progress_file_with_truncated_last_line_is_tolerated(self):
        write_input_csv(self.csv, self.basic_rows())
        self.run_all(FakeTranslator(), limit=2)
        progress = ct.default_workdir(self.csv) / ct.ProgressStore.FILE_NAME
        with progress.open("a", encoding="utf-8") as f:
            f.write('{"clave": "abc", "estado": "ok", "traduc')       # corte a mitad de línea
        status = ct.compute_status(self.csv, self.config)
        self.assertEqual(status.done, 2)
        self.assertEqual(status.corrupt_progress_lines, 1)
        tr = FakeTranslator()
        self.run_all(tr)
        self.assertEqual(len(tr.calls), 3)
        # lo agregado después del corte quedó legible
        self.assertEqual(ct.compute_status(self.csv, self.config).done, 5)

    def test_changed_original_is_not_matched_to_old_progress(self):
        write_input_csv(self.csv, [make_row(0, "Hello")])
        self.run_all(FakeTranslator())
        write_input_csv(self.csv, [make_row(0, "Hello there")])
        tr = FakeTranslator()
        self.run_all(tr)
        self.assertEqual(tr.calls, ["Hello there"])

    def test_export_never_overwrites_existing_files(self):
        write_input_csv(self.csv, [make_row(0, "Hi")])
        self.run_all(FakeTranslator())
        first = ct.export_final(self.csv, self.config).path
        second = ct.export_final(self.csv, self.config).path
        self.assertNotEqual(first, second)
        self.assertTrue(Path(first).exists() and Path(second).exists())
        self.assertTrue(str(second).endswith("_traducido_2.csv"))

    def test_export_blocks_a_tampered_translation_that_lost_a_variable(self):
        write_input_csv(self.csv, [make_row(0, "Hello @BREEDER_NAME@")])
        self.run_all(FakeTranslator(mapping={"Hello @BREEDER_NAME@": "Hola @NOMBRE@"}))
        exp = ct.export_final(self.csv, self.config)
        _, out_rows = read_out(exp.path)
        self.assertEqual(out_rows[0]["traduccion"], "Hello @BREEDER_NAME@")   # no se guarda dañada
        self.assertEqual(len(exp.blocked), 1)

    def test_export_warns_about_manual_translation_with_wrong_variables_without_changing_it(self):
        write_input_csv(self.csv, [make_row(0, "Hello @BREEDER_NAME@", traduccion="Hola @NOMBRE@")])
        self.run_all(FakeTranslator())
        exp = ct.export_final(self.csv, self.config)
        _, out_rows = read_out(exp.path)
        self.assertEqual(out_rows[0]["traduccion"], "Hola @NOMBRE@")
        self.assertEqual(len(exp.warnings), 1)

    def test_special_characters_survive_the_whole_pipeline(self):
        special = "ñ Ñ á é í ó ú ü ¿ ¡"
        write_input_csv(self.csv, [make_row(0, "Hello")])
        self.run_all(FakeTranslator(mapping={"Hello": special}))
        _, out_rows = read_out(ct.export_final(self.csv, self.config).path)
        self.assertEqual(out_rows[0]["traduccion"], special)

    def test_status_counts(self):
        rows = self.basic_rows() + [make_row(5, "Hola", traduccion="Hola manual"), make_row(6, "")]
        write_input_csv(self.csv, rows)
        self.run_all(FakeTranslator(pending_texts={"Press any key."}), limit=4)
        s = ct.compute_status(self.csv, self.config)
        self.assertEqual(s.total_rows, 7)
        self.assertEqual(s.to_translate, 5)
        self.assertEqual((s.done, s.pending, s.unprocessed), (3, 1, 1))
        self.assertEqual((s.skipped_manual, s.skipped_empty), (1, 1))
        self.assertEqual(s.pending_items[0][1], "KEY_2")


class IntegrationWithFakeOllamaTests(Base):
    """CSV -> SafeTranslator -> OllamaClient -> servidor HTTP falso -> CSV."""

    def test_end_to_end_over_http_with_a_misbehaving_first_attempt(self):
        dictionary = {"Hello": "Hola", "welcome to": "bienvenido a", "Press any key.": "Pulsa cualquier tecla.",
                      "loves": "ama a"}

        def model(prompt, payload):
            text = prompt.split("\n\n\n", 1)[1]
            strict = "IMPORTANT" in prompt
            if not strict and "ZXQPH0002QXZ" in text:
                # primer intento: el modelo "traduce" el segundo marcador (el fallo real a evitar)
                return text.replace("ZXQPH0002QXZ", "@NOMBRE_DEL_MUNDO@")
            for en, es in dictionary.items():
                text = text.replace(en, es)
            return text

        rows = [make_row(0, "Hello @BREEDER_NAME@, welcome to @WORLD_NAME@!"),
                make_row(1, "Press any key."),
                make_row(2, "@MONSTER_RACE@ loves @MONSTER_RACE@.")]
        write_input_csv(self.csv, rows)
        before = sha(self.csv)
        with FakeOllama(model) as server:
            cfg = tc.Config(ollama_url=server.base_url, retry_delay_seconds=0.0, timeout_seconds=10)
            client = oc.OllamaClient(cfg.ollama_url, cfg.model, cfg.timeout_seconds)
            client.check()
            translator = tt.SafeTranslator(client, cfg, sleep=lambda s: None)
            result = ct.run_translation(self.csv, translator, cfg)
            self.assertEqual((result.translated, result.pending), (3, 0))
            self.assertEqual(len(server.requests), 5)                 # filas 1 y 3: un reintento estricto cada una
            for req in server.requests:
                prompt = req["prompt"]
                self.assertNotIn("@BREEDER_NAME@", prompt)
                self.assertNotIn("@WORLD_NAME@", prompt)
                self.assertNotIn("@MONSTER_RACE@", prompt)
            exp = ct.export_final(self.csv, cfg)
        _, out_rows = read_out(exp.path)
        self.assertEqual(out_rows[0]["traduccion"], "Hola @BREEDER_NAME@, bienvenido a @WORLD_NAME@!")
        self.assertEqual(out_rows[1]["traduccion"], "Pulsa cualquier tecla.")
        self.assertEqual(out_rows[2]["traduccion"], "@MONSTER_RACE@ ama a @MONSTER_RACE@.")
        self.assertEqual(sha(self.csv), before)

    def test_model_that_always_breaks_variables_leaves_rows_pending(self):
        write_input_csv(self.csv, [make_row(0, "Hello @BREEDER_NAME@")])
        with FakeOllama(lambda prompt, payload: "Hola @NOMBRE_DEL_CRÍA@") as server:
            cfg = tc.Config(ollama_url=server.base_url, retry_delay_seconds=0.0, max_retries=2)
            translator = tt.SafeTranslator(oc.OllamaClient(cfg.ollama_url, cfg.model, 10), cfg, sleep=lambda s: None)
            result = ct.run_translation(self.csv, translator, cfg)
            self.assertEqual((result.translated, result.pending), (0, 1))
            self.assertEqual(len(server.requests), 3)
        exp = ct.export_final(self.csv, cfg)
        _, out_rows = read_out(exp.path)
        self.assertEqual(out_rows[0]["traduccion"], "Hello @BREEDER_NAME@")
        self.assertEqual(exp.pending, 1)

    def test_ollama_not_started_stops_cleanly(self):
        import urllib.error
        write_input_csv(self.csv, [make_row(0, "Hello"), make_row(1, "Bye")])
        cfg = tc.Config(retry_delay_seconds=0.0, timeout_seconds=2)
        client = oc.OllamaClient("http://127.0.0.1:11434", cfg.model, 2)

        def refuse(*args, **kwargs):      # "Ollama apagado", sin depender de la velocidad del sistema
            raise urllib.error.URLError(ConnectionRefusedError(10061, "conexión rechazada"))
        client._opener.open = refuse
        translator = tt.SafeTranslator(client, cfg, sleep=lambda s: None)
        result = ct.run_translation(self.csv, translator, cfg)
        self.assertEqual(result.stopped_reason, "ollama_unavailable")
        self.assertEqual(ct.compute_status(self.csv, cfg).unprocessed, 2)   # nada quedó marcado como traducido


if __name__ == "__main__":
    unittest.main()
