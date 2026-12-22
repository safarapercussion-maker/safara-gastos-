"""Solicitudes de alta y límites compartidos del servidor SAFARA."""

import hashlib
import json
import logging
import re
import smtplib
import ssl
import uuid
from email.message import EmailMessage
from urllib.parse import urlencode

from safara_correo_gastos import DESTINO_SAFARA
from safara_security import normalize_display_name, normalized_name_key, validate_display_name, validate_email
from safara_session_persistence import new_session_token, session_token_hash

FORMATO_HUELLA = re.compile(r"[0-9a-f]{64}")
URL_OFICIAL = "https://safara-gastos.streamlit.app/"
logger = logging.getLogger(__name__)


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


def registrar_solicitud_directa(database, nombre, email, perfil):
    nombre = normalize_display_name(nombre)
    clave = normalized_name_key(nombre)
    email = str(email or "").strip().lower()
    if validate_display_name(nombre) or not correo_de_alta_valido(email):
        return "invalida"

    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-altas-envio'))")
        if not _reservar_intento(cursor, "alta_directa", "global", "1 hour", 30):
            return "limitada"
        cursor.execute(
            """select 1 from safara.usuarios
               where lower(btrim(email))=%s or lower(btrim(nombre))=lower(%s)
               union all
               select 1 from safara.solicitudes_alta
               where nombre_clave=%s and perfil_pendiente is not null limit 1""", (email, nombre, clave),
        )
        if cursor.fetchone():
            return "conflicto"
        cursor.execute(
            """insert into safara.solicitudes_alta (nombre,email,nombre_clave,perfil_pendiente)
               values (%s,%s,%s,%s::jsonb || jsonb_build_object('aviso_admin_estado','PENDIENTE'))
               on conflict (email) do update set nombre=excluded.nombre,nombre_clave=excluded.nombre_clave,
                  perfil_pendiente=excluded.perfil_pendiente,token_hash=null,caduca_en=null,
                  creado_en=now()
               where safara.solicitudes_alta.perfil_pendiente is null
                 and safara.solicitudes_alta.correo_verificado_en is null
                 and safara.solicitudes_alta.aprobado_en is null
                 and safara.solicitudes_alta.activado_en is null returning id""",
            (nombre, email, clave, json.dumps(perfil)),
        )
        return "pendiente" if cursor.fetchone() else "conflicto"

    return database._run(callback)


def reservar_aviso_alta(database, intento):
    """Reserva una solicitud vigente, sin mantener una transacción abierta durante SMTP."""
    def callback(cursor):
        cursor.execute(
            """with pendiente as (
                select id from safara.solicitudes_alta
                where perfil_pendiente is not null and aprobado_en is null and activado_en is null
                  and (
                    coalesce(perfil_pendiente->>'aviso_admin_estado','PENDIENTE') = 'PENDIENTE'
                    or (
                        perfil_pendiente->>'aviso_admin_estado' in ('ERROR','ENVIANDO')
                        and coalesce((perfil_pendiente->>'aviso_admin_intento_en')::timestamptz,
                                     '-infinity'::timestamptz) < now() - interval '5 minutes'
                    )
                  )
                order by creado_en,id limit 1 for update skip locked
            )
            update safara.solicitudes_alta s
            set perfil_pendiente = s.perfil_pendiente || jsonb_build_object(
                'aviso_admin_estado','ENVIANDO','aviso_admin_intento',%s::text,
                'aviso_admin_intento_en',now())
            from pendiente where s.id=pendiente.id
            returning s.id,s.nombre,s.perfil_pendiente->>'instrumento' as instrumento""",
            (intento,),
        )
        return cursor.fetchone()
    return database._run(callback)


def cerrar_aviso_alta(database, solicitud_id, intento, enviado):
    def callback(cursor):
        cursor.execute(
            """update safara.solicitudes_alta
               set perfil_pendiente = (perfil_pendiente - 'aviso_admin_intento') ||
                   jsonb_build_object('aviso_admin_estado',%s::text)
               where id=%s and perfil_pendiente->>'aviso_admin_intento'=%s""",
            ("ENVIADO" if enviado else "ERROR", solicitud_id, intento),
        )
    database._run(callback)


