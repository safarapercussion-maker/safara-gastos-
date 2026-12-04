"""Regresiones de importes opcionales y precisión monetaria en bolos."""
import datetime as dt
from decimal import Decimal
import unittest
from unittest.mock import Mock

from safara_supabase_storage import SupabaseSafaraStorage, _importe_actuacion


class ImporteActuacionTests(unittest.TestCase):
    def test_importe_vacio_y_cero_tienen_significados_distintos(self):
        self.assertIsNone(_importe_actuacion(None))
        self.assertEqual(_importe_actuacion(0), Decimal("0.00"))
        self.assertEqual(_importe_actuacion("1250.37"), Decimal("1250.37"))
        for incorrecto in ("NaN", "Infinity", "-1", "1.235", "10000000000"):
            with self.subTest(importe=incorrecto), self.assertRaises(ValueError):
                _importe_actuacion(incorrecto)

    def test_edita_el_importe_del_mismo_bolo_sin_tocar_votos(self):
        cursor = Mock()
        storage = object.__new__(SupabaseSafaraStorage)
        storage._run = lambda callback: callback(cursor)
        fecha = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
        ficha = dict(hora="19:00h", lugar="Local", enlace_maps="", estado="EVALUACION",
                     actualizado_en=fecha, importe=None)
        cursor.fetchone.side_effect = [{"id": "admin"}, ficha]
        data = dict(hora=ficha["hora"], lugar=ficha["lugar"], enlace_maps="",
                    actualizado_en=fecha.isoformat(), importe=0)
        self.assertEqual(storage.editar_actuacion(21, data, "Admin"), "editada")
        ejecuciones = [c.args for c in cursor.execute.call_args_list]
        sql, params = next(c for c in ejecuciones if c[0].startswith("update "))
        self.assertIn("importe=%s", sql)
        self.assertEqual(params[-2:], (Decimal("0.00"), 21))
        self.assertFalse(any("safara.votos" in c[0] for c in ejecuciones))

    def test_se_puede_publicar_bolo_con_importe(self):
        cursor = Mock()
        storage = object.__new__(SupabaseSafaraStorage)
        storage._run = lambda callback: callback(cursor)
        fecha = dt.datetime(2026, 12, 4, tzinfo=dt.timezone.utc)
        cursor.fetchone.side_effect = [{"id": "admin"}, {"id": 21, "actualizado_en": fecha}]
        data = dict(titulo="Bolo", hora="19:00h", lugar="Local", enlace_maps="", estado="EVALUACION",
                    fecha=fecha.date(), importe=350.25)
        self.assertEqual(storage.crear_actuacion(data, "Admin")["id"], 21)
        sql, params = cursor.execute.call_args.args
        self.assertIn("enlace_maps, importe)", sql)
        self.assertEqual(params[-1], Decimal("350.25"))
