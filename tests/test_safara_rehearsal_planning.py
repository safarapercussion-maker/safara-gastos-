"""Regresiones de planificación, pausa y puntos de ensayos."""

from pathlib import Path
import unittest

from safara_ensayos import UBICACION_BARA, UBICACION_ZIZUR
from safara_supabase_storage import SupabaseSafaraStorage


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = (
    ROOT / "supabase" / "migrations" / "20261120103000_add_rehearsal_planning_and_attendance.sql"
).read_text(encoding="utf-8")
STORAGE = (ROOT / "safara_supabase_storage.py").read_text(encoding="utf-8")
APP = (ROOT / "app_safara_test.py").read_text(encoding="utf-8")


class RehearsalPlanningTests(unittest.TestCase):
    def test_database_keeps_plans_pauses_and_confirmed_attendance(self):
        self.assertIn("safara.ensayos_planificacion", MIGRATION)
        self.assertIn("'PAUSADO'", MIGRATION)
        self.assertIn("safara.ensayos_asistencias", MIGRATION)
        self.assertIn("'CONFIRMADO', 'NO_REALIZADO', 'PAUSADO'", MIGRATION)

    def test_rotation_uses_the_last_active_location_not_a_paused_week(self):
        start = STORAGE.index("def obtener_o_crear_plan_ensayo")
        end = STORAGE.index("def actualizar_plan_ensayo", start)
        source = STORAGE[start:end]
        self.assertIn("estado='ACTIVO'", source)
        self.assertIn("order by lunes desc", source)
        self.assertEqual(SupabaseSafaraStorage._sede_siguiente(UBICACION_BARA, UBICACION_BARA), UBICACION_ZIZUR)
        self.assertEqual(SupabaseSafaraStorage._sede_siguiente(UBICACION_ZIZUR, UBICACION_ZIZUR), UBICACION_BARA)

    def test_points_are_derived_from_current_affirmative_votes(self):
        self.assertIn("def obtener_puntuacion_asistencia", STORAGE)
        self.assertIn("v.respuesta = 'SI'", STORAGE)
        self.assertIn("v.encuesta_id = 'ensayo_proximo'", STORAGE)
        self.assertIn("starts_with(v.encuesta_id, 'bolo_')", STORAGE)
        self.assertIn("2 * count(*)", STORAGE)

    def test_administration_exposes_manual_plan_but_not_manual_points(self):
        self.assertIn("GUARDAR PLAN DEL ENSAYO", APP)
        self.assertIn("Esta semana no hay ensayo", APP)
        self.assertNotIn("CONFIRMAR ASISTENCIA Y SUMAR PUNTOS", APP)
        self.assertIn("Puntuación asistencia Safarers", APP)


if __name__ == "__main__":
    unittest.main()
