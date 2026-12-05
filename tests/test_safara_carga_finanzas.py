"""Regresiones de carga de Caja y Finanzas con navegación y reconexión."""

import ast
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest
from safara_google_storage import StorageOperationError
from safara_security import hash_password
from safara_supabase_storage import SupabaseStorageOperationError

ROOT = Path(__file__).resolve().parents[1]
CANDIDATA = ROOT / "app.py"


class Estado(dict):
    __getattr__ = dict.__getitem__
    __setattr__ = dict.__setitem__


class CargaFinanzasTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(CANDIDATA.read_text(encoding="utf-8"))
        columnas = next(n for n in tree.body if isinstance(n, ast.Assign)
                        and ast.unparse(n.targets[0]) == "COLUMNAS_GASTOS")
        preparar = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                        and n.name == "preparar_finanzas")
        mod = ast.fix_missing_locations(ast.Module(body=[columnas, preparar], type_ignores=[]))
        self.st = Mock(session_state=Estado())
        self.store = Mock()
        self.es_supabase = False
        sandbox = dict(st=self.st, pd=pd, math=math, usar_almacenamiento_google=lambda: True,
                       obtener_almacenamiento_google=lambda: self.store,
                       usar_almacenamiento_supabase=lambda storage: self.es_supabase,
                       StorageOperationError=StorageOperationError,
                       SupabaseStorageOperationError=SupabaseStorageOperationError)
        exec(compile(mod, str(CANDIDATA), "exec"), sandbox)
        self.cargar = sandbox["preparar_finanzas"]
        self.columnas = sandbox["COLUMNAS_GASTOS"]

    def test_sin_gastos_es_un_estado_valido_y_conserva_saldo(self):
        self.store.read_records.side_effect = [[], [{"clave":"saldo_caja", "valor":147.50}]]
        self.assertTrue(self.cargar("reintentar"))
        self.assertTrue(self.st.session_state.gastos.empty)
        self.assertEqual(list(self.st.session_state.gastos.columns), self.columnas)
        self.assertEqual(self.st.session_state.saldo_caja, 147.50)
        self.assertTrue(self.cargar("reintentar"))
        self.assertEqual(self.store.read_records.call_count, 2)

    def test_fallo_parcial_no_publica_un_saldo_cero_y_permite_reintentar(self):
        self.store.read_records.side_effect = [
            [{"ID":1, "Importe":25.5, "Reembolsado":"ABONADO"}], SupabaseStorageOperationError(),
            [{"ID":1, "Importe":25.5, "Reembolsado":"ABONADO"}], [{"clave":"saldo_caja", "valor":250}],
        ]
        self.assertFalse(self.cargar("reintentar"))
        self.assertNotIn("gastos", self.st.session_state)
        self.assertNotIn("saldo_caja", self.st.session_state)
        self.st.button.assert_called_once_with("Reintentar carga", key="reintentar")
        self.assertTrue(self.cargar("reintentar"))
        self.assertEqual(self.st.session_state.gastos["Importe"].sum(), 25.5)
        self.assertEqual(self.st.session_state.saldo_caja, 250)

    def test_falta_de_saldo_o_importe_no_se_convierte_en_cero(self):
        for datos in (([], []), ([{"ID":1, "Importe":"no disponible"}], [{"clave":"saldo_caja","valor":99}])):
            self.st.session_state.clear()
            self.store.read_records.side_effect = datos
            self.assertFalse(self.cargar("reintentar"))
            self.assertNotIn("saldo_caja", self.st.session_state)


    def test_supabase_carga_caja_y_gastos_juntos_y_reutiliza_la_lectura(self):
        self.es_supabase = True
        self.store.leer_caja_y_gastos.return_value = (
            [{"ID": 3, "Importe": 19.90, "Reembolsado": "ABONADO"}], {"saldo_caja": "200.00"}
        )
        self.assertTrue(self.cargar("reintentar"))
        self.assertEqual(self.st.session_state.saldo_caja, 200)
        self.assertAlmostEqual(self.st.session_state.gastos["Importe"].sum(), 19.90)
        self.assertTrue(self.cargar("reintentar"))
        self.store.leer_caja_y_gastos.assert_called_once_with()
        self.store.read_records.assert_not_called()

    def test_supabase_no_guarda_una_lectura_financiera_fallida(self):
        self.es_supabase = True
        self.store.leer_caja_y_gastos.side_effect = SupabaseStorageOperationError()
        self.assertFalse(self.cargar("reintentar"))
        self.assertNotIn("saldo_caja", self.st.session_state)


