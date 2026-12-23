"""Almacenamiento transaccional de SAFARA GASTOS en Supabase.

Este módulo se usa solo desde el servidor Streamlit. La credencial de base de
datos permanece en Streamlit Secrets y nunca se escribe en Git.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from safara_ensayos import UBICACION_BARA, UBICACION_ZIZUR, ciclo_id_para_lunes
from safara_security import validar_enlace_maps, verify_invitation_code
from safara_operativa import confirmar_por_quorum


class SupabaseStorageConfigurationError(RuntimeError):
    """La persistencia de Supabase se activó sin una configuración válida."""


class SupabaseStorageOperationError(RuntimeError):
    """Una operación transaccional no se pudo completar."""


class SupabaseRegistrationConflict(SupabaseStorageOperationError):
    """El alta coincide con una identidad o correo ya reservado."""


class SupabaseStorageAuthenticationError(SupabaseStorageOperationError):
    """La contraseña configurada no permite abrir la conexión privada."""


CAMISETAS_ACTUACION = ("camiseta roja Safara", "camiseta negra Safara", "camiseta blanca Safara")
PANTALONES_ACTUACION = ("vaqueros claros", "pantalón negro")
SUDADERA_ACTUACION = "sudadera negra Safara"


def _importe_actuacion(valor: Any) -> Decimal | None:
    if valor is None:
        return None
    try:
        importe = Decimal(str(valor))
        if not importe.is_finite() or not (0 <= importe <= Decimal("9999999999.99")):
            raise ValueError("Importe fuera de rango.")
        importe_redondeado = importe.quantize(Decimal("0.01"))
        if importe != importe_redondeado:
            raise ValueError("El importe admite dos decimales.")
        return importe_redondeado
    except InvalidOperation as error:
        raise ValueError("Importe inválido.") from error


_CONSULTA_GASTOS = """select g.id as \"ID\", g.referencia_anual as \"Referencia\", g.fecha as \"Fecha\", u.nombre as \"Usuario\",
                g.concepto as \"Concepto\", g.importe as \"Importe\", g.fichero as \"Fichero\",
                g.estado_reembolso as \"Reembolsado\", coalesce(g.enlace_ticket, '') as \"Enlace Ticket\",
                coalesce(g.drive_file_id, '') as \"Drive File ID\", coalesce(g.mime_type, '') as \"MIME Type\",
                g.estado_justificante as \"Estado Justificante\"
                from safara.gastos g join safara.usuarios u on u.id=g.usuario_id"""


_SECRET_SECTIONS = ("safara_supabase_storage", "safara_google_storage")


def _section_values(secrets: Any, section_name: str) -> dict[str, Any]:
    """Lee una sección TOML sin depender de la implementación de Streamlit."""
    try:
        section = secrets.get(section_name, {})
        return section.to_dict() if hasattr(section, "to_dict") else dict(section)
    except (AttributeError, TypeError, ValueError):
        return {}


def _configured_database_url(secrets: Any) -> str:
    """Acepta la configuración histórica y la sección específica nueva."""
    candidates: list[Any] = []
    try:
        candidates.append(secrets.get("database_url", ""))
    except (AttributeError, TypeError):
        pass
    for section_name in _SECRET_SECTIONS:
        candidates.append(_section_values(secrets, section_name).get("database_url", ""))

    for candidate in candidates:
        value = str(candidate or "").strip()
        if value.startswith(("postgresql://", "postgres://", "postgresql+psycopg://")):
            return value
    return ""


def _configured_enablement(secrets: Any) -> list[Any]:
    values: list[Any] = []
    try:
        values.append(secrets.get("enable_supabase_storage", None))
    except (AttributeError, TypeError):
        pass
    for section_name in _SECRET_SECTIONS:
        values.append(
            _section_values(secrets, section_name).get("enable_supabase_storage", None)
        )
    return values


def is_enabled(secrets: Any) -> bool:
    for value in _configured_enablement(secrets):
        if value is True or str(value).strip().lower() in {"true", "1", "si", "sí"}:
            return True
    # Si la URL privada está presente, se trata de una configuración deliberada;
    # evita que una cabecera TOML movida deje los datos críticos sin persistencia.
    return bool(_configured_database_url(secrets))


@dataclass(frozen=True)
class SupabaseStorageConfig:
    database_url: str

    @classmethod
    def from_secrets(cls, secrets: Any) -> "SupabaseStorageConfig":
        url = _configured_database_url(secrets)
        if not url:
            raise SupabaseStorageConfigurationError(
                "La conexión privada de Supabase no tiene un formato válido."
            )
        # El formato +psycopg es habitual en SQLAlchemy; psycopg usa postgresql://.
        return cls(url.replace("postgresql+psycopg://", "postgresql://", 1))


class SupabaseSafaraStorage:
    """Acceso transaccional a la estructura privada ``safara``.

    La aplicación no expone las tablas mediante API pública: toda operación se
    realiza en el servidor con consultas parametrizadas y transacciones cortas.
    """

    def __init__(self, config: SupabaseStorageConfig):
        try:
            import psycopg  # noqa: F401
            from psycopg.rows import dict_row  # noqa: F401
            from psycopg_pool import ConnectionPool  # noqa: F401
        except ImportError as error:
            raise SupabaseStorageConfigurationError(
                "Falta la dependencia segura de PostgreSQL."
            ) from error
        self._database_url = config.database_url
        self._connection_failure: SupabaseStorageOperationError | None = None
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        self._pool = ConnectionPool(
            conninfo=self._database_url,
            # Streamlit mantiene procesos de corta duración. Una conexión
            # caliente evita que cada primer acceso pague el coste completo de
            # negociar TLS con la base; el límite reducido protege el plan de
            # pruebas cuando coinciden varias sesiones.
            min_size=1,
            max_size=3,
            max_waiting=12,
            timeout=4,
            max_idle=60,
            max_lifetime=900,
            kwargs={
                "row_factory": dict_row,
                "sslmode": "require",
                "options": "-c search_path=safara,public",
                # La aplicación usa el pool compartido de Supabase. Desactivar
                # sentencias preparadas evita incompatibilidades si el secreto
                # apunta al modo transaccional del pooler.
                "prepare_threshold": None,
            },
        )

    def _connection(self):
        """Obtiene una conexión breve de un grupo compartido por la aplicación."""
        return self._pool.connection()

    @staticmethod
    def _as_text(value: Any) -> str:
        return "" if value is None else str(value)

    @staticmethod
    def _as_date(value: Any) -> dt.date:
        if isinstance(value, dt.date):
            return value
        raw = str(value)
        try:
            return dt.date.fromisoformat(raw)
        except ValueError:
            return dt.datetime.strptime(raw, "%d/%m/%Y").date()

    @staticmethod
    def _nombre_ticket(referencia: str, fichero_origen: str) -> str:
        """Crea un nombre fiscal claro sin incorporar datos personales."""
        extension = Path(str(fichero_origen)).suffix.lower()
        if extension not in {".png", ".jpg", ".jpeg", ".pdf"}:
            extension = ".bin"
        return f"{referencia}_ticket{extension}"

    def _siguiente_referencia_gasto(self, cursor, fecha: Any) -> str:
        ejercicio = self._as_date(fecha).year
        cursor.execute(
            "select pg_advisory_xact_lock(hashtext(%s))",
            (f"safara-gastos-referencia-{ejercicio}",),
        )
        cursor.execute(
            """select coalesce(max(split_part(referencia_anual, '-', 2)::integer), 0) + 1 as siguiente
               from safara.gastos where referencia_anual like %s""",
            (f"{ejercicio}-%",),
        )
        siguiente = int((cursor.fetchone() or {"siguiente": 1})["siguiente"] or 1)
        return f"{ejercicio}-{siguiente:03d}"

    def _run(self, callback):
        if self._connection_failure is not None:
            raise self._connection_failure
        last_error = None
        # Un único reintento breve absorbe el despertar del pooler o un corte
        # transitorio sin convertir cada clic en una espera larga.
        for attempt in range(2):
            try:
                with self._connection() as connection:
                    with connection.cursor() as cursor:
                        return callback(cursor)
            except SupabaseStorageOperationError:
                raise
            except Exception as error:
                last_error = error
                if "password authentication failed" in str(error).lower():
                    failure = SupabaseStorageAuthenticationError(
                        "La contraseña de la conexión privada de Supabase no coincide."
                    )
                    # Una contraseña errónea no se corrige sola; se evita abrir
                    # una conexión por cada interacción hasta actualizar Secrets.
                    self._connection_failure = failure
                    raise failure from error
                if attempt == 0:
                    time.sleep(0.15)

        # Un corte temporal de red no debe dejar toda la app marcada como
        # fallida hasta el siguiente despliegue. La siguiente acción podrá
        # recuperar la conexión de forma normal.
        raise SupabaseStorageOperationError(
            "No se ha podido guardar la información en Supabase."
        ) from last_error

    def verificar_conexion_segura(self) -> bool:
        """Comprueba la conexión privada antes de habilitar operaciones críticas."""
        def callback(cursor):
            cursor.execute("select 1 as listo")
            row = cursor.fetchone()
            return bool(row and row.get("listo") == 1)

        return bool(self._run(callback))

    def crear_sesion_navegador(
        self, nombre: str, token_hash: str, *, password_hash_esperado: str | None = None,
    ) -> bool:
        """Guarda solo la huella del token tras verificar la contraseña."""
        def callback(cursor):
            cursor.execute(
                "delete from safara.sesiones_navegador where caduca_en <= now()"
            )
            cursor.execute(
                """insert into safara.sesiones_navegador
                   (token_hash, usuario_id, password_hash_al_crear, caduca_en)
                   select %s, id, password_hash, now() + interval '30 minutes'
                   from safara.usuarios
                   where lower(btrim(nombre)) = lower(btrim(%s)) and activo
                     and (%s::text is null or password_hash = %s)
                   returning token_hash""",
                (token_hash, nombre, password_hash_esperado, password_hash_esperado),
            )
            return cursor.fetchone() is not None

        return bool(self._run(callback))

    def confirmar_sesion_navegador(self, token_hash: str) -> str | None:
        """Recupera y renueva una sesión activa sin confiar en el navegador."""
        def callback(cursor):
            cursor.execute(
                """update safara.sesiones_navegador s
                   set ultimo_uso = now(), caduca_en = now() + interval '30 minutes'
                   from safara.usuarios u
                   where s.token_hash = %s and s.usuario_id = u.id
                     and u.activo and s.password_hash_al_crear = u.password_hash
                     and s.caduca_en > now()
                   returning u.nombre""",
                (token_hash,),
            )
            row = cursor.fetchone()
            return str(row["nombre"]) if row else None

        return self._run(callback)

    def revocar_sesion_navegador(self, token_hash: str) -> None:
        """Invalida inmediatamente el token del dispositivo que cierra sesión."""
        def callback(cursor):
            cursor.execute(
                "delete from safara.sesiones_navegador where token_hash = %s",
                (token_hash,),
            )

        self._run(callback)

    def sesion_navegador_activa(self, token_hash: str, nombre: str) -> bool:
        def callback(cursor):
            cursor.execute(
                """select 1 from safara.sesiones_navegador s
                   join safara.usuarios u on u.id = s.usuario_id
                   where s.token_hash = %s and u.nombre = %s and u.activo
                     and s.caduca_en > now() and s.password_hash_al_crear = u.password_hash""",
                (token_hash, nombre),
            )
            return cursor.fetchone() is not None
        return self._run(callback)

    def actualizar_seguridad_personal(self, nombre, token_hash, hash_anterior, nuevas_huellas=None):
        """Cambia la credencial y revoca sesiones dentro de la misma transacción."""
        def callback(cursor):
            cursor.execute(
                """select id, password_hash, email from safara.usuarios
                   where nombre = %s and activo for update""", (nombre,),
            )
            usuario = cursor.fetchone()
            if not usuario or usuario["password_hash"] != hash_anterior:
                return None
            cursor.execute(
                """select 1 from safara.sesiones_navegador
                   where usuario_id = %s and token_hash = %s
                     and password_hash_al_crear = %s and caduca_en > now()""",
                (usuario["id"], token_hash, hash_anterior),
            )
            if cursor.fetchone() is None:
                return None
            if nuevas_huellas is not None:
                cursor.execute(
                    "update safara.usuarios set password_salt = %s, password_hash = %s where id = %s",
                    (*nuevas_huellas, usuario["id"]),
                )
                cursor.execute(
                    "delete from safara.enlaces_seguridad where usuario_id = %s and finalidad = 'recuperar'",
                    (usuario["id"],),
                )
            cursor.execute("delete from safara.sesiones_navegador where usuario_id = %s", (usuario["id"],))
            return {"email": usuario["email"]}
        return self._run(callback)

    @staticmethod
    def _administrador_activo(cursor, actor: str):
        cursor.execute(
            """select u.id, c.usuario_id as maestro_id, m.nombre as maestro_nombre
               from safara.usuarios u
               left join safara.control_administracion c on c.unico
               left join safara.usuarios m on m.id=c.usuario_id
               where lower(btrim(u.nombre))=lower(btrim(%s)) and u.activo
                 and u.rol='admin'""",
            (actor,),
        )
        return cursor.fetchone()

    def permisos_administracion(self, actor: str) -> dict[str, Any]:
        def callback(cursor):
            permisos = self._administrador_activo(cursor, actor)
            if not permisos:
                return {}
            return {"administrador": True, "maestro": permisos["id"] == permisos["maestro_id"],
                    "maestro_nombre": permisos["maestro_nombre"]}
        return self._run(callback)

    def actualizar_rol_usuario(self, objetivo: str, nuevo_rol: str, actor: str) -> bool:
        """Concede o retira administración con controles dentro de la transacción."""
        if nuevo_rol not in {"admin", "usuario"}:
            raise SupabaseStorageOperationError("El permiso solicitado no es válido.")

        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
            actor_record = self._administrador_activo(cursor, actor)
            if not actor_record or not actor_record["maestro_id"]:
                raise SupabaseStorageOperationError("Solo una persona administradora puede gestionar permisos.")

            cursor.execute(
                "select id, rol, nombre from safara.usuarios where lower(btrim(nombre))=lower(btrim(%s)) and activo for update",
                (objetivo,),
            )
            target = cursor.fetchone()
            if not target:
                raise SupabaseStorageOperationError("La persona seleccionada ya no está disponible.")
            if target["id"] == actor_record["id"]:
                raise SupabaseStorageOperationError("No puedes modificar tu propio permiso de administración.")
            if target["id"] == actor_record["maestro_id"]:
                raise SupabaseStorageOperationError("La cuenta maestra está protegida.")
            if target["rol"] == nuevo_rol:
                return False

            if target["rol"] == "admin" and nuevo_rol == "usuario":
                cursor.execute("select count(*) as total from safara.usuarios where activo and rol='admin'")
                if cursor.fetchone()["total"] <= 1:
                    raise SupabaseStorageOperationError("No se puede retirar a la última persona administradora.")

            cursor.execute("update safara.usuarios set rol=%s where id=%s", (nuevo_rol, target["id"]))
            if nuevo_rol == "usuario":
                cursor.execute("delete from safara.sesiones_navegador where usuario_id=%s", (target["id"],))
            evento = "permiso_admin_concedido" if nuevo_rol == "admin" else "permiso_admin_retirado"
            cursor.execute(
                "insert into safara.auditoria (evento, usuario_id, detalle) values (%s, %s, %s)",
                (evento, target["id"], f"Gestionado por: {actor}"),
            )
            return True

        return bool(self._run(callback))

    def obtener_token_google_drive_cifrado(self) -> str:
        """Devuelve el permiso cifrado de Drive, si una persona administradora lo autorizó."""
        def callback(cursor):
            cursor.execute(
                "select token_cifrado from safara.google_drive_oauth where id = 1"
            )
            row = cursor.fetchone()
            return str(row["token_cifrado"]) if row else ""

        return str(self._run(callback) or "")

    def obtener_autorizacion_google_drive(self) -> dict[str, str]:
        """Devuelve solo el permiso cifrado y la carpeta creada por la aplicación."""
        def callback(cursor):
            cursor.execute(
                "select token_cifrado, carpeta_id from safara.google_drive_oauth where id = 1"
            )
            row = cursor.fetchone()
            if not row:
                return {"token_cifrado": "", "carpeta_id": ""}
            return {
                "token_cifrado": str(row.get("token_cifrado") or ""),
                "carpeta_id": str(row.get("carpeta_id") or ""),
            }

        return self._run(callback)

    def guardar_token_google_drive_cifrado(self, token_cifrado: str, actor: str) -> None:
        """Registra un permiso de Drive cifrado, solo tras comprobar administración en BD."""
        if not token_cifrado:
            raise SupabaseStorageOperationError("No se recibió el permiso seguro de Google.")

        def callback(cursor):
            cursor.execute(
                """select id from safara.usuarios
                   where lower(btrim(nombre)) = lower(btrim(%s)) and activo and rol = 'admin'""",
                (actor,),
            )
            admin = cursor.fetchone()
            if not admin:
                raise SupabaseStorageOperationError(
                    "Solo una persona administradora puede autorizar Google Drive."
                )
            cursor.execute(
                """insert into safara.google_drive_oauth
                   (id, token_cifrado, autorizado_por, actualizado_en)
                   values (1, %s, %s, now())
                   on conflict (id) do update set
                     token_cifrado = excluded.token_cifrado,
                     autorizado_por = excluded.autorizado_por,
                     actualizado_en = now()""",
                (token_cifrado, admin["id"]),
            )
            cursor.execute(
                """insert into safara.auditoria (evento, usuario_id, detalle)
                   values ('autorizacion_google_drive_actualizada', %s,
                   'Permiso de Drive renovado de forma cifrada')""",
                (admin["id"],),
            )

        self._run(callback)

    def guardar_autorizacion_google_drive(
        self, token_cifrado: str, carpeta_id: str, actor: str
    ) -> None:
        """Guarda una autorización ya verificada junto a su carpeta propia."""
        if not token_cifrado or not carpeta_id:
            raise SupabaseStorageOperationError(
                "Google Drive no devolvió una autorización completa."
            )

        def callback(cursor):
            cursor.execute(
                """select id from safara.usuarios
                   where lower(btrim(nombre)) = lower(btrim(%s)) and activo and rol = 'admin'""",
                (actor,),
            )
            admin = cursor.fetchone()
            if not admin:
                raise SupabaseStorageOperationError(
                    "Solo una persona administradora puede autorizar Google Drive."
                )
            cursor.execute(
                """insert into safara.google_drive_oauth
                   (id, token_cifrado, carpeta_id, autorizado_por, actualizado_en)
                   values (1, %s, %s, %s, now())
                   on conflict (id) do update set
                     token_cifrado = excluded.token_cifrado,
                     carpeta_id = excluded.carpeta_id,
                     autorizado_por = excluded.autorizado_por,
                     actualizado_en = now()""",
                (token_cifrado, carpeta_id, admin["id"]),
            )
            cursor.execute(
                """insert into safara.auditoria (evento, usuario_id, detalle)
                   values ('autorizacion_google_drive_verificada', %s,
                   'Permiso y carpeta privada de Drive verificados')""",
                (admin["id"],),
            )

        self._run(callback)

    def _user_id(self, cursor, nombre: str):
        cursor.execute(
            """select id from safara.usuarios
               where lower(btrim(nombre)) = lower(btrim(%s)) and activo""",
            (nombre,),
        )
        row = cursor.fetchone()
        if not row:
            raise SupabaseStorageOperationError("La persona usuaria ya no está disponible.")
        return row["id"]


    def leer_caja_y_gastos(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Lee el saldo y los gastos en una consulta y una misma instantánea."""
        def callback(cursor):
            cursor.execute(
                f"""select
                    (select coalesce(jsonb_agg(g order by g."Fecha" desc, g."ID" desc), '[]'::jsonb)
                     from ({_CONSULTA_GASTOS}) as g) as gastos,
                    (select coalesce(jsonb_object_agg(clave, valor), '{{}}'::jsonb)
                     from safara.caja) as caja"""
            )
            fila = cursor.fetchone()
            return fila["gastos"], fila["caja"]

        return self._run(callback)

    def read_records(self, entity: str) -> list[dict[str, Any]]:
        queries = {
            "Usuarios": """select u.nombre as \"Nombre\", u.rol, u.password_salt, u.password_hash,
                u.email, u.telefono as tel,u.fecha_nacimiento as fnac,u.instrumento,
                u.id::text as usuario_uuid, exists(select 1 from safara.correos_seguridad c
                    where c.usuario_id=u.id and c.email=lower(btrim(u.email))) as correo_verificado,
                true as rgpd from safara.usuarios u where u.activo order by lower(u.nombre)""",
            "Invitaciones": """select i.codigo_hash, em.nombre as emitido_por,
                i.creado_en, i.caduca_en, coalesce(us.nombre, '') as usado_por, i.usado_en
                from safara.invitaciones i join safara.usuarios em on em.id=i.emitido_por
                left join safara.usuarios us on us.id=i.usado_por order by i.creado_en desc""",
            "Votos": """select v.encuesta_id, v.ciclo_id, u.nombre as usuario_id,
                case when exists(select 1 from safara.bajas_actuacion b
                    where v.encuesta_id='bolo_'||b.actuacion_id::text and b.usuario_id=u.id)
                    then 'BAJA_ADMIN' else v.respuesta end as respuesta,
                v.actualizado_en from safara.votos v
                join safara.usuarios u on u.id=v.usuario_id""",
            "Actuaciones": """select id, titulo, fecha, hora, lugar, estado, enlace_maps,
                actualizado_en, cambios_aviso, to_jsonb(a)->'ropa_actuacion' as ropa_actuacion,
                (to_jsonb(a)->>'importe')::numeric as importe, contrato_estado,
                duracion_minutos,punto_encuentro,recordatorio_minutos,
                id + 2 as sheet_col from safara.actuaciones a order by fecha, id""",
            "Gastos": _CONSULTA_GASTOS + " order by g.fecha desc, g.id desc",
            "Confesionario": """select u.nombre as usuario, c.mensaje, c.creado_en as fecha
                from safara.confesionario c join safara.usuarios u on u.id=c.usuario_id
                order by c.creado_en""",
            "Caja": "select clave, valor from safara.caja",
        }
        if entity not in queries:
            return []

        def callback(cursor):
            cursor.execute(queries[entity])
            records = list(cursor.fetchall())
            for record in records:
                for key, value in list(record.items()):
                    if isinstance(value, Decimal):
                        record[key] = float(value)
                    elif isinstance(value, (dt.datetime, dt.date)):
                        record[key] = value.isoformat()
            return records

        return self._run(callback)

    def append_audit(self, event: str, user: str = "", detail: str = "", when: str = "") -> None:
        def callback(cursor):
            user_id = None
            if user:
                cursor.execute(
                    "select id from safara.usuarios where lower(btrim(nombre))=lower(btrim(%s))",
                    (user,),
                )
                row = cursor.fetchone()
                user_id = row["id"] if row else None
            timestamp = dt.datetime.fromisoformat(when) if when else dt.datetime.now(dt.timezone.utc)
            cursor.execute(
                "insert into safara.auditoria (fecha_hora, evento, usuario_id, detalle) values (%s, %s, %s, %s)",
                (timestamp, event, user_id, detail.replace("\n", " ")[:2000]),
            )
        try:
            self._run(callback)
        except SupabaseStorageOperationError:
            return

    def fecha_primera_alta(self) -> dt.date | None:
        def callback(cursor):
            cursor.execute(
                "select (min(creado_en) at time zone 'Europe/Madrid')::date as fecha "
                "from safara.usuarios"
            )
            return cursor.fetchone()["fecha"]
        return self._run(callback)

    def registrar_usuario(
        self,
        nombre: str,
        data: dict[str, Any],
        codigo_invitacion: str = "",
        *,
        bootstrap_autorizado: bool = False,
    ) -> bool:
        def callback(cursor):
            # Serializa solo el primer alta para impedir dos administradores iniciales.
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-bootstrap-admin'))")
            cursor.execute("select count(*) as total from safara.usuarios")
            primer_usuario = cursor.fetchone()["total"] == 0
            if primer_usuario and not bootstrap_autorizado:
                return False
            if not primer_usuario:
                candidate = None
                cursor.execute(
                    """select id, codigo_hash from safara.invitaciones
                       where usado_por is null and caduca_en > now() for update"""
                )
                for invitation in cursor.fetchall():
                    if verify_invitation_code(codigo_invitacion, invitation["codigo_hash"]):
                        candidate = invitation["id"]
                        break
                if not candidate:
                    return False
            cursor.execute(
                """insert into safara.usuarios
                   (nombre, rol, password_salt, password_hash, email, telefono, fecha_nacimiento, instrumento, rgpd_aceptado_en)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,now())
                   on conflict do nothing returning id""",
                (nombre, "admin" if primer_usuario else "usuario", data["password_salt"], data["password_hash"], data["email"],
                 data["tel"], self._as_date(data["fnac"]), data["instrumento"]),
            )
            creada = cursor.fetchone()
            if creada is None:
                raise SupabaseRegistrationConflict("No se pudo crear una cuenta con esos datos.")
            created_id = creada["id"]
            if not primer_usuario:
                cursor.execute(
                    "update safara.invitaciones set usado_por=%s, usado_en=now() where id=%s and usado_por is null",
                    (created_id, candidate),
                )
                if cursor.rowcount != 1:
                    raise SupabaseStorageOperationError("El código de alta ya ha sido utilizado.")
            return True
        return bool(self._run(callback))

    def crear_invitacion(self, codigo_hash: str, emitido_por: str, caduca_en: str) -> None:
        def callback(cursor):
            cursor.execute(
                """insert into safara.invitaciones (codigo_hash, emitido_por, caduca_en)
                   values (%s, %s, %s)""",
                (codigo_hash, self._user_id(cursor, emitido_por), dt.datetime.fromisoformat(caduca_en)),
            )
        self._run(callback)

    def leer_votos_visibles(self, ciclo_ensayo: str, ciclo_cena: str) -> list[dict[str, Any]]:
        """Carga las encuestas semanales actuales y los bolos consultables."""
        def callback(cursor):
            cursor.execute(
                """select v.encuesta_id, v.ciclo_id, u.nombre as usuario_id,
                          case when exists(select 1 from safara.bajas_actuacion b
                             where v.encuesta_id='bolo_'||b.actuacion_id::text and b.usuario_id=u.id)
                             then 'BAJA_ADMIN' else v.respuesta end as respuesta, v.actualizado_en
                   from safara.votos v join safara.usuarios u on u.id = v.usuario_id and u.activo
                   where (v.encuesta_id = 'ensayo_proximo' and v.ciclo_id = %s)
                      or (v.encuesta_id = 'cena_proxima' and v.ciclo_id = %s)
                      or v.ciclo_id in ('BOLO_PERMANENTE','EXTRAORDINARIO')""",
                (ciclo_ensayo, ciclo_cena),
            )
            return [
                {**row, "actualizado_en": row["actualizado_en"].isoformat()}
                for row in cursor.fetchall()
            ]
        return self._run(callback)

    def guardar_voto(self, encuesta_id: str, ciclo_id: str, usuario: str, respuesta: str) -> None:
        if respuesta not in ("SI", "NO"):
            raise SupabaseStorageOperationError("Respuesta no válida.")

        def callback(cursor):
            bolo_id = None
            if encuesta_id.startswith("bolo_"):
                if not encuesta_id.removeprefix("bolo_").isdigit() or ciclo_id != "BOLO_PERMANENTE":
                    raise SupabaseStorageOperationError("Actuación no válida.")
                bolo_id = int(encuesta_id.removeprefix("bolo_"))
                cursor.execute("select estado from safara.actuaciones where id=%s for update", (bolo_id,))
                evento = cursor.fetchone()
                if not evento or evento["estado"] == "ANULADA":
                    raise SupabaseStorageOperationError("Esta actuación no está disponible.")
                cursor.execute("""select v.respuesta,(b.usuario_id is not null) as baja
                    from safara.usuarios u left join safara.votos v on v.usuario_id=u.id
                    and v.encuesta_id=%s and v.ciclo_id=%s
                    left join safara.bajas_actuacion b on b.usuario_id=u.id and b.actuacion_id=%s
                    where lower(btrim(u.nombre))=lower(btrim(%s)) and u.activo""",
                    (encuesta_id,ciclo_id,bolo_id,usuario))
                anterior = cursor.fetchone()
                if anterior is None:
                    raise SupabaseStorageOperationError("La persona usuaria ya no está disponible.")
                if anterior["baja"]:
                    raise SupabaseStorageOperationError("Administración ha registrado tu baja de esta actuación.")
                if anterior["respuesta"] == "SI":
                    if respuesta == "SI":
                        return
                    raise SupabaseStorageOperationError("Tu asistencia está confirmada. Contacta con Administración si necesitas darte de baja.")
            elif encuesta_id.startswith("extra_"):
                if not encuesta_id.removeprefix("extra_").isdigit() or ciclo_id != "EXTRAORDINARIO":
                    raise SupabaseStorageOperationError("Ensayo extraordinario no válido.")
                cursor.execute("""select id from safara.ensayos_extraordinarios where id=%s and publicar
                                   and apertura <= clock_timestamp() and cierre > clock_timestamp() for update""",
                               (int(encuesta_id.removeprefix("extra_")),))
                if not cursor.fetchone():
                    raise SupabaseStorageOperationError("La encuesta extraordinaria no está abierta.")
            elif encuesta_id in ("ensayo_proximo", "cena_proxima"):
                cursor.execute("select pg_advisory_xact_lock(hashtext('safara-weekly-rehearsal-plan'))")
                cursor.execute("select estado from safara.ensayos_planificacion where ciclo_id=%s", (ciclo_id,))
                plan = cursor.fetchone()
                if plan and plan["estado"] == "PAUSADO":
                    raise SupabaseStorageOperationError("Esta semana está marcada como pausa de ensayo.")
                from safara_ensayos import informacion_ensayo
                actual = informacion_ensayo()
                if actual["ciclo_id"] != ciclo_id or not actual["votacion_abierta"]:
                    raise SupabaseStorageOperationError("Esta votación está cerrada.")
            else:
                raise SupabaseStorageOperationError("Encuesta no válida.")
            cursor.execute(
                """insert into safara.votos (encuesta_id, ciclo_id, usuario_id, respuesta)
                   select %s, %s, id, %s
                   from safara.usuarios
                   where lower(btrim(nombre)) = lower(btrim(%s)) and activo
                   on conflict (encuesta_id, ciclo_id, usuario_id)
                   do update set respuesta=excluded.respuesta, actualizado_en=now()
                   returning id""",
                (encuesta_id, ciclo_id, respuesta, usuario),
            )
            if not cursor.fetchone():
                raise SupabaseStorageOperationError("La persona usuaria ya no está activa.")
            if bolo_id is not None and respuesta == "SI":
                confirmar_por_quorum(cursor, bolo_id)
        self._run(callback)

    @staticmethod
    def _sede_siguiente(ultima: str, predeterminada: str) -> str:
        if ultima == UBICACION_ZIZUR:
            return UBICACION_BARA
        if ultima == UBICACION_BARA:
            return UBICACION_ZIZUR
        return predeterminada

    def prever_plan_ensayo(
        self, ciclo_id: str, lunes: dt.date, ubicacion_predeterminada: str
    ) -> dict[str, Any]:
        """Consulta la próxima sede sin reservar ni alterar la alternancia."""
        def callback(cursor):
            cursor.execute(
                """select ciclo_id, ubicacion, estado, motivo_pausa
                   from safara.ensayos_planificacion
                   where ciclo_id=%s or (lunes < %s and estado='ACTIVO')
                   order by (ciclo_id=%s) desc, lunes desc limit 1""",
                (ciclo_id, lunes, ciclo_id),
            )
            fila = cursor.fetchone()
            if fila and fila["ciclo_id"] == ciclo_id:
                return dict(fila)
            sede = self._sede_siguiente(str(fila["ubicacion"]) if fila else "", ubicacion_predeterminada)
            return {"ubicacion": sede, "estado": "ACTIVO", "motivo_pausa": ""}
        return self._run(callback)

    def obtener_o_crear_plan_ensayo(
        self, ciclo_id: str, lunes: dt.date, ubicacion_predeterminada: str
    ) -> dict[str, Any]:
        """Obtiene el plan oficial o crea uno respetando la última sede activa."""
        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-weekly-rehearsal-plan'))")
            cursor.execute(
                """select ciclo_id, lunes, ubicacion, estado, motivo_pausa
                   from safara.ensayos_planificacion where ciclo_id=%s""",
                (ciclo_id,),
            )
            plan = cursor.fetchone()
            if plan:
                return plan
            cursor.execute(
                """select ubicacion from safara.ensayos_planificacion
                   where lunes < %s and estado='ACTIVO'
                   order by lunes desc limit 1""",
                (lunes,),
            )
            anterior = cursor.fetchone()
            ubicacion = ubicacion_predeterminada
            if anterior:
                ubicacion = self._sede_siguiente(str(anterior.get("ubicacion") or ""), ubicacion)
            cursor.execute(
                """insert into safara.ensayos_planificacion
                   (ciclo_id, lunes, ubicacion) values (%s, %s, %s)
                   returning ciclo_id, lunes, ubicacion, estado, motivo_pausa""",
                (ciclo_id, lunes, ubicacion),
            )
            return cursor.fetchone()
        return dict(self._run(callback))

    def actualizar_plan_ensayo(
        self,
        ciclo_id: str,
        lunes: dt.date,
        ubicacion: str,
        pausado: bool,
        motivo: str,
        administrador: str,
        semanas_pausa: int = 1,
    ) -> dict[str, Any] | None:
        """Planifica una semana o una pausa consecutiva sin modificar el historial."""
        semanas = int(semanas_pausa) if pausado else 1
        if not 1 <= semanas <= 12 or lunes.weekday() != 0 or ciclo_id != ciclo_id_para_lunes(lunes):
            raise SupabaseStorageOperationError("La planificación semanal no es válida.")
        if ubicacion not in (UBICACION_BARA, UBICACION_ZIZUR):
            raise SupabaseStorageOperationError("La ubicación del ensayo no es válida.")
        estado = "PAUSADO" if pausado else "ACTIVO"
        motivo_seguro = str(motivo or "").strip()[:500] if pausado else ""
        fechas = [lunes + dt.timedelta(weeks=i) for i in range(semanas)]
        ciclos = [ciclo_id_para_lunes(fecha) for fecha in fechas]

        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-weekly-rehearsal-plan'))")
            admin = self._administrador_activo(cursor, administrador)
            if not admin:
                raise SupabaseStorageOperationError("Solo una persona administradora puede cambiar el plan.")
            cursor.execute(
                "select 1 from safara.ensayos_historial where ciclo_id=any(%s) limit 1",
                (ciclos,),
            )
            if cursor.fetchone():
                return None
            primer_plan = None
            for indice, (ciclo, fecha) in enumerate(zip(ciclos, fechas)):
                cursor.execute(
                    """insert into safara.ensayos_planificacion
                       (ciclo_id, lunes, ubicacion, estado, motivo_pausa, actualizado_por)
                       values (%s, %s, %s, %s, %s, %s)
                       on conflict (ciclo_id) do update set
                         lunes=excluded.lunes,
                         ubicacion=case when %s then safara.ensayos_planificacion.ubicacion
                                        else excluded.ubicacion end,
                         estado=excluded.estado, motivo_pausa=excluded.motivo_pausa,
                         actualizado_por=excluded.actualizado_por, actualizado_en=now()
                       returning ciclo_id, lunes, ubicacion, estado, motivo_pausa""",
                    (ciclo, fecha, ubicacion, estado, motivo_seguro, admin["id"], indice > 0),
                )
                # El resultado pertenece al INSERT ... RETURNING de arriba. Hay que
                # leerlo antes de ejecutar la auditoría, que no devuelve filas.
                plan = cursor.fetchone()
                if not plan:
                    raise SupabaseStorageOperationError("No se pudo guardar una semana del plan.")
                if primer_plan is None:
                    primer_plan = dict(plan)
                cursor.execute(
                    """insert into safara.auditoria (evento, usuario_id, detalle)
                       values ('plan_ensayo_actualizado', %s, %s)""",
                    (admin["id"], f"{ciclo}: {estado} - {plan['ubicacion']}"),
                )
            return primer_plan

        return self._run(callback)

    def cerrar_ensayo_semanal(
        self,
        ciclo_id: str,
        fecha: dt.date,
        hora_cierre: dt.time,
        ubicacion: str,
        quorum_minimo: int,
    ) -> dict[str, Any]:
        """Cierra una semana de ensayo una sola vez y conserva su resultado.

        La exclusión transaccional evita que dos visitas simultáneas generen
        resultados distintos. Los votos originales no se modifican ni eliminan.
        """
        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-weekly-rehearsal-plan'))")
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-weekly-rehearsal'))")
            cursor.execute(
                """select ubicacion, estado, motivo_pausa
                   from safara.ensayos_planificacion where ciclo_id=%s""",
                (ciclo_id,),
            )
            plan = cursor.fetchone() or {}
            ubicacion_oficial = str(plan.get("ubicacion") or ubicacion)
            pausado = str(plan.get("estado") or "ACTIVO") == "PAUSADO"
            motivo = str(plan.get("motivo_pausa") or "") if pausado else ""
            cursor.execute(
                """select count(*)::integer as asistentes,
                          count(*) filter (where u.instrumento = 'Repenike')::integer as repenikes,
                          count(*) filter (where u.instrumento = 'Caja')::integer as cajas
                   from safara.votos v
                   join safara.usuarios u on u.id = v.usuario_id and u.activo
                   where v.encuesta_id = 'ensayo_proximo'
                     and v.ciclo_id = %s and v.respuesta = 'SI'""",
                (ciclo_id,),
            )
            resumen = cursor.fetchone() or {"asistentes": 0, "repenikes": 0, "cajas": 0}
            asistentes = int(resumen["asistentes"] or 0)
            repenikes = int(resumen["repenikes"] or 0)
            cajas = int(resumen["cajas"] or 0)
            estado = (
                "PAUSADO" if pausado else "CONFIRMADO"
                if asistentes >= quorum_minimo and repenikes >= 1 and cajas >= 1
                else "NO_REALIZADO"
            )
            cursor.execute(
                """insert into safara.ensayos_historial
                   (ciclo_id, fecha, hora_cierre, ubicacion, estado, motivo,
                    asistentes_confirmados, repenikes_confirmados, cajas_confirmadas)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                   on conflict (ciclo_id) do nothing
                   returning ciclo_id, fecha, hora_cierre, ubicacion, estado, motivo,
                             asistentes_confirmados, repenikes_confirmados,
                             cajas_confirmadas, cerrado_en""",
                (ciclo_id, fecha, hora_cierre, ubicacion_oficial, estado, motivo,
                 asistentes, repenikes, cajas),
            )
            cerrado = cursor.fetchone()
            if cerrado:
                cursor.execute(
                    """insert into safara.auditoria (evento, detalle)
                       values ('ensayo_semanal_cerrado', %s)""",
                    (f"{ciclo_id}: {estado} ({asistentes} asistentes, "
                     f"{repenikes} repenikes, {cajas} cajas)",),
                )
                return cerrado
            cursor.execute(
                """select ciclo_id, fecha, hora_cierre, ubicacion, estado, motivo,
                          asistentes_confirmados, repenikes_confirmados,
                          cajas_confirmadas, cerrado_en
                   from safara.ensayos_historial where ciclo_id = %s""",
                (ciclo_id,),
            )
            return cursor.fetchone()

        return self._run(callback)

    def obtener_historial_ensayos(self, limite: int = 52) -> list[dict[str, Any]]:
        """Devuelve el historial semanal más reciente, sin exponer votos individuales."""
        limite = max(1, min(int(limite), 260))

        def callback(cursor):
            cursor.execute(
                """select h.ciclo_id, h.fecha, h.hora_cierre, h.ubicacion, h.estado,
                          h.motivo,
                          h.asistentes_confirmados, h.repenikes_confirmados,
                          h.cajas_confirmadas, h.cerrado_en,
                          count(a.usuario_id)::integer as asistentes_reales
                   from safara.ensayos_historial h
                   left join safara.ensayos_asistencias a on a.ciclo_id=h.ciclo_id
                   group by h.ciclo_id, h.fecha, h.hora_cierre, h.ubicacion, h.estado,
                            h.motivo, h.asistentes_confirmados, h.repenikes_confirmados,
                            h.cajas_confirmadas, h.cerrado_en
                   order by h.fecha desc limit %s""",
                (limite,),
            )
            rows = list(cursor.fetchall())
            for row in rows:
                for key, value in list(row.items()):
                    if isinstance(value, (dt.datetime, dt.date, dt.time)):
                        row[key] = value.isoformat()
            return rows

        return self._run(callback)

    def candidatos_asistencia_ensayo(self, ciclo_id: str) -> list[dict[str, Any]]:
        """Lista personas activas y marca las que confirmaron la encuesta."""
        def callback(cursor):
            cursor.execute(
                """select u.nombre,
                    exists(select 1 from safara.votos v
                           where v.encuesta_id='ensayo_proximo' and v.ciclo_id=%s
                             and v.usuario_id=u.id and v.respuesta='SI') as confirmado,
                    exists(select 1 from safara.ensayos_asistencias a
                           where a.ciclo_id=%s and a.usuario_id=u.id) as asistio
                   from safara.usuarios u where u.activo order by lower(u.nombre)""",
                (ciclo_id, ciclo_id),
            )
            return list(cursor.fetchall())
        return [dict(row) for row in self._run(callback)]

    def confirmar_asistencias_ensayo(
        self, ciclo_id: str, asistentes: list[str], administrador: str
    ) -> int:
        """Sustituye la lista oficial de asistencia; un punto equivale a una asistencia."""
        nombres = sorted({str(nombre).strip() for nombre in asistentes if str(nombre).strip()})

        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-weekly-rehearsal-attendance'))")
            cursor.execute(
                "select estado from safara.ensayos_historial where ciclo_id=%s for update",
                (ciclo_id,),
            )
            historial = cursor.fetchone()
            if not historial or historial["estado"] != "CONFIRMADO":
                return -1
            admin_id = self._user_id(cursor, administrador)
            usuarios = [self._user_id(cursor, nombre) for nombre in nombres]
            cursor.execute("delete from safara.ensayos_asistencias where ciclo_id=%s", (ciclo_id,))
            for usuario_id in usuarios:
                cursor.execute(
                    """insert into safara.ensayos_asistencias
                       (ciclo_id, usuario_id, confirmado_por) values (%s, %s, %s)""",
                    (ciclo_id, usuario_id, admin_id),
                )
            cursor.execute(
                """insert into safara.auditoria (evento, usuario_id, detalle)
                   values ('asistencia_ensayo_confirmada', %s, %s)""",
                (admin_id, f"{ciclo_id}: {len(usuarios)} asistencia(s) confirmada(s)"),
            )
            return len(usuarios)
        return int(self._run(callback))

    def obtener_puntuacion_ensayos(self, limite: int = 10) -> list[dict[str, Any]]:
        """Clasificación derivada: no hay contadores duplicados ni puntos repetidos."""
        limite = max(1, min(int(limite), 50))
        def callback(cursor):
            cursor.execute(
                """select u.nombre, count(a.ciclo_id)::integer as puntos
                   from safara.usuarios u
                   left join safara.ensayos_asistencias a on a.usuario_id=u.id
                   where u.activo
                   group by u.id, u.nombre
                   order by puntos desc, lower(u.nombre) asc limit %s""",
                (limite,),
            )
            return list(cursor.fetchall())
        return [dict(row) for row in self._run(callback)]

    def obtener_puntuacion_asistencia(self, limite: int = 50) -> list[dict[str, Any]]:
        """Puntuación automática desde votos afirmativos vigentes.

        Un ensayo confirmado suma un punto y una actuación confirmada suma dos.
        La consulta sólo contempla las respuestas posteriores a la activación del
        modelo. Al modificar un voto a ``NO`` deja de cumplir el filtro y el
        punto desaparece sin ninguna gestión adicional.
        """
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

        return [dict(row) for row in self._run(callback)]

    def leer_actuaciones_historicas(self) -> list[dict[str, Any]]:
        def callback(cursor):
            cursor.execute(
                """select fecha, evento, estado, (to_jsonb(a)->>'importe')::numeric as importe
                   from safara.actuaciones_historicas a
                   where fecha >= date '2024-01-01' and fecha < date '2027-01-01'
                   order by fecha desc, evento"""
            )
            return [dict(row) for row in cursor.fetchall()]
        return self._run(callback)

    def crear_actuacion(self, data: dict[str, Any], usuario: str) -> dict[str, Any]:
        enlace = validar_enlace_maps(data.get("enlace_maps"))
        if enlace is None:
            raise SupabaseStorageOperationError("El enlace de Google Maps no es válido.")
        try:
            importe = _importe_actuacion(data.get("importe"))
        except ValueError as error:
            raise SupabaseStorageOperationError("Importe de la actuación inválido.") from error

        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
            actor = self._administrador_activo(cursor, usuario)
            if not actor:
                raise SupabaseStorageOperationError("La publicación requiere Administración.")
            valores = (data["titulo"], self._as_date(data["fecha"]), data["hora"], data["lugar"],
                       data["estado"], actor["id"], data["estado"] == "CONFIRMADA",
                       data.get("duracion_minutos"), str(data.get("punto_encuentro") or "").strip()[:300],
                       data.get("recordatorio_minutos"), enlace, importe)
            cursor.execute(
                """insert into safara.actuaciones (titulo, fecha, hora, lugar, estado, creado_por,
                       contrato_aviso_habilitado,duracion_minutos,punto_encuentro,recordatorio_minutos,enlace_maps, importe)
                    values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id, actualizado_en""",
                valores,
            )
            record = dict(data)
            row = cursor.fetchone()
            record["id"] = int(row["id"])
            record["actualizado_en"] = row["actualizado_en"].isoformat()
            record["sheet_col"] = record["id"] + 2
            return record
        return self._run(callback)

    def editar_actuacion(self, actuacion_id: int, data: dict[str, Any], actor: str) -> str:
        lugar = str(data["lugar"]).strip()
        enlace = validar_enlace_maps(data.get("enlace_maps"))
        try:
            hora = dt.datetime.strptime(data["hora"], "%H:%Mh").strftime("%H:%Mh")
        except (TypeError, ValueError):
            hora = None
        if len(lugar) > 200 or enlace is None:
            return "invalida"
        try:
            importe = _importe_actuacion(data.get("importe"))
        except ValueError:
            return "invalida"
        ropa = data.get("ropa_actuacion", {})
        if (
            not isinstance(ropa, dict)
            or ropa.keys() - {"camiseta", "pantalon", "sudadera"}
            or ropa.get("camiseta") not in (*CAMISETAS_ACTUACION, None)
            or ropa.get("pantalon") not in (*PANTALONES_ACTUACION, None)
            or ropa.get("sudadera") not in (SUDADERA_ACTUACION, None)
        ):
            return "invalida"
        ropa = {prenda: valor for prenda, valor in ropa.items() if valor is not None}

        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
            permisos = self._administrador_activo(cursor, actor)
            if not permisos:
                return "denegada"
            cursor.execute(
                """select titulo,fecha,hora,lugar,enlace_maps,estado,actualizado_en,
                   duracion_minutos,punto_encuentro,recordatorio_minutos,
                   to_jsonb(a)->'ropa_actuacion' as ropa_actuacion, (to_jsonb(a)->>'importe')::numeric as importe
                   from safara.actuaciones a where id=%s for update""", (actuacion_id,),
            )
            anterior = cursor.fetchone()
            if not anterior or anterior["estado"] == "ANULADA":
                return "no_disponible"
            if anterior["actualizado_en"].isoformat() != data["actualizado_en"]:
                return "desactualizada"
            if hora is None and data["hora"] != str(anterior["hora"] or ""):
                return "invalida"
            hora_final = hora if hora is not None else data["hora"]
            if not lugar and str(anterior["lugar"] or "").strip():
                return "invalida"
            cambios = [
                etiqueta for campo, valor, etiqueta in (
                    ("hora", hora_final, "Hora"), ("lugar", lugar, "Lugar"), ("enlace_maps", enlace, "Mapa"),
                ) if str(anterior[campo] or "") != valor
            ]
            ropa_cambiada = "ropa_actuacion" in data and ropa != (anterior.get("ropa_actuacion") or {})
            importe_cambiado = "importe" in data and importe != anterior.get("importe")
            nuevos_campos = {}
            for campo, etiqueta in (("titulo","Título"),("fecha","Fecha"),("duracion_minutos","Duración"),
                                    ("punto_encuentro","Punto de encuentro"),("recordatorio_minutos","Recordatorio")):
                if campo in data:
                    valor = self._as_date(data[campo]) if campo == "fecha" else data[campo]
                    if campo in ("titulo","punto_encuentro"):
                        valor = str(valor or "").strip()[:300]
                    if campo == "titulo" and not valor:
                        return "invalida"
                    if valor != anterior.get(campo):
                        nuevos_campos[campo] = valor
                        cambios.append(etiqueta)
            if not cambios and not ropa_cambiada and not importe_cambiado:
                return "sin_cambios"
            if importe_cambiado:
                cambios.append("Importe")
            campo_importe = ", importe=%s" if importe_cambiado else ""
            valor_importe = (importe,) if importe_cambiado else ()
            if ropa_cambiada:
                cursor.execute(
                    f"""update safara.actuaciones set hora=%s, lugar=%s, enlace_maps=%s,
                        cambios_aviso=coalesce(%s, cambios_aviso), ropa_actuacion=%s::jsonb{campo_importe} where id=%s""",
                    (hora_final, lugar, enlace, ", ".join(cambios) or None, json.dumps(ropa) if ropa else None,
                     *valor_importe, actuacion_id),
                )
                cambios.append("Ropa actuación")
            else:
                cursor.execute(
                    f"""update safara.actuaciones set hora=%s, lugar=%s, enlace_maps=%s, cambios_aviso=%s{campo_importe}
                        where id=%s""", (hora_final, lugar, enlace, ", ".join(cambios), *valor_importe, actuacion_id),
                )
            if nuevos_campos:
                set_sql = ", ".join(f"{campo}=%s" for campo in nuevos_campos)
                cursor.execute(f"update safara.actuaciones set {set_sql} where id=%s",
                               (*nuevos_campos.values(), actuacion_id))
            aviso = ", ".join(cambios)
            cursor.execute(
                "insert into safara.auditoria (evento, usuario_id, detalle) values (%s,%s,%s)",
                ("actuacion_editada", permisos["id"], f"Actuación {actuacion_id}: {aviso}"),
            )
            return "editada"

        return str(self._run(callback))

    def cambiar_estado_actuacion(self, actuacion_id: int, estado: str, *, actor: str = "") -> bool:
        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
            if not self._administrador_activo(cursor, actor):
                raise SupabaseStorageOperationError("La gestión de actuaciones requiere Administración.")
            if estado not in ("CONFIRMADA","EVALUACION","STANDBY","ANULADA"):
                raise SupabaseStorageOperationError("Estado de actuación no válido.")
            cursor.execute("""update safara.actuaciones set estado=%s,
                               contrato_aviso_habilitado=contrato_aviso_habilitado or (%s='CONFIRMADA' and estado<>'CONFIRMADA'),
                               actualizado_en=now() where id=%s""", (estado,estado,actuacion_id))
            return cursor.rowcount == 1
        return bool(self._run(callback))

    def eliminar_actuacion(self, actuacion_id: int, *, actor: str = "") -> bool:
        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
            if not self._administrador_activo(cursor, actor):
                raise SupabaseStorageOperationError("La gestión de actuaciones requiere Administración.")
            cursor.execute("""delete from safara.actuaciones a where a.id=%s and a.estado<>'CONFIRMADA'
                               and not exists(select 1 from safara.votos v where v.encuesta_id='bolo_'||a.id::text)
                               and not exists(select 1 from safara.contratos_historial h where h.actuacion_id=a.id)
                               and not exists(select 1 from safara.contratos_documentos d where d.actuacion_id=a.id)
                               and not exists(select 1 from safara.avisos_operativos q where q.grupo='contrato:'||a.id::text
                                        or q.grupo like 'cal:'||a.id::text||':%%')""", (actuacion_id,))
            return cursor.rowcount == 1
        return bool(self._run(callback))

    def crear_gasto(self, data: dict[str, Any]) -> dict[str, Any]:
        def callback(cursor):
            referencia = self._siguiente_referencia_gasto(cursor, data["Fecha"])
            fichero = self._nombre_ticket(referencia, str(data["Fichero"]))
            cursor.execute(
                """insert into safara.gastos
                   (fecha, usuario_id, concepto, importe, fichero, referencia_anual, estado_reembolso, enlace_ticket, drive_file_id, mime_type)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                (self._as_date(data["Fecha"]), self._user_id(cursor, data["Usuario"]), data["Concepto"],
                 data["Importe"], fichero, referencia, data["Reembolsado"], data.get("Enlace Ticket") or None,
                 data.get("Drive File ID") or None, data.get("MIME Type") or None),
            )
            record = dict(data)
            record["ID"] = int(cursor.fetchone()["id"])
            record["Referencia"] = referencia
            record["Fichero"] = fichero
            return record
        return self._run(callback)

    def crear_gasto_con_justificante_pendiente(
        self, data: dict[str, Any], contenido: bytes
    ) -> dict[str, Any]:
        """Confirma primero el gasto y conserva el archivo hasta que Drive responda.

        No se vuelve a pedir al usuario un ticket que ya ha enviado cuando Google
        tenga una incidencia temporal.
        """
        if not contenido or len(contenido) > 10 * 1024 * 1024:
            raise SupabaseStorageOperationError("El justificante no tiene un tamaño válido.")

        def callback(cursor):
            referencia = self._siguiente_referencia_gasto(cursor, data["Fecha"])
            fichero = self._nombre_ticket(referencia, str(data["Fichero"]))
            usuario_id = self._user_id(cursor, data["Usuario"])
            cursor.execute(
                """insert into safara.gastos
                   (fecha, usuario_id, concepto, importe, fichero, referencia_anual, estado_reembolso,
                    enlace_ticket, drive_file_id, mime_type, estado_justificante, aviso_correo_estado)
                   values (%s,%s,%s,%s,%s,%s,%s,null,null,%s,'PENDIENTE_DRIVE','PENDIENTE') returning id""",
                (
                    self._as_date(data["Fecha"]), usuario_id,
                    data["Concepto"], data["Importe"], fichero, referencia,
                    data["Reembolsado"], data.get("MIME Type") or None,
                ),
            )
            gasto_id = int(cursor.fetchone()["id"])
            cursor.execute(
                """insert into safara.justificantes_pendientes
                   (gasto_id, contenido, nombre_fichero, mime_type)
                   values (%s, %s, %s, %s)""",
                (gasto_id, contenido, fichero, data.get("MIME Type") or None),
            )
            # El registro económico y su huella de auditoría se confirman en
            # la misma transacción. Aunque el proceso se interrumpa después,
            # nunca existirá un gasto fiscal sin trazabilidad.
            cursor.execute(
                """insert into safara.auditoria (evento, usuario_id, detalle)
                   values ('gasto_registrado', %s, %s)""",
                (usuario_id, f"Gasto {referencia} registrado"),
            )
            record = dict(data)
            record["ID"] = gasto_id
            record["Referencia"] = referencia
            record["Fichero"] = fichero
            record["Estado Justificante"] = "PENDIENTE_DRIVE"
            return record

        return self._run(callback)

    def historial_gastos(self, busqueda: str, mes: Any, estado: str, pagina: int, tamano: int):
        """Devuelve una página y una fila extra para saber si hay más resultados."""
        def callback(cursor):
            condiciones = []
            parametros = []
            if busqueda:
                literal = busqueda.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
                condiciones.append(
                    "lower(concat_ws(' ', g.referencia_anual, g.concepto, u.nombre)) like %s escape '!'"
                )
                parametros.append(f"%{literal}%")
            if mes:
                condiciones.append("g.fecha >= %s and g.fecha < (%s::date + interval '1 month')")
                parametros.extend((mes, mes))
            if estado:
                condiciones.append("g.estado_reembolso = %s")
                parametros.append(estado)
            filtro = " where " + " and ".join(condiciones) if condiciones else ""
            cursor.execute(
                """select g.id as "ID", g.referencia_anual as "Referencia", g.fecha as "Fecha",
                   u.nombre as "Usuario", g.concepto as "Concepto", g.importe as "Importe",
                   g.estado_reembolso as "Reembolsado", g.enlace_ticket as "Enlace Ticket",
                   g.estado_justificante as "Estado Justificante", g.aviso_correo_estado as "Aviso Correo",
                   coalesce(g.aviso_correo_reserva_hasta > now(), false) as "Aviso En Curso"
                   from safara.gastos g join safara.usuarios u on u.id=g.usuario_id"""
                + filtro + " order by g.fecha desc, g.id desc limit %s offset %s",
                (*parametros, tamano + 1, pagina * tamano),
            )
            filas = cursor.fetchall()
            return [dict(fila) for fila in filas[:tamano]], len(filas) > tamano
        return self._run(callback)

    def reservar_aviso_gasto(self, gasto_id: int, intento: str):
        """Reserva el envío en la base para impedir dos intentos simultáneos."""
        def callback(cursor):
            cursor.execute(
                """update safara.gastos g
                   set aviso_correo_estado='EN_CURSO', aviso_correo_intento=%s,
                       aviso_correo_reserva_hasta=now() + interval '5 minutes'
                   from safara.usuarios u
                   where g.id=%s and u.id=g.usuario_id and g.estado_reembolso='PENDIENTE ABONO'
                     and (g.aviso_correo_estado in ('PENDIENTE','ERROR')
                          or (g.aviso_correo_estado='EN_CURSO' and g.aviso_correo_reserva_hasta <= now()))
                   returning g.referencia_anual as referencia, g.fecha, g.concepto,
                             g.importe, u.nombre as usuario""",
                (intento, gasto_id),
            )
            fila = cursor.fetchone()
            return dict(fila) if fila else None
        return self._run(callback)

    def cerrar_aviso_gasto(self, gasto_id: int, intento: str, enviado: bool) -> None:
        def callback(cursor):
            cursor.execute(
                """update safara.gastos
                   set aviso_correo_estado=%s, aviso_correo_intento=null, aviso_correo_reserva_hasta=null
                   where id=%s and aviso_correo_intento=%s""",
                ("ENVIADO" if enviado else "ERROR", gasto_id, intento),
            )
        self._run(callback)

    def obtener_justificante_pendiente(self, gasto_id: int) -> dict[str, Any] | None:
        def callback(cursor):
            cursor.execute(
                """select gasto_id, contenido, nombre_fichero, mime_type, intentos
                   from safara.justificantes_pendientes where gasto_id = %s""",
                (int(gasto_id),),
            )
            return cursor.fetchone()

        return self._run(callback)

    def reservar_justificantes_pendientes(
        self, limite: int = 10, forzar: bool = False
    ) -> list[dict[str, Any]]:
        """Reserva tickets para un único envío de Drive sin duplicarlos.

        La reserva se guarda antes de salir de la transacción. Así dos sesiones
        de Streamlit nunca suben por error el mismo justificante a Drive.
        """
        limite = max(1, min(int(limite), 25))

        def callback(cursor):
            condition = "true" if forzar else "(p.proximo_intento_en is null or p.proximo_intento_en <= now())"
            cursor.execute(
                f"""select p.gasto_id, p.contenido, p.nombre_fichero, p.mime_type
                       from safara.justificantes_pendientes p
                      where {condition}
                      order by p.actualizado_en asc
                      limit %s for update skip locked""",
                (limite,),
            )
            pendientes = list(cursor.fetchall())
            if not pendientes:
                return []
            cursor.execute(
                """update safara.justificantes_pendientes
                      set intentos = intentos + 1, ultimo_intento_en = now(),
                          proximo_intento_en = now() + interval '5 minutes',
                          actualizado_en = now()
                    where gasto_id = any(%s)""",
                ([int(item["gasto_id"]) for item in pendientes],),
            )
            return pendientes

        return list(self._run(callback))

    def confirmar_justificante_drive(
        self, gasto_id: int, drive_file_id: str, enlace_ticket: str
    ) -> None:
        if not drive_file_id:
            raise SupabaseStorageOperationError("Drive no devolvió el identificador del justificante.")

        def callback(cursor):
            cursor.execute(
                """update safara.gastos set drive_file_id=%s, enlace_ticket=%s,
                   estado_justificante='GUARDADO' where id=%s""",
                (drive_file_id, enlace_ticket or None, int(gasto_id)),
            )
            if cursor.rowcount != 1:
                raise SupabaseStorageOperationError("No se encuentra el gasto que se iba a actualizar.")
            cursor.execute(
                "delete from safara.justificantes_pendientes where gasto_id=%s", (int(gasto_id),)
            )

        self._run(callback)

    def marcar_justificante_pendiente(self, gasto_id: int, error: str) -> None:
        """Anota el fallo sin borrar el justificante pendiente ni bloquear al usuario."""
        def callback(cursor):
            cursor.execute(
                """update safara.justificantes_pendientes
                   set ultimo_error = %s,
                       proximo_intento_en = now() + (
                         least(60, power(2, least(intentos, 6))::integer) * interval '1 minute'
                       ),
                       actualizado_en = now()
                   where gasto_id = %s""",
                (str(error)[:1000], int(gasto_id)),
            )
            cursor.execute(
                "update safara.gastos set estado_justificante='PENDIENTE_DRIVE' where id=%s",
                (int(gasto_id),),
            )

        self._run(callback)

    def listar_justificantes_pendientes(self, limite: int = 50) -> list[dict[str, Any]]:
        limite = max(1, min(int(limite), 100))

        def callback(cursor):
            cursor.execute(
                """select p.gasto_id, p.nombre_fichero, p.mime_type, p.intentos,
                          p.ultimo_error, p.proximo_intento_en, p.actualizado_en, u.nombre as usuario
                   from safara.justificantes_pendientes p
                   join safara.gastos g on g.id=p.gasto_id
                   join safara.usuarios u on u.id=g.usuario_id
                   order by p.actualizado_en asc limit %s""",
                (limite,),
            )
            return list(cursor.fetchall())

        return self._run(callback)

    def listar_justificantes_para_archivar(self) -> list[dict[str, Any]]:
        """Devuelve tickets existentes para su organización física en Drive."""
        def callback(cursor):
            cursor.execute(
                """select id as gasto_id, referencia_anual, fichero, drive_file_id
                   from safara.gastos
                   where drive_file_id is not null and drive_file_id <> ''
                   order by fecha, id"""
            )
            return list(cursor.fetchall())
        return self._run(callback)

    def confirmar_nombre_justificante(self, gasto_id: int, fichero: str) -> None:
        """Actualiza el nombre visible de Drive sin cambiar enlace ni identificador."""
        def callback(cursor):
            cursor.execute(
                """update safara.gastos set fichero=%s
                   where id=%s and fichero is distinct from %s""",
                (str(fichero)[:255], int(gasto_id), str(fichero)[:255]),
            )
        self._run(callback)

    def marcar_gasto_abonado(self, gasto_id: int, usuario: str) -> bool:
        def callback(cursor):
            usuario_id = self._user_id(cursor, usuario)
            cursor.execute(
                """update safara.gastos set estado_reembolso='ABONADO', abonado_en=now(), abonado_por=%s
                   where id=%s and estado_reembolso='PENDIENTE ABONO'""",
                (usuario_id, gasto_id),
            )
            actualizado = cursor.rowcount == 1
            if actualizado:
                cursor.execute(
                    """insert into safara.auditoria (evento, usuario_id, detalle)
                       values ('gasto_abonado', %s, %s)""",
                    (usuario_id, f"Gasto {int(gasto_id)} marcado como abonado"),
                )
            return actualizado
        return bool(self._run(callback))

    def guardar_confesion(self, usuario: str, mensaje: str) -> None:
        def callback(cursor):
            cursor.execute(
                "insert into safara.confesionario (usuario_id, mensaje) values (%s, %s)",
                (self._user_id(cursor, usuario), mensaje.strip()),
            )
        self._run(callback)

    def actualizar_saldo(self, saldo: float, usuario: str) -> bool:
        def callback(cursor):
            cursor.execute(
                """update safara.caja set valor=%s, version=version+1, actualizado_por=%s, actualizado_en=now()
                   where clave='saldo_caja'""",
                (saldo, self._user_id(cursor, usuario)),
            )
            return cursor.rowcount == 1
        return bool(self._run(callback))

    def desactivar_usuario(self, nombre: str, *, actor: str = "") -> bool:
        def callback(cursor):
            cursor.execute("select pg_advisory_xact_lock(hashtext('safara-role-management'))")
            permisos = self._administrador_activo(cursor, actor)
            if not permisos or permisos["id"] != permisos["maestro_id"]:
                raise SupabaseStorageOperationError("Solo la cuenta maestra puede desactivar cuentas.")
            cursor.execute(
                """update safara.usuarios set activo=false
                   where lower(btrim(nombre))=lower(btrim(%s)) and activo and id <> %s returning id""",
                (nombre, permisos["id"]),
            )
            objetivo = cursor.fetchone()
            if not objetivo:
                return False
            cursor.execute("delete from safara.sesiones_navegador where usuario_id=%s", (objetivo["id"],))
            cursor.execute(
                "insert into safara.auditoria (evento, usuario_id, detalle) values (%s,%s,%s)",
                ("usuario_desactivado", objetivo["id"], f"Gestionado por: {actor}"),
            )
            return True

        return bool(self._run(callback))

    def iniciar_mantenimiento_google(self) -> dict[str, Any] | None:
        """Obtiene una exclusión temporal para sincronizar sin bloquear a usuarios."""
        def callback(cursor):
            cursor.execute(
                """update safara.mantenimiento
                   set bloqueado_hasta = now() + interval '15 minutes', actualizado_en = now()
                   where clave = 'integracion_google'
                     and (bloqueado_hasta is null or bloqueado_hasta < now())
                     and (proximo_intento_en is null or proximo_intento_en <= now())
                     and (sheets_revision <> sheets_synced_revision or ultimo_respaldo is null or ultimo_respaldo < current_date)
                   returning sheets_revision, sheets_synced_revision,
                             (ultimo_respaldo is null or ultimo_respaldo < current_date) as respaldo_pendiente"""
            )
            return cursor.fetchone()
        return self._run(callback)

    def terminar_mantenimiento_google(self, revision_sincronizada: int, respaldo_realizado: bool) -> None:
        def callback(cursor):
            cursor.execute(
                """update safara.mantenimiento
                   set sheets_synced_revision = greatest(sheets_synced_revision, %s),
                       ultimo_respaldo = case when %s then current_date else ultimo_respaldo end,
                       bloqueado_hasta = null, proximo_intento_en = null, ultimo_error = null,
                       actualizado_en = now()
                   where clave = 'integracion_google'""",
                (revision_sincronizada, respaldo_realizado),
            )
        self._run(callback)

    def confirmar_informes_google(self, revision_sincronizada: int) -> None:
        """Confirma Sheets antes de intentar la copia adicional de Drive.

        Los informes son una vista de consulta. Si la copia diaria tuviera una
        incidencia, no debe dejar a la administración sin poder ver los gastos
        que ya se sincronizaron correctamente.
        """
        def callback(cursor):
            cursor.execute(
                """update safara.mantenimiento
                   set sheets_synced_revision = greatest(sheets_synced_revision, %s),
                       actualizado_en = now()
                   where clave = 'integracion_google'""",
                (revision_sincronizada,),
            )
        self._run(callback)

    def fallar_respaldo_google(self, error: str) -> None:
        """Deja pendiente solo la copia de respaldo, nunca los informes."""
        def callback(cursor):
            cursor.execute(
                """update safara.mantenimiento
                   set bloqueado_hasta = null, proximo_intento_en = now() + interval '5 minutes',
                       ultimo_error = %s, actualizado_en = now()
                   where clave = 'integracion_google'""",
                (error[:1000],),
            )
        try:
            self._run(callback)
        except SupabaseStorageOperationError:
            return

    def estado_mantenimiento_google(self) -> dict[str, Any]:
        """Estado seguro para administración; no devuelve credenciales ni rutas privadas."""
        def callback(cursor):
            cursor.execute(
                """select sheets_revision, sheets_synced_revision, ultimo_respaldo,
                          proximo_intento_en, ultimo_error, actualizado_en
                   from safara.mantenimiento where clave = 'integracion_google'"""
            )
            return cursor.fetchone() or {}
        return dict(self._run(callback))

    def fallar_mantenimiento_google(self, error: str) -> None:
        def callback(cursor):
            cursor.execute(
                """update safara.mantenimiento
                   set bloqueado_hasta = null, proximo_intento_en = now() + interval '5 minutes',
                       ultimo_error = %s, actualizado_en = now()
                   where clave = 'integracion_google'""",
                (error[:1000],),
            )
        try:
            self._run(callback)
        except SupabaseStorageOperationError:
            return

    def obtener_informes_google(self) -> dict[str, list[dict[str, Any]]]:
        """Genera una vista minimizada para administración, no una copia de credenciales."""
        queries = {
            "Informe Socios": """select nombre as \"Nombre\", rol as \"Rol\", instrumento as \"Instrumento\",
                creado_en::date as \"Activo desde\" from safara.usuarios where activo order by lower(nombre)""",
            "Informe Votos": """select v.encuesta_id as \"Encuesta\", v.ciclo_id as \"Ciclo\", u.nombre as \"Persona\",
                v.respuesta as \"Respuesta\", v.actualizado_en as \"Actualizado\" from safara.votos v
                join safara.usuarios u on u.id=v.usuario_id order by v.actualizado_en desc""",
            "Votos Actuaciones": """select coalesce(a.titulo, 'Actuación histórica ('||v.encuesta_id||')') as "Actuación", (a.fecha-date '1899-12-30') as "Fecha", coalesce(a.estado,'HISTÓRICA') as "Estado", u.nombre as "Persona", u.instrumento as "Instrumento", case when b.usuario_id is not null then 'BAJA ADMIN' when v.respuesta='SI' then 'SÍ' when v.respuesta='NO' then 'NO' else v.respuesta end as "Respuesta", extract(epoch from (v.actualizado_en at time zone 'Europe/Madrid') - timestamp '1899-12-30 00:00:00')/86400 as "Votado el", v.encuesta_id as "ID Encuesta" from safara.votos v join safara.usuarios u on u.id=v.usuario_id left join safara.actuaciones a on v.encuesta_id='bolo_'||a.id::text left join safara.bajas_actuacion b on b.actuacion_id=a.id and b.usuario_id=u.id where v.ciclo_id='BOLO_PERMANENTE' and v.encuesta_id like 'bolo_%' order by a.fecha desc nulls last, a.titulo, lower(u.nombre)""",
            "Votos Ensayos": """select case when v.encuesta_id='ensayo_proximo' then 'Ensayo semanal' else coalesce(e.titulo,'Ensayo extraordinario ('||v.encuesta_id||')') end as "Ensayo", (case when v.encuesta_id='ensayo_proximo' then coalesce(h.fecha,p.lunes+4,case when v.ciclo_id ~ '^[0-9]{4}-W[0-9]{2} """select id as \"ID\", titulo as \"Título\", fecha as \"Fecha\", hora as \"Hora\",
                lugar as \"Lugar\", estado as \"Estado\" from safara.actuaciones order by fecha, id""",
            "Informe Gastos": """select g.referencia_anual as \"Referencia\", g.id as \"ID\", g.fecha as \"Fecha\", u.nombre as \"Persona\", g.concepto as \"Concepto\",
                g.importe as \"Importe\", g.estado_reembolso as \"Estado\", coalesce(g.enlace_ticket, '') as \"Ticket\"
                from safara.gastos g join safara.usuarios u on u.id=g.usuario_id order by g.fecha desc, g.id desc""",
            "Informe Caja": """select 'Saldo de caja' as \"Concepto\", valor as \"Importe\", actualizado_en as \"Actualizado\"
                from safara.caja where clave='saldo_caja'""",
        }
        def callback(cursor):
            result: dict[str, list[dict[str, Any]]] = {}
            for title, query in queries.items():
                cursor.execute(query)
                rows = list(cursor.fetchall())
                for row in rows:
                    for key, value in list(row.items()):
                        if isinstance(value, Decimal):
                            row[key] = float(value)
                        elif isinstance(value, (dt.datetime, dt.date)):
                            row[key] = value.isoformat()
                result[title] = rows
            return result
        return self._run(callback)

    def obtener_archivo_financiero(self) -> dict[str, list[dict[str, Any]]]:
        """Devuelve solo la información necesaria para copias administrativas y fiscales."""
        reports = self.obtener_informes_google()
        def callback(cursor):
            cursor.execute(
                """select a.fecha_hora as "Fecha", a.evento as "Evento",
                          coalesce(u.nombre, '') as "Persona", a.detalle as "Detalle"
                   from safara.auditoria a
                   left join safara.usuarios u on u.id=a.usuario_id
                   order by a.fecha_hora desc, a.id desc
                   limit 1000"""
            )
            rows = list(cursor.fetchall())
            for row in rows:
                for key, value in list(row.items()):
                    if isinstance(value, (dt.datetime, dt.date)):
                        row[key] = value.isoformat()
            return rows
        return {
            "gastos": reports["Informe Gastos"],
            "caja": reports["Informe Caja"],
            "actuaciones": reports["Informe Actuaciones"],
            "auditoria": self._run(callback),
        }

 then to_date(v.ciclo_id||'-5','IYYY-"W"IW-ID') end) else e.fecha end-date '1899-12-30') as "Fecha", u.nombre as "Persona", u.instrumento as "Instrumento", case when v.respuesta='SI' then 'SÍ' when v.respuesta='NO' then 'NO' else v.respuesta end as "Respuesta", extract(epoch from (v.actualizado_en at time zone 'Europe/Madrid') - timestamp '1899-12-30 00:00:00')/86400 as "Votado el", v.ciclo_id as "Ciclo", v.encuesta_id as "ID Encuesta" from safara.votos v join safara.usuarios u on u.id=v.usuario_id left join safara.ensayos_historial h on h.ciclo_id=v.ciclo_id and v.encuesta_id='ensayo_proximo' left join safara.ensayos_planificacion p on p.ciclo_id=v.ciclo_id and v.encuesta_id='ensayo_proximo' left join safara.ensayos_extraordinarios e on v.encuesta_id='extra_'||e.id::text where v.encuesta_id='ensayo_proximo' or (v.ciclo_id='EXTRAORDINARIO' and v.encuesta_id like 'extra_%') order by "Fecha" desc nulls last, "Ensayo", lower(u.nombre)""",
            "Votos Cenas": """select 'Cena semanal' as "Cena", (coalesce(h.fecha,p.lunes+4,case when v.ciclo_id ~ '^[0-9]{4}-W[0-9]{2} """select id as \"ID\", titulo as \"Título\", fecha as \"Fecha\", hora as \"Hora\",
                lugar as \"Lugar\", estado as \"Estado\" from safara.actuaciones order by fecha, id""",
            "Informe Gastos": """select g.referencia_anual as \"Referencia\", g.id as \"ID\", g.fecha as \"Fecha\", u.nombre as \"Persona\", g.concepto as \"Concepto\",
                g.importe as \"Importe\", g.estado_reembolso as \"Estado\", coalesce(g.enlace_ticket, '') as \"Ticket\"
                from safara.gastos g join safara.usuarios u on u.id=g.usuario_id order by g.fecha desc, g.id desc""",
            "Informe Caja": """select 'Saldo de caja' as \"Concepto\", valor as \"Importe\", actualizado_en as \"Actualizado\"
                from safara.caja where clave='saldo_caja'""",
        }
        def callback(cursor):
            result: dict[str, list[dict[str, Any]]] = {}
            for title, query in queries.items():
                cursor.execute(query)
                rows = list(cursor.fetchall())
                for row in rows:
                    for key, value in list(row.items()):
                        if isinstance(value, Decimal):
                            row[key] = float(value)
                        elif isinstance(value, (dt.datetime, dt.date)):
                            row[key] = value.isoformat()
                result[title] = rows
            return result
        return self._run(callback)

    def obtener_archivo_financiero(self) -> dict[str, list[dict[str, Any]]]:
        """Devuelve solo la información necesaria para copias administrativas y fiscales."""
        reports = self.obtener_informes_google()
        def callback(cursor):
            cursor.execute(
                """select a.fecha_hora as "Fecha", a.evento as "Evento",
                          coalesce(u.nombre, '') as "Persona", a.detalle as "Detalle"
                   from safara.auditoria a
                   left join safara.usuarios u on u.id=a.usuario_id
                   order by a.fecha_hora desc, a.id desc
                   limit 1000"""
            )
            rows = list(cursor.fetchall())
            for row in rows:
                for key, value in list(row.items()):
                    if isinstance(value, (dt.datetime, dt.date)):
                        row[key] = value.isoformat()
            return rows
        return {
            "gastos": reports["Informe Gastos"],
            "caja": reports["Informe Caja"],
            "actuaciones": reports["Informe Actuaciones"],
            "auditoria": self._run(callback),
        }

 then to_date(v.ciclo_id||'-5','IYYY-"W"IW-ID') end)-date '1899-12-30') as "Fecha", u.nombre as "Persona", case when v.respuesta='SI' then 'SÍ' when v.respuesta='NO' then 'NO' else v.respuesta end as "Respuesta", extract(epoch from (v.actualizado_en at time zone 'Europe/Madrid') - timestamp '1899-12-30 00:00:00')/86400 as "Votado el", v.ciclo_id as "Ciclo" from safara.votos v join safara.usuarios u on u.id=v.usuario_id left join safara.ensayos_historial h on h.ciclo_id=v.ciclo_id left join safara.ensayos_planificacion p on p.ciclo_id=v.ciclo_id where v.encuesta_id='cena_proxima' order by "Fecha" desc nulls last, lower(u.nombre)""",
            "Informe Actuaciones": """select id as \"ID\", titulo as \"Título\", fecha as \"Fecha\", hora as \"Hora\",
                lugar as \"Lugar\", estado as \"Estado\" from safara.actuaciones order by fecha, id""",
            "Informe Gastos": """select g.referencia_anual as \"Referencia\", g.id as \"ID\", g.fecha as \"Fecha\", u.nombre as \"Persona\", g.concepto as \"Concepto\",
                g.importe as \"Importe\", g.estado_reembolso as \"Estado\", coalesce(g.enlace_ticket, '') as \"Ticket\"
                from safara.gastos g join safara.usuarios u on u.id=g.usuario_id order by g.fecha desc, g.id desc""",
            "Informe Caja": """select 'Saldo de caja' as \"Concepto\", valor as \"Importe\", actualizado_en as \"Actualizado\"
                from safara.caja where clave='saldo_caja'""",
        }
        def callback(cursor):
            result: dict[str, list[dict[str, Any]]] = {}
            for title, query in queries.items():
                cursor.execute(query)
                rows = list(cursor.fetchall())
                for row in rows:
                    for key, value in list(row.items()):
                        if isinstance(value, Decimal):
                            row[key] = float(value)
                        elif isinstance(value, (dt.datetime, dt.date)):
                            row[key] = value.isoformat()
                result[title] = rows
            return result
        return self._run(callback)

    def obtener_archivo_financiero(self) -> dict[str, list[dict[str, Any]]]:
        """Devuelve solo la información necesaria para copias administrativas y fiscales."""
        reports = self.obtener_informes_google()
        def callback(cursor):
            cursor.execute(
                """select a.fecha_hora as "Fecha", a.evento as "Evento",
                          coalesce(u.nombre, '') as "Persona", a.detalle as "Detalle"
                   from safara.auditoria a
                   left join safara.usuarios u on u.id=a.usuario_id
                   order by a.fecha_hora desc, a.id desc
                   limit 1000"""
            )
            rows = list(cursor.fetchall())
            for row in rows:
                for key, value in list(row.items()):
                    if isinstance(value, (dt.datetime, dt.date)):
                        row[key] = value.isoformat()
            return rows
        return {
            "gastos": reports["Informe Gastos"],
            "caja": reports["Informe Caja"],
            "actuaciones": reports["Informe Actuaciones"],
            "auditoria": self._run(callback),
        }

