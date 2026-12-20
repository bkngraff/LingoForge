# -*- coding: utf-8 -*-
"""Pruebas de la protección de variables (@NOMBRE@) frente al modelo."""
import unittest

import variable_protection as vp


def roundtrip(original, simulated_translation, **kwargs):
    protected = vp.protect(original)
    return protected, vp.validate_and_restore(protected, simulated_translation, **kwargs)


class DetectionTests(unittest.TestCase):
    def test_detects_known_and_new_variables(self):
        text = ("@BREEDER_NAME@ @MONSTER_RACE@ @WORLD_NAME@ "
                "@ORGASM_TOY_SENSATION@ @RANDOM_TOY_SENSATION@ @NEW_VAR_42@")
        self.assertEqual(
            vp.extract_variables(text),
            ["@BREEDER_NAME@", "@MONSTER_RACE@", "@WORLD_NAME@",
             "@ORGASM_TOY_SENSATION@", "@RANDOM_TOY_SENSATION@", "@NEW_VAR_42@"],
        )

    def test_adjacent_variables_are_both_detected(self):
        self.assertEqual(vp.extract_variables("@A@@B@"), ["@A@", "@B@"])

    def test_lone_at_sign_is_not_a_variable(self):
        self.assertEqual(vp.extract_variables("mail me @ home, 5 @ 6"), [])

    def test_placeholders_store_value_and_position(self):
        text = "Hello @BREEDER_NAME@, welcome to @WORLD_NAME@!"
        p = vp.protect(text)
        self.assertEqual([x.value for x in p.placeholders], ["@BREEDER_NAME@", "@WORLD_NAME@"])
        for ph in p.placeholders:
            self.assertEqual(text[ph.start:ph.end], ph.value)


class ProtectionFormatTests(unittest.TestCase):
    def test_protected_text_matches_spec_example(self):
        p = vp.protect("Hello @BREEDER_NAME@, welcome to @WORLD_NAME@!")
        self.assertEqual(p.protected, "Hello ZXQPH0001QXZ, welcome to ZXQPH0002QXZ!")

    def test_each_occurrence_gets_its_own_token(self):
        p = vp.protect("@MONSTER_RACE@ loves @MONSTER_RACE@.")
        self.assertEqual(p.protected, "ZXQPH0001QXZ loves ZXQPH0002QXZ.")

    def test_original_text_is_not_mutated(self):
        original = "Hi @BREEDER_NAME@"
        p = vp.protect(original)
        self.assertEqual(p.original, "Hi @BREEDER_NAME@")

    def test_token_collision_with_original_text_is_avoided(self):
        original = "Code ZXQPH0001QXZ and @BREEDER_NAME@ and qxz"
        p = vp.protect(original)
        self.assertNotEqual(p.prefix, "ZXQPH")
        self.assertIn("Code ZXQPH0001QXZ and", p.protected)  # el texto real queda intacto
        token = p.placeholders[0].token
        self.assertNotIn(token, original)
        # el viaje de ida y vuelta sigue funcionando
        translated = p.protected.replace("Code", "Codigo")
        result = vp.validate_and_restore(p, translated)
        self.assertTrue(result.ok, result.problems)
        self.assertEqual(result.text, "Codigo ZXQPH0001QXZ and @BREEDER_NAME@ and qxz")

    def test_text_without_variables_is_untouched(self):
        p = vp.protect("Just a normal sentence.")
        self.assertEqual(p.protected, "Just a normal sentence.")
        self.assertEqual(p.placeholders, [])


