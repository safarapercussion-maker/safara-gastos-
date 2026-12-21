"""Regresiones de planificación, pausa y puntos de ensayos."""

from pathlib import Path
import datetime as dt
import unittest
from unittest.mock import Mock

from safara_ensayos import UBICACION_BARA, UBICACION_ZIZUR, aviso_ensayo_extraordinario_reyes
from safara_supabase_storage import SupabaseSafaraStorage, SupabaseStorageOperationError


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

    def test_actualizar_plan_lee_returning_antes_de_auditar_y_pausa_dos_semanas(self):
        cursor = Mock()
        storage = SupabaseSafaraStorage.__new__(SupabaseSafaraStorage)
        storage._run = lambda callback: callback(cursor)
        plan1 = {"ciclo_id": "2026-W52", "ubicacion": UBICACION_BARA, "estado": "PAUSADO"}
        plan2 = {"ciclo_id": "2026-W53", "ubicacion": UBICACION_BARA, "estado": "PAUSADO"}
        cursor.fetchone.side_effect = [{"id": "admin"}, None, plan1, plan2]
        resultado = storage.actualizar_plan_ensayo(
            "2026-W52", dt.date(2026, 12, 21), UBICACION_BARA, True,
            "Navidad", "Administración", semanas_pausa=2)
        self.assertEqual(resultado, plan1)
        inserciones = [call.args for call in cursor.execute.call_args_list
                      if "insert into safara.ensayos_planificacion" in call.args[0]]
        self.assertEqual([x[1][0] for x in inserciones], ["2026-W52", "2026-W53"])
        self.assertEqual([x[1][1] for x in inserciones], [dt.date(2026, 12, 21), dt.date(2026, 12, 28)])
        self.assertEqual(cursor.fetchone.call_count, 4)
        self.assertEqual(sum("insert into safara.auditoria" in c.args[0] for c in cursor.execute.call_args_list), 2)

    def test_no_modifica_semana_cerrada_o_sin_permiso(self):
        cursor = Mock()
        storage = SupabaseSafaraStorage.__new__(SupabaseSafaraStorage)
        storage._run = lambda callback: callback(cursor)
        cursor.fetchone.side_effect = [{"id": "admin"}, {"cerrado": True}]
        self.assertIsNone(storage.actualizar_plan_ensayo(
            "2026-W52", dt.date(2026, 12, 21), UBICACION_BARA, True, "", "Admin", 2))
        self.assertFalse(any("insert into safara.ensayos_planificacion" in c.args[0]
                             for c in cursor.execute.call_args_list))
        cursor.reset_mock()
        cursor.fetchone.side_effect = [None]
        with self.assertRaises(SupabaseStorageOperationError):
            storage.actualizar_plan_ensayo(
                "2026-W52", dt.date(2026, 12, 21), UBICACION_BARA, True, "", "Socio")

    def test_voto_ensayo_o_cena_en_semana_pausada_se_rechaza(self):
        for encuesta in ("ensayo_proximo", "cena_proxima"):
            cursor = Mock()
            storage = SupabaseSafaraStorage.__new__(SupabaseSafaraStorage)
            storage._run = lambda callback: callback(cursor)
            cursor.fetchone.return_value = {"estado": "PAUSADO"}
            with self.assertRaisesRegex(SupabaseStorageOperationError, "pausa de ensayo"):
                storage.guardar_voto(encuesta, "2026-W52", "Safarer", "SI")
            self.assertFalse(any("insert into safara.votos" in c.args[0]
                                 for c in cursor.execute.call_args_list))

    def test_aviso_reyes_es_temporal_y_pendiente_de_confirmacion(self):
        self.assertIn("4 de enero", aviso_ensayo_extraordinario_reyes(dt.datetime(2027, 1, 4, 12)))
        self.assertIn("pendientes de confirmar", aviso_ensayo_extraordinario_reyes(dt.datetime(2026, 12, 25, 12)))
        self.assertEqual(aviso_ensayo_extraordinario_reyes(dt.datetime(2027, 1, 5, 0)), "")

    def test_points_are_derived_from_current_affirmative_votes(self):
        self.assertIn("def obtener_puntuacion_asistencia", STORAGE)
        self.assertIn("v.respuesta = 'SI'", STORAGE)
        self.assertIn("v.encuesta_id = 'ensayo_proximo'", STORAGE)
        self.assertIn("starts_with(v.encuesta_id, 'bolo_')", STORAGE)
        self.assertIn("2 * count(*)", STORAGE)
        self.assertIn("plan.ciclo_id = v.ciclo_id and plan.estado = 'PAUSADO'", STORAGE)

    def test_administration_exposes_manual_plan_but_not_manual_points(self):
        self.assertIn("GUARDAR PLAN DEL ENSAYO", APP)
        self.assertIn("Esta semana no hay ensayo", APP)
        self.assertNotIn("CONFIRMAR ASISTENCIA Y SUMAR PUNTOS", APP)
        self.assertIn("Puntuación asistencia Safarers", APP)


if __name__ == "__main__":
    unittest.main()
