"""Regresiones de altas, correo transaccional y límites de acceso."""

import ast
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

import safara_altas as altas
from safara_session_persistence import new_session_token


class AltasTests(unittest.TestCase):
    def setUp(self):
        self.cursor = Mock()
        self.storage = Mock()
        self.storage._run.side_effect = lambda callback: callback(self.cursor)
        self.token = new_session_token()
        self.huella = altas.session_token_hash(self.token)

    def test_correo_acepta_una_direccion_y_rechaza_inyeccion_o_destinatarios_multiples(self):
        self.assertTrue(altas.correo_de_alta_valido("socio+prueba@example.invalid"))
        for correo in ("uno,two@example.com", "uno@example.com\r\nBcc:otro@example.com",
                       "Persona <uno@example.com>"):
            self.assertFalse(altas.correo_de_alta_valido(correo))

    def test_solicitud_guarda_la_huella_y_el_correo_normalizado(self):
        self.cursor.fetchone.side_effect = [None, None, {"intentos":1}, {"intentos":1}]
        with patch.object(altas, "new_session_token", return_value=self.token):
            datos = altas.solicitar_alta(self.storage, "Socio Ficticio", "SOCIO@Example.INVALID")
        self.assertEqual(datos["email"], "socio@example.invalid")
        self.assertFalse(datos["activar"])
        query, args = self.cursor.execute.call_args.args
        self.assertIn("insert into safara.solicitudes_alta", query)
        self.assertEqual(args, ("socio@example.invalid", "Socio Ficticio", self.huella))

    def test_un_correo_con_enlace_vigente_no_genera_otro_mensaje(self):
        self.cursor.fetchone.return_value = {"activado_en":None, "enlace_vigente":True}
        self.assertIsNone(altas.solicitar_alta(self.storage, "Socio Ficticio", "socio@example.invalid"))
        self.assertFalse(any("insert into safara.solicitudes_alta" in c.args[0]
                             for c in self.cursor.execute.call_args_list))

    def test_verificar_consume_el_enlace_una_vez_y_revisa_el_vencimiento(self):
        self.cursor.fetchone.side_effect = [{"id":"solicitud"}, None]
        self.assertTrue(altas.verificar_correo(self.storage,self.huella))
        self.assertFalse(altas.verificar_correo(self.storage,self.huella))
        query, args = self.cursor.execute.call_args.args
        self.assertIn("caduca_en > now()",query)
        self.assertIn("token_hash=null",query)
        self.assertEqual(args,(self.huella,))

    def test_aprobar_solo_permite_administradores_y_estado_pendiente(self):
        self.storage._administrador_activo.return_value = None
        self.assertIsNone(altas.aprobar_alta(self.storage,"solicitud","Socio"))
        self.storage._administrador_activo.return_value = {"id":"admin"}
        self.cursor.fetchone.side_effect = [{"email":"socio@example.invalid","nombre":"Socio Ficticio"},None]
        self.assertTrue(altas.aprobar_alta(self.storage,"solicitud","Admin")["activar"])
        self.assertIsNone(altas.aprobar_alta(self.storage,"solicitud","Admin"))
        self.assertIn("aprobado_en is null", self.cursor.execute.call_args.args[0])

    def test_activar_no_acepta_rol_del_cliente_y_conserva_unicidad(self):
        self.cursor.fetchone.side_effect = [
            {"id":"solicitud","email":"socio@example.invalid","nombre":"Socio Ficticio"},
            {"id":"nuevo-usuario"}, None,
        ]
        datos = {"rol":"admin","email":"distinto@example.invalid","nombre":"Otro",
                 "password_salt":"sal","password_hash":"huella","telefono":"+34600000000",
                 "fecha":"2000-01-01","instrumento":"Caja"}
        self.assertEqual(altas.activar_alta(self.storage,self.huella,datos),"activada")
        self.assertEqual(altas.activar_alta(self.storage,self.huella,datos),"caducado")
        operaciones = [c.args for c in self.cursor.execute.call_args_list]
        insercion = next(c for c in operaciones if "insert into safara.usuarios" in c[0])
        self.assertIn("values (%s,'usuario'",insercion[0])
        self.assertIn("on conflict do nothing",insercion[0])
        self.assertEqual(insercion[1][0],"Socio Ficticio")
        self.assertIn("socio@example.invalid",insercion[1])

    def test_el_correo_se_envia_al_destino_y_apunta_a_produccion(self):
        config = Mock(remitente="remitente@example.invalid",contrasena_aplicacion="ficticia")
        with patch.object(altas.smtplib,"SMTP_SSL") as smtp:
            self.assertTrue(altas.enviar_enlace_alta(config,"socio@example.invalid",self.token,True))
        msg = smtp.return_value.__enter__.return_value.send_message.call_args.args[0]
        self.assertEqual(msg["To"],"socio@example.invalid")
        self.assertIn("https://safara-gastos.streamlit.app/?safara_activar="+self.token,msg.get_content())

    def test_limite_de_acceso_usa_clave_estable_y_tope_en_bd(self):
        self.cursor.fetchone.side_effect = [{"intentos":8},None]
        self.assertTrue(altas.reservar_acceso(self.storage,"Socio Ficticio"))
        primera = self.cursor.execute.call_args.args[1]
        self.assertFalse(altas.reservar_acceso(self.storage,"  SOCIO   ficticio "))
        segunda = self.cursor.execute.call_args.args[1]
        self.assertEqual(primera,segunda)
        self.assertRegex(primera[1], r"^[0-9a-f]{64}$")
        self.assertEqual(primera[-1],8)