def crear_aviso_alta(config, solicitud):
    mensaje = EmailMessage()
    mensaje["From"] = config.remitente
    mensaje["To"] = DESTINO_SAFARA
    mensaje["Subject"] = "SAFARA · Nuevo Safarer pendiente de aprobación"
    mensaje["Message-ID"] = f"<alta-{solicitud['id']}@safarapercussion.com>"
    mensaje.set_content(
        f"Nombre: {solicitud['nombre']}\n"
        f"Instrumento: {solicitud['instrumento'] or 'Sin especificar'}\n"
        "Estado: Pendiente de aprobación.\n\n"
        "Accede a Administración → Safarers para revisar y aprobar su solicitud.\n"
        f"{URL_OFICIAL}\n"
    )
    return mensaje


def _procesar_avisos_pendientes(database, config, reservar, crear, cerrar):
    """Procesa avisos pendientes; conserva el estado para reintentar fallos."""
    for _ in range(30):
        intento = str(uuid.uuid4())
        try:
            solicitud = reservar(database, intento)
            if not solicitud:
                return
            enviado = False
            try:
                mensaje = crear(config, solicitud)
                with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10,
                                      context=ssl.create_default_context()) as smtp:
                    smtp.login(config.remitente, config.contrasena_aplicacion)
                    smtp.send_message(mensaje)
                    enviado = True
            except (OSError, ValueError, smtplib.SMTPException):
                logger.warning("Gmail no confirmó el aviso de alta %s", solicitud["id"])
            finally:
                cerrar(database, solicitud["id"], intento, enviado)
            if not enviado:
                return
        except Exception:
            logger.warning("No se pudo completar un aviso de alta de SAFARA")
            return


def enviar_avisos_altas(database, config):
    _procesar_avisos_pendientes(database, config, reservar_aviso_alta, crear_aviso_alta, cerrar_aviso_alta)


def reservar_aviso_bienvenida(database, intento):
    """Recupera solo cuentas activadas que mantienen el correo original de alta."""
    token = new_session_token()
    huella = session_token_hash(token)
    def callback(cursor):
        cursor.execute(
            """with pendiente as (
                select s.id from safara.solicitudes_alta s
                join safara.usuarios u on u.id=(s.aviso_bienvenida->>'usuario_id')::uuid
                where s.aprobado_en is not null and s.activado_en is not null
                  and s.aviso_bienvenida is not null and u.activo
                  and lower(btrim(u.email))=s.email
                  and (
                    s.aviso_bienvenida->>'estado'='PENDIENTE'
                    or (
                        s.aviso_bienvenida->>'estado' in ('ERROR','ENVIANDO')
                        and coalesce((s.aviso_bienvenida->>'intento_en')::timestamptz,
                                     '-infinity'::timestamptz) < now() - interval '5 minutes'
                    )
                  )
                order by s.activado_en,s.id limit 1 for update of s skip locked
            )
            update safara.solicitudes_alta s
            set aviso_bienvenida=s.aviso_bienvenida || jsonb_build_object(
                'estado','ENVIANDO','intento',%s::text,'intento_en',now())
            from pendiente where s.id=pendiente.id
            returning s.id,s.email,s.aviso_bienvenida->>'usuario_id' as usuario_id""",
            (intento,),
        )
        fila = cursor.fetchone()
        if fila and fila.get('usuario_id'):
            cursor.execute("""insert into safara.enlaces_seguridad (usuario_id, finalidad, email, token_hash, caduca_en)
                select %s::uuid,'verificar',%s,%s,now()+interval '15 minutes'
                where not exists(select 1 from safara.correos_seguridad where usuario_id=%s::uuid and email=%s)
                on conflict(usuario_id,finalidad) do update set email=excluded.email,
                token_hash=excluded.token_hash,caduca_en=excluded.caduca_en returning usuario_id""",
                (fila['usuario_id'],fila['email'],huella,fila['usuario_id'],fila['email']))
            if cursor.fetchone():
                fila['verificacion_token'] = token
        return fila
    return database._run(callback)


def cerrar_aviso_bienvenida(database, solicitud_id, intento, enviado):
    def callback(cursor):
        cursor.execute(
            """update safara.solicitudes_alta
               set aviso_bienvenida=(aviso_bienvenida - 'intento') ||
                   jsonb_build_object('estado',%s::text)
               where id=%s and aviso_bienvenida->>'intento'=%s""",
            ("ENVIADO" if enviado else "ERROR", solicitud_id, intento),
        )
    database._run(callback)