class NavegacionFinanzasTests(unittest.TestCase):
    def setUp(self):
        st.cache_data.clear()
        bridge = patch.object(st.components.v2, "component", return_value=lambda **kwargs: {})
        bridge.start()
        self.addCleanup(bridge.stop)
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        viejo = Path.cwd()
        self.addCleanup(os.chdir, viejo)
        os.chdir(temp.name)
        fuente = CANDIDATA.read_text(encoding="utf-8")
        inicio = fuente.index("try:\n  base_produccion")
        fin = fuente.index("\n", fuente.index("  st.stop()", inicio))
        self.entrada = Path(temp.name) / "app_aislada.py"
        self.entrada.write_text(fuente[:inicio] + fuente[fin:], encoding="utf-8")
        sal, huella = hash_password("SoloLocalFicticia2026")
        pd.DataFrame([{"Nombre":"Socio Ficticio","rol":"admin","password_salt":sal,"password_hash":huella,
                       "email":"socio@example.invalid","tel":"+34600000000","fnac":"01/01/2000",
                       "instrumento":"Repenike","rgpd":True}]).to_excel("usuarios_safara_v2.xlsx",index=False)
        Path("saldo_caja.txt").write_text("250", encoding="utf-8")
        pd.DataFrame([{"ID":1,"Fecha":"03/12/2026","Usuario":"Socio Ficticio","Concepto":"Bebidas",
                       "Importe":25.5,"Reembolsado":"ABONADO","Fichero":""}]).to_excel("gastos_safara.xlsx",index=False)

    def iniciar(self, seccion="Nuestras Movidas"):
        app = AppTest.from_file(str(self.entrada), default_timeout=20)
        app.secrets["enable_supabase_storage"] = False
        app.session_state["_safara_backend_persistencia"] = "local"
        app.session_state["usuario_autenticado"] = "Socio Ficticio"
        app.session_state["seccion_principal_safara"] = seccion
        return app

    def test_primer_acceso_con_navegacion_resuelta_tarde(self):
        app = self.iniciar()
        original = st.radio

        def radio(label, *args, **kwargs):
            if kwargs.get("key") == "seccion_principal_safara":
                return "Caja & Finanzas"
            return original(label, *args, **kwargs)

        with patch.object(st, "radio", side_effect=radio):
            app.run()
        self.assertFalse(app.exception)
        self.assertEqual(next(m.value for m in app.metric if m.label == "Gastos Totales"), "25,50 €")

    def test_sesion_reconstruida_en_finanzas_muestra_los_totales(self):
        app = self.iniciar("Caja & Finanzas").run()
        self.assertFalse(app.exception)
        self.assertEqual(next(m.value for m in app.metric if m.label == "Gastos Totales"), "25,50 €")
        self.assertEqual(app.session_state["saldo_caja"], 250)

    def test_administracion_control_carga_al_entrar_y_actividad_no_precarga_finanzas(self):
        app = self.iniciar("Administración").run()
        self.assertFalse(app.exception)
        self.assertNotIn("gastos", app.session_state)
        app.button(key="admin_tab_control").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(any("Confirmar Reembolso" in m.value for m in app.markdown))
        self.assertEqual(app.session_state["saldo_caja"], 250)