class AltasInterfazTests(unittest.TestCase):
    def vista(self, funcion, codigo):
        fuente = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
        definicion = next(n for n in ast.parse(fuente).body if isinstance(n, ast.FunctionDef) and n.name == funcion)
        temporal = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temporal.cleanup)
        archivo = Path(temporal.name) / "alta_aislada.py"
        archivo.write_text("import streamlit as st\n" + ast.unparse(definicion) + "\n" + codigo,
                           encoding="utf-8")
        app = AppTest.from_file(str(archivo))
        app.secrets["test"] = True
        return app

    def test_bandeja_muestra_cinco_solicitudes_y_aprueba_una_sola(self):
        app = self.vista("mostrar_bandeja_altas", """
import html
class SupabaseStorageOperationError(Exception):
    pass
class CorreoGastosConfig:
    @staticmethod
    def from_secrets(secrets):
        return True
def almacenamiento_sesiones_navegador():
    return True
def escapar_html(texto):
    return html.escape(texto)
def solicitudes_pendientes(storage, actor):
    return [dict(id=str(i), nombre=f'Socio {i}', email=f'socio{i}@example.invalid')
            for i in range(5) if i not in st.session_state.get('prueba_aprobados', [])]
def aprobar_alta(storage, solicitud_id, actor):
    st.session_state['prueba_aprobados'] = [int(solicitud_id)]
    return dict(email='socio@example.invalid')
def entregar_enlace_alta(*args, **kwargs):
    return True
mostrar_bandeja_altas('Administrador ficticio')
""")
        app.secrets["test"] = True
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual([x.label for x in app.button], ["Aprobar"] * 5)
        app.button(key="aprobar_alta_2").click().run()
        self.assertFalse(app.exception)
        self.assertEqual([x.label for x in app.button].count("Aprobar"), 4)
        self.assertTrue(app.button(key="alta_aprobada_2").disabled)
        self.assertIn("Solicitud aprobada", app.success[0].value)

    def test_alta_publica_solo_pide_nombre_y_correo(self):
        app = self.vista("mostrar_solicitud_alta", """
class CorreoGastosConfig:
    @staticmethod
    def from_secrets(secrets):
        return True
mostrar_solicitud_alta()
""").run()
        self.assertFalse(app.exception)
        self.assertEqual([x.label for x in app.text_input], ["Nombre y apellidos", "Correo electrónico"])
