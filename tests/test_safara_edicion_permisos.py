"""Regresiones de edición de bolos y permisos de administración."""

import datetime as dt
import json
import unittest
from unittest.mock import Mock

from safara_security import validar_enlace_maps
from safara_supabase_storage import SupabaseSafaraStorage, SupabaseStorageOperationError


class GestionSafaraTests(unittest.TestCase):
    def setUp(self):
        self.cursor = Mock()
        self.store = object.__new__(SupabaseSafaraStorage)
        self.store._run = lambda operation: operation(self.cursor)
        self.maestro = {"id": "id-maestro", "maestro_id": "id-maestro", "maestro_nombre": "Maestro ficticio"}
        self.admin = {"id": "id-admin", "maestro_id": "id-maestro", "maestro_nombre": "Maestro ficticio"}
        self.fecha = dt.datetime(2026, 12, 3, 11, tzinfo=dt.timezone.utc)
        self.link = "https://maps.app.goo.gl/punto-de-encuentro"
        self.valor = {"hora": "20:30h", "lugar": "Nuevo local", "enlace_maps": self.link,
                      "actualizado_en": self.fecha.isoformat()}
        self.ficha = {"hora": "20:00h", "lugar": "Local anterior", "estado": "CONFIRMADA",
                      "enlace_maps": "", "actualizado_en": self.fecha}

    def sql(self):
        return [(c.args[0], c.args[1] if len(c.args) > 1 else None)
                for c in self.cursor.execute.call_args_list]

    def test_mapas_acepta_compartidos_y_rechaza_enlaces_ajenos(self):
        self.assertEqual(validar_enlace_maps(self.link), self.link)
        self.assertEqual(validar_enlace_maps("https://www.google.es/maps?q=Pamplona"),
                         "https://www.google.es/maps?q=Pamplona")
        self.assertEqual(validar_enlace_maps("   "), "")
        for url in ("javascript:alert(1)", "https://www.google.com.ejemplo/maps",
                    "https://www.google.com@ejemplo.com/maps", "http://maps.app.goo.gl/abc"):
            self.assertIsNone(validar_enlace_maps(url))

    def test_edita_misma_ficha_y_no_toca_votos_estado_o_fecha(self):
        self.cursor.fetchone.side_effect = [self.admin, self.ficha]
        self.assertEqual(self.store.editar_actuacion(37, self.valor, "Admin"), "editada")
        cambios = [(s, args) for s,args in self.sql() if s.lstrip().startswith("update ")]
        self.assertEqual(len(cambios), 1)
        sql, args = cambios[0]
        self.assertIn("update safara.actuaciones set hora=%s, lugar=%s, enlace_maps=%s, cambios_aviso=%s", sql)
        self.assertTrue(sql.strip().endswith("where id=%s"))
        self.assertEqual(args, ("20:30h", "Nuevo local", self.link, "Hora, Lugar, Mapa", 37))
        self.assertFalse(any("safara.votos" in s for s,_ in self.sql()))


    def test_guarda_y_retira_ropa_sobre_el_bolo_original(self):
        ropa = {"camiseta": "camiseta roja Safara", "pantalon": "vaqueros claros"}
        ficha = {**self.ficha, "hora": "19:00h - 20:00h"}
        valores = {campo: ficha[campo] for campo in ("hora", "lugar", "enlace_maps")}
        valores["actualizado_en"] = self.fecha.isoformat()
        for anterior, nueva in (({}, ropa), (ropa, {})):
            self.cursor.reset_mock()
            self.cursor.fetchone.side_effect = [self.admin, {**ficha, "ropa_actuacion": anterior}]
            self.assertEqual(self.store.editar_actuacion(37, {**valores, "ropa_actuacion": nueva}, "Admin"), "editada")
            escrituras = [(sql, args) for sql, args in self.sql() if sql.lstrip().startswith("update ")]
            self.assertEqual(len(escrituras), 1)
            sql, args = escrituras[0]
            self.assertIn("ropa_actuacion=", sql)
            self.assertEqual(args[-1], 37)
            self.assertEqual(json.loads(args[-2]) if args[-2] else {}, nueva)
            self.assertFalse(any("safara.votos" in sql for sql, _ in self.sql()))

    def test_rechaza_prenda_que_no_existe(self):
        valores = {**self.valor, "ropa_actuacion": {"camiseta": "otra camiseta"}}
        self.assertEqual(self.store.editar_actuacion(37, valores, "Admin"), "invalida")
        self.cursor.execute.assert_not_called()

    def test_edicion_desactualizada_o_sin_permiso_no_escribe(self):
        otras = {**self.ficha, "actualizado_en": self.fecha + dt.timedelta(seconds=1)}
        for rows, resultado in (([None], "denegada"), ([self.admin, otras], "desactualizada")):
            self.cursor.reset_mock()
            self.cursor.fetchone.side_effect = rows
            self.assertEqual(self.store.editar_actuacion(37, self.valor, "Admin"), resultado)
            self.assertFalse(any(s.lstrip().startswith("update ") for s,_ in self.sql()))

    def test_solo_la_cuenta_maestra_puede_desactivar_y_conserva_el_historial(self):
        self.cursor.fetchone.side_effect = [self.admin]
        with self.assertRaises(SupabaseStorageOperationError):
            self.store.desactivar_usuario("Socio", actor="Admin")
        self.cursor.reset_mock()
        self.cursor.fetchone.side_effect = [self.maestro, {"id": "id-socio"}]
        self.assertTrue(self.store.desactivar_usuario("Socio", actor="Maestro"))
        self.assertTrue(any("activo=false" in s for s,_ in self.sql()))
        self.assertTrue(any("delete from safara.sesiones_navegador" in s for s,_ in self.sql()))
        self.assertFalse(any("delete from safara.usuarios" in s for s,_ in self.sql()))

    def test_retirada_revoca_sesiones_y_protege_a_la_cuenta_maestra(self):
        self.cursor.fetchone.side_effect = [self.admin, {"id": "id-maestro", "rol": "admin"}]
        with self.assertRaises(SupabaseStorageOperationError):
            self.store.actualizar_rol_usuario("Maestro", "usuario", "Admin")
        self.assertFalse(any("update safara.usuarios" in s for s,_ in self.sql()))
        self.cursor.reset_mock()
        self.cursor.fetchone.side_effect = [self.maestro, {"id": "id-admin", "rol": "admin"}, {"total": 2}]
        self.assertTrue(self.store.actualizar_rol_usuario("Admin", "usuario", "Maestro"))
        self.assertTrue(any("delete from safara.sesiones_navegador" in s for s,_ in self.sql()))
        self.assertTrue(any("insert into safara.auditoria" in s for s,_ in self.sql()))

    def test_alta_de_admin_no_retira_sesiones_ni_cambia_otras_cuentas(self):
        self.cursor.fetchone.side_effect = [self.admin, {"id": "id-socio", "rol": "usuario"}]
        self.assertTrue(self.store.actualizar_rol_usuario("Socio", "admin", "Admin"))
        self.assertFalse(any("delete from safara.sesiones_navegador" in s for s,_ in self.sql()))
        self.assertIn(("update safara.usuarios set rol=%s where id=%s", ("admin", "id-socio")), self.sql())

    def test_gestion_de_bolos_valida_permiso_antes_de_escribir(self):
        self.cursor.fetchone.return_value = None
        for operacion in (lambda: self.store.cambiar_estado_actuacion(37, "ANULADA", actor="Socio"),
                          lambda: self.store.eliminar_actuacion(37, actor="Socio")):
            with self.assertRaises(SupabaseStorageOperationError):
                operacion()
        self.assertFalse(any(s.lstrip().startswith(("delete ", "update ")) for s,_ in self.sql()))


    def test_agenda_solo_muestra_ropa_guardada_en_bolos_confirmados(self):
        import ast
        import tempfile
        from pathlib import Path
        from streamlit.testing.v1 import AppTest

        fuente = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
        agenda = next(
            nodo for nodo in ast.parse(fuente).body
            if isinstance(nodo, ast.If) and ast.unparse(nodo.test) == "seccion_activa == 'Agenda & Bolos'"
        )
        preparacion = """
import datetime
import html
import pandas as pd
import streamlit as st
seccion_activa = 'Agenda & Bolos'
QUORUM_BOLO_MINIMO = 8
usuario_actual = 'Socio ficticio'
def obtener_todos_votos_encuesta(key):
    return pd.DataFrame()
def escapar_html(texto):
    return html.escape(str(texto or ''))
def validar_enlace_maps(url):
    return ''
def render_control_encuesta_en_vivo(*args):
    pass
def mostrar_historico_actuaciones():
    pass
base = dict(fecha='2026-12-31', hora='19:30h', lugar='Local ficticio')
st.session_state.actuaciones = [
    dict(base, id=1, titulo='Confirmada con ropa', estado='CONFIRMADA',
         ropa_actuacion={'camiseta': 'camiseta roja Safara', 'pantalon': 'vaqueros claros'}),
    dict(base, id=2, titulo='Confirmada sin ropa', estado='CONFIRMADA'),
    dict(base, id=3, titulo='Standby con ropa', estado='STANDBY',
         ropa_actuacion={'sudadera': 'sudadera negra Safara'}),
    dict(base, id=4, titulo='Anulada con ropa', estado='ANULADA',
         ropa_actuacion={'camiseta': 'camiseta blanca Safara'}),
]
"""
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directorio:
            archivo = Path(directorio) / "agenda_aislada.py"
            archivo.write_text(preparacion + "\n" + ast.unparse(agenda), encoding="utf-8")
            app = AppTest.from_file(str(archivo)).run()
        self.assertFalse(app.exception)
        fichas = [bloque.value for bloque in app.markdown if '<article class="safara-bolo"' in bloque.value]
        self.assertEqual(len(fichas), 4)
        visibles = [ficha for ficha in fichas if "Ropa actuación:" in ficha]
        self.assertEqual(len(visibles), 1)
        self.assertIn("camiseta roja Safara · vaqueros claros", visibles[0])
        self.assertLess(visibles[0].index("Local ficticio"), visibles[0].index("Ropa actuación:"))