class SpecTestsAtoG(unittest.TestCase):
    def test_A_single_variable(self):
        _, r = roundtrip("Hello @BREEDER_NAME@!", "¡Hola, ZXQPH0001QXZ!")
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, "¡Hola, @BREEDER_NAME@!")

    def test_B_several_variables(self):
        _, r = roundtrip("Welcome @BREEDER_NAME@ to @WORLD_NAME@.",
                         "Bienvenido ZXQPH0001QXZ a ZXQPH0002QXZ.")
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, "Bienvenido @BREEDER_NAME@ a @WORLD_NAME@.")

    def test_C_repeated_variable(self):
        _, r = roundtrip("@MONSTER_RACE@ loves @MONSTER_RACE@.",
                         "ZXQPH0001QXZ ama a ZXQPH0002QXZ.")
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, "@MONSTER_RACE@ ama a @MONSTER_RACE@.")

    def test_C_repeated_variable_tokens_swapped_by_model_is_harmless(self):
        _, r = roundtrip("@MONSTER_RACE@ loves @MONSTER_RACE@.",
                         "ZXQPH0002QXZ ama a ZXQPH0001QXZ.")
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, "@MONSTER_RACE@ ama a @MONSTER_RACE@.")

    def test_D_model_alters_marker_is_rejected(self):
        altered = [
            "¡Hola, ZXQPH 0001 QXZ!",
            "¡Hola, zxqph0001qxz!",
            "¡Hola, ZXQPH001QXZ!",
            "¡Hola, ZXQPH0001QX!",
            "¡Hola, ZXQPH0001QXZ_!QXZ",
        ]
        for translation in altered:
            with self.subTest(translation=translation):
                _, r = roundtrip("Hello @BREEDER_NAME@!", translation)
                self.assertFalse(r.ok)
                self.assertIsNone(r.text)
                self.assertTrue(r.problems)

    def test_D_model_translates_the_variable_itself_is_rejected(self):
        # el fallo real observado: @BREEDER_NAME@ -> @NOMBRE_DEL_CRÍA@
        _, r = roundtrip("Hello @BREEDER_NAME@!", "¡Hola, @NOMBRE_DEL_CRÍA@!")
        self.assertFalse(r.ok)
        self.assertIn("marcador_faltante", r.codes)
        _, r = roundtrip("Hello @BREEDER_NAME@!", "¡Hola, @NOMBRE_DEL_CRIA@!")
        self.assertFalse(r.ok)

    def test_D_invented_variable_next_to_valid_marker_is_rejected(self):
        _, r = roundtrip("Hello @BREEDER_NAME@!", "¡Hola, ZXQPH0001QXZ @EXTRA_VAR@!")
        self.assertFalse(r.ok)
        self.assertIn("variable_inventada", r.codes)

    def test_E_model_removes_marker_is_rejected(self):
        _, r = roundtrip("Welcome @BREEDER_NAME@ to @WORLD_NAME@.", "Bienvenido a ZXQPH0002QXZ.")
        self.assertFalse(r.ok)
        self.assertIsNone(r.text)
        self.assertIn("marcador_faltante", r.codes)

    def test_E_model_removes_all_markers_is_rejected(self):
        _, r = roundtrip("Hello @BREEDER_NAME@!", "¡Hola!")
        self.assertFalse(r.ok)
        self.assertIsNone(r.text)

    def test_F_text_without_variables(self):
        _, r = roundtrip("Press any key to continue.", "Pulsa cualquier tecla para continuar.")
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, "Pulsa cualquier tecla para continuar.")

    def test_G_special_characters_are_preserved(self):
        special = "ñ Ñ á é í ó ú ü ¿ ¡"
        _, r = roundtrip("Hi @BREEDER_NAME@", "{} ZXQPH0001QXZ".format(special))
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, special + " @BREEDER_NAME@")
        _, r = roundtrip("Plain text", special)
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, special)


