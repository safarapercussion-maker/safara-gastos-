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


    def test_solicitud_directa_reserva_identidad_y_deja_aviso_pendiente(self):
        perfil = {"password_hash": "huella", "password_salt": "sal", "fecha": "2000-01-02"}
        self.cursor.fetchone.side_effect = [{"intentos": 1}, None, {"id": "solicitud"}]
        with patch.object(altas, "enviar_enlace_alta") as correo:
            self.assertEqual(altas.registrar_solicitud_directa(self.storage, "Socio Ficticio",
                             "SOCIO@Example.INVALID", perfil), "pendiente")
        correo.assert_not_called()
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("perfil_pendiente", sql)
        self.assertIn("'aviso_admin_estado','PENDIENTE'", sql)
        self.assertEqual(params[:3], ("Socio Ficticio", "socio@example.invalid", "socio ficticio"))

    def test_aviso_alta_se_envia_una_vez_al_buzon_de_safara(self):
        solicitud = {"id": "solicitud", "nombre": "Socio Ficticio", "instrumento": "Caja"}
        config = Mock(remitente="safarapercussion@gmail.com", contrasena_aplicacion="ficticia")
        with patch.object(altas, "reservar_aviso_alta", side_effect=[solicitud, None]), \
             patch.object(altas, "cerrar_aviso_alta") as cerrar, \
             patch.object(altas.smtplib, "SMTP_SSL") as smtp:
            altas.enviar_avisos_altas(self.storage, config)
        envio = smtp.return_value.__enter__.return_value.send_message
        envio.assert_called_once()
        msg = envio.call_args.args[0]
        self.assertEqual(msg["To"], "safarapercussion@gmail.com")
        self.assertIn("Socio Ficticio", msg.get_content())
        self.assertIn("Caja", msg.get_content())
        self.assertIn(altas.URL_OFICIAL, msg.get_content())
        self.assertNotIn("contraseña", msg.get_content())
        cerrar.assert_called_once()
        self.assertTrue(cerrar.call_args.args[-1])

    def test_aviso_fallido_conserva_estado_y_no_bloquea_altas(self):
        solicitud = {"id": "solicitud", "nombre": "Socio Ficticio", "instrumento": "Caja"}
        config = Mock(remitente="safarapercussion@gmail.com", contrasena_aplicacion="ficticia")
        with patch.object(altas, "reservar_aviso_alta", return_value=solicitud) as reservar, \
             patch.object(altas, "cerrar_aviso_alta") as cerrar, \
             patch.object(altas.smtplib, "SMTP_SSL", side_effect=OSError("fallo simulado")):
            altas.enviar_avisos_altas(self.storage, config)
        reservar.assert_called_once()
        cerrar.assert_called_once()
        self.assertFalse(cerrar.call_args.args[-1])

    def test_aviso_reserva_atomicamente_y_reintenta_solo_si_caduca(self):
        self.cursor.fetchone.return_value = None
        self.assertIsNone(altas.reservar_aviso_alta(self.storage, "intento"))
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("for update skip locked", sql)
        self.assertIn("interval '5 minutes'", sql)
        self.assertIn("aprobado_en is null", sql)
        self.assertEqual(params, ("intento",))
        altas.cerrar_aviso_alta(self.storage, "solicitud", "intento", False)
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("aviso_admin_intento", sql)
        self.assertEqual(params, ("ERROR", "solicitud", "intento"))

    def test_aprobacion_directa_requiere_admin_y_crea_usuario_una_vez(self):
        self.storage._administrador_activo.return_value = None
        self.assertEqual(altas.aprobar_solicitud_directa(self.storage, "solicitud", "Socio"), "denegada")
        self.storage._administrador_activo.return_value = {"id": "admin"}
        perfil = dict(password_hash="huella", password_salt="sal", telefono="+34600000000",
                      fecha="2000-01-02", instrumento="Caja", consentimiento_en="2026-12-05T00:00:00Z", rol="admin")
        self.cursor.fetchone.side_effect = [
            {"nombre": "Socio Ficticio", "email": "socio@example.invalid", "perfil_pendiente": perfil},
            {"id": "nuevo"}, None,
        ]
        self.assertEqual(altas.aprobar_solicitud_directa(self.storage, "solicitud", "Admin"), "activada")
        self.assertEqual(altas.aprobar_solicitud_directa(self.storage, "solicitud", "Admin"), "no_disponible")
        sentencias = [c.args for c in self.cursor.execute.call_args_list]
        altas_usuario = [c for c in sentencias if "insert into safara.usuarios" in c[0]]
        self.assertEqual(len(altas_usuario), 1)
        self.assertIn("'usuario'", altas_usuario[0][0])
        self.assertEqual(altas_usuario[0][1][-3], "2000-01-02")
        actualizacion = next(c for c in sentencias if "perfil_pendiente=null" in c[0])
        self.assertIn("aviso_bienvenida=jsonb_build_object('estado','PENDIENTE'", actualizacion[0])
        self.assertEqual(actualizacion[1], ("admin", "nuevo", "solicitud"))

    def test_bienvenida_se_envia_al_nuevo_safarer_con_el_texto_acordado(self):
        solicitud = {"id": "solicitud", "email": "socio@example.invalid"}
        config = Mock(remitente="safarapercussion@gmail.com", contrasena_aplicacion="ficticia")
        with patch.object(altas, "reservar_aviso_bienvenida", side_effect=[solicitud, None]), \
             patch.object(altas, "cerrar_aviso_bienvenida") as cerrar, \
             patch.object(altas.smtplib, "SMTP_SSL") as smtp:
            altas.enviar_avisos_bienvenida(self.storage, config)
        envio = smtp.return_value.__enter__.return_value.send_message
        envio.assert_called_once()
        msg = envio.call_args.args[0]
        self.assertEqual(msg["To"], "socio@example.invalid")
        self.assertEqual(msg["Subject"], "🔥 ¡Tenemos un nuevo Safarer!")
        self.assertIn("¡Y ojito, que pasamos lista!", msg.get_content())
        self.assertIn(altas.URL_OFICIAL, msg.get_content())
        self.assertNotIn("contraseña", msg.get_content())
        cerrar.assert_called_once()
        self.assertTrue(cerrar.call_args.args[-1])

    def test_bienvenida_fallida_se_puede_reintentar(self):
        solicitud = {"id": "solicitud", "email": "socio@example.invalid"}
        config = Mock(remitente="safarapercussion@gmail.com", contrasena_aplicacion="ficticia")
        with patch.object(altas, "reservar_aviso_bienvenida", return_value=solicitud) as reservar, \
             patch.object(altas, "cerrar_aviso_bienvenida") as cerrar, \
             patch.object(altas.smtplib, "SMTP_SSL", side_effect=OSError("fallo simulado")):
            altas.enviar_avisos_bienvenida(self.storage, config)
        reservar.assert_called_once()
        cerrar.assert_called_once()
        self.assertFalse(cerrar.call_args.args[-1])

    def test_bienvenida_reserva_solo_altas_activadas_y_correo_actual(self):
        self.cursor.fetchone.return_value = None
        self.assertIsNone(altas.reservar_aviso_bienvenida(self.storage, "intento"))
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("for update of s skip locked", sql)
        self.assertIn("u.activo", sql)
        self.assertIn("s.activado_en is not null", sql)
        self.assertIn("lower(btrim(u.email))=s.email", sql)
        self.assertIn("interval '5 minutes'", sql)
        altas.cerrar_aviso_bienvenida(self.storage, "solicitud", "intento", False)
        sql, params = self.cursor.execute.call_args.args
        self.assertIn("aviso_bienvenida->>'intento'", sql)
        self.assertEqual(params, ("ERROR", "solicitud", "intento"))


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
class altas_safara:
    @staticmethod
    def listar_solicitudes_para_aprobar(storage, actor):
        return [dict(id=str(i), nombre=f'Socio {i}', email=f'socio{i}@example.invalid', directa=True)
                for i in range(5) if i not in st.session_state.get('prueba_aprobados', [])]
    @staticmethod
    def aprobar_solicitud_directa(storage, solicitud_id, actor):
        st.session_state['prueba_aprobados'] = [int(solicitud_id)]
        return 'activada'
