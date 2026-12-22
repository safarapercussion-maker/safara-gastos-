import datetime as dt
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from safara_operativa import crear_ics, crear_mensaje, confirmar_por_quorum, guardar_contrato, dar_baja_participante
from safara_poll_display import nombres_visibles
from safara_ensayos import informacion_ensayo, ZONA_HORARIA
from safara_supabase_storage import SupabaseSafaraStorage, SupabaseStorageOperationError

UID = "12345678-1234-1234-1234-123456789abc"
EVENTO = {"id": 4, "titulo": "Cabalgata · Reyes", "fecha": "2027-01-05", "hora": "17:00h", "lugar": "Ansoáin", "punto_encuentro": "Plaza", "duracion_minutos": 90, "recordatorio_minutos": 60}
class OperativaTests(unittest.TestCase):
    def test_calendar_uid_versions_and_privacy(self):
        primero = crear_ics(EVENTO, UID, 0, "test@example.com")
        editado = crear_ics(dict(EVENTO, hora="18:00h"), UID, 1, "test@example.com")
        cancelado = crear_ics(EVENTO, UID, 2, "test@example.com", True)
        uid_line = next(l for l in primero.splitlines() if l.startswith("UID:"))
        self.assertIn(uid_line, editado)
        self.assertIn(uid_line, cancelado)
        self.assertIn("DTSTART:20270105T160000Z", primero)
        self.assertIn("SEQUENCE:1", editado)
        self.assertIn("METHOD:CANCEL", cancelado)
        self.assertNotIn("BEGIN:VALARM", cancelado)
        self.assertEqual(primero.count("ATTENDEE;"), 1)
        msg = crear_mensaje(SimpleNamespace(remitente="test@gmail.com"), {"tipo":"calendario","datos":EVENTO, "destinatario":"test@example.com","grupo":"cal:4:" + UID,"usuario_id":UID,"version":0})
        self.assertEqual(msg["To"], "test@example.com")
        self.assertEqual(next(msg.iter_attachments()).get_content_type(), "text/calendar")

    def test_nombres_privados(self):
        self.assertEqual(nombres_visibles({"María García":{}, "María Blanco":{}, "Diego Álvarez":{}}), {"María García":"María G.","María Blanco":"María B.","Diego Álvarez":"Diego"})

    def test_limites_horarios(self):
        fecha = dt.datetime(2027,1,4,8,tzinfo=ZONA_HORARIA)
        self.assertFalse(informacion_ensayo(fecha-dt.timedelta(seconds=1))["votacion_abierta"])
        self.assertTrue(informacion_ensayo(fecha)["votacion_abierta"])
        self.assertFalse(informacion_ensayo(dt.datetime(2027,1,8,19,30,tzinfo=ZONA_HORARIA))["votacion_abierta"])

    def test_quorum_oficial(self):
        cursor = Mock()
        cursor.fetchone.return_value = {"id":4}
        self.assertTrue(confirmar_por_quorum(cursor,4))
        self.assertIn("CONFIRMADA", cursor.execute.call_args_list[0].args[0])
        self.assertEqual(cursor.execute.call_args_list[0].args[1],(4,8))

    def test_denegacion_de_contrato_y_baja(self):
        db = Mock()
        cursor = Mock()
        db._run.side_effect = lambda callback: callback(cursor)
        db._administrador_activo.return_value = None
        self.assertEqual(guardar_contrato(db,4,"FIRMADO","Socio"),"denegado")
        self.assertFalse(dar_baja_participante(db,4,UID,"Motivo","Socio"))
        self.assertFalse(any("insert into safara.bajas" in c.args[0] for c in cursor.execute.call_args_list))

    def test_voto_si_definitivo(self):
        db = object.__new__(SupabaseSafaraStorage)
        cursor = Mock()
        db._run = lambda callback: callback(cursor)
        cursor.fetchone.side_effect = [{"estado":"CONFIRMADA"},{"respuesta":"SI","baja":False}]
        with self.assertRaisesRegex(SupabaseStorageOperationError,"asistencia está confirmada"):
            db.guardar_voto("bolo_4","BOLO_PERMANENTE","Socio","NO")
        self.assertFalse(any("insert into safara.votos" in c.args[0] for c in cursor.execute.call_args_list))
