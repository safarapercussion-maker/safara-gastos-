"""Solicitudes de alta y límites compartidos del servidor SAFARA."""

import hashlib
import re
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlencode

from safara_security import normalize_display_name, normalized_name_key, validate_display_name, validate_email
from safara_session_persistence import new_session_token, session_token_hash

FORMATO_HUELLA = re.compile(r"[0-9a-f]{64}")
URL_OFICIAL = "https://safara-gastos.streamlit.app/"


def _reservar_intento(cursor, ambito, clave, intervalo, maximo):
    cursor.execute(
        """insert into safara.limites_operativos (ambito, clave, tramo, intentos)
           values (%s,%s,date_bin(%s::interval,now(),timestamptz '2000-01-01 UTC'),1)
           on conflict (ambito, clave, tramo) do update
             set intentos=safara.limites_operativos.intentos+1
             where safara.limites_operativos.intentos < %s returning intentos""",
        (ambito, clave, intervalo, maximo),
    )
    return cursor.fetchone() is not None


def reservar_acceso(database, nombre):
    clave = hashlib.sha256(normalized_name_key(nombre).encode("utf-8")).hexdigest()

    def callback(cursor):
        cursor.execute("delete from safara.limites_operativos where tramo < now() - interval '2 days'")
        return _reservar_intento(cursor, "acceso", clave, "10 minutes", 8)

    return bool(database._run(callback))


def enviar_enlace_alta(config, destinatario, token, activar):
    asunto = "Activa tu cuenta SAFARA" if activar else "Verifica tu correo para SAFARA"
    campo = "safara_activar" if activar else "safara_verificar"
    url = URL_OFICIAL + "?" + urlencode({campo: token})
    mensaje = EmailMessage()
    mensaje["From"] = config.remitente
    mensaje["To"] = destinatario
    mensaje["Subject"] = asunto
    mensaje.set_content(
        f"{asunto}\n\nAbre este enlace para continuar:\n{url}\n\n"
        "El enlace es personal y caduca. Si no pediste el alta, puedes ignorar este mensaje."
    )
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=8, context=ssl.create_default_context()) as smtp:
            smtp.login(config.remitente, config.contrasena_aplicacion)
            smtp.send_message(mensaje)
    except (OSError, smtplib.SMTPException):
        return False
    return True


def correo_de_alta_valido(email):
    return bool(validate_email(email) and re.fullmatch(
        r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}", email, re.IGNORECASE,
    ))


def solicitar_alta(database, nombre, email):
    nombre = normalize_display_name(nombre)
    email = str(email or "").strip().lower()
    if validate_display_name(nombre) or not correo_de_alta_valido(email):
        return None
    token = new_session_token()
    huella = session_token_hash(token)

    def callback(cursor):
        # La exclusión serializa el presupuesto de correo. La cuota y la cola
        # son compartidas por todas las sesiones y sobreviven a los reinicios.
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-altas-envio'))")
        cursor.execute("delete from safara.limites_operativos where tramo < now() - interval '2 days'")
        cursor.execute(
            """select id, nombre, correo_verificado_en, aprobado_en, activado_en,
                      (caduca_en > now()) as enlace_vigente
               from safara.solicitudes_alta where email=%s for update""", (email,),
        )
        fila = cursor.fetchone()
        if fila and (
            fila["activado_en"] or fila["enlace_vigente"]
            or (fila["correo_verificado_en"] and not fila["aprobado_en"])
            or (fila["correo_verificado_en"] and normalized_name_key(fila["nombre"]) != normalized_name_key(nombre))
        ):
            return None
        cursor.execute("select 1 from safara.usuarios where lower(btrim(email))=%s", (email,))
        if cursor.fetchone():
            return None
        if not _reservar_intento(cursor, "alta_correo", "global", "1 hour", 24):
            return None
        if not _reservar_intento(cursor, "alta_destino", hashlib.sha256(email.encode()).hexdigest(), "1 hour", 2):
            return None
        if fila:
            cursor.execute(
                """update safara.solicitudes_alta
                   set token_hash=%s, caduca_en=now() + interval '1 day',
                       nombre=case when correo_verificado_en is null then %s else nombre end where id=%s""",
                (huella, nombre, fila["id"]),
            )
        else:
            cursor.execute(
                """insert into safara.solicitudes_alta (email,nombre,token_hash,caduca_en)
                   values (%s,%s,%s,now() + interval '1 day')""", (email,nombre,huella),
            )
        return {"email": email, "token": token, "activar": bool(fila and fila["aprobado_en"])}

    return database._run(callback)


