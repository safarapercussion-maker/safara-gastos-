"""Avisos de publicación de bolos: rotación persistente y sin reenvíos."""
from __future__ import annotations

import datetime as dt
import random
from zoneinfo import ZoneInfo

INICIO_AVISOS_BOLO = dt.datetime(2026, 12, 24, 7, 22, 38, tzinfo=dt.timezone.utc)
VERSION_AVISOS_BOLOS = "2026-12-24-v3"
TIPO_AVISO_BOLO = "bolo_nuevo"
TIPO_RECORDATORIO_BOLOS = "recordatorio_bolos"
FRASES = (
    "Cada uno aporta su ritmo, pero juntos hacemos que pasen cosas increíbles.",
    "El mejor ritmo de Safara es el que nace cuando volvemos a encontrarnos.",
    "Hay momentos que solo existen porque decidimos compartirlos. ¡Vamos a crear otro!",
    "No importa cuántas veces hayamos tocado juntos: siempre queda una historia nueva por vivir.",
    "Un tambor suena fuerte; un grupo unido llega mucho más lejos.",
    "Recordad que lo más bonito del camino es la gente con la que lo recorremos.",
    "Lo que empezó con un ritmo se ha convertido en un lugar al que siempre apetece volver.",
    "Cada encuentro suma una anécdota, una sonrisa y una razón más para seguir.",
    "El secreto de Safara no está en tocar más alto, sino en escucharnos y sentirnos parte de algo.",
    "Si algo merece la pena, es hacer hueco para las personas que nos hacen vibrar.",
    "El escenario se acaba, pero lo que construimos juntos se queda.",
    "A veces no hace falta un gran plan para pasar un gran día: basta con volver a juntarnos.",
    "Nuestros mejores recuerdos tienen algo en común: los hicimos entre todos.",
    "Cuando cada persona aporta su energía, el resultado es mucho más grande que la suma de las partes.",
    "Que nunca se nos olvide lo afortunados que somos de tener algo que nos une.",
    "Las mejores historias de Safara todavía están por escribirse. ¡Escribamos una más!",
    "Hay ritmos que se aprenden y otros que se sienten. El nuestro se comparte.",
    "No siempre tendremos el mismo día, pero siempre podemos encontrar un momento para nosotros.",
    "El verdadero espectáculo es disfrutar con la gente que tenemos al lado.",
    "Lo bonito de pertenecer a un grupo es que siempre hay alguien dispuesto a seguir tu compás.",
    "Cada ensayo, cada bolo y cada risa son pequeños motivos para seguir haciendo grande a Safara.",
    "Que el ruido del día a día nunca nos haga olvidar la alegría de tocar juntos.",
    "No hace falta que todo sea perfecto para que un momento sea inolvidable.",
    "Lo que nos trajo hasta aquí fue la música; lo que nos hace volver es la gente.",
    "A cada ritmo le ponemos ganas, y a cada encuentro le ponemos corazón.",
    "El tiempo compartido es uno de esos regalos que no se pueden comprar.",
    "Las ganas se contagian, las sonrisas se multiplican y los ritmos se hacen grandes cuando estamos juntos.",
    "Lo que nos hace únicos no es sonar igual, sino encontrar la manera de sonar juntos.",
    "Una buena actuación se recuerda por lo que suena; una gran actuación, por lo que sentimos.",
    "Siempre hay espacio para una nueva aventura cuando la compartimos con nuestra gente.",
    "Juntarnos es una forma bonita de recordarnos que la vida también está para disfrutarla.",
    "Safara es mucho más que unos instrumentos: es la ilusión que ponemos en cada encuentro.",
    "Cada persona tiene su sitio y su manera de aportar. Eso es lo que hace especial al grupo.",
    "El próximo recuerdo que nos haga reír puede empezar hoy, con un simple sí.",
    "Lo importante no es llegar más lejos que nadie, sino seguir avanzando juntos.",
    "Cuando el ritmo nos reúne, el resto del mundo puede esperar un ratito.",
    "Tenemos la suerte de poder convertir cualquier día en un pequeño festival de amistad.",
    "Los planes que más apetece recordar son los que compartimos sin mirar el reloj.",
    "Entre tambores, abrazos y risas, seguimos haciendo de Safara un sitio del que sentirnos orgullosos.",
    "El futuro de Safara se construye con un montón de pequeños momentos que decidimos vivir juntos.",
)


