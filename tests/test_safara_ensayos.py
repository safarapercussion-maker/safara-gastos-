import datetime as dt
import unittest
from zoneinfo import ZoneInfo

from safara_ensayos import (
    UBICACION_BARA,
    UBICACION_ZIZUR,
    ciclos_que_deben_cerrarse,
    informacion_ensayo,
    informacion_ensayo_visible,
    resultado_quorum,
)


MADRID = ZoneInfo("Europe/Madrid")


class CicloEnsayosTests(unittest.TestCase):
    def test_lunes_antes_de_las_ocho_mantiene_la_semana_anterior(self):
        info = informacion_ensayo(dt.datetime(2026, 11, 23, 7, 59, tzinfo=MADRID))
        self.assertEqual(info["ciclo_id"], "2026-W47")
        self.assertFalse(info["votacion_abierta"])
        self.assertEqual(info["ubicacion_nombre"], UBICACION_ZIZUR)

    def test_lunes_a_las_ocho_abre_nueva_encuesta_en_bara(self):
        info = informacion_ensayo(dt.datetime(2026, 11, 23, 8, 0, tzinfo=MADRID))
        self.assertEqual(info["ciclo_id"], "2026-W48")
        self.assertTrue(info["votacion_abierta"])
        self.assertEqual(info["ubicacion_nombre"], UBICACION_BARA)

    def test_viernes_a_las_diecinueve_treinta_cierra_la_encuesta(self):
        antes = informacion_ensayo(dt.datetime(2026, 11, 20, 19, 29, tzinfo=MADRID))
        self.assertTrue(antes["votacion_abierta"])
        info = informacion_ensayo(dt.datetime(2026, 11, 20, 19, 30, tzinfo=MADRID))
        self.assertFalse(info["votacion_abierta"])
        self.assertEqual(info["hora"], "19:30h")

    def test_recordatorio_cambia_el_viernes_despues_del_cierre(self):
        antes = dt.datetime(2026, 11, 27, 21, 29, tzinfo=MADRID)
        despues = antes + dt.timedelta(minutes=1)
        self.assertEqual(informacion_ensayo_visible(antes)["ubicacion_nombre"], UBICACION_BARA)
        self.assertEqual(informacion_ensayo_visible(despues)["ubicacion_nombre"], UBICACION_ZIZUR)
        self.assertFalse(informacion_ensayo(despues)["votacion_abierta"])
        self.assertFalse(informacion_ensayo_visible(despues)["votacion_abierta"])

    def test_preview_del_lunes_no_abre_antes_de_las_ocho(self):
        antes = dt.datetime(2026, 11, 30, 7, 59, tzinfo=MADRID)
        apertura = antes + dt.timedelta(minutes=1)
        self.assertEqual(informacion_ensayo_visible(antes)["fecha"], dt.date(2026, 12, 4))
        self.assertEqual(informacion_ensayo(antes)["ciclo_id"], "2026-W48")
        self.assertFalse(informacion_ensayo(antes)["votacion_abierta"])
        self.assertEqual(informacion_ensayo(apertura)["ciclo_id"], "2026-W49")
        self.assertTrue(informacion_ensayo(apertura)["votacion_abierta"])

    def test_cena_visible_hasta_2130_y_desde_lunes_0800(self):
        casos = [
            (dt.datetime(2026, 11, 27, 19, 29, tzinfo=MADRID), True, True),
            (dt.datetime(2026, 11, 27, 19, 30, tzinfo=MADRID), True, False),
            (dt.datetime(2026, 11, 27, 21, 29, tzinfo=MADRID), True, False),
            (dt.datetime(2026, 11, 27, 21, 30, tzinfo=MADRID), False, False),
            (dt.datetime(2026, 11, 29, 14, 0, tzinfo=MADRID), False, False),
            (dt.datetime(2026, 11, 30, 7, 59, tzinfo=MADRID), False, False),
            (dt.datetime(2026, 11, 30, 8, 0, tzinfo=MADRID), True, True),
        ]
        for instante, visible, abierta in casos:
            with self.subTest(instante=instante):
                ensayo = informacion_ensayo(instante)
                agenda = informacion_ensayo_visible(instante)
                self.assertEqual(ensayo["ciclo_id"] == agenda["ciclo_id"], visible)
                self.assertEqual(ensayo["votacion_abierta"], abierta)

    def test_quorum_exige_personas_repenike_y_caja(self):
        self.assertEqual(resultado_quorum(6, 1, 1), "CONFIRMADO")
        self.assertEqual(resultado_quorum(5, 1, 1), "NO_REALIZADO")
        self.assertEqual(resultado_quorum(6, 0, 1), "NO_REALIZADO")
        self.assertEqual(resultado_quorum(6, 1, 0), "NO_REALIZADO")

    def test_cierre_del_viernes_incluye_semana_actual(self):
        ciclos = ciclos_que_deben_cerrarse(dt.datetime(2026, 11, 20, 19, 31, tzinfo=MADRID))
        self.assertEqual(ciclos[0]["ciclo_id"], "2026-W47")


if __name__ == "__main__":
    unittest.main()