def cancelar_envio(database, entrega, revertir_aprobacion=False):
    """Libera el intento fallido solo si su enlace sigue siendo el vigente."""
    huella = session_token_hash(entrega["token"])
    def callback(cursor):
        if revertir_aprobacion:
            cursor.execute(
                """update safara.solicitudes_alta
                   set token_hash=null, caduca_en=null, aprobado_por=null, aprobado_en=null
                   where token_hash=%s and activado_en is null""", (huella,),
            )
        else:
            cursor.execute(
                """update safara.solicitudes_alta set token_hash=null, caduca_en=null
                   where token_hash=%s and activado_en is null""", (huella,),
            )
    database._run(callback)


def verificar_correo(database, huella):
    if not FORMATO_HUELLA.fullmatch(str(huella or "")):
        return False
    def callback(cursor):
        cursor.execute(
            """update safara.solicitudes_alta
               set correo_verificado_en=now(), token_hash=null, caduca_en=null
               where token_hash=%s and caduca_en > now() and correo_verificado_en is null returning id""",
            (huella,),
        )
        return cursor.fetchone() is not None
    return bool(database._run(callback))


def solicitudes_pendientes(database, actor):
    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
        if not database._administrador_activo(cursor, actor):
            return []
        cursor.execute(
            """select id, nombre, email from safara.solicitudes_alta
               where correo_verificado_en is not null and aprobado_en is null
               order by correo_verificado_en,id limit 100"""
        )
        return list(cursor.fetchall())
    return database._run(callback)


def aprobar_alta(database, solicitud_id, actor):
    token = new_session_token()
    huella = session_token_hash(token)
    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
        admin = database._administrador_activo(cursor, actor)
        if not admin:
            return None
        cursor.execute(
            """update safara.solicitudes_alta
               set aprobado_en=now(), aprobado_por=%s, token_hash=%s, caduca_en=now() + interval '2 days'
               where id=%s and correo_verificado_en is not null and aprobado_en is null
               returning email,nombre""", (admin["id"],huella,solicitud_id),
        )
        fila = cursor.fetchone()
        if not fila:
            return None
        cursor.execute(
            "insert into safara.auditoria (evento, usuario_id, detalle) values (%s,%s,%s)",
            ("alta_solicitud_aprobada",admin["id"],str(solicitud_id)),
        )
        return {**fila, "token":token, "activar":True}
    return database._run(callback)


_SQL_ACTIVACION = """select id,nombre,email from safara.solicitudes_alta
    where token_hash=%s and caduca_en > now() and aprobado_en is not null and activado_en is null"""


def solicitud_para_activar(database, huella):
    if not FORMATO_HUELLA.fullmatch(str(huella or "")):
        return None
    def callback(cursor):
        cursor.execute(_SQL_ACTIVACION, (huella,))
        return cursor.fetchone()
    return database._run(callback)


def activar_alta(database, huella, datos):
    if not FORMATO_HUELLA.fullmatch(str(huella or "")):
        return "caducado"
    def callback(cursor):
        cursor.execute(_SQL_ACTIVACION + " for update", (huella,))
        fila = cursor.fetchone()
        if not fila:
            return "caducado"
        cursor.execute(
            """insert into safara.usuarios (nombre,rol,password_salt,password_hash,email,telefono,
                                            fecha_nacimiento,instrumento,rgpd_aceptado_en)
               values (%s,'usuario',%s,%s,%s,%s,%s,%s,now()) on conflict do nothing returning id""",
            (fila["nombre"],datos["password_salt"],datos["password_hash"],fila["email"],
             datos["telefono"],datos["fecha"],datos["instrumento"]),
        )
        usuario = cursor.fetchone()
        if not usuario:
            return "conflicto"
        cursor.execute(
            """update safara.solicitudes_alta set activado_en=now(),token_hash=null,caduca_en=null
               where id=%s""", (fila["id"],),
        )
        cursor.execute("insert into safara.auditoria (evento,usuario_id) values (%s,%s)",
                       ("alta_usuario_verificada",usuario["id"]))
        return "activada"
    return database._run(callback)