def crear_aviso_bienvenida(config, solicitud):
    email = solicitud["email"]
    if not correo_de_alta_valido(email):
        raise ValueError("Correo inválido para bienvenida")
    mensaje = EmailMessage()
    mensaje["From"] = config.remitente
    mensaje["To"] = email
    mensaje["Subject"] = "🔥 ¡Tenemos un nuevo Safarer!"
    mensaje["Message-ID"] = f"<bienvenida-{solicitud['id']}@safarapercussion.com>"
    token = solicitud.get("verificacion_token")
    enlace = ("Verifica tu correo para recibir avisos y recuperar el acceso "
              "desde este enlace (válido durante 15 minutos):\n" + URL_OFICIAL + "?" +
              urlencode({"safara_verificar_seguridad": token}) + "\n\n" if token else "")
    mensaje.set_content(
        "¡Bienvenido a SAFARA PERCUSSION!\n\n"
        "Ya eres un Safarer más. Tu cuenta está activada y es hora de prender fuego al ritmo.\n\n"
        "Prepárate para ensayos, bolos, actuaciones épicas y alguna que otra cena… "
        "¡Y ojito, que pasamos lista! 😜\n\n"
        f"¡Entra en la app y dale caña!\n{URL_OFICIAL}\n\n"
        f"{enlace}"
        "¡SOMOS FUEGO! 🔥\n"
    )
    return mensaje


def enviar_avisos_bienvenida(database, config):
    _procesar_avisos_pendientes(
        database, config, reservar_aviso_bienvenida, crear_aviso_bienvenida, cerrar_aviso_bienvenida
    )


def credenciales_solicitud_pendiente(database, nombre):
    def callback(cursor):
        cursor.execute(
            """select perfil_pendiente->>'password_salt' as password_salt,
                      perfil_pendiente->>'password_hash' as password_hash
               from safara.solicitudes_alta where nombre_clave=%s and perfil_pendiente is not null
                 and aprobado_en is null and activado_en is null""", (normalized_name_key(nombre),),
        )
        return cursor.fetchone() or {}

    return database._run(callback)


def aprobar_solicitud_directa(database, solicitud_id, actor):
    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
        admin = database._administrador_activo(cursor, actor)
        if not admin:
            return "denegada"
        cursor.execute(
            """select nombre,email,perfil_pendiente from safara.solicitudes_alta where id=%s
               and perfil_pendiente is not null and aprobado_en is null and activado_en is null for update""",
            (solicitud_id,),
        )
        fila = cursor.fetchone()
        if not fila:
            return "no_disponible"
        perfil = fila["perfil_pendiente"]
        cursor.execute(
            """insert into safara.usuarios
               (nombre,rol,password_salt,password_hash,email,telefono,fecha_nacimiento,instrumento,rgpd_aceptado_en)
               values (%s,'usuario',%s,%s,%s,%s,%s,%s,%s) on conflict do nothing returning id""",
            (fila["nombre"], perfil["password_salt"], perfil["password_hash"], fila["email"],
             perfil["telefono"], perfil["fecha"], perfil["instrumento"], perfil["consentimiento_en"]),
        )
        nuevo = cursor.fetchone()
        if not nuevo:
            return "conflicto"
        cursor.execute(
            """update safara.solicitudes_alta set aprobado_en=now(),aprobado_por=%s,activado_en=now(),
                perfil_pendiente=null,token_hash=null,caduca_en=null,
                aviso_bienvenida=jsonb_build_object('estado','PENDIENTE','usuario_id',%s::text)
                where id=%s""",
            (admin["id"], str(nuevo["id"]), solicitud_id),
        )
        cursor.execute(
            "insert into safara.auditoria (evento,usuario_id,detalle) values (%s,%s,%s)",
            ("alta_solicitud_aprobada", admin["id"], str(solicitud_id)),
        )
        return "activada"

    return database._run(callback)


def listar_solicitudes_para_aprobar(database, actor):
    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
        if not database._administrador_activo(cursor, actor):
            return []
        cursor.execute(
            """select id,nombre,email,perfil_pendiente is not null as directa,
                      case when perfil_pendiente is not null then
                        coalesce(perfil_pendiente->>'aviso_admin_estado','PENDIENTE')
                      end as aviso_admin_estado
               from safara.solicitudes_alta
               where aprobado_en is null and activado_en is null
                 and (perfil_pendiente is not null or correo_verificado_en is not null)
               order by creado_en,id limit 100"""
        )
        return list(cursor.fetchall())

    return database._run(callback)
