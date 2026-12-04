"""Prueba de entrega y restablecimiento con una única cuenta ficticia."""

import hashlib
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage
from threading import Lock
from urllib.parse import quote, unquote, urlsplit

import streamlit as st
import psycopg

from safara_correo_gastos import CorreoGastosConfig, enviar_aviso_cambio_clave
from safara_production import PROYECTO_PRUEBAS
from safara_recuperacion import consumir_enlace, enviar_enlace, preparar_enlace
from safara_security import hash_password, validate_email, validate_password
from safara_session_persistence import session_token_hash
from safara_supabase_storage import (
    SupabaseSafaraStorage, SupabaseStorageConfig, SupabaseStorageConfigurationError,
    SupabaseStorageOperationError,
)


URL_PRUEBA = "https://safara-recuperacion-validacion.streamlit.app/"
CUENTA = "Validación recuperación SAFARA"
SERVIDOR_PRUEBAS = "aws-0-eu-west-1.pooler.supabase.com"


def crear_cuenta_ficticia(database, email):
    sal, huella = hash_password(secrets.token_urlsafe(32))

    def callback(cursor):
        cursor.execute(
            """insert into safara.usuarios
               (nombre, rol, password_salt, password_hash, email, telefono,
                fecha_nacimiento, instrumento, rgpd_aceptado_en)
               values (%s, 'usuario', %s, %s, %s, '+34600000000', '1990-01-01', 'Validación', now())
               on conflict do nothing returning id""",
            (CUENTA, sal, huella, email),
        )
        cuenta = cursor.fetchone()
        if cuenta is None:
            cursor.execute(
                """select id from safara.usuarios where nombre = %s
                   and lower(btrim(email)) = %s and rol = 'usuario' and activo""", (CUENTA, email),
            )
            cuenta = cursor.fetchone()
        if not cuenta:
            return False
        cursor.execute(
            """insert into safara.correos_seguridad (usuario_id, email) values (%s, %s)
               on conflict (usuario_id) do nothing""", (cuenta["id"], email),
        )
        return True

    return database._run(callback)


@st.cache_resource(max_entries=1)
def obtener_base(revision_clave, _config):
    return SupabaseSafaraStorage(_config)


def configuracion_pruebas():
    clave = str(st.secrets.get("safara_test_database_password", "")).strip()
    plantilla = str(st.secrets.get("safara_test_database_template", "")).strip()
    prefijo = f"postgresql://postgres.{PROYECTO_PRUEBAS}:"
    sufijo = f"@{SERVIDOR_PRUEBAS}:5432/postgres"
    if plantilla.startswith(prefijo) and sufijo in plantilla:
        embebida, cola = plantilla[len(prefijo):].rsplit(sufijo, 1)
        if cola in ("", "?sslmode=require") and embebida not in (
            "", "[YOUR-DATABASE-PASSWORD]", "[YOUR-PASSWORD]",
        ):
            clave = unquote(embebida).strip()
    if clave.startswith("[") and clave.endswith("]"):
        clave = clave[1:-1]
    if not clave:
        raise ValueError("Falta la contraseña de Supabase de pruebas.")
    return SupabaseStorageConfig.from_secrets({
        "database_url": (
            f"postgresql://postgres.{PROYECTO_PRUEBAS}:{quote(clave, safe='')}"
            f"@{SERVIDOR_PRUEBAS}:5432/postgres?sslmode=require"
        ),
        "enable_supabase_storage": True,
    })


def diagnosticar_base(config):
    try:
        with psycopg.connect(config.database_url, sslmode="require", connect_timeout=5) as conexion:
            conexion.execute("select 1")
    except psycopg.Error as error:
        detalle = str(error).lower()
        if "password authentication failed" in detalle or error.sqlstate == "28P01":
            return "Supabase rechazó la contraseña de la base de pruebas."
        if "tenant or user not found" in detalle:
            return "La dirección Session pooler no corresponde al proyecto de pruebas."
        return "Streamlit no pudo conectar con Supabase de pruebas."
    return "La conexión a Supabase funciona, pero no se pudo guardar la cuenta ficticia."


@st.cache_resource
def control_prueba_correo():
    return Lock(), {"ultimo": None}


def comprobar_correo(config, email):
    bloqueo, estado = control_prueba_correo()
    with bloqueo:
        ahora = time.monotonic()
        if estado["ultimo"] is not None and ahora - estado["ultimo"] < 300:
            return "Ya se intentó el envío hace menos de cinco minutos."
        estado["ultimo"] = ahora
    aviso = EmailMessage()
    aviso["From"] = config.remitente
    aviso["To"] = email
    aviso["Subject"] = "SAFARA · Comprobación del correo de pruebas"
    aviso.set_content("Este mensaje comprueba el correo saliente de Safara. No cambia ninguna contraseña.")
    try:
        with smtplib.SMTP_SSL(
            "smtp.gmail.com", 465, timeout=8, context=ssl.create_default_context()
        ) as smtp:
            smtp.login(config.remitente, config.contrasena_aplicacion)
            smtp.send_message(aviso)
    except smtplib.SMTPAuthenticationError:
        return "Gmail rechazó la contraseña de aplicación configurada."
    except (OSError, smtplib.SMTPException):
        return "No se pudo completar el envío a través de Gmail."
    return "Gmail aceptó el mensaje de comprobación."