class RejectionTests(unittest.TestCase):
    def test_duplicated_marker_is_rejected(self):
        _, r = roundtrip("Hello @BREEDER_NAME@!", "Hola ZXQPH0001QXZ ZXQPH0001QXZ")
        self.assertFalse(r.ok)
        self.assertIn("marcador_duplicado", r.codes)

    def test_unknown_marker_is_rejected(self):
        _, r = roundtrip("Hello @BREEDER_NAME@!", "Hola ZXQPH0001QXZ ZXQPH0007QXZ")
        self.assertFalse(r.ok)
        self.assertIn("marcador_desconocido", r.codes)

    def test_changed_number_of_occurrences_is_rejected(self):
        _, r = roundtrip("@MONSTER_RACE@ loves @MONSTER_RACE@.", "ZXQPH0001QXZ ama.")
        self.assertFalse(r.ok)
        _, r = roundtrip("@MONSTER_RACE@ loves @MONSTER_RACE@.",
                         "ZXQPH0001QXZ ama a ZXQPH0002QXZ y ZXQPH0002QXZ.")
        self.assertFalse(r.ok)

    def test_empty_response_is_rejected(self):
        for empty in ("", "   \n", None):
            with self.subTest(empty=empty):
                _, r = roundtrip("Hello @BREEDER_NAME@!", empty)
                self.assertFalse(r.ok)
                self.assertIn("respuesta_vacia", r.codes)
        _, r = roundtrip("Hello", "")
        self.assertFalse(r.ok)

    def test_stray_at_sign_change_is_rejected(self):
        _, r = roundtrip("Hello @BREEDER_NAME@ @", "Hola ZXQPH0001QXZ")
        self.assertFalse(r.ok)
        self.assertIn("arroba_suelta", r.codes)

    def test_lone_at_sign_preserved_is_accepted(self):
        _, r = roundtrip("Meet @ the gate, @BREEDER_NAME@", "Nos vemos @ la puerta, ZXQPH0001QXZ")
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, "Nos vemos @ la puerta, @BREEDER_NAME@")

    def test_suspiciously_long_response_is_rejected(self):
        _, r = roundtrip("Hello @BREEDER_NAME@!", "Hola ZXQPH0001QXZ " + "blah " * 80, max_length_ratio=4.0)
        self.assertFalse(r.ok)
        self.assertIn("respuesta_demasiado_larga", r.codes)

    def test_all_problems_are_reported_together(self):
        _, r = roundtrip("A @X_1@ B @Y_2@", "A ZXQPH0001QXZ ZXQPH0001QXZ")
        self.assertFalse(r.ok)
        self.assertIn("marcador_duplicado", r.codes)
        self.assertIn("marcador_faltante", r.codes)


class RestoreTests(unittest.TestCase):
    def test_many_variables_restore_correctly(self):
        names = ["@V%d@" % i for i in range(1, 13)]
        original = " ".join(names)
        p = vp.protect(original)
        r = vp.validate_and_restore(p, p.protected)
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, original)

    def test_model_may_reorder_variables(self):
        _, r = roundtrip("@A@ meets @B@", "ZXQPH0002QXZ conoce a ZXQPH0001QXZ")
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, "@B@ conoce a @A@")

    def test_restore_or_raise(self):
        p = vp.protect("Hello @BREEDER_NAME@!")
        self.assertEqual(vp.restore_or_raise(p, "Hola ZXQPH0001QXZ"), "Hola @BREEDER_NAME@")
        with self.assertRaises(vp.PlaceholderValidationError):
            vp.restore_or_raise(p, "Hola")

    def test_same_variables_helper(self):
        self.assertTrue(vp.same_variables("Hi @A@ and @B@", "Hola @B@ y @A@"))
        self.assertFalse(vp.same_variables("Hi @A@", "Hola @NOMBRE@"))
        self.assertFalse(vp.same_variables("Hi @A@ @A@", "Hola @A@"))
        self.assertTrue(vp.same_variables("No vars", "Sin variables"))


class ExtraPatternTests(unittest.TestCase):
    def test_extra_patterns_are_protected_too(self):
        p = vp.protect("Deal {0} damage to <b>@ENEMY@</b>", extra_patterns=[r"\{[0-9]+\}", r"</?b>"])
        self.assertEqual(len(p.placeholders), 4)
        r = vp.validate_and_restore(p, "Inflige " + p.placeholders[0].token + " de daño a "
                                    + p.placeholders[1].token + p.placeholders[2].token + p.placeholders[3].token)
        self.assertTrue(r.ok, r.problems)
        self.assertEqual(r.text, "Inflige {0} de daño a <b>@ENEMY@</b>")

    def test_invalid_or_empty_matching_pattern_is_refused(self):
        with self.assertRaises(vp.ProtectionError):
            vp.protect("x", extra_patterns=["("])
        with self.assertRaises(vp.ProtectionError):
            vp.protect("x", extra_patterns=["a*"])


if __name__ == "__main__":
    unittest.main()
