"""Lectura de puntuación de asistencia: ensayos desde enero de 2027, bolos según su fecha original."""


def obtener_puntuacion_asistencia(database, limite=50):
    """Calcula los puntos sin escribir ni modificar ningún voto."""
    limite = max(1, min(int(limite), 50))

    def callback(cursor):
        cursor.execute(
            """with semana as (
                       select date_trunc('week', now() at time zone 'Europe/Madrid')::date as lunes
                   ), configuracion as (
                       select activada_en
                       from safara.puntuacion_asistencia_configuracion
                       where clave = 'votos_confirmados_desde'
                   ), puntuacion as (
                       select v.usuario_id,
                              count(*) filter (
                                where v.encuesta_id = 'ensayo_proximo'
                              )::integer as ensayos,
                              count(*) filter (
                                where starts_with(v.encuesta_id, 'bolo_')
                              )::integer as actuaciones,
                              (count(*) filter (
                                where v.encuesta_id = 'ensayo_proximo'
                              ) + 2 * count(*) filter (
                                where starts_with(v.encuesta_id, 'bolo_')
                              ))::integer as puntos,
                              sum(case when v.encuesta_id = 'ensayo_proximo' then 1 else 2 end)
                                filter (where a.dia >= s.lunes and a.dia < s.lunes + 7)::integer as semana_actual,
                              sum(case when v.encuesta_id = 'ensayo_proximo' then 1 else 2 end)
                                filter (where a.dia >= s.lunes - 7 and a.dia < s.lunes)::integer as semana_1,
                              sum(case when v.encuesta_id = 'ensayo_proximo' then 1 else 2 end)
                                filter (where a.dia >= s.lunes - 14 and a.dia < s.lunes - 7)::integer as semana_2,
                              sum(case when v.encuesta_id = 'ensayo_proximo' then 1 else 2 end)
                                filter (where a.dia >= s.lunes - 21 and a.dia < s.lunes - 14)::integer as semana_3
                       from safara.votos v
                       cross join configuracion c
                       cross join semana s
                       cross join lateral (
                           select (v.actualizado_en at time zone 'Europe/Madrid')::date as dia
                       ) a
                       where v.respuesta = 'SI'
                         and v.actualizado_en >= c.activada_en
                         and (v.encuesta_id <> 'ensayo_proximo' or (
                           v.ciclo_id >= '2027-W01'
                           and v.actualizado_en >= timestamptz '2027-01-04 08:00:00+01'
                         ))
                         and (v.encuesta_id <> 'ensayo_proximo' or not exists (
                           select 1 from safara.ensayos_planificacion plan
                           where plan.ciclo_id = v.ciclo_id and plan.estado = 'PAUSADO'
                         ))
                         and not exists(select 1 from safara.bajas_actuacion b
                             where v.encuesta_id='bolo_'||b.actuacion_id::text and b.usuario_id=v.usuario_id)
                         and (
                           v.encuesta_id = 'ensayo_proximo'
                           or starts_with(v.encuesta_id, 'bolo_')
                         )
                       group by v.usuario_id
                   )
                   select u.nombre,
                          coalesce(p.ensayos, 0)::integer as ensayos,
                          coalesce(p.actuaciones, 0)::integer as actuaciones,
                          coalesce(p.puntos, 0)::integer as puntos,
                          array[coalesce(p.semana_3, 0), coalesce(p.semana_2, 0),
                                coalesce(p.semana_1, 0), coalesce(p.semana_actual, 0)] as semanas
                   from safara.usuarios u
                   left join puntuacion p on p.usuario_id = u.id
                   where u.activo
                   order by puntos desc, lower(u.nombre) asc
                   limit %s""",
            (limite,),
        )
        return list(cursor.fetchall())

    return [dict(row) for row in database._run(callback)]
