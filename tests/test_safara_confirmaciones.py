"""Regresiones de confirmaciones junto a la acción original."""

import ast
from pathlib import Path
import tempfile
import unittest

from streamlit.testing.v1 import AppTest


class ConfirmacionesTests(unittest.TestCase):
    def vista(self, nodos, preparacion, cierre=""):
        temporal = tempfile.TemporaryDirectory()
        self.addCleanup(temporal.cleanup)
        archivo = Path(temporal.name) / "confirmaciones.py"
        archivo.write_text(preparacion + "\n" + "\n".join(map(ast.unparse, nodos)) + "\n" + cierre,
                           encoding="utf-8")
        return AppTest.from_file(str(archivo))

    def fuente(self):
        return ast.parse((Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8"))

    def comprobar_orden(self, app, boton, confirmacion):
        elementos = list(app)
        accion = next(i for i, elemento in enumerate(elementos)
                      if elemento.type == "button" and elemento.label == boton)
        aviso = next(i for i, elemento in enumerate(elementos)
                     if elemento.type == "success" and confirmacion in elemento.value)
        self.assertEqual(aviso, accion + 1)

    def test_publicacion_de_bolo_muestra_aviso_despues_del_boton(self):
        funcion = next(n for n in self.fuente().body
                       if isinstance(n, ast.FunctionDef) and n.name == "render_lanzador_bolo_prioritario")
        app = self.vista([funcion], """
import datetime
import streamlit as st
st.session_state["_confirmacion_bolo_publicado"] = True
""", 'render_lanzador_bolo_prioritario("Admin de prueba")').run()
        self.assertFalse(app.exception)
        self.comprobar_orden(app, "PUBLICAR ENCUESTA DE BOLO", "Encuesta de bolo publicada")

    def test_editar_bolo_mantiene_abierto_el_panel_y_muestra_aviso_debajo(self):
        editor = next(n for n in ast.walk(self.fuente())
                      if isinstance(n, ast.With) and any(
                          isinstance(i.context_expr, ast.Call)
                          and ast.unparse(i.context_expr).startswith("st.expander('Editar actuación'")
                          for i in n.items))
        app = self.vista([editor], """
import streamlit as st
from safara_supabase_storage import CAMISETAS_ACTUACION, PANTALONES_ACTUACION, SUDADERA_ACTUACION
id_sel = 8
seleccion = {"id": 8, "hora": "17:00h", "lugar": "Local ficticio"}
guardado = True
""").run()
        self.assertFalse(app.exception)
        self.assertTrue(app.expander[0].proto.expanded)
        self.comprobar_orden(app, "Guardar cambios", "Actuación actualizada")

    def test_recordatorio_no_lee_votos_de_eventos_posteriores(self):
        funcion = next(n for n in self.fuente().body
                       if isinstance(n, ast.FunctionDef) and n.name == "siguiente_bolo_confirmado")
        app = self.vista([funcion], """
import datetime
import re
import streamlit as st
QUORUM_BOLO_MINIMO = 8
st.session_state.actuaciones = [
    dict(id=9, fecha="2026-12-30", hora="19:30h", estado="STANDBY"),
    dict(id=8, fecha="2026-12-25", hora="18:00h", estado="CONFIRMADA"),
]
def obtener_todos_votos_encuesta(_):
    raise AssertionError("El evento posterior no necesita leerse.")
""", 'st.write(siguiente_bolo_confirmado(datetime.datetime(2026, 12, 4))[2]["id"])').run()
        self.assertFalse(app.exception)
        self.assertIn("8", app.markdown[0].value)
