"""Operativa de eventos y avisos duraderos de SAFARA (solo servidor)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import smtplib
import ssl
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage

from safara_correo_gastos import DESTINO_SAFARA
from safara_avisos_bolos import (TIPO_AVISO_BOLO, TIPO_RECORDATORIO_BOLOS,
                                 encolar_nuevos_bolos, encolar_recordatorios_bolos,
                                 texto_aviso, texto_recordatorio)
from safara_ensayos import ZONA_HORARIA, informacion_ensayo

logger = logging.getLogger(__name__)
APP = "https://safara-gastos.streamlit.app/"
VERSION_GESTOR_AVISOS = "2026-12-24-v2"
QUORUM_BOLO = 8
INICIO_AUTOMATICO = dt.date(2027, 1, 4)
COMPROMISO = ("Al confirmar tu asistencia, te comprometes a acudir a esta actuación. "
              "Si finalmente no puedes asistir, contacta con Administración.")


def confirmar_por_quorum(cursor, actuacion_id):
    """Promoción oficial y auditable; nunca se retrocede al bajar del quórum."""
    cursor.execute(
        """update safara.actuaciones a
           set estado='CONFIRMADA', contrato_aviso_habilitado=true, actualizado_en=now()
           where a.id=%s and a.estado in ('EVALUACION','STANDBY')
             and (select count(*) from safara.votos v join safara.usuarios u on u.id=v.usuario_id
                  where v.encuesta_id='bolo_'||a.id::text and v.ciclo_id='BOLO_PERMANENTE'
                    and v.respuesta='SI' and u.activo
                    and not exists(select 1 from safara.bajas_actuacion b
                        where b.actuacion_id=a.id and b.usuario_id=v.usuario_id)) >= %s
           returning id""", (actuacion_id, QUORUM_BOLO)
    )
    fila = cursor.fetchone()
    if fila:
        cursor.execute("insert into safara.auditoria (evento,detalle) values (%s,%s)",
                       ("actuacion_confirmada_quorum", f"Actuación {actuacion_id}"))
    return bool(fila)


def _json(datos):
    return json.dumps(datos, ensure_ascii=False, sort_keys=True, default=str)


def _firma(datos):
    return hashlib.sha256(_json(datos).encode("utf-8")).hexdigest()


def _encolar(cursor, grupo, tipo, destino, datos, usuario_id=None, vence=None, version=0):
    cursor.execute(
        """insert into safara.avisos_operativos
           (grupo,version,tipo,destinatario,usuario_id,datos,firma,vence_en)
           values (%s,%s,%s,%s,%s,%s::jsonb,%s,%s) on conflict (grupo,version) do nothing""",
        (grupo, version, tipo, destino, usuario_id, _json(datos), _firma(datos), vence),
    )


def _datos_evento(fila):
    return {campo: str(fila[campo]) if fila.get(campo) is not None else None
            for campo in ("id", "titulo", "fecha", "hora", "lugar", "punto_encuentro",
                          "duracion_minutos", "recordatorio_minutos", "importe")}


def _fecha_evento(datos):
    fecha = dt.date.fromisoformat(str(datos["fecha"])[:10])
    hora = dt.time.fromisoformat(str(datos["hora"]).strip().lower().removesuffix("h"))
    return dt.datetime.combine(fecha, hora, tzinfo=ZONA_HORARIA)


def _hora_utc(fecha):
    return fecha.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _ical_text(value):
    return str(value or "").replace("\\", "\\\\").replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n").replace(";", "\\;").replace(",", "\\,")


def _fold_ical(line):
    """RFC 5545: plegado UTF-8 sin partir caracteres."""
    parts, partida = [], ""
    for char in line:
        if len((partida + char).encode("utf-8")) > 75:
            parts.append(partida)
            partida = " "
        partida += char
    parts.append(partida)
    return "\r\n".join(parts)


def crear_ics(datos, usuario_id, version=0, destinatario="", cancelado=False, ahora=None):
    inicio = _fecha_evento(datos)
    ahora = ahora or dt.datetime.now(dt.timezone.utc)
    metodo = "CANCEL" if cancelado else "REQUEST" if destinatario else "PUBLISH"
    uid = f"safara-bolo-{int(datos['id'])}-{uuid.UUID(str(usuario_id))}@safarapercussion.com"
    descripcion = "Consulta y gestiona tu asistencia exclusivamente en SAFARA: " + APP
    if datos.get("punto_encuentro"):
        descripcion += "\nPunto de encuentro: " + datos["punto_encuentro"]
    lineas = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//SAFARA PERCUSSION//Agenda//ES",
              "CALSCALE:GREGORIAN", f"METHOD:{metodo}", "BEGIN:VEVENT", f"UID:{uid}",
              f"SEQUENCE:{int(version)}", f"DTSTAMP:{_hora_utc(ahora)}",
              f"DTSTART:{_hora_utc(inicio)}", f"SUMMARY:{_ical_text(datos['titulo'])}",
              f"LOCATION:{_ical_text(datos.get('lugar'))}", f"DESCRIPTION:{_ical_text(descripcion)}",
              f"STATUS:{'CANCELLED' if cancelado else 'CONFIRMED'}",
              "ORGANIZER;CN=SAFARA PERCUSSION:mailto:" + DESTINO_SAFARA]
    if datos.get("duracion_minutos") is not None:
        lineas.append("DTEND:" + _hora_utc(inicio + dt.timedelta(minutes=int(datos["duracion_minutos"]))))
    if destinatario:
        if any(c in destinatario for c in "\r\n;,"):
            raise ValueError("Destinatario de calendario inválido")
        lineas.append(f"ATTENDEE;ROLE=REQ-PARTICIPANT;RSVP=TRUE:mailto:{destinatario}")
    if not cancelado and datos.get("recordatorio_minutos") is not None:
        lineas += ["BEGIN:VALARM", f"TRIGGER:-PT{int(datos['recordatorio_minutos'])}M",
                   "ACTION:DISPLAY", "DESCRIPTION:Actuación SAFARA", "END:VALARM"]
    lineas += ["END:VEVENT", "END:VCALENDAR"]
    return "\r\n".join(_fold_ical(l) for l in lineas) + "\r\n"


def crear_mensaje(config, fila):
    datos, tipo = fila["datos"], fila["tipo"]
    mensaje = EmailMessage()
    mensaje["From"] = config.remitente
    mensaje["To"] = fila["destinatario"]
    digest = hashlib.sha256(f"{fila['grupo']}:{fila['version']}".encode()).hexdigest()[:32]
    mensaje["Message-ID"] = f"<safara-{digest}@safarapercussion.com>"
    if tipo == "contrato":
        titulo = " ".join(str(datos["titulo"]).splitlines()).strip()
        mensaje["Subject"] = "🎉 ¡Buenas noticias! Actuación confirmada · " + titulo
        votos = datos.get("participantes_confirmados")
        motivo = (f"Ya tenemos {votos} Safarers confirmados y el mínimo de {QUORUM_BOLO} alcanzado."
                  if votos is not None and int(votos) >= QUORUM_BOLO
                  else "La actuación ya está confirmada oficialmente desde Administración.")
        detalle = [f"¡Buenas noticias, equipo! 🎉", "", f"{titulo} ha quedado CONFIRMADA.",
                   motivo, "", f"📅 {datos['fecha']} · {datos['hora']} · {datos['lugar']}"]
        if datos.get("duracion_minutos"):
            detalle.append(f"Duración acordada: {datos['duracion_minutos']} min")
        if datos.get("importe") is not None:
            detalle.append(f"Importe acordado: {datos['importe']} €")
        else:
            detalle.append("Importe: pendiente de concretar.")
        detalle.extend(["", "📋 GESTIONES PENDIENTES",
                        "1. Confirmar con el organizador los detalles y enviar el contrato para su firma.",
                        "2. Hacer seguimiento hasta recibir el contrato firmado.",
                        "3. Subir el contrato firmado a la app:",
                        "   Administración → Actividad → Gestionar actuaciones.",
                        "   Seleccionar el bolo → Contrato de la actuación.",
                        "   Adjuntar el PDF firmado (máx. 5 MB), elegir FIRMADO y pulsar GUARDAR CONTRATO.",
                        "   El documento quedará disponible en Consultar contrato e historial.",
                        "", "¡Un bolo más para seguir creando recuerdos juntos! ❤️", APP])
        mensaje.set_content("\n".join(detalle))
    elif tipo == "calendario":
        cancelado = bool(datos.get("cancelado"))
        mensaje["Subject"] = ("SAFARA · Cancelación de calendario · " if cancelado else
                              "SAFARA · Actuación confirmada · ") + datos["titulo"]
        mensaje.set_content(f"{datos['titulo']}\n{datos['fecha']} · {datos['hora']} · {datos['lugar']}\n\n"
                            "Tu asistencia se gestiona exclusivamente en SAFARA. "
                            "Aceptar o rechazar esta cita en tu calendario no cambia tu voto.\n" + APP)
        ics = crear_ics(datos, fila["usuario_id"], fila["version"], fila["destinatario"], cancelado)
        mensaje.add_attachment(ics.encode("utf-8"), maintype="text", subtype="calendar",
                               params={"method": "CANCEL" if cancelado else "REQUEST", "charset": "UTF-8"},
                               filename="SAFARA.ics")
    elif tipo == TIPO_AVISO_BOLO:
        asunto, contenido = texto_aviso(datos["titulo"], datos.get("frase"), APP)
        mensaje["Subject"] = asunto
        mensaje.set_content(contenido)
    elif tipo == TIPO_RECORDATORIO_BOLOS:
        asunto, contenido = texto_recordatorio(datos["titulos"], APP, datos.get("nombre", ""))
        mensaje["Subject"] = asunto
        mensaje.set_content(contenido)
    elif tipo == "semanal":
        mensaje["Subject"] = "SAFARA · ¡Ya puedes votar ensayo y cena!"
        mensaje.set_content(f"¡Safarers! Ya están abiertas las dos encuestas de esta semana.\n"
                            f"Ensayo: {datos['fecha']} · 19:30 · {datos['ubicacion']}\n"
                            "Vota por separado ensayo y cena antes del viernes a las 19:30.\n"
                            + APP + "\n¡SOMOS FUEGO!")
    elif tipo == "extraordinario":
        mensaje["Subject"] = "SAFARA · Encuesta de ensayo extraordinario"
        mensaje.set_content(f"{datos['titulo']}\n{datos['fecha']} · {datos['hora']} · {datos['lugar']}\n"
                            f"{datos['aviso']}\nVota en Nuestras Movidas:\n{APP}")
    else:
        raise ValueError("Tipo de aviso inválido")
    return mensaje


def reconciliar(database, ahora=None):
    ahora = ahora or dt.datetime.now(ZONA_HORARIA)
    local = ahora.astimezone(ZONA_HORARIA)
    semanal = informacion_ensayo(local)

    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-avisos-operativos'))")
        # No se envían avisos de contrato retroactivos de bolos ya confirmados
        # antes de esta actualización; sí los que pasan a confirmados por quórum.
        cursor.execute("""select id from safara.actuaciones
                          where fecha >= %s and estado in ('EVALUACION','STANDBY') order by id for update""",
                       (local.date(),))
        for fila in cursor.fetchall():
            confirmar_por_quorum(cursor, fila["id"])
        cursor.execute(
            """select u.id::text as uid,u.email from safara.usuarios u
               join safara.correos_seguridad c on c.usuario_id=u.id and c.email=lower(btrim(u.email))
               where u.activo and u.email is not null""")
        verificados = list(cursor.fetchall())
        # Aislar el nuevo aviso: un fallo de este bloque no afecta a calendario ni contratos.
        cursor.execute("savepoint aviso_bolo_nuevo")
        try:
            encolar_nuevos_bolos(cursor, ahora, local.date(), _encolar)
        except Exception:
            cursor.execute("rollback to savepoint aviso_bolo_nuevo")
            logger.warning("No se pudo preparar el aviso de nuevo bolo")
        finally:
            cursor.execute("release savepoint aviso_bolo_nuevo")
        cursor.execute("savepoint recordatorio_bolos")
        try:
            encolar_recordatorios_bolos(cursor, local, local.date(), _encolar)
        except Exception:
            cursor.execute("rollback to savepoint recordatorio_bolos")
            logger.warning("No se pudo preparar el recordatorio de bolos")
        finally:
            cursor.execute("release savepoint recordatorio_bolos")

        cursor.execute("""update safara.avisos_operativos q set estado='OBSOLETO'
            where q.estado in ('PENDIENTE','ERROR') and (
              (q.tipo='semanal' and exists(select 1 from safara.ensayos_planificacion p
                where split_part(q.grupo,':',2)=p.ciclo_id and p.estado='PAUSADO'))
              or (q.tipo='extraordinario' and not exists(select 1 from safara.ensayos_extraordinarios e
                where split_part(q.grupo,':',2)=e.id::text and e.publicar and e.avisar
                  and e.apertura<=now() and e.cierre>now())))""")
        if local.date() >= INICIO_AUTOMATICO and semanal["votacion_abierta"]:
            cursor.execute("""select estado,ubicacion from safara.ensayos_planificacion where ciclo_id=%s""",
                           (semanal["ciclo_id"],))
            plan = cursor.fetchone()
            if not plan:
                cursor.execute("""select ubicacion from safara.ensayos_planificacion
                                   where lunes < %s and estado='ACTIVO' order by lunes desc limit 1""",
                               (semanal["lunes"],))
                anterior = cursor.fetchone()
                if anterior:
                    ubicacion = ("Baragazte (Barañain)" if anterior["ubicacion"] == "Gaztetxe de Zizur"
                                 else "Gaztetxe de Zizur")
                else:
                    ubicacion = semanal["ubicacion_nombre"]
            else:
                ubicacion = plan["ubicacion"]
            if not plan or plan["estado"] != "PAUSADO":
                datos = {"fecha": semanal["fecha"].isoformat(), "ubicacion": ubicacion}
                for u in verificados:
                    _encolar(cursor, f"semanal:{semanal['ciclo_id']}:{u['uid']}", "semanal",
                             u["email"], datos, u["uid"], semanal["cierre"])

        cursor.execute("""select id,titulo,fecha,hora,lugar,aviso,cierre from safara.ensayos_extraordinarios
                          where publicar and avisar and apertura<=%s and cierre>%s and fecha >= %s""",
                       (ahora, ahora, local.date()))
        extras = list(cursor.fetchall())
        for extra in extras:
            datos = {k: str(extra[k]) for k in ("titulo","fecha","hora","lugar","aviso")}
            for u in verificados:
                _encolar(cursor, f"extra:{extra['id']}:{u['uid']}", "extraordinario",
                         u["email"], datos, u["uid"], extra["cierre"])

        cursor.execute("""update safara.avisos_operativos q set estado='OBSOLETO'
                         where tipo='contrato' and estado in ('PENDIENTE','ERROR')
                         and not exists(select 1 from safara.actuaciones a
                             where q.grupo='contrato:'||a.id::text and a.estado='CONFIRMADA'
                               and a.contrato_estado='PENDIENTE')""")
        cursor.execute("""select a.id,a.titulo,a.fecha,a.hora,a.lugar,a.punto_encuentro,a.duracion_minutos,
                          a.recordatorio_minutos,a.importe,
                          (select count(*) from safara.votos v join safara.usuarios u on u.id=v.usuario_id
                            where v.encuesta_id='bolo_'||a.id::text and v.ciclo_id='BOLO_PERMANENTE'
                              and v.respuesta='SI' and u.activo
                              and not exists(select 1 from safara.bajas_actuacion b
                                where b.actuacion_id=a.id and b.usuario_id=u.id)) as participantes_confirmados
                          from safara.actuaciones a
                          where a.fecha >= %s and a.estado='CONFIRMADA' and a.contrato_estado='PENDIENTE'
                            and a.contrato_aviso_habilitado""", (local.date(),))
        for ev in cursor.fetchall():
            grupo = f"contrato:{ev['id']}"
            datos = _datos_evento(ev)
            datos["participantes_confirmados"] = int(ev["participantes_confirmados"])
            _encolar(cursor, grupo, "contrato", DESTINO_SAFARA, datos)
            cursor.execute("""update safara.avisos_operativos set datos=%s::jsonb,firma=%s,estado='PENDIENTE'
                where grupo=%s and estado in ('PENDIENTE','ERROR','OBSOLETO') and firma<>%s""",
                (_json(datos),_firma(datos),grupo,_firma(datos)))

        cursor.execute("""select distinct on (grupo) grupo,version,firma,estado,datos,destinatario
                          from safara.avisos_operativos where tipo='calendario'
                          order by grupo,version desc""")
        ultimos = {f["grupo"]: f for f in cursor.fetchall()}
        cursor.execute(
            """select a.id,a.titulo,a.fecha,a.hora,a.lugar,a.punto_encuentro,a.duracion_minutos,
                      a.recordatorio_minutos,a.importe,a.estado,u.id::text as uid,u.email,
                      (b.usuario_id is not null) as baja
               from safara.actuaciones a
               join safara.votos v on v.encuesta_id='bolo_'||a.id::text and v.ciclo_id='BOLO_PERMANENTE' and v.respuesta='SI'
               join safara.usuarios u on u.id=v.usuario_id and u.activo
               join safara.correos_seguridad c on c.usuario_id=u.id and c.email=lower(btrim(u.email))
               left join safara.bajas_actuacion b on b.actuacion_id=a.id and b.usuario_id=u.id
               where a.fecha >= %s""", (local.date(),))
        participantes = list(cursor.fetchall())
        for ev in participantes:
            grupo = f"cal:{ev['id']}:{ev['uid']}"
            anterior = ultimos.get(grupo)
            activo = ev["estado"] == "CONFIRMADA" and not ev["baja"]
            if not activo and not anterior:
                continue
            if not activo and anterior["datos"].get("cancelado"):
                continue
            datos = _datos_evento(ev)
            datos["cancelado"] = not activo
            # Solo versiona los campos que realmente forman parte de la cita.
            datos.pop("importe", None)
            try:
                fecha = _fecha_evento(datos)
            except (TypeError, ValueError):
                continue
            firma = _firma(datos)
            if anterior and anterior["firma"] == firma and anterior["destinatario"] == ev["email"]:
                continue
            if anterior:
                cursor.execute("""update safara.avisos_operativos set estado='OBSOLETO'
                                   where grupo=%s and estado in ('PENDIENTE','ERROR')""", (grupo,))
            _encolar(cursor, grupo, "calendario", ev["email"], datos, ev["uid"], fecha+dt.timedelta(days=1),
                     1 + anterior["version"] if anterior else 0)

    database._run(callback)


def reservar_aviso(database, intento):
    def callback(cursor):
        cursor.execute("""update safara.avisos_operativos set estado='OBSOLETO'
                          where estado in ('PENDIENTE','ERROR','ENVIANDO')
                            and (vence_en is not null and vence_en <= now()
                              or (tipo <> 'contrato' and (usuario_id is null or not exists(
                                select 1 from safara.usuarios u join safara.correos_seguridad c
                                on c.usuario_id=u.id and c.email=lower(btrim(u.email))
                                where u.id=avisos_operativos.usuario_id and u.activo
                                  and lower(btrim(u.email))=avisos_operativos.destinatario))))""")
        cursor.execute("""with candidato as (
             select q.grupo,q.version from safara.avisos_operativos q
             where (q.estado in ('PENDIENTE','ERROR') or (q.estado='ENVIANDO' and q.reserva_hasta<now()))
               and q.proximo_intento<=now()
               and (q.tipo<>'recordatorio_bolos' or
                  extract(hour from now() at time zone 'Europe/Madrid') between 9 and 19)
               and not exists(select 1 from safara.avisos_operativos anterior
                   where anterior.grupo=q.grupo and anterior.version<q.version
                     and anterior.estado='ENVIANDO' and anterior.reserva_hasta>=now())
             order by q.creado_en,q.version limit 1 for update of q skip locked)
             update safara.avisos_operativos q set estado='ENVIANDO',intento=%s,
                 reserva_hasta=now()+interval '5 minutes',intentos=intentos+1
             from candidato c where q.grupo=c.grupo and q.version=c.version returning q.*""", (intento,))
        return cursor.fetchone()
    return database._run(callback)


def cerrar_aviso(database, fila, intento, enviado):
    def callback(cursor):
        cursor.execute("""update safara.avisos_operativos
                          set estado=%s,intento=null,reserva_hasta=null,
                              enviado_en=case when %s then now() else enviado_en end,
                              proximo_intento=now()+interval '5 minutes'
                          where grupo=%s and version=%s and intento=%s""",
                       ("ENVIADO" if enviado else "ERROR", enviado, fila["grupo"], fila["version"], intento))
    database._run(callback)


def procesar_avisos(database, config):
    try:
        reconciliar(database)
        for _ in range(100):
            intento = str(uuid.uuid4())
            fila = reservar_aviso(database, intento)
            if fila is None:
                break
            enviado = False
            try:
                mensaje = crear_mensaje(config, fila)
                with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=10,
                                     context=ssl.create_default_context()) as smtp:
                    smtp.login(config.remitente, config.contrasena_aplicacion)
                    smtp.send_message(mensaje)
                    enviado = True
            except (OSError, ValueError, smtplib.SMTPException):
                logger.warning("No se pudo enviar un aviso operativo de SAFARA")
            finally:
                cerrar_aviso(database, fila, intento, enviado)
            if not enviado:
                break
    except Exception:
        logger.warning("No se pudo completar el proceso de avisos de SAFARA")


class GestorAvisos:
    """Un único trabajador por proceso, las reservas persistentes protegen otras sesiones."""
    def __init__(self):
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="safara-avisos")
        self._lock = threading.Lock()
        self._future = None
        self._ultimo = -1000.0
        self._repetir = False

    def programar(self, database, config, forzar=False):
        with self._lock:
            if self._future is not None and not self._future.done():
                self._repetir |= forzar
                return
            if not forzar and time.monotonic() - self._ultimo < 60:
                return
            self._ultimo = time.monotonic()
            self._future = self._executor.submit(self._trabajar, database, config)

    def _trabajar(self, database, config):
        while True:
            procesar_avisos(database, config)
            with self._lock:
                if not self._repetir:
                    return
                self._repetir = False


def listar_extraordinarios(database, incluir_pasados=False):
    def callback(cursor):
        cursor.execute("""select id,titulo,fecha,hora,lugar,apertura,cierre,aviso,publicar,avisar
                          from safara.ensayos_extraordinarios
                          where %s or fecha >= (now() at time zone 'Europe/Madrid')::date
                          order by fecha,id""", (incluir_pasados,))
        return list(cursor.fetchall())
    return database._run(callback)


def guardar_extraordinario(database, actor, datos, evento_id=None):
    titulo = str(datos.get("titulo") or "").strip()[:150]
    lugar = str(datos.get("lugar") or "").strip()[:200]
    aviso = str(datos.get("aviso") or "").strip()[:500]
    fecha, hora = datos.get("fecha"), datos.get("hora")
    abrir, cerrar = datos.get("apertura"), datos.get("cierre")
    publicar = bool(datos.get("publicar"))
    if not titulo or not isinstance(fecha, dt.date):
        return "invalido"
    if publicar and (not lugar or not isinstance(hora, dt.time) or not abrir or not cerrar or
                      abrir >= cerrar or cerrar > dt.datetime.combine(fecha,hora,tzinfo=ZONA_HORARIA)):
        return "invalido"

    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
        admin = database._administrador_activo(cursor, actor)
        if not admin:
            return "denegado"
        parametros = (titulo,fecha,hora,lugar,abrir,cerrar,aviso,publicar,bool(datos.get("avisar")))
        if evento_id is None:
            cursor.execute("""insert into safara.ensayos_extraordinarios
                              (titulo,fecha,hora,lugar,apertura,cierre,aviso,publicar,avisar,creado_por)
                              values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) on conflict do nothing returning id""",
                           (*parametros,admin["id"]))
        else:
            cursor.execute("""update safara.ensayos_extraordinarios
                              set titulo=%s,fecha=%s,hora=%s,lugar=%s,apertura=%s,cierre=%s,
                                  aviso=%s,publicar=%s,avisar=%s,actualizado_en=now()
                              where id=%s returning id""", (*parametros,evento_id))
        fila = cursor.fetchone()
        if not fila:
            return "duplicado"
        cursor.execute("insert into safara.auditoria (evento,usuario_id,detalle) values (%s,%s,%s)",
                       ("ensayo_extraordinario_guardado",admin["id"],str(fila["id"])))
        return "guardado"
    return database._run(callback)


def listar_participantes(database, actuacion_id, actor):
    def callback(cursor):
        if not database._administrador_activo(cursor, actor):
            return []
        cursor.execute("""select u.id::text as uid,u.nombre,u.instrumento,b.motivo,b.realizada_en
                          from safara.votos v join safara.usuarios u on u.id=v.usuario_id
                          left join safara.bajas_actuacion b on b.actuacion_id=%s and b.usuario_id=u.id
                          where v.encuesta_id='bolo_'||%s::text and v.ciclo_id='BOLO_PERMANENTE' and v.respuesta='SI'
                          order by lower(u.nombre)""", (actuacion_id,actuacion_id))
        return list(cursor.fetchall())
    return database._run(callback)


def dar_baja_participante(database, actuacion_id, usuario_id, motivo, actor):
    motivo = str(motivo or "").strip()[:500]
    if not motivo:
        return False
    try:
        uid = str(uuid.UUID(str(usuario_id)))
    except ValueError:
        return False

    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
        admin = database._administrador_activo(cursor, actor)
        if not admin:
            return False
        cursor.execute("select id from safara.actuaciones where id=%s for update", (actuacion_id,))
        if not cursor.fetchone():
            return False
        cursor.execute("""insert into safara.bajas_actuacion (actuacion_id,usuario_id,motivo,administrador_id)
                          select %s,v.usuario_id,%s,%s from safara.votos v
                          where v.encuesta_id='bolo_'||%s::text and v.ciclo_id='BOLO_PERMANENTE'
                            and v.usuario_id=%s and v.respuesta='SI'
                          on conflict do nothing returning usuario_id""",
                       (actuacion_id,motivo,admin["id"],actuacion_id,uid))
        fila = cursor.fetchone()
        if not fila:
            return False
        cursor.execute("insert into safara.auditoria (evento,usuario_id,detalle) values (%s,%s,%s)",
                       ("actuacion_baja_participante",admin["id"],f"Actuación {actuacion_id}; socio {uid}"))
        return True
    return database._run(callback)


def guardar_contrato(database, actuacion_id, estado, actor, documento=None):
    if estado not in ("PENDIENTE","FIRMADO"):
        return "invalido"
    if documento is not None:
        nombre, contenido = documento
        if not (str(nombre).lower().endswith(".pdf") and 5 <= len(contenido) <= 5*1024*1024
                and contenido.startswith(b"%PDF-")):
            return "invalido"
        nombre = str(nombre).replace("\\","/").rsplit("/",1)[-1][:180]

    def callback(cursor):
        cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
        admin = database._administrador_activo(cursor, actor)
        if not admin:
            return "denegado"
        cursor.execute("select contrato_estado from safara.actuaciones where id=%s for update", (actuacion_id,))
        fila = cursor.fetchone()
        if not fila:
            return "invalido"
        if fila["contrato_estado"] != estado:
            cursor.execute("""update safara.actuaciones set contrato_estado=%s,
                contrato_firmado_en=case when %s='FIRMADO' then now() else null end,
                contrato_firmado_por=case when %s='FIRMADO' then %s::uuid else null end
                where id=%s""", (estado,estado,estado,admin["id"],actuacion_id))
            cursor.execute("""insert into safara.contratos_historial
                              (actuacion_id,anterior,nuevo,administrador_id) values (%s,%s,%s,%s)""",
                           (actuacion_id,fila["contrato_estado"],estado,admin["id"]))
        if documento is not None:
            cursor.execute("""insert into safara.contratos_documentos (actuacion_id,fichero,contenido,guardado_por)
                              values (%s,%s,%s,%s) on conflict(actuacion_id) do update set
                              fichero=excluded.fichero,contenido=excluded.contenido,guardado_por=excluded.guardado_por,
                              guardado_en=now()""", (actuacion_id,nombre,contenido,admin["id"]))
            cursor.execute("insert into safara.auditoria (evento,usuario_id,detalle) values (%s,%s,%s)",
                           ("contrato_documento_guardado",admin["id"],str(actuacion_id)))
        return "guardado"
    return database._run(callback)


def leer_contrato_privado(database, actuacion_id, actor):
    def callback(cursor):
        if not database._administrador_activo(cursor, actor):
            return None
        cursor.execute("select fichero,contenido from safara.contratos_documentos where actuacion_id=%s", (actuacion_id,))
        return cursor.fetchone()
    return database._run(callback)


def historial_contrato(database, actuacion_id, actor):
    def callback(cursor):
        if not database._administrador_activo(cursor, actor):
            return []
        cursor.execute("""select h.anterior,h.nuevo,h.realizado_en,coalesce(u.nombre,'Administración') as administrador
                         from safara.contratos_historial h left join safara.usuarios u on u.id=h.administrador_id
                         where h.actuacion_id=%s order by h.realizado_en desc""", (actuacion_id,))
        return list(cursor.fetchall())
    return database._run(callback)


def version_calendario(database, actuacion_id, uid):
    def callback(cursor):
        cursor.execute("select coalesce(max(version),0) as version from safara.avisos_operativos where grupo=%s",
                       (f"cal:{actuacion_id}:{uid}",))
        return int(cursor.fetchone()["version"])
    return database._run(callback)