st.set_page_config(page_title="Safara · Validación de recuperación")
if st.query_params.get("vista_perfil") == "1":
    from safara_perfil_visual import abrir_perfil, presentar_datos
    st.title("SAFARA · Vista de prueba")
    if abrir_perfil(st):
        with st.container(key="perfil_personal"):
            st.markdown("### Mi perfil")
            presentar_datos(st, "Persona Ficticia de Safara", {
                "email": "persona-de-prueba-con-correo-largo@example.invalid",
                "tel": "+34 600 000 000", "fnac": "01/01/1990", "instrumento": "Repenike",
            })
            st.markdown("#### Seguridad y privacidad")
            st.caption("Tu contraseña es personal, privada e intransferible.")
    st.stop()
st.title("SAFARA · Prueba de recuperación")
st.caption("Esta página usa exclusivamente una cuenta ficticia y la base de pruebas.")
try:
    config = configuracion_pruebas()
    url = urlsplit(config.database_url)
    correo = CorreoGastosConfig.from_secrets(st.secrets)
    email = str(st.secrets.get("safara_test_email", "")).strip().lower()
    base_correcta = (
        url.scheme == "postgresql" and url.path == "/postgres" and url.port == 5432
        and (url.hostname or "").endswith(".pooler.supabase.com")
        and unquote(url.username or "") == f"postgres.{PROYECTO_PRUEBAS}"
    )
except (FileNotFoundError, SupabaseStorageConfigurationError, ValueError):
    st.info("Falta guardar la contraseña de Supabase de pruebas en Secrets.")
    st.stop()
if not base_correcta or not correo or not validate_email(email):
    st.info("La app necesita una conexión de pruebas y su configuración de correo.")
    st.stop()
database = obtener_base(hashlib.sha256(config.database_url.encode()).hexdigest(), config)

if "safara_recuperar_seguridad" in st.query_params:
    st.session_state["huella_prueba"] = session_token_hash(st.query_params.pop("safara_recuperar_seguridad"))
huella = st.session_state.get("huella_prueba")
if huella:
    with st.form("recuperar_prueba", clear_on_submit=True):
        nueva = st.text_input("Nueva contraseña de prueba", type="password", max_chars=128, autocomplete="new-password")
        repetir = st.text_input("Confirmar contraseña", type="password", max_chars=128, autocomplete="new-password")
        guardar = st.form_submit_button("Guardar contraseña de prueba")
    if guardar:
        problema = validate_password(nueva)
        if problema or nueva != repetir:
            st.error(problema or "Las contraseñas no coinciden.")
            st.stop()
        try:
            resultado = consumir_enlace(database, huella, "recuperar", lambda: hash_password(nueva))
        except SupabaseStorageOperationError:
            st.error("No se pudo completar la recuperación en la base de pruebas.")
            st.stop()
        if resultado:
            aviso = enviar_aviso_cambio_clave(correo, resultado["email"])
            st.success("Contraseña de la cuenta ficticia actualizada.")
            if not aviso:
                st.warning("El servidor de correo no confirmó el aviso de cambio.")
        else:
            st.warning("Enlace caducado o ya utilizado.")
    st.stop()

with st.form("enviar_prueba", clear_on_submit=True):
    destino = st.text_input("Correo autorizado para la prueba", max_chars=254)
    enviar = st.form_submit_button("Enviar recuperación de prueba")
    solo_correo = st.form_submit_button("Comprobar solo el correo")
if enviar or solo_correo:
    if not secrets.compare_digest(destino.strip().lower().encode(), email.encode()):
        st.info("Si el correo está autorizado, recibirá un enlace.")
        st.stop()
    if solo_correo:
        st.info(comprobar_correo(correo, email))
        st.stop()
    try:
        cuenta_lista = crear_cuenta_ficticia(database, email)
        entrega = preparar_enlace(database, email) if cuenta_lista else None
    except Exception:
        st.error(diagnosticar_base(config))
        st.stop()
    if entrega and enviar_enlace(correo, entrega, url_base=URL_PRUEBA):
        st.success("Gmail aceptó el mensaje. Revisa la bandeja de entrada o Spam.")
    else:
        st.warning("No se pudo enviar el enlace. Puede haber un envío reciente o un conflicto con una cuenta de pruebas existente.")