def elegir_frase(usadas, rng=None):
    """No reutiliza una frase reservada en los últimos 366 días."""
    usadas = set(usadas)
    disponibles = [f for f in FRASES if f not in usadas]
    if not disponibles:
        # Si se publican más de 40 bolos en un año, no repetir la coletilla.
        return ""
    return (rng or random.SystemRandom()).choice(disponibles)


def texto_aviso(titulo, frase, app):
    titulo = " ".join(str(titulo).splitlines()).strip()
    texto = ("🔥 ¡Buenas, Safarers! ¡Nueva actuación a la vista!\n\n"
             f"🥁 {titulo}\n\n"
             "Entrad en la app, en Agenda & Bolos, y votad vuestra disponibilidad. "
             "¡Vamos a darle caña!\n" + app)
    if frase:
        texto += "\n\n✨ " + frase + " ❤️"
    return "🥁 SAFARA · Nueva actuación a la vista · " + titulo, texto


def encolar_nuevos_bolos(cursor, ahora, fecha_local, encolar):
    """Se ejecuta bajo el bloqueo existente de reconciliación, con una frase por bolo."""
    cursor.execute("""update safara.avisos_operativos q set estado='OBSOLETO'
        where q.tipo='bolo_nuevo' and q.estado in ('PENDIENTE','ERROR')
          and (not exists(select 1 from safara.actuaciones a
                         where a.id::text=q.datos->>'id' and a.estado in ('EVALUACION','STANDBY','CONFIRMADA')
                           and a.fecha >= %s))""",
        (fecha_local,))
    cursor.execute("""select a.id,a.titulo,a.creado_en,a.fecha
        from safara.actuaciones a
        where a.creado_en >= %s and a.fecha >= %s
          and a.estado in ('EVALUACION','STANDBY','CONFIRMADA')
        order by a.creado_en,a.id""",
        (INICIO_AVISOS_BOLO, fecha_local))
    for a in list(cursor.fetchall()):
        cursor.execute("""select u.id::text as uid,lower(btrim(u.email)) as email
            from safara.usuarios u join safara.correos_seguridad c on c.usuario_id=u.id
                and c.email=lower(btrim(u.email)) and c.verificado_en is not null
            where u.activo and u.email is not null
            and not exists(select 1 from safara.avisos_operativos q
                where q.grupo='bolo_nuevo:'||%s::text||':'||u.id::text)""", (a["id"],))
        pendientes = list(cursor.fetchall())
        if not pendientes:
            continue
        cursor.execute("""select datos->>'frase' as frase from safara.avisos_operativos
            where tipo='bolo_nuevo' and datos->>'id'=%s order by creado_en limit 1""", (str(a["id"]),))
        anterior = cursor.fetchone()
        if anterior:
            frase = anterior["frase"] or ""
        else:
            cursor.execute("""select distinct datos->>'frase' as frase from safara.avisos_operativos
                where tipo='bolo_nuevo' and creado_en >= %s""", (ahora-dt.timedelta(days=366),))
            frase = elegir_frase(f["frase"] for f in cursor.fetchall())
        datos = {"id": str(a["id"]), "titulo": a["titulo"], "frase": frase}
        for u in pendientes:
            encolar(cursor, f"bolo_nuevo:{a['id']}:{u['uid']}", TIPO_AVISO_BOLO, u["email"],
                    datos, u["uid"], dt.datetime.combine(a["fecha"]+dt.timedelta(days=1), dt.time.min,
                                                          tzinfo=ZoneInfo("Europe/Madrid")))


def texto_recordatorio(titulos, app, nombre=""):
    nombre = " ".join(str(nombre or "").split()).split(" ")[0] or "Safarer"
    return ("🥁 SAFARA · ¡Que no se te escape el próximo bolo!",
            f"¡Buenas, {nombre}! ❤️\n\n"
            "¡Espabila, Safarer, que te quedas dormido! 😜\n\n"
            "Tienes actuaciones pendientes de responder en la app. "
            "Entra en Agenda & Bolos y dinos si contamos contigo para poder cerrar los próximos bolos.\n\n"
            "¡Son solo cinco minuticos! Menos de lo que tardamos en decidir dónde cenar después del ensayo. 😂🥁\n\n"
            "¡Vamos a darle caña, que nos quedan muchas cosas bonitas por vivir juntos!\n\n" + app)


