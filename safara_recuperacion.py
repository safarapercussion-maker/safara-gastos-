"""Verificación de correo y recuperación de acceso para cuentas SAFARA."""

import hashlib
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlencode

from safara_altas import URL_OFICIAL, _reservar_intento, correo_de_alta_valido
from safara_session_persistence import new_session_token, session_token_hash


def preparar_enlace(database, email, *, nombre=None, sesion=None):
    email = str(email or "").strip().lower()
    if not correo_de_alta_valido(email):
        return None
    verificar = nombre is not None
    finalidad = "verificar" if verificar else "recuperar"
    token = new_session_token()
    huella = session_token_hash(token)
    destinatario = hashlib.sha256(email.encode()).hexdigest()

    def callback(cursor):
        cursor.execute(
            """select u.id from safara.usuarios u
               where lower(btrim(u.email)) = %s and u.activo
                 and case when %s then u.nombre = %s and exists (
                   select 1 from safara.sesiones_navegador s
                   where s.usuario_id = u.id and s.token_hash = %s
                     and s.caduca_en > now() and s.password_hash_al_crear = u.password_hash
                 ) else (
                   exists (select 1 from safara.correos_seguridad c
                           where c.usuario_id = u.id and c.email = %s)
                   or exists (select 1 from safara.solicitudes_alta a
                              where lower(btrim(a.email)) = %s
                                and lower(btrim(a.nombre)) = lower(btrim(u.nombre))
                                and a.correo_verificado_en is not null and a.activado_en is not null)
                 ) end
               for update of u""",
            (email, verificar, nombre, sesion, email, email),
        )
        usuario = cursor.fetchone()
        if usuario is None:
            return False
        if not _reservar_intento(cursor, f"{finalidad}_destino", destinatario, "1 hour", 3):
            return False
        if not _reservar_intento(cursor, "seguridad_correo_global", "global", "1 hour", 20):
            return False
        cursor.execute(
            """insert into safara.enlaces_seguridad (usuario_id, finalidad, email, token_hash, caduca_en)
               values (%s, %s, %s, %s, now() + interval '15 minutes')
               on conflict (usuario_id, finalidad) do update
               set email = excluded.email, token_hash = excluded.token_hash, caduca_en = excluded.caduca_en""",
            (usuario["id"], finalidad, email, huella),
        )
        return True

    return (email, finalidad, token) if database._run(callback) else None


def enviar_enlace(config, entrega, *, url_base=URL_OFICIAL):
    email, finalidad, token = entrega
    asunto = "Verifica tu correo de SAFARA" if finalidad == "verificar" else "Recupera tu acceso a SAFARA"
    url = url_base + "?" + urlencode({f"safara_{finalidad}_seguridad": token})
    mensaje = EmailMessage()
    mensaje["From"] = config.remitente
    mensaje["To"] = email
    mensaje["Subject"] = asunto
    mensaje.set_content(
        f"{asunto}\n\n{url}\n\n"
        "El enlace es personal, de un solo uso y caduca en 15 minutos. "
        "Si no lo solicitaste, puedes ignorar este mensaje."
    )
    try:
        with smtplib.SMTP_SSL(
            "smtp.gmail.com", 465, timeout=8, context=ssl.create_default_context()
        ) as smtp:
            smtp.login(config.remitente, config.contrasena_aplicacion)
            smtp.send_message(mensaje)
    except (OSError, smtplib.SMTPException):
        return False
    return True


def consumir_enlace(database, huella, finalidad, calcular_huellas=None):
    if finalidad not in {"verificar", "recuperar"} or (
        (finalidad == "recuperar") != (calcular_huellas is not None)
    ):
        raise ValueError("Finalidad de seguridad no válida.")

    def callback(cursor):
        # Se toma el mismo bloqueo de usuario que en la emisión y el cambio personal.
        cursor.execute(
            """select u.id, u.nombre from safara.usuarios u
               join safara.enlaces_seguridad e on e.usuario_id = u.id
               where e.token_hash = %s and e.finalidad = %s and u.activo
                 and e.email = lower(btrim(u.email)) and e.caduca_en > clock_timestamp()
               for update of u""",
            (huella, finalidad),
        )
        usuario = cursor.fetchone()
        if usuario is None:
            return None
        cursor.execute(
            """delete from safara.enlaces_seguridad
               where usuario_id = %s and finalidad = %s and token_hash = %s
                 and caduca_en > clock_timestamp() returning email""",
            (usuario["id"], finalidad, huella),
        )
        consumido = cursor.fetchone()
        if consumido is None:
            return None
        if finalidad == "verificar":
            cursor.execute(
                """insert into safara.correos_seguridad (usuario_id, email) values (%s, %s)
                   on conflict (usuario_id) do update set email = excluded.email, verificado_en = now()""",
                (usuario["id"], consumido["email"]),
            )
        else:
            cursor.execute(
                "update safara.usuarios set password_salt = %s, password_hash = %s where id = %s",
                (*calcular_huellas(), usuario["id"]),
            )
            cursor.execute("delete from safara.sesiones_navegador where usuario_id = %s", (usuario["id"],))
        return {"email": consumido["email"], "nombre": usuario["nombre"]}

    return database._run(callback)