def invalidar_usuarios_compartidos():
    pass
def programar_avisos_altas(storage, bienvenida=False):
    if bienvenida:
        st.session_state["bienvenida_programada"] = True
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
        self.assertTrue(app.session_state["bienvenida_programada"])

    def test_alta_publica_rellena_ficha_y_confirma_pendiente(self):
        app = self.vista("mostrar_solicitud_alta", """
import datetime
from safara_security import validate_display_name, validate_phone, validate_password, hash_password
from safara_altas import correo_de_alta_valido
def almacenamiento_sesiones_navegador():
    return True
class altas_safara:
    @staticmethod
    def registrar_solicitud_directa(storage, nombre, correo, perfil):
        assert perfil['fecha'] == '1998-06-15'
        assert perfil['password_hash'] != 'Ficticia123456'
        return 'pendiente'
def programar_avisos_altas(storage):
    st.session_state["aviso_programado"] = True
mostrar_solicitud_alta()
""").run()
        self.assertFalse(app.exception)
        app.text_input[0].set_value("Socio Ficticio")
        app.text_input[1].set_value("socio@example.invalid")
        app.text_input[2].set_value("600000000")
        app.date_input[0].set_value(__import__("datetime").date(1998, 6, 15))
        app.text_input[3].set_value("Ficticia123456")
        app.text_input[4].set_value("Ficticia123456")
        app.checkbox[0].check()
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertIn("Pendiente de aprobación", app.success[0].value)
        self.assertFalse(app.text_input[3].value)
        self.assertTrue(app.session_state["aviso_programado"])

    def test_pendiente_solo_avisa_con_contrasena_correcta_y_no_abre_sesion(self):
        fuente = (Path(__file__).resolve().parents[1] / "app.py").read_text(encoding="utf-8")
        acceso = next(n for n in ast.walk(ast.parse(fuente))
                      if isinstance(n, ast.If) and isinstance(n.test, ast.Name) and n.test.id == "iniciar_sesion")
        temporal = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temporal.cleanup)
        archivo = Path(temporal.name) / "acceso_pendiente.py"
        archivo.write_text("""
import datetime
import streamlit as st
from safara_security import normalize_display_name, normalized_name_key, hash_password, verify_password
st.session_state.setdefault("fallos_acceso", 0)
st.session_state.setdefault("bloqueado_hasta", None)
nombre_ingresado = "Socio Ficticio"
password_login = st.text_input("Contraseña", type="password")
iniciar_sesion = st.button("Entrar")
cargar_usuarios_seguro = dict
def supabase_storage_enabled(secrets):
    return True
def almacenamiento_sesiones_navegador():
    return True
def reservar_acceso(*args):
    return True
class altas_safara:
    @staticmethod
    def credenciales_solicitud_pendiente(*args):
        sal, huella = hash_password("Ficticia123456")
        return {"password_salt": sal, "password_hash": huella}
""" + ast.unparse(acceso), encoding="utf-8")
        app = AppTest.from_file(str(archivo))
        app.secrets["test"] = True
        app.run()
        app.text_input[0].set_value("Incorrecta123456")
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertIn("no son correctos", app.error[0].value)
        self.assertFalse(app.info)
        app.text_input[0].set_value("Ficticia123456")
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertIn("Tu alta está pendiente de aprobación", app.info[0].value)
        self.assertNotIn("usuario_autenticado", app.session_state)