def encolar_recordatorios_bolos(cursor, ahora, fecha_local, encolar):
    """Un único recordatorio por actuación y miembro, agrupado, como máximo cada 7 días."""
    # No se envían recordatorios en horario de descanso.
    if not 9 <= ahora.hour < 20:
        return
    cursor.execute("""select q.grupo, q.datos, q.version, q.usuario_id
        from safara.avisos_operativos q
        where q.tipo='recordatorio_bolos' and q.estado in ('PENDIENTE','ERROR')""")
    for q in list(cursor.fetchall()):
        cursor.execute("""select a.id,a.titulo from safara.actuaciones a
            where a.id::text=any(%s::text[]) and a.fecha >= %s
              and a.estado in ('EVALUACION','STANDBY','CONFIRMADA')
              and not exists(select 1 from safara.votos v where v.usuario_id=%s
                and v.encuesta_id='bolo_'||a.id::text and v.ciclo_id='BOLO_PERMANENTE'
                and v.respuesta in ('SI','NO','BAJA_ADMIN'))
            order by a.fecha,a.id""", (q["datos"]["ids"], fecha_local, q["usuario_id"]))
        actuales = list(cursor.fetchall())
        if not actuales:
            cursor.execute("""update safara.avisos_operativos set estado='OBSOLETO'
                where grupo=%s and version=%s and estado in ('PENDIENTE','ERROR')""",
                (q["grupo"],q["version"]))
        else:
            import json, hashlib
            datos = {"ids":[str(a["id"]) for a in actuales], "titulos":[a["titulo"] for a in actuales], "nombre":q["datos"].get("nombre", "")}
            serial = json.dumps(datos, ensure_ascii=False, sort_keys=True, default=str)
            cursor.execute("""update safara.avisos_operativos set datos=%s::jsonb,firma=%s
                where grupo=%s and version=%s and estado in ('PENDIENTE','ERROR')""",
                (serial,hashlib.sha256(serial.encode("utf-8")).hexdigest(),q["grupo"],q["version"]))

    cursor.execute("""select u.id::text as uid,lower(btrim(u.email)) as email,u.nombre
        from safara.usuarios u join safara.correos_seguridad c on c.usuario_id=u.id
             and c.email=lower(btrim(u.email)) and c.verificado_en is not null
        where u.activo and u.email is not null
          and not exists(select 1 from safara.avisos_operativos q where q.usuario_id=u.id
            and ((q.tipo='recordatorio_bolos' and q.creado_en >= %s)
              or (q.tipo='bolo_nuevo' and q.creado_en >= %s)))""",
        (ahora-dt.timedelta(days=7), ahora-dt.timedelta(days=1)))
    for u in list(cursor.fetchall()):
        cursor.execute("""select a.id,a.titulo from safara.actuaciones a
            where a.fecha >= %s and a.creado_en <= %s
              and a.estado in ('EVALUACION','STANDBY','CONFIRMADA')
              and not exists(select 1 from safara.votos v where v.usuario_id=%s
                and v.encuesta_id='bolo_'||a.id::text and v.ciclo_id='BOLO_PERMANENTE'
                and v.respuesta in ('SI','NO','BAJA_ADMIN'))
              and not exists(select 1 from safara.avisos_operativos q
                where q.tipo='recordatorio_bolos' and q.usuario_id=%s
                  and q.datos->'ids' ? a.id::text)
            order by a.fecha,a.id""", (fecha_local, ahora-dt.timedelta(days=2), u["uid"], u["uid"]))
        pendientes = list(cursor.fetchall())
        if pendientes:
            datos = {"ids":[str(a["id"]) for a in pendientes], "titulos":[a["titulo"] for a in pendientes], "nombre":u.get("nombre", "")}
            encolar(cursor, f"recordatorio_bolos:{fecha_local.isoformat()}:{u['uid']}",
                    TIPO_RECORDATORIO_BOLOS, u["email"], datos, u["uid"], ahora+dt.timedelta(days=2))
