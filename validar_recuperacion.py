"""Prueba de entrega y restablecimiento con una única cuenta ficticia."""

import secrets
from urllib.parse import quote, unquote, urlsplit

import streamlit as st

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


@st.cache_resource
def obtener_base():
    return SupabaseSafaraStorage(configuracion_pruebas())


def configuracion_pruebas():
    plantilla = str(st.secrets.get("safara_test_database_template", "")).strip()
    clave = str(st.secrets.get("safara_test_database_password", ""))
    marcador = "[YOUR-DATABASE-PASSWORD]"
    if not clave or plantilla.count(marcador) != 1:
        raise ValueError("Falta la conexión de pruebas.")
    return SupabaseStorageConfig.from_secrets({
        "database_url": plantilla.replace(marcador, quote(clave, safe="")),
        "enable_supabase_storage": True,
    })


st.set_page_config(page_title="Safara · Validación de recuperación")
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
    st.info("Falta configurar la base y el envío de correo de pruebas.")
    st.stop()
if not base_correcta or not correo or not validate_email(email):
    st.info("La app necesita una conexión de pruebas y su configuración de correo.")
    st.stop()
database = obtener_base()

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
if enviar:
    if not secrets.compare_digest(destino.strip().lower().encode(), email.encode()):
        st.info("Si el correo está autorizado, recibirá un enlace.")
        st.stop()
    try:
        cuenta_lista = crear_cuenta_ficticia(database, email)
        entrega = preparar_enlace(database, email) if cuenta_lista else None
    except SupabaseStorageOperationError:
        st.error("No se pudo preparar la cuenta ficticia en la base de pruebas.")
        st.stop()
    if entrega and enviar_enlace(correo, entrega, url_base=URL_PRUEBA):
        st.success("Gmail aceptó el mensaje. Revisa la bandeja de entrada o Spam.")
    else:
        st.warning("No se pudo enviar el enlace. Puede haber un envío reciente o un conflicto con una cuenta de pruebas existente.")
