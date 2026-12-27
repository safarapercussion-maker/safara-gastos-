import base64
import datetime
import hashlib
import html
import math
import os
import random
import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

try:
  from zoneinfo import ZoneInfo
except ImportError:
  from backports.zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from safara_security import (
    generate_invitation_code,
    hash_invitation_code,
    hash_password,
    normalize_display_name,
    normalized_name_key,
    validate_display_name,
    validate_email,
    validate_password,
    validate_phone,
    validate_receipt_upload,
    validar_enlace_maps,
    verify_bootstrap_token,
    verify_invitation_code,
    verify_password,
)
from safara_google_storage import (
    GoogleSafaraStorage,
    StorageConfigurationError,
    StorageOperationError,
    is_enabled as google_storage_enabled,
    GoogleStorageConfig,
)
from safara_google_drive_oauth import (
    GoogleDriveOAuthConfig,
    GoogleDriveOAuthConfigurationError,
    GoogleDriveOAuthOperationError,
    authorization_url as google_drive_authorization_url,
    credentials_from_encrypted_token,
    exchange_code_for_encrypted_token,
    returning_user_from_state,
)
from safara_supabase_storage import (
    CAMISETAS_ACTUACION, PANTALONES_ACTUACION, SUDADERA_ACTUACION,
    SupabaseSafaraStorage,
    SupabaseRegistrationConflict,
    SupabaseStorageAuthenticationError,
    SupabaseStorageConfig,
    SupabaseStorageConfigurationError,
    SupabaseStorageOperationError,
    is_enabled as supabase_storage_enabled,
)
from safara_maintenance import crear_paquete_financiero_descargable, run_google_maintenance
from safara_correo_gastos import CorreoGastosConfig, enviar_aviso_cambio_clave, enviar_aviso_gasto
from safara_recuperacion import consumir_enlace, enviar_enlace, preparar_enlace
import safara_altas as altas_safara
from safara_altas import (
    activar_alta, aprobar_alta, cancelar_envio, correo_de_alta_valido, enviar_enlace_alta,
    reservar_acceso, solicitud_para_activar, verificar_correo,
)
from safara_poll_display import agrupar_por_instrumento, nombres_visibles
from safara_puntuacion import obtener_puntuacion_asistencia as consultar_puntuacion_asistencia
import safara_operativa as operativa
from safara_production import conexion_de_produccion_valida
from safara_session_persistence import (
    SESSION_BRIDGE_JS,
    new_session_token,
    session_token_hash,
)
from safara_home_icon import HOME_ICON_JS
from safara_ensayos import (
    QUORUM_ENSAYO_MINIMO,
    ciclos_que_deben_cerrarse,
    ciclo_id_para_lunes,
    aviso_ensayo_extraordinario_reyes,
    informacion_ensayo,
    informacion_ensayo_visible,
    resultado_quorum,
)

st.set_page_config(
    page_title="Safara Percussion - App Oficial",
    page_icon=os.path.join(os.path.dirname(__file__), "static", "safara-icon-v2-32.png"),
    layout="centered",
    initial_sidebar_state="collapsed",
)

# Este punto de entrada se publica con Secrets propios y una base independiente.
try:
  base_produccion = SupabaseStorageConfig.from_secrets(st.secrets)
  proyecto_produccion = str(st.secrets.get("safara_supabase_project_ref", "")).strip()
  produccion_lista = (
      st.secrets.get("safara_environment") == "production"
      and conexion_de_produccion_valida(base_produccion.database_url, proyecto_produccion)
  )
except (FileNotFoundError, SupabaseStorageConfigurationError):
  produccion_lista = False
if not produccion_lista:
  st.info("El acceso de SAFARA se está preparando.")
  st.stop()

session_bridge = st.components.v2.component(
    "safara_browser_session", js=SESSION_BRIDGE_JS
)
st.components.v2.component("safara_home_icon_v2", js=HOME_ICON_JS)(key="safara_home_icon")

# --- FRASES DE CHAPAS SAFARA PARA LA CABECERA ---
FRASES_SAFARA = [
    "Safara • Yo toco pero bailo",
    "Safara • Chupinazo y luego terapia",
    "Safara • La última y pa casa",
    "Safara • Tocamos y luego hablamos",
    "Safara • Pues güeno depende... si no Gomito",
    "Safara • Me vine arriba y aquí estoy",
    "Safara • On Fire",
]

# --- FRASES FELICITACIÓN CUMPLEAÑOS ---
FRASES_CUMPLE = [
    "Hoy el surdo retumba por ti. Feliz cumpleaños.",
    "Un año más en el DNI pero sigues dándole duro al palo. Felicidades.",
    "Hoy no hay excusa: te toca pagar las cervezas post-ensayo. Feliz cumple.",
    "Que el ritmo no pare. Disfruta de tu día con toda la energía de Safara.",
    "Cumpleaños On Fire. A celebrarlo como se merece.",
]

# --- UBICACIONES HABITUALES DE ENSAYO ---
UBICACIONES_ENSAYO = {
    "Baragazte (Barañain)": "https://maps.app.goo.gl/U1M1adwLtcDgEqKE9?g_st=ic",
    "Gaztetxe de Zizur": "https://maps.app.goo.gl/jf44LrvY41HtXxhZA?g_st=ic",
}

QUORUM_BOLO_MINIMO = 8  # Quórum automático para confirmar un bolo


# --- FUNCIONES DE APOYO Y CICLO SEMANAL ---
def obtener_ciclo_semanal_actual():
  tz_madrid = ZoneInfo("Europe/Madrid")
  ahora_madrid = datetime.datetime.now(tz_madrid)
  anio, semana, _ = ahora_madrid.isocalendar()
  return f"{anio}-W{semana:02d}"


def obtener_fecha_espanol(fecha=None):
  hoy = fecha or datetime.datetime.now(ZoneInfo("Europe/Madrid")).date()
  dias = [
      "Lunes",
      "Martes",
      "Miércoles",
      "Jueves",
      "Viernes",
      "Sábado",
      "Domingo",
  ]
  meses = [
      "enero",
      "febrero",
      "marzo",
      "abril",
      "mayo",
      "junio",
      "julio",
      "agosto",
      "septiembre",
      "octubre",
      "noviembre",
      "diciembre",
  ]
  return f"{dias[hoy.weekday()]}, {hoy.day} de {meses[hoy.month - 1]}"


def fecha_actuacion_visible(fecha):
  """Fecha de un bolo con día de la semana, sin cambiar el dato original."""
  if not isinstance(fecha, datetime.date):
    texto = str(fecha or "").strip()
    try:
      fecha = (datetime.datetime.strptime(texto, "%d/%m/%Y").date()
               if "/" in texto else datetime.date.fromisoformat(texto))
    except (ValueError, TypeError):
      return texto
  return f"{obtener_fecha_espanol(fecha)} de {fecha.year}"


def formato_espanol(valor):
  try:
    s = f"{valor:,.2f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")
  except:
    return "0,00"


def escapar_html(valor):
  """Evita que texto introducido por usuarios se interprete como HTML."""
  return html.escape(str(valor or ""), quote=True)


def url_recurso_visual(filename):
  if not filename:
    return None
  origen = os.path.basename(filename).lower()
  estatico = {
      "img_0753.jpeg": "safara-fondo.jpeg",
      "logo delante png.png": "safara-logo.png",
  }.get(origen)
  if origen.startswith("logo detra"):
    estatico = "safara-fuego.png"
  if estatico and st.get_option("server.enableStaticServing"):
    ruta = os.path.join(os.path.dirname(__file__), "static", estatico)
    if os.path.isfile(ruta):
      return f"app/static/{estatico}"
  encoded, mime = cargar_recurso_visual(filename)
  return f"data:{mime};base64,{encoded}" if encoded else None


def render_logo_png(filename, width=210):
  src = url_recurso_visual(filename)
  if not src:
    return None
  return f"""
                <div class="sparta-logo-container">
                    <div class="sparta-circle-logo">
                        <img src="{src}" width="{width}" />
                    </div>
                </div>
            """


@st.cache_data(show_spinner=False)
def cargar_recurso_visual(filename):
  """Memoriza imágenes estáticas para que cada interacción no las vuelva a leer."""
  if not filename or not os.path.exists(filename):
    return "", ""
  try:
    with open(filename, "rb") as f:
      encoded = base64.b64encode(f.read()).decode()
    ext = filename.rsplit(".", 1)[-1].lower()
    return encoded, "image/png" if ext == "png" else "image/jpeg"
  except OSError:
    return "", ""


def buscar_logo_fuego():
  for f in os.listdir("."):
    f_lower = f.lower()
    if "detra" in f_lower and f_lower.endswith((".png", ".jpg", ".jpeg")):
      return f
  return "Logo detrás PNG.png"


def buscar_logo_delante():
  for f in os.listdir("."):
    f_lower = f.lower()
    if "delant" in f_lower and f_lower.endswith((".png", ".jpg", ".jpeg")):
      return f
  return "Logo delante PNG.png"


# --- ESTILOS CSS INTACTOS ---
logo_fuego_file = buscar_logo_fuego()
logo_delante_file = buscar_logo_delante()
logo_b64_inline = url_recurso_visual(logo_fuego_file) or ""

fondo_url = url_recurso_visual("IMG_0753.jpeg")

bg_css_login = (
    f"background: linear-gradient(rgba(0, 0, 0, 0.72), rgba(0, 0, 0, 0.88)),"
    f" url('{fondo_url}'); background-size: cover;"
    " background-position: center; background-attachment: fixed;"
    if fondo_url
    else "background-color: #050505;"
)

st.markdown(
    f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Montserrat:wght@400;600;700;800;900&family=Cinzel:wght@700&display=swap');

    * {{
        font-family: 'Montserrat', sans-serif !important;
    }}

    .safara-alta-nombre {{ color:#f4eef0; font-size:.96rem; font-weight:700; margin:0 0 .25rem; overflow-wrap:anywhere; }}
    .safara-alta-correo {{ color:#e0d3d9; font-size:.85rem; margin:0; overflow-wrap:anywhere; }}

    /* El historial usa una flecha CSS, independiente de la fuente de iconos. */
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] details {{
        background: #15171d;
        border: 1px solid #353943;
        border-radius: 12px;
        overflow: hidden;
    }}
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary {{
        padding: 12px 14px;
        min-height: 52px;
        color: #f3f4f7;
    }}
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary:hover,
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] details[open] > summary {{
        background: #221a1d;
    }}
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary:focus-visible {{
        outline: 2px solid #ff776a;
        outline-offset: -3px;
    }}
    .st-key-editar_bolo [data-testid="stExpander"] summary > span,
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary > span {{
        display: flex;
        width: 100%;
        min-width: 0;
        align-items: center;
        gap: 10px;
    }}
    .st-key-editar_bolo [data-testid="stExpander"] summary > span::before,
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary > span::before {{
        content: "";
        display: block;
        width: 7px;
        height: 7px;
        flex: 0 0 7px;
        margin-right: 3px;
        border-right: 2px solid #ff776a;
        border-bottom: 2px solid #ff776a;
        transform: rotate(-45deg);
    }}
    .st-key-editar_bolo [data-testid="stExpander"] details[open] > summary > span::before,
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] details[open] > summary > span::before {{
        transform: rotate(45deg);
    }}
    .st-key-editar_bolo [data-testid="stExpander"] summary span:has(> [data-testid="stIconMaterial"]),
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary span:has(> [data-testid="stIconMaterial"]) {{
        display: none;
    }}
    .st-key-editar_bolo [data-testid="stExpander"] summary > span > div,
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary > span > div {{
        flex: 1 1 auto;
        min-width: 0;
    }}
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary p {{
        margin: 0;
        white-space: normal;
        overflow-wrap: anywhere;
        line-height: 1.45;
        color: #d7dce6;
        font-size: 0.88rem;
    }}
    [class*="st-key-historial_gasto_"] [data-testid="stExpander"] summary p strong {{
        color: #f6f7fa;
    }}
    .historial-gasto-datos {{
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr);
        gap: 8px 14px;
        margin: 0;
        font-size: 0.9rem;
        line-height: 1.5;
    }}
    .historial-gasto-datos dt {{
        color: #c8d0de;
        font-weight: 600;
    }}
    .historial-gasto-datos dd {{
        color: #f2f4f8;
        margin: 0;
        overflow-wrap: anywhere;
    }}
    [class*="st-key-historial_gasto_"] [data-testid="stCaptionContainer"] p {{
        color: #c8d0de !important;
        -webkit-text-fill-color: #c8d0de !important;
    }}
    .historial-gasto-fecha {{
        margin: 8px 0 0;
        padding-bottom: 5px;
        border-bottom: 1px solid #353943;
        color: #d7dce6;
        font-size: 0.85rem;
        font-weight: 700;
    }}

    .stApp {{
        --safara-granate:123,36,40;
        {bg_css_login}
        color: #FFFFFF !important;
    }}

    [data-testid="stStatusWidget"], header {{
        visibility: hidden !important;
        display: none !important;
    }}

    .sparta-logo-container {{
        text-align: center;
        margin-top: 0.6rem;
        margin-bottom: 0.4rem;
    }}
    .sparta-circle-logo {{
        width: 210px;
        height: 210px;
        border-radius: 50%;
        border: 2.5px solid rgba(231, 76, 60, 0.9);
        box-shadow: 0 0 35px rgba(231, 76, 60, 0.65);
        display: inline-flex;
        align-items: center;
        justify-content: center;
        background: transparent !important;
        padding: 12px;
        overflow: hidden;
        margin: 0 auto;
    }}
    .sparta-circle-logo img {{
        max-width: 100%;
        max-height: 100%;
        object-fit: contain;
        filter: drop-shadow(0px 0px 12px rgba(231, 76, 60, 0.85));
    }}

    .frase-chapa-badge {{
        text-align: center;
        font-size: 13px;
        color: #E74C3C;
        font-weight: 700;
        font-style: italic;
        margin-bottom: 18px;
        letter-spacing: 1px;
        text-transform: uppercase;
    }}

    .safara-footer {{ text-align:center; padding:14px 0 6px; }}
    .safara-footer .sparta-circle-logo {{
        border:3px solid #f8896e !important;
        background:radial-gradient(ellipse at 49% 34%, #511c29, #251019 44%, #0a070a 79%);
        box-shadow:inset 0 3px 5px #ffd0aa, inset 0 -9px 18px #050205,
                   0 5px 0 #6e2430, 0 12px 19px #030203, 0 0 29px #f064596e !important;
    }}
    .safara-footer .sparta-circle-logo img {{ filter:brightness(1.58) saturate(1.16) contrast(1.1) drop-shadow(0 3px 2px #31030b); }}
    .somos-fuego-footer {{
        position:relative; display:inline-block; color:#ffb454 !important;
        font:900 clamp(1.35rem,5vw,2rem) 'Cinzel',serif; letter-spacing:.14em;
        text-shadow:0 1px #ffe39a, 0 4px #712612, 0 0 12px #ff982b, 0 0 25px #ff63009c; margin:20px 0 12px;
    }}
    .somos-fuego-footer::before, .somos-fuego-footer::after {{
        position:absolute; pointer-events:none; color:#ffe0a2; font-size:.6em; text-shadow:0 0 9px #ff852e;
    }}
    .somos-fuego-footer::before {{ content:"✦"; left:-.9em; top:-.38em; }}
    .somos-fuego-footer::after {{ content:"✧"; right:-.9em; bottom:.15em; }}
    @keyframes safara-destello {{
        0%,100% {{ opacity:.56; transform:scale(.8); }}
        42% {{ opacity:1; transform:scale(1.25); }}
    }}
    @supports (animation-timeline: view()) {{
        @media (prefers-reduced-motion: no-preference) {{
            .somos-fuego-footer::before,.somos-fuego-footer::after {{
                animation:safara-destello linear both;
                animation-timeline:view(); animation-range:entry 0% cover 32%;
            }}
        }}
    }}

    .glass-card {{
        background: rgba(12, 12, 12, 0.82);
        backdrop-filter: blur(12px);
        border: 1px solid rgba(231, 76, 60, 0.25);
        border-radius: 16px;
        padding: 20px;
        box-shadow: 0 8px 32px 0 rgba(0, 0, 0, 0.7);
    }}

    div[data-testid="stSelectbox"] > label,
    div[data-testid="stTextInput"] > label {{
        padding-top: 0 !important;
        margin-bottom: 2px !important;
    }}
    [data-testid="stWidgetLabel"],
    [data-testid="stWidgetLabel"] *,
    [data-testid="stCaptionContainer"],
    [data-testid="stCaptionContainer"] *,
    [data-testid="stMetricLabel"] *,
    [data-testid="stFileUploader"] label,
    [data-testid="stFileUploader"] label * {{
        color: #D7DFE9 !important;
        -webkit-text-fill-color: #D7DFE9 !important;
    }}
    div[data-testid="stTabs"] button[role="tab"],
    div[data-testid="stTabs"] button[role="tab"] * {{
        color: #D7DFE9 !important;
        -webkit-text-fill-color: #D7DFE9 !important;
    }}
    div[data-testid="stTabs"] button[role="tab"][aria-selected="true"] p {{
        color: #FF6659 !important;
        -webkit-text-fill-color: #FF6659 !important;
    }}
    div[class*="st-key-admin_tab_"] button {{
        width: 100% !important;
        min-height: 44px !important;
        background: #1B2028 !important;
        border: 1px solid #6F7D8D !important;
        border-radius: 8px !important;
        color: #E1E7EF !important;
        -webkit-text-fill-color: #E1E7EF !important;
        font-size: 0.88rem !important;
        font-weight: 700 !important;
    }}
    div[class*="st-key-admin_tab_"] button p {{
        color: #E1E7EF !important;
        -webkit-text-fill-color: #E1E7EF !important;
    }}
    div[class*="st-key-admin_tab_"] button[kind="primary"] {{
        background: #84221F !important;
        border: 2px solid #FF6659 !important;
        color: #FFF4F2 !important;
        -webkit-text-fill-color: #FFF4F2 !important;
        box-shadow: 0 0 0 1px rgba(255,102,89,.2) !important;
    }}
    div[class*="st-key-admin_tab_"] button[kind="primary"] p {{
        color: #FFF4F2 !important;
        -webkit-text-fill-color: #FFF4F2 !important;
    }}

    .st-key-acciones_roles [data-testid="stHorizontalBlock"] {{ flex-wrap:nowrap !important; gap:8px; }}
    .st-key-acciones_roles [data-testid="stColumn"] {{ flex:0 1 auto !important; width:auto !important; min-width:0 !important; }}
    .st-key-acciones_roles [data-testid="stButton"] > button {{
        width:auto !important; min-height:44px !important; padding:4px 10px !important;
        margin:0 !important; background:#271d21 !important; border:1px solid #925653 !important;
        text-transform:none !important; box-shadow:none !important;
    }}
    .st-key-acciones_roles button p {{ font-size:.76rem !important; color:#fff1ec !important; white-space:nowrap; }}

    .instrument-heading {{
        color: #C9D3DF;
        font-size: 0.78rem;
        font-weight: 600;
        margin: 10px 0 3px;
    }}
    .instrument-summary {{
        display: flex;
        flex-wrap: wrap;
        gap: 3px 12px;
        margin: 0 0 12px;
    }}
    .instrument-item {{
        color: #BFC9D6;
        font-size: 0.78rem;
        line-height: 1.5;
        overflow-wrap: anywhere;
    }}
    .instrument-item strong {{ color: #DCE4EE; font-weight: 600; }}
    .instrument-item b {{ color: #8BCF9A; font-weight: 700; }}
    .instrument-item-empty, .instrument-item-empty strong {{ color: #AAB5C2; }}
    .safara-redes-titulo {{
        color:#ffb8ad !important; font-family:'Cinzel',Georgia,serif !important;
        font-size:clamp(1rem,4vw,1.35rem) !important; letter-spacing:.045em; margin:0 !important;
    }}
    .safara-web-card {{
        display:grid; gap:4px; text-align:center; text-decoration:none !important;
        padding:clamp(17px,4vw,30px) 12px; border:1px solid #ad5366;
        border-top:2px solid #ff776a; border-radius:14px;
        background:radial-gradient(ellipse at 18% 0%, #662237, transparent 72%),
                   linear-gradient(115deg,#371320,#171a22);
        box-shadow:0 8px 24px #0006;
    }}
    .safara-web-card strong {{
        color:#fff3ed; font-family:'Cinzel',Georgia,serif !important;
        font-size:clamp(1.27rem,5vw,2.4rem); letter-spacing:.055em; line-height:1.15;
    }}
    .safara-web-card span {{ color:#e0d6dc; font-size:.8rem; }}
    .safara-web-card .safara-web-dominio {{
        color:#ffc7b8; font-size:.84rem; font-weight:800; margin-top:5px;
    }}
    .safara-social-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; }}
    .safara-social-card {{
        display:block; background:#171219; border:1px solid #824750; border-radius:12px;
        overflow:hidden; text-align:center; text-decoration:none !important;
    }}
    .safara-social-card img {{ display:block; width:100%; aspect-ratio:16 / 9; object-fit:cover; }}
    .safara-social-card strong {{
        display:block; color:#fff1ec; background:#251a24; padding:8px 4px;
        font-size:clamp(.7rem,3.6vw,1rem); letter-spacing:.02em;
    }}
    .safara-web-card:hover, .safara-social-card:hover {{ border-color:#ff8e80; }}
    .safara-web-card:focus-visible, .safara-social-card:focus-visible {{
        outline:2px solid #ffc7b8; outline-offset:3px;
    }}

    div[data-baseweb="select"] > div {{
        background-color: #121212 !important;
        color: #FFFFFF !important;
        border-radius: 10px !important;
        border: 1px solid #333333 !important;
    }}

    /* Nunca estilizar todos los inputs: BaseWeb usa inputs internos para
       selectores y buscadores. Al hacerlo aparecía una banda vacía en el
       acceso. Se aplican estilos solo a los campos visibles de Streamlit. */
    div[data-testid="stTextInput"] input,
    div[data-testid="stTextArea"] textarea,
    div[data-testid="stNumberInput"] input,
    div[data-testid="stDateInput"] input {{
        background-color: #121212 !important;
        color: #FFFFFF !important;
        -webkit-text-fill-color: #FFFFFF !important;
        border-radius: 10px !important;
        border: 1px solid #333333 !important;
        font-weight: 600 !important;
    }}

    [data-testid="stTextInputRootElement"]:has(button[aria-label]) {{
        min-height:44px; height:auto !important;
    }}
    [data-testid="stTextInputRootElement"] [data-baseweb="base-input"]:has(> button[aria-label]) {{
        min-height:44px;
    }}
    [data-testid="stTextInputRootElement"] input {{
        flex:1 1 0; min-width:0;
    }}
    [data-testid="stTextInputRootElement"] [data-baseweb="base-input"] > button[aria-label] {{
        flex:0 0 44px !important; width:44px !important; min-height:44px !important;
        padding:0 !important; position:relative; z-index:1;
        background:#251c24 !important; color:#ffc2b4 !important;
    }}
    [data-testid="stTextInputRootElement"] button[aria-label] svg {{
        pointer-events:none; color:inherit !important; width:20px !important; height:20px !important;
    }}
    div[data-testid="stTextInput"] input:-webkit-autofill {{
        -webkit-box-shadow:0 0 0 40px #121212 inset !important;
        -webkit-text-fill-color:#fff5ef !important;
        caret-color:#fff5ef;
    }}
    div[data-testid="stTextInput"] button:focus-visible {{ outline:2px solid #ffc2b4 !important; outline-offset:-3px; }}

    .stButton>button, div[data-testid="stFormSubmitButton"]>button {{
        background: linear-gradient(135deg, #B01E10 0%, #7A0000 100%) !important;
        color: #FFFFFF !important;
        font-weight: 700 !important;
        font-size: 0.75rem !important;
        letter-spacing: 0.8px !important;
        text-transform: uppercase !important;
        border-radius: 6px !important;
        border: 1px solid rgba(231, 76, 60, 0.4) !important;
        width: 100% !important;
        margin: 6px auto !important;
        padding: 8px 12px !important;
        box-shadow: 0 2px 8px rgba(176, 30, 16, 0.3) !important;
    }}

    [data-testid="stMainBlockContainer"]:has(.st-key-cabecera_safara),
    .block-container:has(.st-key-cabecera_safara) {{
        padding-top:max(20px, env(safe-area-inset-top)) !important;
    }}
    .st-key-cabecera_safara div[data-testid="stHorizontalBlock"] {{
        flex-wrap:nowrap !important; gap:8px !important; align-items:flex-start;
    }}
    .st-key-cabecera_safara div[data-testid="stColumn"] {{
        width:auto !important; min-width:0 !important; flex:1 1 0 !important;
    }}
    .st-key-cabecera_safara div[data-testid="stColumn"]:has(.st-key-btn_logout_piro) {{
        flex:0 0 auto !important;
    }}
    .st-key-btn_logout_piro {{ align-self:flex-end; }}
    .st-key-btn_logout_piro button {{
        background:rgba(28,20,20,.65) !important; border:1px solid rgba(195,116,112,.62) !important;
        border-radius:8px !important; padding:0 8px !important; width:auto !important;
        min-height:44px !important; margin:0 !important; box-shadow:none !important;
        text-transform:none !important; letter-spacing:0 !important;
    }}
    .st-key-btn_logout_piro button p {{
        color:#f0d8d2 !important; font-size:.76rem !important; white-space:nowrap;
    }}
    .st-key-btn_logout_piro button:hover {{ background:rgba(var(--safara-granate),.78) !important; border-color:#fa9e9b !important; }}
    .safara-cabecera {{ display:flex; align-items:center; gap:clamp(8px,2.5vw,14px); min-width:0; }}
    .safara-cabecera-copy {{ min-width:0; }}
    .safara-cabecera-logo {{
        width:clamp(54px,16vw,80px); aspect-ratio:1; flex:none; overflow:hidden;
        display:grid; place-items:center; border-radius:50%; padding:6px;
        background:radial-gradient(circle,rgba(var(--safara-granate),.34),rgba(21,10,10,.55) 74%);
        border:2px solid rgba(247,122,109,.88); box-shadow:0 0 10px rgba(232,74,74,.36);
    }}
    .safara-cabecera-logo img {{ width:100%; height:100%; object-fit:contain; filter:brightness(1.17) saturate(1.1); }}
    .safara-cabecera h3 {{ margin:0 !important; padding:0 !important; color:#fff4ef !important; overflow-wrap:anywhere; font-size:clamp(.88rem,3.85vw,1.18rem) !important; line-height:1.23 !important; }}
    .safara-cabecera p {{ margin:3px 0 0 !important; color:#ded1d7 !important; font-size:.74rem; line-height:1.25; }}
    .frase-chapa-badge.safara-frase-cabecera {{
        max-width:40ch; margin:0 auto; padding:4px 2px 8px; line-height:1.45;
        font-size:clamp(.73rem,3.4vw,.83rem); color:#ff8b81;
        overflow-wrap:anywhere; text-shadow:0 1px 3px #13080d;
    }}
    @media (max-width:640px) {{
        [data-testid="stMainBlockContainer"]:has(.st-key-cabecera_safara),
        .block-container:has(.st-key-cabecera_safara) {{
            padding-top:max(12px, env(safe-area-inset-top)) !important;
        }}
        .st-key-cabecera_safara {{ padding-bottom:16px; }}
    }}

    /* Una única acción real por voto: logo + frase, sin recuadros ni botones
       adicionales. Se mantienen en una sola fila incluso en móvil. */
    div[data-testid="stHorizontalBlock"]:has(div[class*="st-key-vote_positive_"]):has(div[class*="st-key-vote_negative_"]) {{
        flex-wrap: nowrap !important;
        gap: 8px !important;
    }}
    div[data-testid="stHorizontalBlock"]:has(div[class*="st-key-vote_positive_"]):has(div[class*="st-key-vote_negative_"]) > div[data-testid="stColumn"] {{
        flex: 1 1 0 !important;
        min-width: 0 !important;
        width: calc(50% - 4px) !important;
    }}
    div[class*="st-key-vote_positive_"] button,
    div[class*="st-key-vote_negative_"] button {{
        position: relative !important;
        width: 100% !important;
        max-width: 176px !important;
        min-height: 148px !important;
        margin: 0 auto 8px auto !important;
        padding: 108px 4px 8px !important;
        background: transparent !important;
        border: 0 !important;
        border-radius: 0 !important;
        box-shadow: none !important;
        transition: transform 0.16s ease, opacity 0.16s ease, box-shadow 0.16s ease !important;
    }}
    div[class*="st-key-vote_positive_"] button::before,
    div[class*="st-key-vote_negative_"] button::before {{
        content: "" !important;
        position: absolute !important;
        top: 8px !important;
        left: 50% !important;
        width: 94px !important;
        height: 94px !important;
        transform: translateX(-50%) !important;
        background: currentColor !important;
        -webkit-mask: url('{logo_b64_inline}') center / contain no-repeat !important;
        mask: url('{logo_b64_inline}') center / contain no-repeat !important;
        pointer-events: none !important;
    }}
    div[class*="st-key-vote_positive_"] button {{ color: #39FF14 !important; }}
    div[class*="st-key-vote_negative_"] button {{ color: #FF1744 !important; }}
    div[class*="st-key-vote_positive_"] button p {{ color: #39FF14 !important; }}
    div[class*="st-key-vote_negative_"] button p {{ color: #FF1744 !important; }}
    div[class*="st-key-vote_positive_"] button,
    div[class*="st-key-vote_negative_"] button {{
        opacity: 0.56 !important;
    }}
    div[class*="st-key-vote_positive_"] button p,
    div[class*="st-key-vote_negative_"] button p {{
        position: relative !important;
        z-index: 1 !important;
        font-size: 0.82rem !important;
        font-weight: 800 !important;
        white-space: normal !important;
        line-height: 1.15 !important;
        text-align: center !important;
    }}
    div[class*="st-key-vote_control_"]:has([data-safara-vote="SI"]) div[class*="st-key-vote_positive_"] button,
    div[class*="st-key-vote_control_"]:has([data-safara-vote="NO"]) div[class*="st-key-vote_negative_"] button {{
        opacity: 1 !important;
        transform: none !important;
    }}
    div[class*="st-key-vote_control_"]:has([data-safara-vote="SI"]) div[class*="st-key-vote_positive_"] button::before,
    div[class*="st-key-vote_control_"]:has([data-safara-vote="NO"]) div[class*="st-key-vote_negative_"] button::before {{
        filter: drop-shadow(0 0 9px currentColor) drop-shadow(0 0 12px currentColor) !important;
        transform: translateX(-50%) translateY(-3px) scale(1.08) !important;
    }}
    div[class*="st-key-vote_control_"]:has([data-safara-vote="SI"]) div[class*="st-key-vote_positive_"] button p,
    div[class*="st-key-vote_control_"]:has([data-safara-vote="NO"]) div[class*="st-key-vote_negative_"] button p {{
        text-shadow: 0 0 8px currentColor !important;
    }}
    .safara-vote-feedback {{
        min-height: 1.25rem;
        margin: 0;
        font-size: 0.8rem;
        color: #c8efbb;
    }}
    .safara-vote-feedback[data-error="true"] {{ color: #ffb2b0; }}
    @media (hover: hover) and (pointer: fine) {{
        div[class*="st-key-vote_positive_"] button:hover,
        div[class*="st-key-vote_negative_"] button:hover {{
            opacity: 1 !important;
        }}
    }}
    @media (max-width: 560px) {{
        div[class*="st-key-vote_positive_"] button,
        div[class*="st-key-vote_negative_"] button {{
            min-height: 136px !important;
            padding-top: 100px !important;
        }}
        div[class*="st-key-vote_positive_"] button::before,
        div[class*="st-key-vote_negative_"] button::before {{
            width: 84px !important;
            height: 84px !important;
        }}
    }}

    /* Navegación siempre legible sobre la imagen de fondo. */
    div[data-testid="stRadio"] label p {{
        color: #EAF0F8 !important;
        font-weight: 700 !important;
        text-shadow: 0 1px 4px #000000 !important;
    }}
    div[data-testid="stRadio"] label:has(input:checked) p {{
        color: #FF5A4D !important;
    }}

    div[data-baseweb="popover"] [role="listbox"],
    div[data-baseweb="popover"] [role="listbox"] input {{
        background: #FFFFFF !important;
        color: #101318 !important;
        -webkit-text-fill-color: #101318 !important;
    }}
    div[data-baseweb="popover"] [role="option"] {{
        color: #101318 !important;
        background: #FFFFFF !important;
    }}

    /* Acceso: tarjeta única, sobria y táctil, sin alterar el logo ni el fondo. */
    div[data-testid="stTabs"] div[role="tabpanel"] {{
        background: rgba(10, 12, 16, 0.86) !important;
        border: 1px solid rgba(231, 76, 60, 0.34) !important;
        border-radius: 16px !important;
        box-shadow: 0 12px 32px rgba(0, 0, 0, 0.48) !important;
        margin-top: 10px !important;
        padding: 22px !important;
    }}
    .access-intro {{
        border-left: 3px solid #E74C3C;
        margin: 0 0 18px 0;
        padding: 2px 0 2px 12px;
    }}
    .access-intro span {{
        color: #FF8A80;
        font-size: 0.68rem;
        font-weight: 800;
        letter-spacing: 1.2px;
    }}
    .access-intro h2 {{
        color: #FFFFFF;
        font-size: 1.28rem;
        margin: 3px 0 2px 0;
    }}
    .access-intro p {{
        color: #D5DAE3;
        font-size: 0.84rem;
        margin: 0;
    }}
    div[class*="st-key-btn_recuperar_toggle"] button {{
        background: transparent !important;
        border: 0 !important;
        box-shadow: none !important;
        color: #D7DCE4 !important;
        font-size: 0.78rem !important;
        font-weight: 600 !important;
        margin-top: 8px !important;
        padding: 4px 0 !important;
        text-align: left !important;
        text-decoration: underline !important;
        width: auto !important;
    }}
    @media (max-width: 560px) {{
        div[data-testid="stTabs"] div[role="tabpanel"] {{ padding: 16px !important; }}
        .access-intro h2 {{ font-size: 1.15rem; }}
    }}

    .codigo-alta-visible {{
        background: #16181D;
        border: 1px solid #FF5A4D;
        border-radius: 10px;
        color: #FFFFFF;
        font-family: monospace;
        font-size: 1rem;
        font-weight: 800;
        letter-spacing: 1px;
        overflow-wrap: anywhere;
        padding: 12px;
        text-align: center;
    }}

    div[class*="st-key-financial-download"] [data-testid="stDownloadButton"] > button {{
        background: linear-gradient(135deg, #0E6B38 0%, #064E27 100%) !important;
        color: #FFFFFF !important;
        border: 1px solid #55D98B !important;
        min-height: 46px !important;
        font-size: 0.82rem !important;
        letter-spacing: 0.7px !important;
    }}

    .st-key-recordatorio_safara button {{
        justify-content:start !important; min-height:46px !important; margin:0 !important;
        padding:8px 12px !important; border:1px solid rgba(203,126,116,.77) !important;
        border-radius:10px !important; background:rgba(var(--safara-granate),.70) !important;
        box-shadow:none !important; text-transform:none !important; letter-spacing:0 !important;
        overflow:hidden;
    }}
    .st-key-recordatorio_safara button p {{
        color:#fff2e9 !important; text-align:left !important; line-height:1.3;
        font-size:.8rem !important; margin:0; white-space:normal; overflow-wrap:anywhere;
    }}
    .st-key-recordatorio_safara button[kind="primary"] {{
        background:linear-gradient(140deg,rgba(137,26,40,.72) 0%,rgba(83,15,28,.84) 100%) !important;
        border:1px solid rgba(246,140,141,.68) !important;
        border-radius:16px !important; min-height:108px !important;
        padding:15px 16px !important;
        box-shadow:0 5px 18px rgba(0,0,0,.27),inset 0 1px 0 rgba(255,255,255,.09) !important;
    }}
    .st-key-recordatorio_safara button[kind="primary"] p {{
        font-size:1.02rem !important; line-height:1.58 !important;
        white-space:normal !important; overflow-wrap:anywhere; color:#fff !important;
        text-shadow:0 1px 3px rgba(0,0,0,.38); font-weight:500;
    }}
    .st-key-recordatorio_safara button[kind="primary"] p strong {{
        color:#fff !important; font-size:1.15rem !important; font-weight:800;
    }}
    @media (prefers-reduced-motion: no-preference) {{
        .st-key-recordatorio_safara button:not([kind="primary"]) p {{ animation:safara-aviso-entrada 2.4s ease-out both; }}
    }}
    @keyframes safara-aviso-entrada {{
        from {{ transform:translateX(24%); }}
        to {{ transform:translateX(0); }}
    }}

    .st-key-seccion_principal_safara [role="radiogroup"] {{
        display:grid !important; grid-template-columns:repeat(4,minmax(0,1fr)); gap:6px !important;
    }}
    .st-key-seccion_principal_safara label[data-baseweb="radio"] {{
        margin:0 !important; min-height:44px; min-width:0; padding:5px 7px !important; align-self:stretch;
        background:rgba(24,22,22,.69); border:1px solid rgba(176,150,146,.55); border-radius:8px;
        align-items:center; justify-content:center;
    }}
    .st-key-seccion_principal_safara label[data-baseweb="radio"]:has(> input) > div:first-child {{ display:none; }}
    .st-key-seccion_principal_safara label[data-baseweb="radio"] p {{
        font-size:.78rem !important; text-shadow:none !important;
    }}
    .st-key-seccion_principal_safara label:has(input:checked) {{
        background:rgba(var(--safara-granate),.70); border-color:#f2a194; box-shadow:inset 0 -2px rgba(239,137,127,.69);
    }}
    .st-key-seccion_principal_safara label:has(input:checked) p {{ color:#fff1e9 !important; }}
    .st-key-seccion_principal_safara label:has(input:focus-visible) {{ outline:2px solid #ffd1be; outline-offset:2px; }}
    @media (max-width:640px) {{
        .st-key-seccion_principal_safara [role="radiogroup"] {{ grid-template-columns:repeat(2,minmax(0,1fr)); }}
    }}

    .safara-bolo {{
        display:grid; gap:7px; padding:12px 14px; background:linear-gradient(110deg,#241a22,#181a22);
        border:1px solid #674e5b; border-left:3px solid var(--estado-bolo); border-radius:12px;
    }}
    .safara-bolo h4 {{ color:#fff2ec !important; margin:0 !important; padding:0 !important; overflow-wrap:anywhere; }}
    .safara-bolo-estado {{
        color:var(--estado-bolo); border:1px solid currentColor; border-radius:999px;
        justify-self:start; padding:2px 7px; font-size:.68rem; font-weight:800;
    }}
    .safara-bolo-meta {{ display:flex; flex-wrap:wrap; gap:3px 12px; color:#e0d6dd; font-size:.83rem; }}
    .safara-bolo-meta span {{ overflow-wrap:anywhere; min-width:0; }}
    .safara-bolo-importe, .safara-bolo-ropa {{ color:#ded4d8; font-size:.8rem; margin:.4rem 0 0; }}
    .safara-bolo-importe strong, .safara-bolo-ropa strong {{ color:#e7a4af; font-weight:600; }}

    .st-key-seccion_finanzas [role="radiogroup"] {{ gap:6px !important; }}
    .st-key-seccion_finanzas label[data-baseweb="radio"] {{
        border:1px solid #46434a; border-radius:9px; min-height:42px; padding:4px 10px !important; background:#201e23;
    }}
    .st-key-seccion_finanzas label:has(input:checked) {{ background:#4e2837; border-color:#a76674; }}
    .st-key-viernes_safara [data-testid="stCaptionContainer"] p {{ color:#ded7dc !important; }}
    @media (max-width:520px) {{
        div[data-testid="stTabs"] div[role="tabpanel"] {{ padding:14px !important; }}
    }}
    .safara-archivo {{ display:grid; gap:12px; margin:6px 0 12px; }}
    .safara-archivo-fila {{ display:grid; grid-template-columns:3.2rem minmax(0,1fr); gap:9px; align-items:center; }}
    .safara-archivo-anio {{ color:#fff0ea; font-weight:800; font-size:.96rem; }}
    .safara-archivo-pista {{
        display:flex; height:14px; border-radius:8px; overflow:hidden; background:#2b2328; width:100%;
    }}
    .safara-archivo-si {{ background:linear-gradient(90deg,#641737,#a42448 58%,#e75b52); }}
    .safara-archivo-no {{ background:#ce9b5b; }}
    .safara-archivo-recuento {{ color:#e4d8e0; font-size:.76rem; padding-top:4px; text-align:right; }}
    .safara-archivo-evento {{
        border-bottom:1px solid #67475677; color:#f7ede8; padding:8px 1px; font-size:.86rem;
    }}
    .safara-archivo-estado {{ color:#e8a8bf; font-size:.73rem; }}
    .safara-archivo-estado-anulada {{ color:#f1c478; }}

    .st-key-viernes_safara {{
        background:linear-gradient(120deg,rgba(var(--safara-granate),.46),rgba(29,22,22,.75)); border-color:#a2635f !important;
        border-radius:13px !important;
    }}
    .st-key-viernes_safara:has(.fin-de-semana) {{ background:none; }}
    .st-key-viernes_safara .safara-viernes-titulo {{
        color:#fff3ec !important; font-family:'Cinzel',Georgia,serif !important;
        font-size:clamp(1.05rem,4.6vw,1.6rem) !important; padding:0 !important; margin:0 !important;
    }}
    .st-key-viernes_safara .safara-viernes-cena {{
        border-top:1px solid #a2635f80; padding:14px 0 0 !important; margin:0 !important;
        color:#fff3ec !important;
    }}
    .safara-ensayo-meta {{ color:#ded7dc !important; font-size:.88rem; }}
    .safara-ensayo-tarjeta {{
        display:grid; gap:5px; color:#fff1ec; border-radius:12px;
    }}
    .safara-ensayo-tarjeta.fin-de-semana {{
        background:linear-gradient(120deg,rgba(var(--safara-granate),.42),rgba(24,21,21,.74));
        border:1px solid #985b58; border-left:3px solid #cd8479;
        padding:12px 14px;
    }}
    .safara-ensayo-tarjeta h4 {{ margin:0 !important; padding:0 !important; color:#fff2ec !important; }}
    .safara-ensayo-fecha {{ color:#fff2ec; font-size:.96rem; }}
    .safara-ensayo-sede {{ display:flex; flex-wrap:wrap; column-gap:8px; align-items:center; color:#e9dee4; font-size:.85rem; }}
    [class*="st-key-calendario_accion_"] button {{
        width:auto !important;
        min-height:38px !important;
        padding:6px 12px !important;
        border:1px solid rgba(205,132,121,.68) !important;
        border-radius:999px !important;
        background:rgba(var(--safara-granate),.42) !important;
        color:#fff1ec !important;
        font-size:.78rem !important;
        font-weight:650 !important;
        box-shadow:none !important;
    }}
    [class*="st-key-calendario_accion_"] button:hover,
    [class*="st-key-calendario_accion_"] button:focus-visible {{
        background:rgba(var(--safara-granate),.78) !important;
        border-color:#ef9c8b !important;
    }}
    @media (max-width:640px) {{
        [class*="st-key-calendario_accion_"] button {{
            min-height:44px !important;
            font-size:.8rem !important;
        }}
    }}
    .safara-maps-link {{
        display:inline-flex; align-items:center; min-height:44px; padding:2px 4px;
        text-decoration:none !important; color:#ffedf0 !important;
    }}
    .safara-maps-link span {{
        display:inline-flex; align-items:center; gap:4px; padding:3px 8px;
        background:rgba(var(--safara-granate),.72); border:1px solid #bb756c; border-radius:999px;
        font-size:.72rem; font-weight:700; white-space:nowrap;
    }}
    .safara-maps-link:focus-visible {{ outline:2px solid #ffc3b6; outline-offset:1px; border-radius:7px; }}
    .safara-maps-link:hover span {{ background:rgba(var(--safara-granate),.92); }}
    .safara-ensayo-apertura {{ color:#d8c4cf; font-size:.75rem; }}
    .safara-score-bars {{ display:grid; grid-template-columns:repeat(4,1fr); gap:8px; }}
    .safara-score-week {{ color:#e7dce2; font-size:.72rem; }}
    .safara-score-week progress {{ width:100%; height:.5rem; display:block; accent-color:#b87b93; margin:4px 0; }}
    .st-key-form_acceso_safarers [data-testid="stFormSubmitButton"] button {{ min-height:48px !important; }}

    </style>
""",
    unsafe_allow_html=True,
)

# --- ARCHIVOS DE DATOS Y DIRECTORIOS ---
RECEIPTS_DIR = "recibos_subidos"
os.makedirs(RECEIPTS_DIR, exist_ok=True)
EXCEL_FILE = "gastos_safara.xlsx"
SALDO_FILE = "saldo_caja.txt"
# Fichero nuevo y deliberadamente separado del registro heredado de credenciales.
# No se migra ni se carga el fichero anterior: las pruebas empiezan sin cuentas.
EXCEL_USUARIOS = "usuarios_safara_v2.xlsx"
EXCEL_INVITACIONES = "invitaciones_safara_v2.xlsx"
VOTOS_PERSIST_FILE = "votos_safara_historial.xlsx"
CONFESIONARIO_FILE = "confesionario_safara.xlsx"
ACTUACIONES_FILE = "actuaciones_safara.xlsx"
AUDITORIA_FILE = "auditoria_safara.log"

FECHA_FUNDACION = datetime.date(2023, 4, 23)

hoy_m = datetime.datetime.now(ZoneInfo("Europe/Madrid")).date()
ciclo_actual = obtener_ciclo_semanal_actual()


_google_storage = None
_google_storage_error = ""
_supabase_storage = None
_supabase_storage_error = ""
_google_maintenance_future = None


def version_backend_supabase():
  """Cambia la clave de caché si se publica una nueva conexión compatible.

  Streamlit reutiliza recursos entre recargas para dar rapidez. La identidad se
  calcula con el archivo del adaptador, de modo que una mejora de Supabase no
  puede dejar en memoria una instancia anterior sin sus métodos nuevos.
  """
  try:
    source = os.path.join(os.path.dirname(__file__), "safara_supabase_storage.py")
    # La hora de modificación puede variar incluso en cambios solo visuales.
    # El contenido identifica el adaptador sin abrir otro pool innecesario.
    with open(source, "rb") as archivo:
      return hashlib.sha256(archivo.read()).hexdigest()
  except OSError:
    return "supabase-safe-v1"


@st.cache_resource(show_spinner=False)
def crear_almacenamiento_supabase_compartido(database_url, backend_version):
  """Reutiliza un grupo pequeño de conexiones para todas las sesiones activas."""
  del backend_version  # Fuerza una instancia nueva y compatible tras cada despliegue relevante.
  return SupabaseSafaraStorage(SupabaseStorageConfig(database_url))


def obtener_almacenamiento_google():
  """Devuelve el almacén autorizado, priorizando Supabase para datos transaccionales."""
  global _google_storage, _google_storage_error, _supabase_storage, _supabase_storage_error
  if supabase_storage_enabled(st.secrets):
    if _supabase_storage is not None:
      return _supabase_storage
    if _supabase_storage_error:
      return None
    try:
      config = SupabaseStorageConfig.from_secrets(st.secrets)
      _supabase_storage = crear_almacenamiento_supabase_compartido(
          config.database_url, version_backend_supabase()
      )
      return _supabase_storage
    except SupabaseStorageConfigurationError as error:
      _supabase_storage_error = str(error)
      return None
  return obtener_almacenamiento_drive()


def obtener_almacenamiento_drive():
  """Devuelve Google Drive únicamente para justificantes; nunca para datos críticos."""
  global _google_storage, _google_storage_error
  if not google_storage_enabled(st.secrets):
    return None
  if _google_storage is not None:
    return _google_storage
  if _google_storage_error:
    return None
  try:
    credenciales_drive = None
    try:
      oauth_config = GoogleDriveOAuthConfig.from_secrets(st.secrets)
    except GoogleDriveOAuthConfigurationError as error:
      if "safara_google_drive_oauth" in st.secrets:
        _google_storage_error = str(error)
        return None
    else:
      if not supabase_storage_enabled(st.secrets):
        _google_storage_error = (
            "La autorización de Drive necesita la base segura de pruebas activa."
        )
        return None
      database = obtener_almacenamiento_google()
      if not usar_almacenamiento_supabase(database):
        _google_storage_error = (
            "La autorización de Drive necesita la base segura de pruebas activa."
        )
        return None
      autorizacion_drive = database.obtener_autorizacion_google_drive()
      token_cifrado = autorizacion_drive.get("token_cifrado", "")
      carpeta_id = autorizacion_drive.get("carpeta_id", "")
      if not token_cifrado:
        _google_storage_error = (
            "Google Drive aún no ha sido autorizado por una persona administradora."
        )
        return None
      if not carpeta_id:
        _google_storage_error = (
            "La autorización de Google Drive debe completarse de nuevo para preparar la carpeta segura."
        )
        return None
      credenciales_drive = credentials_from_encrypted_token(oauth_config, token_cifrado)

    _google_storage = GoogleSafaraStorage(
        GoogleStorageConfig.from_secrets(st.secrets), drive_credentials=credenciales_drive,
        receipts_folder_id=carpeta_id if credenciales_drive else None,
    )
    # Las pestañas antiguas solo pertenecen al modo legado de Google como
    # almacenamiento. Con Supabase activo, Sheets recibe exclusivamente el
    # informe reducido y seguro definido por la integración de mantenimiento.
    if not supabase_storage_enabled(st.secrets):
      _google_storage.ensure_schema()
    return _google_storage
  except (StorageConfigurationError, GoogleDriveOAuthOperationError,
          SupabaseStorageOperationError) as error:
    _google_storage_error = str(error)
    return None


def reiniciar_almacenamiento_drive():
  """Fuerza a que el siguiente uso adopte una nueva autorización ya guardada."""
  global _google_storage, _google_storage_error
  _google_storage = None
  _google_storage_error = ""


def usar_almacenamiento_google():
  """Indica que hay persistencia remota autorizada y evita archivos efímeros."""
  return supabase_storage_enabled(st.secrets) or google_storage_enabled(st.secrets)


def sincronizacion_google_habilitada():
  """Activa la sincronización heredada únicamente sin Supabase."""
  return not supabase_storage_enabled(st.secrets) and google_storage_enabled(st.secrets)


def usar_almacenamiento_supabase(storage=None):
  candidato = storage if storage is not None else obtener_almacenamiento_google()
  # Streamlit puede conservar recursos entre despliegues. El nombre estable
  # evita que una instancia válida de la versión anterior se confunda con
  # Google por cambiar la identidad interna de la clase Python.
  return getattr(candidato.__class__, "__name__", "") == "SupabaseSafaraStorage"


def diagnostico_supabase_para_administracion():
  """Devuelve un estado seguro y concreto, sin revelar ningún secreto."""
  if not supabase_storage_enabled(st.secrets):
    return None, (
        "Supabase no está activado en los secretos de esta aplicación de pruebas. "
        "No se iniciará Google Drive ni se usarán rutas antiguas."
    )
  almacenamiento = obtener_almacenamiento_google()
  if not usar_almacenamiento_supabase(almacenamiento):
    return None, _supabase_storage_error or (
        "La conexión privada de Supabase no se ha podido preparar."
    )
  try:
    almacenamiento.verificar_conexion_segura()
  except SupabaseStorageAuthenticationError:
    return None, "La contraseña privada de Supabase no coincide con la conexión guardada."
  except SupabaseStorageOperationError:
    return None, "No se puede contactar ahora con la base segura de Supabase."
  return almacenamiento, ""


@st.cache_resource(show_spinner=False)
def obtener_ejecutor_correo_gastos():
  return ThreadPoolExecutor(max_workers=2, thread_name_prefix="safara-correo-gastos")


def programar_aviso_gasto(database, gasto_id):
  try:
    config = CorreoGastosConfig.from_secrets(st.secrets)
    if config is None:
      return False
    obtener_ejecutor_correo_gastos().submit(enviar_aviso_gasto, database, config, gasto_id)
    return True
  except (AttributeError, TypeError, ValueError, RuntimeError):
    return False


@st.cache_resource(show_spinner=False)
def obtener_ejecutor_avisos_altas():
  return ThreadPoolExecutor(max_workers=1, thread_name_prefix="safara-correo-altas")


def programar_avisos_altas(database, bienvenida=False):
  try:
    config = CorreoGastosConfig.from_secrets(st.secrets)
    if config is not None:
      enviar = altas_safara.enviar_avisos_bienvenida if bienvenida else altas_safara.enviar_avisos_altas
      obtener_ejecutor_avisos_altas().submit(enviar, database, config)
  except (AttributeError, TypeError, ValueError, RuntimeError):
    # La solicitud ya está guardada y se reintentará desde la bandeja de altas.
    pass


@st.cache_resource(show_spinner=False)
def obtener_gestor_avisos_operativos_v3(version):
  # Streamlit puede conservar el recurso anterior al actualizar el repositorio.
  import importlib
  import safara_avisos_bolos as avisos_bolos
  if getattr(avisos_bolos, "VERSION_AVISOS_BOLOS", None) != version:
    importlib.reload(avisos_bolos)
    importlib.reload(operativa)
  elif getattr(operativa, "VERSION_GESTOR_AVISOS", None) != version:
    importlib.reload(operativa)
  return operativa.GestorAvisos()


def programar_avisos_operativos(forzar=False):
  """Procesa avisos en segundo plano; recordatorios a partir de las 09:00."""
  try:
    config = CorreoGastosConfig.from_secrets(st.secrets)
    database = almacenamiento_sesiones_navegador()
    if config is not None and database is not None:
      obtener_gestor_avisos_operativos_v3("2026-12-24-v3").programar(database, config, forzar=forzar)
  except (AttributeError, TypeError, ValueError, RuntimeError):
    pass


@st.cache_resource(show_spinner=False)
def obtener_ejecutor_mantenimiento_google():
  """Mantiene las copias de consulta fuera del recorrido de la persona usuaria."""
  return ThreadPoolExecutor(max_workers=1, thread_name_prefix="safara-google")


def ejecutar_mantenimiento_google_configurado(
    database, google_config, oauth_config, forzar_justificantes=False
):
  """Prepara Google fuera del recorrido de la persona usuaria."""
  try:
    credenciales_drive = None
    carpeta_id = None
    if oauth_config is not None:
      autorizacion = database.obtener_autorizacion_google_drive()
      token_cifrado = str(autorizacion.get("token_cifrado") or "")
      carpeta_id = str(autorizacion.get("carpeta_id") or "")
      if not token_cifrado or not carpeta_id:
        return False
      credenciales_drive = credentials_from_encrypted_token(oauth_config, token_cifrado)
    google = GoogleSafaraStorage(
        google_config,
        drive_credentials=credenciales_drive,
        receipts_folder_id=carpeta_id,
    )
    return run_google_maintenance(
        database, google, forzar_justificantes=forzar_justificantes
    )
  except Exception:
    return False


def actualizar_informes_y_copias_en_segundo_plano(forzar_justificantes=False):
  """Programa Google como copia de consulta sin frenar ninguna pantalla."""
  global _google_maintenance_future
  if not supabase_storage_enabled(st.secrets):
    return False
  try:
    # Una única tarea por proceso evita carreras y duplicados. Supabase conserva
    # el bloqueo transaccional como segunda capa cuando hay varias sesiones.
    if _google_maintenance_future and not _google_maintenance_future.done():
      return True
    database = obtener_almacenamiento_google()
    if not usar_almacenamiento_supabase(database):
      return False
    if not google_storage_enabled(st.secrets):
      return False
    google_config = GoogleStorageConfig.from_secrets(st.secrets)
    try:
      oauth_config = GoogleDriveOAuthConfig.from_secrets(st.secrets)
    except GoogleDriveOAuthConfigurationError:
      oauth_config = None
    _google_maintenance_future = obtener_ejecutor_mantenimiento_google().submit(
        ejecutar_mantenimiento_google_configurado,
        database,
        google_config,
        oauth_config,
        bool(forzar_justificantes),
    )
    return True
  except Exception:
    # La operación principal ya se confirmó en Supabase. Google se reintenta
    # en la siguiente acción autorizada sin mostrar un error técnico al grupo.
    return False


def reintentar_justificantes_pendientes_sin_interrumpir(database):
  """Programa un reintento en segundo plano, sin bloquear Administración."""
  if not usar_almacenamiento_supabase(database):
    return False
  return actualizar_informes_y_copias_en_segundo_plano(forzar_justificantes=True)


# Los informes se actualizan al terminar acciones que cambian datos. El bloqueo
# temporal de Supabase evita que varias personas lancen la misma copia a la vez.


def reiniciar_estado_si_cambia_backend():
  """Evita reutilizar en la sesión datos de un almacenamiento anterior."""
  if supabase_storage_enabled(st.secrets):
    backend_actual = "supabase"
  elif google_storage_enabled(st.secrets):
    backend_actual = "google"
  else:
    backend_actual = "local"

  if st.session_state.get("_safara_backend_persistencia") == backend_actual:
    return

  for clave in (
      "votos_historial",
      "_ultima_lectura_votos",
      "actuaciones",
      "confesionario_mensajes",
      "gastos",
      "saldo_caja",
      "_finanzas_cargadas",
      "usuarios_registrados",
      "invitaciones",
      "invitaciones_cargadas",
      "usuario_autenticado",
      "ultimo_acceso",
      "fallos_acceso",
      "bloqueado_hasta",
      "mostrar_recuperacion",
  ):
    st.session_state.pop(clave, None)
  st.session_state["_safara_backend_persistencia"] = backend_actual


reiniciar_estado_si_cambia_backend()

# Streamlit reinicia session_state al refrescar. Un componente mínimo conserva
# solo un token opaco en la pestaña del navegador; Supabase decide si sigue vivo.
accion_sesion_navegador = st.session_state.get("_accion_sesion_navegador", "")
token_sesion_pendiente = st.session_state.get("_token_sesion_pendiente", "")
estado_sesion_navegador = session_bridge(
    key="safara_browser_session",
    data={
        "action": accion_sesion_navegador,
        "token": token_sesion_pendiente,
    },
    on_session_token_change=lambda: None,
)
token_sesion_navegador = getattr(
    estado_sesion_navegador, "session_token", ""
) or ""
if not session_token_hash(token_sesion_navegador):
  token_sesion_navegador = ""
if (
    accion_sesion_navegador == "set"
    and token_sesion_navegador == token_sesion_pendiente
) or (accion_sesion_navegador == "clear" and not token_sesion_navegador):
  st.session_state.pop("_accion_sesion_navegador", None)
  st.session_state.pop("_token_sesion_pendiente", None)

destino_recordatorio = st.session_state.pop("_destino_recordatorio_safara", "")
if destino_recordatorio:
  st.session_state.seccion_principal_safara = destino_recordatorio

# La navegación se conoce antes de cargar datos remotos. Así el primer acceso
# solo prepara la sección de inicio y nunca toda la aplicación.
if (
    st.session_state.get("usuario_autenticado")
    and "seccion_principal_safara" not in st.session_state
):
  st.session_state.seccion_principal_safara = "Nuestras Movidas"


def usuario_autenticado_en_sesion():
  """Evita cargar módulos de trabajo antes de que exista una sesión válida."""
  return bool(st.session_state.get("usuario_autenticado"))


def guardar_excel_atomico(dataframe, destino):
  """Evita dejar un Excel incompleto si la escritura se interrumpe."""
  temporal = f"{destino}.tmp.xlsx"
  try:
    dataframe.to_excel(temporal, index=False)
    os.replace(temporal, destino)
    return True
  except Exception:
    try:
      if os.path.exists(temporal):
        os.remove(temporal)
    except OSError:
      pass
    return False


def guardar_texto_atomico(texto, destino):
  temporal = f"{destino}.tmp"
  try:
    with open(temporal, "w", encoding="utf-8") as archivo:
      archivo.write(str(texto))
    os.replace(temporal, destino)
    return True
  except OSError:
    try:
      if os.path.exists(temporal):
        os.remove(temporal)
    except OSError:
      pass
    return False


def _registrar_auditoria_directa(evento, usuario="", detalle=""):
  """Registra solo eventos técnicos; nunca secretos, contraseñas ni códigos."""
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if storage:
    marca_tiempo = datetime.datetime.now(ZoneInfo("Europe/Madrid")).isoformat()
    storage.append_audit(str(evento), str(usuario), str(detalle), marca_tiempo)
    return
  try:
    marca_tiempo = datetime.datetime.now(ZoneInfo("Europe/Madrid")).isoformat()
    linea = " | ".join(
        [marca_tiempo, str(evento), str(usuario), str(detalle).replace("\n", " ")]
    )
    with open(AUDITORIA_FILE, "a", encoding="utf-8") as archivo:
      archivo.write(linea + "\n")
  except OSError:
    pass


@st.cache_resource(show_spinner=False)
def obtener_ejecutor_auditoria():
  """Evita que los eventos administrativos retrasen el acceso de una persona."""
  return ThreadPoolExecutor(max_workers=1, thread_name_prefix="safara-auditoria")


def registrar_auditoria_en_segundo_plano(evento, usuario="", detalle=""):
  """Agenda auditoría no crítica para la respuesta visual, sin perder seguridad."""
  obtener_ejecutor_auditoria().submit(
      _registrar_auditoria_directa, evento, usuario, detalle
  )


def registrar_auditoria(evento, usuario="", detalle=""):
  """Compatibilidad: ningún clic de la aplicación espera a la auditoría."""
  registrar_auditoria_en_segundo_plano(evento, usuario, detalle)


VOTE_COLUMNS = ["encuesta_id", "ciclo_id", "usuario_id", "respuesta", "actualizado_en"]
VOTE_COALESCE_SECONDS = 1


def ciclos_semanales_de_voto():
  ciclo = informacion_ensayo()["ciclo_id"]
  return ciclo, ciclo


def ciclo_de_encuesta(encuesta_id):
  if str(encuesta_id).startswith("bolo_"):
    return "BOLO_PERMANENTE"
  if str(encuesta_id).startswith("extra_"):
    return "EXTRAORDINARIO"
  ciclo_ensayo, ciclo_cena = ciclos_semanales_de_voto()
  return ciclo_ensayo if encuesta_id == "ensayo_proximo" else ciclo_cena


@st.cache_data(ttl=15, show_spinner=False, max_entries=1)
def cargar_votos_remotos(_storage, ciclo_ensayo, ciclo_cena):
  """Comparte los votos de los ciclos visibles entre sesiones."""
  if usar_almacenamiento_supabase(_storage):
    return _storage.leer_votos_visibles(ciclo_ensayo, ciclo_cena)
  return _storage.read_records("Votos")


@st.cache_data(ttl=15, show_spinner=False, max_entries=1)
def cargar_puntuacion_asistencia_remota(_storage):
  """Comparte una lectura segura de puntos sin retrasar la pantalla.

  La puntuación es informativa: una incidencia breve de conexión no puede
  romper la página principal ni impedir que se vote. En tal caso se devuelve
  un estado neutro y el llamador conserva la última lectura válida.
  """
  try:
    return {"disponible": True, "puntos": consultar_puntuacion_asistencia(_storage)}
  except Exception:
    # La excepción queda contenida dentro de la caché de Streamlit. No se
    # expone información técnica y la siguiente lectura se reintentará pronto.
    return {"disponible": False, "puntos": []}


def recargar_votos_sin_bloquear():
  """Los fragmentos de una misma página comparten la última lectura válida."""
  ciclos = ciclos_semanales_de_voto()
  ultima_lectura = st.session_state.get("_ultima_lectura_votos")
  if ultima_lectura and ultima_lectura[0] == ciclos:
    if time.monotonic() - ultima_lectura[1] < VOTE_COALESCE_SECONDS:
      return ultima_lectura[2]

  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if not storage:
    return False
  try:
    registros = cargar_votos_remotos(storage, *ciclos)
  except (StorageOperationError, SupabaseStorageOperationError):
    st.session_state["_ultima_lectura_votos"] = (ciclos, time.monotonic(), False)
    return False
  st.session_state.votos_historial = pd.DataFrame(registros, columns=VOTE_COLUMNS)
  st.session_state["_ultima_lectura_votos"] = (ciclos, time.monotonic(), True)
  return True


def invalidar_votos_compartidos():
  """Hace visibles inmediatamente los votos y puntuaciones actualizados."""
  cargar_votos_remotos.clear()
  cargar_puntuacion_asistencia_remota.clear()


# --- INICIALIZACIÓN DE VOTOS ---
# Los datos de trabajo no son necesarios para identificar a una persona. Cargarlos
# antes del acceso multiplicaba consultas y mostraba fallos de infraestructura en
# la pantalla pública. Se inicializan en el primer rerun posterior al acceso.
if (
    "votos_historial" not in st.session_state
    and usuario_autenticado_en_sesion()
    and st.session_state.get("seccion_principal_safara") in {"Nuestras Movidas", "Agenda & Bolos"}
):
  st.session_state.votos_historial = pd.DataFrame(columns=VOTE_COLUMNS)
  if usar_almacenamiento_google():
    recargar_votos_sin_bloquear()
  elif os.path.exists(VOTOS_PERSIST_FILE):
    try:
      st.session_state.votos_historial = pd.read_excel(VOTOS_PERSIST_FILE)
    except (OSError, ValueError):
      pass


def guardar_votos_persistentes():
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if storage:
    if usar_almacenamiento_supabase(storage):
      return True
    try:
      storage.replace_records("Votos", st.session_state.votos_historial.to_dict(orient="records"))
      return True
    except (StorageOperationError, SupabaseStorageOperationError):
      st.error("No se han podido guardar los votos. Inténtalo de nuevo.")
      registrar_auditoria("error_guardado_votos")
      return False
  if usar_almacenamiento_google():
    st.error("La conexión segura con Google aún no está lista. No se han guardado los votos.")
    return False
  if not guardar_excel_atomico(st.session_state.votos_historial, VOTOS_PERSIST_FILE):
    st.error("No se han podido guardar los votos. Inténtalo de nuevo.")
    registrar_auditoria("error_guardado_votos")
    return False
  return True


# --- FUNCIONES DE SINCRONIZACIÓN Y GESTIÓN CON GOOGLE SHEETS (NUBE) ---
def sincronizar_bolo_en_sheets(titulo, fecha_obj, hora_str, lugar_str, estado_str):
  if usar_almacenamiento_google():
    # Las actuaciones ya se guardan completas en la pestaña de pruebas propia.
    return 1 if obtener_almacenamiento_google() else None
  try:
    if sincronizacion_google_habilitada() and "gcp_service_account" in st.secrets:
      import gspread
      from google.oauth2.service_account import Credentials

      scopes = [
          "https://www.googleapis.com/auth/spreadsheets",
          "https://www.googleapis.com/auth/drive",
      ]
      credentials = Credentials.from_service_account_info(
          st.secrets["gcp_service_account"], scopes=scopes
      )
      client = gspread.authorize(credentials)
      sheet = client.open_by_key(
          "16uviY0tWNPcMKgtnPHA5N5AneW8nquD5A-6Nst-egRM"
      ).worksheet("ACTUACIONES 2026")

      # Determinar la siguiente columna libre al final (basado en la Fila 3 UBICACION)
      fila3 = sheet.row_values(3)
      next_col = len(fila3) + 1
      if next_col < 3:
        next_col = 3

      f_str = (
          fecha_obj.strftime("%d/%m/%Y")
          if isinstance(fecha_obj, datetime.date)
          else str(fecha_obj)
      )

      # Escribir los datos en la nueva columna al final
      sheet.update_cell(2, next_col, estado_str)
      sheet.update_cell(3, next_col, titulo)
      sheet.update_cell(4, next_col, f_str)
      sheet.update_cell(5, next_col, hora_str if hora_str else "19:00h")

      # Inicializar las celdas de los socios (filas 6 en adelante) con '?'
      col_b = sheet.col_values(2)
      for r_idx in range(6, len(col_b) + 1):
        try:
          sheet.update_cell(r_idx, next_col, "?")
        except:
          pass

      return next_col
    return None
  except Exception as e:
    st.error(f"Error al sincronizar con Google Sheets: {e}")
    return None


def cambiar_estado_bolo_en_sheets(sheet_col, nuevo_estado):
  if usar_almacenamiento_google():
    return
  try:
    if sincronizacion_google_habilitada() and "gcp_service_account" in st.secrets and sheet_col:
      import gspread
      from google.oauth2.service_account import Credentials

      scopes = [
          "https://www.googleapis.com/auth/spreadsheets",
          "https://www.googleapis.com/auth/drive",
      ]
      credentials = Credentials.from_service_account_info(
          st.secrets["gcp_service_account"], scopes=scopes
      )
      client = gspread.authorize(credentials)
      sheet = client.open_by_key(
          "16uviY0tWNPcMKgtnPHA5N5AneW8nquD5A-6Nst-egRM"
      ).worksheet("ACTUACIONES 2026")

      sheet.update_cell(2, sheet_col, nuevo_estado)
  except Exception as e:
    st.error(f"Error actualizando estado en Google Sheets: {e}")


def eliminar_bolo_en_sheets(sheet_col):
  if usar_almacenamiento_google():
    return
  try:
    if sincronizacion_google_habilitada() and "gcp_service_account" in st.secrets and sheet_col:
      import gspread
      from google.oauth2.service_account import Credentials

      scopes = [
          "https://www.googleapis.com/auth/spreadsheets",
          "https://www.googleapis.com/auth/drive",
      ]
      credentials = Credentials.from_service_account_info(
          st.secrets["gcp_service_account"], scopes=scopes
      )
      client = gspread.authorize(credentials)
      sheet = client.open_by_key(
          "16uviY0tWNPcMKgtnPHA5N5AneW8nquD5A-6Nst-egRM"
      ).worksheet("ACTUACIONES 2026")

      for r in range(2, 50):
        try:
          sheet.update_cell(r, sheet_col, "")
        except:
          pass
  except Exception as e:
    st.error(f"Error eliminando actuación en Google Sheets: {e}")


def registrar_voto_en_sheets_cloud(encuesta_id, usuario_id, respuesta):
  if usar_almacenamiento_google():
    return
  try:
    if sincronizacion_google_habilitada() and "gcp_service_account" in st.secrets and str(encuesta_id).startswith(
        "bolo_"
    ):
      import gspread
      from google.oauth2.service_account import Credentials

      scopes = [
          "https://www.googleapis.com/auth/spreadsheets",
          "https://www.googleapis.com/auth/drive",
      ]
      credentials = Credentials.from_service_account_info(
          st.secrets["gcp_service_account"], scopes=scopes
      )
      client = gspread.authorize(credentials)
      sheet = client.open_by_key(
          "16uviY0tWNPcMKgtnPHA5N5AneW8nquD5A-6Nst-egRM"
      ).worksheet("ACTUACIONES 2026")

      bolo_id = int(str(encuesta_id).split("_")[1])
      target_col = None
      for a in st.session_state.get("actuaciones", []):
        if a.get("id") == bolo_id:
          target_col = a.get("sheet_col")
          break

      if not target_col:
        target_col = bolo_id + 2

      col_b_values = sheet.col_values(2)
      user_row = None
      for idx, val in enumerate(col_b_values):
        if val.strip().lower() == str(usuario_id).strip().lower():
          user_row = idx + 1
          break

      if not user_row:
        next_row = len(col_b_values) + 1
        if next_row < 6:
          next_row = 6
        sheet.update_cell(next_row, 2, str(usuario_id))
        user_row = next_row

      sheet.update_cell(user_row, target_col, str(respuesta))
  except Exception as e:
    st.error(f"Error registrando voto en Google Sheets: {e}")


def registrar_voto_backend(encuesta_id, usuario_id, respuesta, ciclo_esperado=None):
  """Confirma el voto y protege el ciclo incluso con una pestaña antigua abierta."""
  ciclo_target = ciclo_de_encuesta(encuesta_id)
  if encuesta_id in {"ensayo_proximo", "cena_proxima"}:
    ensayo = resolver_ensayo_actual()
    ciclo_target = ensayo["ciclo_id"]
    if not ensayo.get("plan_disponible", True):
      return "No se ha podido comprobar el horario. Inténtalo de nuevo."
    if ensayo.get("pausado"):
      return "Esta semana está marcada como pausa de ensayo."
    if not ensayo["votacion_abierta"] or (ciclo_esperado and ciclo_esperado != ciclo_target):
      return "Esta votación está cerrada. Las dos se abren el lunes a las 08:00."

  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  usar_supabase = usar_almacenamiento_supabase(storage)
  if usar_supabase:
    try:
      storage.guardar_voto(str(encuesta_id), str(ciclo_target), str(usuario_id), respuesta)
    except SupabaseStorageOperationError as error:
      mensaje_seguro = str(error)
      if mensaje_seguro == "Esta semana está marcada como pausa de ensayo.":
        st.session_state.pop("_plan_ensayo_actual_cache", None)
        st.session_state.pop("_plan_ensayo_proximo_cache", None)
      if mensaje_seguro in (
          "Esta semana está marcada como pausa de ensayo.", "Esta votación está cerrada.",
          "Tu asistencia está confirmada. Contacta con Administración si necesitas darte de baja.",
          "Administración ha registrado tu baja de esta actuación.", "Esta actuación no está disponible.",
          "La encuesta extraordinaria no está abierta.",
      ):
        return mensaje_seguro
      return "No se ha podido guardar tu respuesta. Inténtalo de nuevo."

  df = st.session_state.get("votos_historial")
  if df is None:
    df = pd.DataFrame(columns=VOTE_COLUMNS)
  votos_anteriores = df.copy(deep=True) if not usar_supabase else None
  cond = (
      (df["encuesta_id"] == str(encuesta_id))
      & (df["ciclo_id"] == str(ciclo_target))
      & (df["usuario_id"] == str(usuario_id))
  )
  ahora_str = datetime.datetime.now(ZoneInfo("Europe/Madrid")).strftime(
      "%Y-%m-%d %H:%M:%S"
  )
  if cond.any():
    df.loc[cond, "respuesta"] = respuesta
    df.loc[cond, "actualizado_en"] = ahora_str
  else:
    nuevo_reg = pd.DataFrame([{
        "encuesta_id": str(encuesta_id),
        "ciclo_id": str(ciclo_target),
        "usuario_id": str(usuario_id),
        "respuesta": respuesta,
        "actualizado_en": ahora_str,
    }])
    df = pd.concat([df, nuevo_reg], ignore_index=True)
  st.session_state.votos_historial = df

  if not usar_supabase and not guardar_votos_persistentes():
    st.session_state.votos_historial = votos_anteriores
    return "No se ha podido guardar tu respuesta. Inténtalo de nuevo."
  invalidar_votos_compartidos()
  if str(encuesta_id).startswith("bolo_"):
    cargar_bolos_compartidos.clear()
    programar_avisos_operativos(forzar=True)
  registrar_voto_en_sheets_cloud(encuesta_id, usuario_id, respuesta)
  registrar_auditoria("voto_actualizado", usuario_id, encuesta_id)
  actualizar_informes_y_copias_en_segundo_plano()
  return None


def procesar_voto_encuesta(encuesta_id, usuario_id, clave, respuesta, ciclo_esperado):
  if st.session_state.get("usuario_autenticado") != usuario_id:
    return
  st.session_state.pop(f"_confirmar_bolo_{clave}", None)
  error = registrar_voto_backend(encuesta_id, usuario_id, respuesta, ciclo_esperado)
  st.session_state[f"_resultado_voto_{clave}"] = (
      (error, True) if error else ("Respuesta guardada.", False)
  )


def obtener_voto_usuario(encuesta_id, usuario_id):
  ciclo_target = ciclo_de_encuesta(encuesta_id)
  df = st.session_state.get("votos_historial")
  if df is None or df.empty:
    return None
  res = df[
      (df["encuesta_id"] == str(encuesta_id))
      & (df["ciclo_id"] == str(ciclo_target))
      & (df["usuario_id"] == str(usuario_id))
  ]
  if not res.empty:
    return res.iloc[0]["respuesta"]
  return None


def obtener_todos_votos_encuesta(encuesta_id):
  ciclo_target = ciclo_de_encuesta(encuesta_id)
  # Un retorno externo (OAuth) puede reconstruir la sesión en un rerun. Este
  # acceso defensivo garantiza que una encuesta vacía nunca derribe el panel.
  df = st.session_state.get("votos_historial")
  if df is None or df.empty:
    return pd.DataFrame()
  return df[
      (df["encuesta_id"] == str(encuesta_id))
      & (df["ciclo_id"] == str(ciclo_target))
  ]


def mostrar_confirmados_por_instrumento(confirmados):
  grupos = agrupar_por_instrumento(
      confirmados, st.session_state.usuarios_registrados
  )
  elementos = []
  alias = nombres_visibles(st.session_state.usuarios_registrados)
  for instrumento, personas in grupos.items():
    nombres = ", ".join(escapar_html(alias.get(persona, str(persona).split()[0])) for persona in personas)
    clase = "instrument-item" if personas else "instrument-item instrument-item-empty"
    elementos.append(
        f'<span class="{clase}"><strong>{escapar_html(instrumento)}</strong> '
        f'<b>{len(personas)}</b>{" · " + nombres if nombres else ""}</span>'
    )
  st.markdown(
      '<div class="instrument-heading">Confirmaciones por instrumento</div>'
      '<div class="instrument-summary">' + "".join(elementos) + '</div>',
      unsafe_allow_html=True,
  )


def resumen_nombres_respuestas_bolo(usuarios, registros):
  """Lista de nombres de pila de ausencias y pendientes, sin agrupar instrumentos."""
  respuestas = {str(fila.get("usuario_id")): str(fila.get("respuesta")) for fila in registros}
  alias = nombres_visibles(usuarios)
  ausentes = []
  pendientes = []
  for nombre in usuarios:
    respuesta = respuestas.get(nombre)
    etiqueta = alias.get(nombre, str(nombre).split()[0])
    if respuesta in {"NO", "BAJA_ADMIN"}:
      ausentes.append(etiqueta)
    elif respuesta != "SI":
      pendientes.append(etiqueta)
  return sorted(ausentes, key=str.casefold), sorted(pendientes, key=str.casefold)


def mostrar_ausentes_y_pendientes_bolo(usuarios, registros):
  if not usuarios:
    return
  ausentes, pendientes = resumen_nombres_respuestas_bolo(usuarios, registros)
  texto_ausentes = "1 Safarer no puede asistir" if len(ausentes) == 1 else f"{len(ausentes)} Safarers no pueden asistir"
  texto_pendientes = "1 Safarer pendiente de responder" if len(pendientes) == 1 else f"{len(pendientes)} Safarers pendientes de responder"
  st.caption(f"🔴 {texto_ausentes}" + (f" · {', '.join(ausentes)}" if ausentes else ""))
  st.caption(f"🟠 {texto_pendientes}" + (f" · {', '.join(pendientes)}" if pendientes else ""))


@st.fragment(run_every="15s")
def render_control_encuesta_en_vivo(encuesta_id, usuario_id, clave):
  """Mantiene los controles táctiles y su posición al actualizar la selección."""
  resultado = st.session_state.pop(f"_resultado_voto_{clave}", None)
  ultima_lectura = st.session_state.get("_ultima_lectura_votos")
  lectura_valida = bool(ultima_lectura and ultima_lectura[2])
  if resultado is None:
    lectura_valida = recargar_votos_sin_bloquear()
  if not usar_almacenamiento_google():
    lectura_valida = "votos_historial" in st.session_state
  respuesta_actual = obtener_voto_usuario(encuesta_id, usuario_id)
  respuesta_visual = respuesta_actual if respuesta_actual in {"SI", "NO"} else ""
  mensaje, hubo_error = resultado or ("", False)
  ciclo_visible = ciclo_de_encuesta(encuesta_id)
  es_bolo = str(encuesta_id).startswith("bolo_")
  bloqueado = es_bolo and respuesta_actual in {"SI", "BAJA_ADMIN"}
  with st.container(key=f"vote_control_{clave}"):
    voto_si, voto_no = st.columns(2)
    if es_bolo:
      voto_si.button(
          "A tope, se le da", key=f"vote_positive_{clave}", type="secondary",
          use_container_width=False, disabled=bloqueado,
          on_click=lambda: st.session_state.update({f"_confirmar_bolo_{clave}": True}),
      )
    else:
      voto_si.button(
          "A tope, se le da", key=f"vote_positive_{clave}", type="secondary",
          use_container_width=False, on_click=procesar_voto_encuesta,
          args=(encuesta_id, usuario_id, clave, "SI", ciclo_visible),
      )
    voto_no.button(
        "No puedo, tengo lío",
        key=f"vote_negative_{clave}",
        type="secondary", disabled=bloqueado,
        use_container_width=False,
        on_click=procesar_voto_encuesta,
        args=(encuesta_id, usuario_id, clave, "NO", ciclo_visible),
    )
    if bloqueado:
      st.session_state.pop(f"_confirmar_bolo_{clave}", None)
      st.caption("Asistencia confirmada. Si no puedes acudir, contacta con Administración."
                 if respuesta_actual == "SI" else "Administración ha registrado tu baja.")
    elif es_bolo and st.session_state.get(f"_confirmar_bolo_{clave}"):
      st.info(operativa.COMPROMISO)
      c_si,c_no = st.columns(2)
      c_si.button("Confirmar asistencia", key=f"confirmacion_definitiva_{clave}",
                  on_click=procesar_voto_encuesta, args=(encuesta_id,usuario_id,clave,"SI",ciclo_visible))
      c_no.button("Volver", key=f"cancelar_confirmacion_{clave}",
                  on_click=lambda: st.session_state.pop(f"_confirmar_bolo_{clave}",None))
    st.markdown(
        f'<p class="safara-vote-feedback" role="status" '
        f'data-safara-vote="{respuesta_visual}" data-error="{str(hubo_error).lower()}">'
        f'{escapar_html(mensaje)}</p>',
        unsafe_allow_html=True,
    )

  df_votos = obtener_todos_votos_encuesta(encuesta_id)
  personas = df_votos.loc[df_votos["respuesta"].eq("SI"), "usuario_id"] if not df_votos.empty else []
  confirmados = len(personas)
  if encuesta_id == "cena_proxima":
    st.caption(f"🟢 {confirmados} Safarers confirmados para cena")
  elif str(encuesta_id).startswith("bolo_"):
    st.caption(f"🟢 {confirmados} Safarers confirmados para este bolo")
    mostrar_confirmados_por_instrumento(personas)
    if lectura_valida:
      usuarios_activos = cargar_usuarios_seguro()
      mostrar_ausentes_y_pendientes_bolo(usuarios_activos, df_votos.to_dict(orient="records"))
  elif str(encuesta_id).startswith("extra_"):
    st.caption(f"🟢 {confirmados} Safarers confirmados para este ensayo extraordinario")
    mostrar_confirmados_por_instrumento(personas)
  else:
    instrumentos = agrupar_por_instrumento(personas, st.session_state.usuarios_registrados)
    alcanzado = resultado_quorum(confirmados, len(instrumentos["Repenike"]), len(instrumentos["Caja"])) == "CONFIRMADO"
    estado = "Ensayo confirmado" if alcanzado else "Pendiente de quórum"
    st.caption(f"{estado} · {confirmados} Safarers confirmados")
    mostrar_confirmados_por_instrumento(personas)


def sincronizar_historial_ensayos():
  """Cierra por reloj los ensayos vencidos y devuelve el historial disponible."""
  ahora = datetime.datetime.now(ZoneInfo("Europe/Madrid"))
  ciclo = informacion_ensayo(ahora)["ciclo_id"]
  cache = st.session_state.get("_historial_ensayos_cache")
  if (
      cache
      and cache.get("ciclo") == ciclo
      and ahora - cache.get("consultado_en", ahora) < datetime.timedelta(seconds=60)
  ):
    return cache.get("historial", [])
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if not usar_almacenamiento_supabase(storage):
    return []
  try:
    fecha_inicio = storage.fecha_primera_alta()
    for cierre in ciclos_que_deben_cerrarse():
      if fecha_inicio is None or cierre["fecha"] < fecha_inicio:
        continue
      storage.cerrar_ensayo_semanal(
          cierre["ciclo_id"],
          cierre["fecha"],
          cierre["hora_cierre"],
          cierre["ubicacion"],
          QUORUM_ENSAYO_MINIMO,
      )
    historial = storage.obtener_historial_ensayos()
    st.session_state["_historial_ensayos_cache"] = {
        "ciclo": ciclo, "consultado_en": ahora, "historial": historial,
    }
    return historial
  except SupabaseStorageOperationError:
    return []


def resolver_ensayo_actual(ahora=None, *, recordatorio=False):
  """La próxima sede se puede consultar durante el fin de semana sin fijarla."""
  actual = informacion_ensayo(ahora)
  ensayo = informacion_ensayo_visible(ahora) if recordatorio else actual
  futuro = ensayo["ciclo_id"] != actual["ciclo_id"]
  ensayo.update(pausado=False, motivo_pausa="", plan_disponible=True)
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if not usar_almacenamiento_supabase(storage):
    if usar_almacenamiento_google():
      ensayo.update(votacion_abierta=False, plan_disponible=False)
    return ensayo
  clave = "_plan_ensayo_proximo_cache" if futuro else "_plan_ensayo_actual_cache"
  try:
    cache = st.session_state.get(clave)
    instante = time.monotonic()
    if cache and cache["ciclo_id"] == ensayo["ciclo_id"] and instante - cache["consultado_en"] < 60:
      plan = cache["plan"]
    else:
      leer_plan = storage.prever_plan_ensayo if futuro else storage.obtener_o_crear_plan_ensayo
      plan = leer_plan(ensayo["ciclo_id"], ensayo["lunes"], ensayo["ubicacion_nombre"])
      st.session_state[clave] = {
          "ciclo_id": ensayo["ciclo_id"], "consultado_en": instante, "plan": plan,
      }
    ensayo["ubicacion_nombre"] = str(plan.get("ubicacion") or ensayo["ubicacion_nombre"])
    ensayo["pausado"] = str(plan.get("estado") or "ACTIVO") == "PAUSADO"
    ensayo["motivo_pausa"] = str(plan.get("motivo_pausa") or "")
    if ensayo["pausado"]:
      ensayo["votacion_abierta"] = False
  except SupabaseStorageOperationError:
    ensayo.update(votacion_abierta=False, plan_disponible=False)
  return ensayo


# --- PERSISTENCIA Y CARGA DE ACTUACIONES / BOLOS (CON GOOGLE SHEETS) ---
def guardar_actuaciones_excel():
  try:
    df_act = pd.DataFrame(st.session_state.actuaciones)
    if "fecha" in df_act.columns:
      df_act["fecha"] = df_act["fecha"].apply(
          lambda x: x.isoformat() if isinstance(x, datetime.date) else str(x)
      )
    storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
    if storage:
      if usar_almacenamiento_supabase(storage):
        return True
      storage.replace_records("Actuaciones", df_act.to_dict(orient="records"))
      return True
    if usar_almacenamiento_google():
      return False
    if not guardar_excel_atomico(df_act, ACTUACIONES_FILE):
      st.error("No se han podido guardar las actuaciones.")
      return False
    return True
  except Exception:
    st.error("No se han podido preparar las actuaciones para guardarlas.")
    return False


def cargar_actuaciones_desde_fuentes():
  acts = []
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if storage:
    try:
      acts = storage.read_records("Actuaciones")
      for actuacion in acts:
        try:
          actuacion["id"] = int(actuacion.get("id", 0))
        except (TypeError, ValueError):
          actuacion["id"] = 0
        try:
          actuacion["sheet_col"] = int(actuacion.get("sheet_col", 0))
        except (TypeError, ValueError):
          actuacion["sheet_col"] = actuacion["id"] + 2
        try:
          actuacion["fecha"] = datetime.date.fromisoformat(str(actuacion.get("fecha", "")))
        except ValueError:
          actuacion["fecha"] = hoy_m
      return [actuacion for actuacion in acts if actuacion.get("id")]
    except (StorageOperationError, SupabaseStorageOperationError):
      return []
  if usar_almacenamiento_google():
    return []
  try:
    if sincronizacion_google_habilitada() and "gcp_service_account" in st.secrets:
      import gspread
      from google.oauth2.service_account import Credentials

      scopes = [
          "https://www.googleapis.com/auth/spreadsheets",
          "https://www.googleapis.com/auth/drive",
      ]
      credentials = Credentials.from_service_account_info(
          st.secrets["gcp_service_account"], scopes=scopes
      )
      client = gspread.authorize(credentials)
      sheet = client.open_by_key(
          "16uviY0tWNPcMKgtnPHA5N5AneW8nquD5A-6Nst-egRM"
      ).worksheet("ACTUACIONES 2026")
      data = sheet.get_all_values()
      if len(data) >= 3:
        estado_row = data[0] if len(data) > 0 else []
        headers_row = data[1] if len(data) > 1 else data[0]
        fecha_row = data[2] if len(data) > 2 else []
        hora_row = data[3] if len(data) > 3 else []

        for col_idx in range(2, len(headers_row)):
          titulo_bolo = headers_row[col_idx].strip()
          if not titulo_bolo:
            continue
          f_str = fecha_row[col_idx].strip() if col_idx < len(fecha_row) else ""
          h_str = hora_row[col_idx].strip() if col_idx < len(hora_row) else ""
          e_str = (
              estado_row[col_idx].strip().upper()
              if col_idx < len(estado_row)
              else "CONFIRMADA"
          )

          match_f = re.search(r"\d{2}/\d{2}/\d{4}", f_str)
          fecha_obj = hoy_m
          if match_f:
            try:
              fecha_obj = datetime.datetime.strptime(
                  match_f.group(0), "%d/%m/%Y"
              ).date()
            except:
              pass

          acts.append({
              "id": col_idx - 1,
              "titulo": titulo_bolo,
              "fecha": fecha_obj,
              "hora": h_str if h_str else "19:00h",
              "lugar": "Pamplona / Navarra",
              "estado": e_str if e_str else "CONFIRMADA",
              "sheet_col": col_idx + 1,
          })
  except Exception:
    pass

  if not acts:
    if os.path.exists(ACTUACIONES_FILE):
      try:
        df_act = pd.read_excel(ACTUACIONES_FILE)
        list_acts = df_act.to_dict(orient="records")
        for a in list_acts:
          if isinstance(a.get("fecha"), str):
            try:
              a["fecha"] = datetime.date.fromisoformat(a["fecha"])
            except:
              pass
          if "sheet_col" not in a:
            a["sheet_col"] = a.get("id", 1) + 2
        acts = list_acts
      except:
        acts = []
    if not acts:
      acts = [
          {
              "id": 1,
              "titulo": "Halloween Ocasiones Especiales",
              "fecha": datetime.date(2026, 10, 31),
              "hora": "19:00h",
              "lugar": "Pamplona",
              "estado": "CONFIRMADA",
              "sheet_col": 3,
          },
          {
              "id": 2,
              "titulo": "Boda Amaia (Iruña Park)",
              "fecha": datetime.date(2026, 11, 7),
              "hora": "19:00h - 20:00h",
              "lugar": "Iruña Park, Pamplona",
              "estado": "CONFIRMADA",
              "sheet_col": 4,
          },
      ]
  return acts


@st.cache_data(ttl=15, show_spinner=False, max_entries=1)
def cargar_bolos_compartidos():
  return cargar_actuaciones_desde_fuentes()


# --- CONFESIONARIO PERSISTENTE ---
if (
    "confesionario_mensajes" not in st.session_state
    and usuario_autenticado_en_sesion()
    and st.session_state.get("seccion_principal_safara") == "Administración"
):
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if storage:
    try:
      st.session_state.confesionario_mensajes = storage.read_records("Confesionario")
    except (StorageOperationError, SupabaseStorageOperationError):
      st.session_state.confesionario_mensajes = []
  elif os.path.exists(CONFESIONARIO_FILE) and not usar_almacenamiento_google():
    try:
      df_conf = pd.read_excel(CONFESIONARIO_FILE)
      st.session_state.confesionario_mensajes = df_conf.to_dict(
          orient="records"
      )
    except:
      st.session_state.confesionario_mensajes = []
  else:
    st.session_state.confesionario_mensajes = []

# En la portada solo se necesita poder enviar una propuesta. La lectura del
# historial completo se reserva para Administración, donde realmente se
# consulta. Esto evita una descarga remota innecesaria justo al iniciar sesión.
if (
    "confesionario_mensajes" not in st.session_state
    and usuario_autenticado_en_sesion()
):
  st.session_state.confesionario_mensajes = []


def guardar_confesionario_excel():
  try:
    df_conf = pd.DataFrame(st.session_state.confesionario_mensajes)
    storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
    if storage:
      storage.replace_records("Confesionario", df_conf.to_dict(orient="records"))
      return True
    if usar_almacenamiento_google():
      return False
    if not guardar_excel_atomico(df_conf, CONFESIONARIO_FILE):
      st.error("No se ha podido guardar el mensaje.")
      return False
    return True
  except Exception:
    st.error("No se ha podido preparar el mensaje para guardarlo.")
    return False


COLUMNAS_GASTOS = [
    "Referencia", "ID", "Fecha", "Usuario", "Concepto", "Importe", "Fichero",
    "Reembolsado", "Enlace Ticket", "Drive File ID", "MIME Type",
]


def preparar_finanzas(clave_reintento):
  """Carga gastos y saldo juntos cuando la sección activa los necesita."""
  if st.session_state.get("_finanzas_cargadas") and {"gastos", "saldo_caja"}.issubset(st.session_state):
    return True

  try:
    if usar_almacenamiento_google():
      storage = obtener_almacenamiento_google()
      if storage is None:
        raise StorageOperationError("No se pudo obtener el almacenamiento financiero.")
      leer_finanzas = getattr(storage, "leer_caja_y_gastos", None) if usar_almacenamiento_supabase(storage) else None
      if leer_finanzas is not None:
        registros, caja = leer_finanzas()
      else:
        registros = storage.read_records("Gastos")
        caja = {item["clave"]: item["valor"] for item in storage.read_records("Caja")}
      gastos = pd.DataFrame(registros)
      saldo = float(caja["saldo_caja"])
    else:
      gastos = pd.read_excel(EXCEL_FILE) if os.path.exists(EXCEL_FILE) else pd.DataFrame()
      saldo = 1250.50
      if os.path.exists(SALDO_FILE):
        with open(SALDO_FILE, encoding="utf-8") as fichero_saldo:
          saldo = float(fichero_saldo.read().strip())

    if not math.isfinite(saldo):
      raise ValueError("El saldo no es un número finito.")
    if gastos.empty:
      gastos = pd.DataFrame(columns=COLUMNAS_GASTOS)
    else:
      gastos["ID"] = pd.to_numeric(gastos["ID"], errors="raise").astype(int)
      gastos["Importe"] = pd.to_numeric(gastos["Importe"], errors="raise")
      if not gastos["Importe"].map(math.isfinite).all():
        raise ValueError("Hay un importe no válido.")
      if "Reembolsado" not in gastos.columns:
        gastos["Reembolsado"] = "PENDIENTE ABONO"
  except (StorageOperationError, SupabaseStorageOperationError, OSError, TypeError, ValueError, KeyError, OverflowError):
    st.warning("No se pudieron cargar los datos de Caja y Finanzas. Vuelve a intentarlo.")
    st.button("Reintentar carga", key=clave_reintento)
    return False

  st.session_state.gastos = gastos
  st.session_state.saldo_caja = saldo
  st.session_state["_finanzas_cargadas"] = True
  return True


def guardar_gastos_persistentes():
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if storage:
    if usar_almacenamiento_supabase(storage):
      return True
    if not hasattr(storage, "replace_records"):
      return False
    try:
      storage.replace_records("Gastos", st.session_state.gastos.to_dict(orient="records"))
      return True
    except (StorageOperationError, SupabaseStorageOperationError):
      return False
  if usar_almacenamiento_google():
    return False
  return guardar_excel_atomico(st.session_state.gastos, EXCEL_FILE)


def guardar_saldo_persistente(usuario):
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if storage:
    if usar_almacenamiento_supabase(storage):
      try:
        return storage.actualizar_saldo(float(st.session_state.saldo_caja), usuario)
      except SupabaseStorageOperationError:
        return False
    try:
      storage.replace_records("Caja", [{"clave": "saldo_caja", "valor": st.session_state.saldo_caja}])
      return True
    except (StorageOperationError, SupabaseStorageOperationError):
      return False
  if usar_almacenamiento_google():
    return False
  return guardar_texto_atomico(st.session_state.saldo_caja, SALDO_FILE)


@st.fragment
def render_ajuste_saldo_rapido(usuario):
  """Actualiza el saldo sin reconstruir el resto de Administración."""
  with st.form("form_ajuste_saldo"):
    nuevo_saldo_input = st.number_input(
        "Nuevo Saldo Total en Caja (€)",
        min_value=0.0,
        value=float(st.session_state.saldo_caja),
        step=10.0,
        format="%.2f",
    )
    btn_actualizar_saldo = st.form_submit_button("ACTUALIZAR SALDO")
    if btn_actualizar_saldo:
      saldo_anterior = st.session_state.saldo_caja
      st.session_state.saldo_caja = float(nuevo_saldo_input)
      if guardar_saldo_persistente(usuario):
        st.session_state.pop("paquete_financiero", None)
        registrar_auditoria("saldo_actualizado", usuario)
        st.success("¡Importe actualizado con éxito!")
      else:
        st.session_state.saldo_caja = saldo_anterior
        st.error("No se ha podido guardar el saldo.")


def render_lanzador_bolo_prioritario(usuario):
  """Acción operativa principal de Administración, visible al abrir el panel."""
  st.markdown("### Lanzar nueva encuesta de bolo")
  st.caption("Crea la actuación y deja disponible su votación para todo el grupo.")
  with st.form("form_crear_bolo_admin"):
    b_tit = st.text_input("Título de la actuación")
    b_fec = st.date_input("Fecha del evento", datetime.date.today())
    b_hor = st.text_input("Hora", value="19:00h")
    b_lug = st.text_input("Lugar / municipio", max_chars=200)
    b_mapa = st.text_input("Enlace de Google Maps (opcional)", max_chars=2048)
    b_importe = st.number_input("Importe de la actuación (€)", min_value=0.0, max_value=9999999999.99,
                               value=None, step=0.01, format="%.2f", placeholder="Opcional")
    b_duracion = st.number_input("Duración acordada (minutos, opcional)", min_value=1, max_value=1440,
                                 value=None, step=1)
    b_encuentro = st.text_input("Punto de encuentro (opcional)", max_chars=300)
    b_recordatorio = st.number_input("Recordatorio antes del bolo (minutos, opcional)", min_value=0,
                                     max_value=10080, value=None, step=15)
    b_est = st.selectbox(
        "Estado inicial", ["CONFIRMADA", "EVALUACION", "STANDBY"]
    )
    btn_guardar_act = st.form_submit_button("PUBLICAR ENCUESTA DE BOLO")
    if st.session_state.pop("_confirmacion_bolo_publicado", False):
      st.success("Encuesta de bolo publicada.")

    if btn_guardar_act:
      b_tit, b_lug = b_tit.strip(), b_lug.strip()
      mapa = validar_enlace_maps(b_mapa)
      if mapa is None:
        st.error("Pega un enlace de Google Maps obtenido con Compartir → Copiar enlace.")
        return
      if not (b_tit and b_lug):
        st.error("Completa el título y el lugar antes de publicar.")
        return
      try:
        hora_publicacion = datetime.datetime.strptime(b_hor.strip().lower().removesuffix("h"), "%H:%M")
      except ValueError:
        st.error("Introduce una hora válida en formato HH:MM.")
        return
      b_hor = hora_publicacion.strftime("%H:%M") + "h"
      duplicado = any(
          a.get("titulo", "").strip().lower() == b_tit.strip().lower()
          and str(a.get("fecha")) == str(b_fec)
          for a in st.session_state.actuaciones
      )
      if duplicado:
        st.warning("Ya existe una actuación registrada con este mismo título y fecha.")
        return

      storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
      if usar_almacenamiento_supabase(storage):
        try:
          nueva_actuacion = storage.crear_actuacion({
              "titulo": b_tit, "fecha": b_fec, "hora": b_hor,
              "lugar": b_lug, "estado": b_est, "enlace_maps": mapa,
              "importe": b_importe,"duracion_minutos": b_duracion,
              "punto_encuentro": b_encuentro,"recordatorio_minutos": b_recordatorio,
          }, usuario)
        except SupabaseStorageOperationError:
          nueva_actuacion = None
        if nueva_actuacion is None:
          st.error("No se ha podido guardar la actuación.")
        else:
          st.session_state.actuaciones.append(nueva_actuacion)
          cargar_bolos_compartidos.clear()
          registrar_auditoria("actuacion_creada", usuario, b_tit)
          st.session_state["_confirmacion_bolo_publicado"] = True
          programar_avisos_operativos(forzar=True)
          st.rerun()
        return

      if supabase_storage_enabled(st.secrets):
        st.error("No se pudo verificar el almacenamiento. Inténtalo de nuevo en unos instantes.")
        return
      sincronizacion_activa = sincronizacion_google_habilitada()
      sheet_col_asignado = (
          sincronizar_bolo_en_sheets(b_tit, b_fec, b_hor, b_lug, b_est)
          if sincronizacion_activa else None
      )
      nuevo_id_act = max([a["id"] for a in st.session_state.actuaciones], default=0) + 1
      if not sincronizacion_activa:
        sheet_col_asignado = nuevo_id_act + 2
      if sheet_col_asignado is None:
        st.error("No se pudo sincronizar con Google Sheets. Comprueba la conexión.")
        return
      st.session_state.actuaciones.append({
          "id": nuevo_id_act, "titulo": b_tit, "fecha": b_fec, "hora": b_hor,
          "lugar": b_lug, "estado": b_est, "sheet_col": sheet_col_asignado, "enlace_maps": mapa,
          "importe": b_importe,
      })
      if guardar_actuaciones_excel():
        registrar_auditoria("actuacion_creada", usuario, b_tit)
        st.session_state["_confirmacion_bolo_publicado"] = True
        st.rerun()
      else:
        st.session_state.actuaciones.pop()
        st.error("No se ha podido guardar la actuación.")


USER_REQUIRED_COLUMNS = {
    "Nombre",
    "rol",
    "password_salt",
    "password_hash",
    "email",
    "tel",
    "fnac",
    "instrumento",
    "rgpd",
}


@st.cache_data(ttl=300, show_spinner=False, max_entries=1)
def _cargar_usuarios_seguro_cache():
  """Reutiliza solo lecturas completas; un corte de conexión no se cachea."""
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if usar_almacenamiento_google() and not storage:
    raise SupabaseStorageOperationError("No se pudo leer el registro de acceso.")
  if storage:
    try:
      df_u = pd.DataFrame(storage.read_records("Usuarios"))
      df_u.rename(columns={"telefono": "tel", "fecha_nacimiento": "fnac"}, inplace=True)
      if "activo" in df_u.columns:
        df_u = df_u[df_u["activo"].astype(str).str.lower() != "false"]
    except (StorageOperationError, SupabaseStorageOperationError):
      raise
    except Exception as error:
      raise SupabaseStorageOperationError("No se pudo leer el registro de acceso.") from error
  elif not os.path.exists(EXCEL_USUARIOS):
    return {}
  else:
    try:
      df_u = pd.read_excel(EXCEL_USUARIOS)
    except Exception:
      return {}
  try:
    if not USER_REQUIRED_COLUMNS.issubset(df_u.columns):
      if storage and not df_u.empty:
        raise SupabaseStorageOperationError("El registro de acceso no está disponible.")
      return {}
    usuarios = {}
    claves_usuarios = set()
    for record in df_u.to_dict(orient="records"):
      nombre = normalize_display_name(record.get("Nombre"))
      clave_nombre = normalized_name_key(nombre)
      if (
          not nombre
          or clave_nombre in claves_usuarios
          or str(record.get("rol")) not in {"admin", "usuario"}
          or not str(record.get("password_salt") or "")
          or not str(record.get("password_hash") or "")
      ):
        continue
      usuarios[nombre] = {
          "rol": str(record["rol"]),
          "password_salt": str(record["password_salt"]),
          "password_hash": str(record["password_hash"]),
          "email": str(record["email"]),
          "tel": str(record["tel"]),
          "fnac": str(record["fnac"]),
          "instrumento": str(record["instrumento"]),
          "rgpd": bool(record["rgpd"]),
          "usuario_uuid": str(record.get("usuario_uuid") or ""),
          "correo_verificado": record.get("correo_verificado") is True,
        }
      claves_usuarios.add(clave_nombre)
    return usuarios
  except Exception as error:
    if storage:
      raise SupabaseStorageOperationError("No se pudo interpretar el registro de acceso.") from error
    return {}


def cargar_usuarios_seguro(*, estricto=False):
  """Mantiene la lectura de consulta tolerante a cortes, sin cachearlos."""
  try:
    return _cargar_usuarios_seguro_cache()
  except (StorageOperationError, SupabaseStorageOperationError):
    if estricto:
      raise
    return {}


def invalidar_usuarios_compartidos():
  """Evita que un alta, baja o cambio de rol quede esperando a la caché."""
  _cargar_usuarios_seguro_cache.clear()


def guardar_usuarios_excel():
  """Persiste el registro de usuarios de forma atómica y sin contraseñas."""
  try:
    df_u = pd.DataFrame.from_dict(
        st.session_state.usuarios_registrados, orient="index"
    ).reset_index()
    df_u.rename(columns={"index": "Nombre"}, inplace=True)
    df_u = df_u[
        [
            "Nombre",
            "rol",
            "password_salt",
            "password_hash",
            "email",
            "tel",
            "fnac",
            "instrumento",
            "rgpd",
        ]
    ]
    storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
    if storage:
      records = df_u.to_dict(orient="records")
      for record in records:
        record["activo"] = "true"
      storage.replace_records("Usuarios", records)
      return True
    if usar_almacenamiento_google():
      return False
    temporal = f"{EXCEL_USUARIOS}.tmp.xlsx"
    df_u.to_excel(temporal, index=False)
    os.replace(temporal, EXCEL_USUARIOS)
    return True
  except Exception:
    return False


INVITATION_COLUMNS = [
    "codigo_hash",
    "emitido_por",
    "creado_en",
    "caduca_en",
    "usado_por",
    "usado_en",
]


def cargar_invitaciones_seguras():
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if usar_almacenamiento_google() and not storage:
    return []
  if storage:
    try:
      df = pd.DataFrame(storage.read_records("Invitaciones"))
    except (StorageOperationError, SupabaseStorageOperationError):
      return []
  elif not os.path.exists(EXCEL_INVITACIONES):
    return []
  else:
    try:
      df = pd.read_excel(EXCEL_INVITACIONES)
    except Exception:
      return []
  try:
    if not set(INVITATION_COLUMNS).issubset(df.columns):
      return []
    invitaciones = []
    for record in df[INVITATION_COLUMNS].to_dict(orient="records"):
      def valor_celda(key):
        value = record.get(key)
        return "" if pd.isna(value) else str(value)

      code_hash = valor_celda("codigo_hash")
      if re.fullmatch(r"[0-9a-f]{64}", code_hash):
        invitaciones.append({key: valor_celda(key) for key in INVITATION_COLUMNS})
    return invitaciones
  except Exception:
    return []


def asegurar_invitaciones_cargadas():
  """Las invitaciones no retrasan el acceso; solo se leen al necesitarlas."""
  if st.session_state.get("invitaciones_cargadas"):
    return
  st.session_state.invitaciones = cargar_invitaciones_seguras()
  st.session_state.invitaciones_cargadas = True


def guardar_invitaciones_excel():
  try:
    df = pd.DataFrame(st.session_state.invitaciones, columns=INVITATION_COLUMNS)
    storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
    if storage:
      storage.replace_records("Invitaciones", df.to_dict(orient="records"))
      return True
    if usar_almacenamiento_google():
      return False
    temporal = f"{EXCEL_INVITACIONES}.tmp.xlsx"
    df.to_excel(temporal, index=False)
    os.replace(temporal, EXCEL_INVITACIONES)
    return True
  except Exception:
    return False


def crear_invitacion(usuario_admin, dias_validez):
  asegurar_invitaciones_cargadas()
  codigo = generate_invitation_code()
  ahora = datetime.datetime.now(datetime.timezone.utc)
  registro = {
      "codigo_hash": hash_invitation_code(codigo),
      "emitido_por": str(usuario_admin),
      "creado_en": ahora.isoformat(),
      "caduca_en": (ahora + datetime.timedelta(days=dias_validez)).isoformat(),
      "usado_por": "",
      "usado_en": "",
  }
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if usar_almacenamiento_supabase(storage):
    try:
      storage.crear_invitacion(registro["codigo_hash"], usuario_admin, registro["caduca_en"])
      st.session_state.invitaciones.append(registro)
      return codigo
    except SupabaseStorageOperationError:
      return None
  st.session_state.invitaciones.append(registro)
  if guardar_invitaciones_excel():
    return codigo
  st.session_state.invitaciones.pop()
  return None


def invitacion_valida(codigo):
  asegurar_invitaciones_cargadas()
  ahora = datetime.datetime.now(datetime.timezone.utc)
  for registro in st.session_state.invitaciones:
    if registro.get("usado_por"):
      continue
    try:
      caduca_en = datetime.datetime.fromisoformat(registro["caduca_en"])
    except (TypeError, ValueError):
      continue
    if caduca_en < ahora:
      continue
    if verify_invitation_code(codigo, registro.get("codigo_hash")):
      return registro
  return None


def consumir_invitacion(codigo, usuario):
  registro = invitacion_valida(codigo)
  if not registro:
    return False
  registro["usado_por"] = str(usuario)
  registro["usado_en"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
  if guardar_invitaciones_excel():
    return True
  registro["usado_por"] = ""
  registro["usado_en"] = ""
  return False


def obtener_token_bootstrap():
  try:
    return str(st.secrets.get("bootstrap_admin_token", ""))
  except Exception:
    return ""


def consultar_permisos_administracion(nombre):
  if not nombre:
    return {}
  if not supabase_storage_enabled(st.secrets):
    return {"administrador": st.session_state.usuarios_registrados.get(nombre, {}).get("rol") == "admin"}
  storage = almacenamiento_sesiones_navegador()
  if storage is None:
    return {}
  try:
    return storage.permisos_administracion(nombre)
  except SupabaseStorageOperationError:
    return {}


def es_administrador(nombre):
  return bool(consultar_permisos_administracion(nombre).get("administrador"))


def almacenamiento_sesiones_navegador():
  storage = obtener_almacenamiento_google() if supabase_storage_enabled(st.secrets) else None
  return storage if usar_almacenamiento_supabase(storage) else None


def activar_sesion_navegador(nombre, *, password_hash_esperado=None):
  """Emite una sesión revocable sin enviar la contraseña al navegador."""
  storage = almacenamiento_sesiones_navegador()
  if storage is None:
    return False
  token = new_session_token()
  try:
    if not storage.crear_sesion_navegador(
        nombre, session_token_hash(token), password_hash_esperado=password_hash_esperado,
    ):
      return False
  except SupabaseStorageOperationError:
    return False
  st.session_state.token_sesion_servidor = token
  st.session_state.ultima_renovacion_sesion = datetime.datetime.now()
  st.session_state["_accion_sesion_navegador"] = "set"
  st.session_state["_token_sesion_pendiente"] = token
  st.session_state.pop("_token_sesion_rechazado", None)
  return True


def cerrar_sesion_navegador():
  """Revoca la sesión actual y ordena borrar el token del navegador."""
  token = st.session_state.pop("token_sesion_servidor", "")
  token_hash = session_token_hash(token)
  if token_hash:
    storage = almacenamiento_sesiones_navegador()
    if storage is not None:
      try:
        storage.revocar_sesion_navegador(token_hash)
      except SupabaseStorageOperationError:
        pass
  st.session_state["_token_sesion_rechazado"] = token
  st.session_state["_accion_sesion_navegador"] = "clear"
  st.session_state["_token_sesion_pendiente"] = ""
  st.session_state.pop("ultima_renovacion_sesion", None)
  for clave in ("gastos", "saldo_caja", "_finanzas_cargadas", "paquete_financiero", "_perfil_abierto"):
    st.session_state.pop(clave, None)
  st.session_state.usuario_autenticado = None


def solicitar_verificacion_correo(nombre, datos, storage, token):
  """Usa el flujo de verificación autenticado desde el perfil o el aviso inicial."""
  try:
    config = CorreoGastosConfig.from_secrets(st.secrets)
    entrega = preparar_enlace(storage, datos.get("email"), nombre=nombre, sesion=token) if config else None
  except (SupabaseStorageOperationError, AttributeError, TypeError, ValueError, RuntimeError):
    entrega = None
  if entrega:
    obtener_ejecutor_correo_gastos().submit(enviar_enlace, config, entrega)
    st.success("Aviso de verificación programado. Revisa tu correo y abre el enlace en los próximos 15 minutos. Si caduca, puedes solicitar otro.")
  else:
    st.warning("No se pudo enviar el enlace. Comprueba el correo de tu perfil o inténtalo más tarde.")


def mostrar_aviso_verificacion_correo(nombre):
  datos = cargar_usuarios_seguro().get(nombre, {})
  if not datos or datos.get("correo_verificado"):
    return
  storage = almacenamiento_sesiones_navegador()
  token = session_token_hash(st.session_state.get("token_sesion_servidor", ""))
  with st.container(key="aviso_verificacion_correo"):
    st.warning("✉️ **¡Verifica tu correo!** Es necesario para recibir las invitaciones al calendario de las actuaciones y los avisos de Safara. No necesitas registrarte de nuevo ni repetir tus votos.")
    if storage is None or not token or not datos.get("password_hash"):
      st.caption("Vuelve a iniciar sesión para verificar tu correo con seguridad.")
      return
    if st.button("VERIFICAR MI CORREO", key="verificar_correo_inicio", type="primary", use_container_width=True):
      solicitar_verificacion_correo(nombre, datos, storage, token)


def mostrar_perfil_personal(nombre):
  from safara_perfil_visual import abrir_perfil, presentar_datos
  if not abrir_perfil(st):
    return
  with st.container(key="perfil_personal"):
    datos = cargar_usuarios_seguro().get(nombre, {})
    st.markdown("### Mi perfil")
    presentar_datos(st, nombre, datos)
    # Las operaciones de seguridad mantienen los formularios existentes.
    st.markdown("#### Seguridad y privacidad")
    st.caption(
        "Tu contraseña es personal, privada e intransferible. "
        "Ningún administrador puede consultar tu contraseña original."
    )
    storage = almacenamiento_sesiones_navegador()
    token = session_token_hash(st.session_state.get("token_sesion_servidor", ""))
    if storage is None or not token or not datos.get("password_hash"):
      st.info("Vuelve a iniciar sesión para gestionar la seguridad de tu cuenta.")
      return
    if datos.get("correo_verificado"):
      st.success("Correo verificado. Recuperación y avisos de calendario habilitados.")
    if not datos.get("correo_verificado") and st.button("Verificar mi correo para recuperar el acceso"):
      solicitar_verificacion_correo(nombre, datos, storage, token)
    with st.form("perfil_cambio_clave", clear_on_submit=True):
      actual = st.text_input("Contraseña actual", type="password", max_chars=128, autocomplete="current-password")
      nueva = st.text_input("Nueva contraseña", type="password", max_chars=128, autocomplete="new-password")
      repetir = st.text_input("Confirmar nueva contraseña", type="password", max_chars=128, autocomplete="new-password")
      cambiar = st.form_submit_button("GUARDAR NUEVA CONTRASEÑA")
    confirmado = st.checkbox("Confirmo que quiero cerrar todas mis sesiones")
    cerrar_todas = st.button("CERRAR TODAS LAS SESIONES", disabled=not confirmado)
    if not (cambiar or cerrar_todas):
      return
    try:
      huellas = None
      if cambiar:
        problema = validate_password(nueva)
        if problema or nueva != repetir or nueva == actual:
          st.error(problema or "Comprueba la confirmación y elige una contraseña distinta de la actual.")
          return
        if not reservar_acceso(storage, nombre):
          st.warning("Demasiados intentos. Espera unos minutos antes de volver a intentarlo.")
          return
        if not verify_password(actual, datos["password_salt"], datos["password_hash"]):
          st.error("La contraseña actual no es correcta.")
          return
        huellas = hash_password(nueva)
      resultado = storage.actualizar_seguridad_personal(nombre, token, datos["password_hash"], huellas)
    except SupabaseStorageOperationError:
      st.error("No se pudo completar la operación. Vuelve a intentarlo.")
      return
    if resultado is None:
      st.warning("La sesión o la cuenta ha cambiado. Vuelve a iniciar sesión.")
      return
    invalidar_usuarios_compartidos()
    st.session_state.pop("usuarios_registrados", None)
    cerrar_sesion_navegador()
    if cambiar:
      registrar_auditoria("cambio_contrasena", nombre)
      config = CorreoGastosConfig.from_secrets(st.secrets)
      enviado = enviar_aviso_cambio_clave(config, resultado["email"])
      st.session_state["_aviso_seguridad_personal"] = (
          "Contraseña actualizada. Ya puedes entrar con la nueva contraseña."
          if enviado else "Contraseña actualizada. El servidor de correo no confirmó el envío del aviso."
      )
    else:
      registrar_auditoria("cierre_todas_sesiones", nombre)
      st.session_state["_aviso_seguridad_personal"] = "Se han cerrado todas tus sesiones."
    st.rerun()


if "usuarios_registrados" not in st.session_state:
  st.session_state.usuarios_registrados = cargar_usuarios_seguro()

if "invitaciones" not in st.session_state:
  st.session_state.invitaciones = []

if "invitaciones_cargadas" not in st.session_state:
  st.session_state.invitaciones_cargadas = False

if "usuario_autenticado" not in st.session_state:
  st.session_state.usuario_autenticado = None

if "ultimo_acceso" not in st.session_state:
  st.session_state.ultimo_acceso = datetime.datetime.now()

if "fallos_acceso" not in st.session_state:
  st.session_state.fallos_acceso = 0

if "bloqueado_hasta" not in st.session_state:
  st.session_state.bloqueado_hasta = None

if "mostrar_recuperacion" not in st.session_state:
  st.session_state.mostrar_recuperacion = False

# Una recarga crea una nueva conexión Streamlit. Restauramos solo sesiones que
# siguen activas en la base privada y cuyo usuario continúa habilitado.
if (
    not st.session_state.usuario_autenticado
    and token_sesion_navegador
    and st.session_state.get("_accion_sesion_navegador") != "clear"
    and token_sesion_navegador != st.session_state.get("_token_sesion_rechazado")
):
  storage_sesion = almacenamiento_sesiones_navegador()
  error_recuperacion = False
  try:
    nombre_recuperado = (
        storage_sesion.confirmar_sesion_navegador(
            session_token_hash(token_sesion_navegador)
        )
        if storage_sesion is not None else None
    )
  except SupabaseStorageOperationError:
    nombre_recuperado = None
    error_recuperacion = True
  if nombre_recuperado and nombre_recuperado not in st.session_state.usuarios_registrados:
    _cargar_usuarios_seguro_cache.clear()
    st.session_state.usuarios_registrados = cargar_usuarios_seguro()
  if nombre_recuperado in st.session_state.usuarios_registrados:
    st.session_state.usuario_autenticado = nombre_recuperado
    st.session_state.ultimo_acceso = datetime.datetime.now()
    st.session_state.token_sesion_servidor = token_sesion_navegador
    st.session_state.ultima_renovacion_sesion = datetime.datetime.now()
    if "state" in st.query_params and es_administrador(nombre_recuperado):
      st.session_state["_destino_recordatorio_safara"] = "Administración"
    st.rerun()
  elif not nombre_recuperado and not error_recuperacion:
    st.session_state["_token_sesion_rechazado"] = token_sesion_navegador
    st.session_state["_accion_sesion_navegador"] = "clear"
    st.rerun()

if st.session_state.usuario_autenticado:
  ahora = datetime.datetime.now()
  tiempo_inactivo = ahora - st.session_state.ultimo_acceso
  if tiempo_inactivo > datetime.timedelta(minutes=30):
    cerrar_sesion_navegador()
    st.rerun()
  else:
    st.session_state.ultimo_acceso = ahora
    token_servidor = st.session_state.get("token_sesion_servidor", "")
    ultima_renovacion = st.session_state.get("ultima_renovacion_sesion")
    if token_servidor and (
        not ultima_renovacion
        or ahora - ultima_renovacion > datetime.timedelta(minutes=5)
    ):
      storage_sesion = almacenamiento_sesiones_navegador()
      try:
        if storage_sesion is None:
          raise SupabaseStorageOperationError("No se pudo verificar la sesión.")
        nombre_renovado = storage_sesion.confirmar_sesion_navegador(
            session_token_hash(token_servidor)
        )
      except SupabaseStorageOperationError:
        st.warning("No se pudo verificar tu sesión. Vuelve a intentarlo.")
        st.button("Reintentar verificación", key="reintentar_verificacion_sesion")
        st.stop()
      if nombre_renovado != st.session_state.usuario_autenticado:
        cerrar_sesion_navegador()
        st.rerun()
      st.session_state.ultima_renovacion_sesion = ahora
    elif token_servidor:
      storage_sesion = almacenamiento_sesiones_navegador()
      try:
        if storage_sesion is None:
          raise SupabaseStorageOperationError("No se pudo verificar la sesión.")
        vigente = storage_sesion.sesion_navegador_activa(
            session_token_hash(token_servidor), st.session_state.usuario_autenticado
        )
      except SupabaseStorageOperationError:
        st.warning("No se pudo verificar tu sesión. Vuelve a intentarlo.")
        st.button("Reintentar verificación", key="reintentar_verificacion_sesion")
        st.stop()
      if not vigente:
        cerrar_sesion_navegador()
        st.rerun()
    elif supabase_storage_enabled(st.secrets):
      cerrar_sesion_navegador()
      st.rerun()

# ==============================================================================
# --- PANTALLA DE ACCESO Y REGISTRO --------------------------------------------
def entregar_enlace_alta(database, config, entrega, revertir_aprobacion=False):
  if enviar_enlace_alta(config, entrega["email"], entrega["token"], entrega["activar"]):
    return True
  try:
    cancelar_envio(database, entrega, revertir_aprobacion=revertir_aprobacion)
  except SupabaseStorageOperationError:
    pass
  return False


def mostrar_solicitud_alta():
  st.markdown("### Solicitar alta")
  st.caption("Completa tu ficha. Avisaremos a Administración por correo. Podrás entrar con tu nombre y contraseña cuando aprueben tu solicitud.")
  version = st.session_state.get("_form_alta_directa", 0)
  with st.form(f"solicitar_alta_directa_{version}"):
    nombre = st.text_input("Nombre y apellidos", max_chars=80, autocomplete="name")
    correo = st.text_input("Correo electrónico", max_chars=254, autocomplete="email")
    movil = st.text_input("Teléfono móvil", max_chars=30, autocomplete="tel")
    nacimiento = st.date_input(
        "Fecha de nacimiento", value=None, min_value=datetime.date(1950, 1, 1),
        max_value=datetime.date.today(), format="DD/MM/YYYY",
    )
    instrumento = st.selectbox("Instrumento principal", ["Repenike", "Caja", "Surdo", "Surdo de contra", "Ganza (bailarinas)"])
    clave = st.text_input("Contraseña", type="password", max_chars=128, autocomplete="new-password")
    repetir = st.text_input("Repite tu contraseña", type="password", max_chars=128, autocomplete="new-password")
    consentimiento = st.checkbox("Acepto la política de privacidad y los derechos de imagen.")
    enviar = st.form_submit_button("Solicitar alta")
    if st.session_state.pop("_confirmacion_alta_directa", False):
      st.success("Solicitud enviada. Pendiente de aprobación.")
    if not enviar:
      return
    telefono = validate_phone(movil)
    error = (
        validate_display_name(nombre)
        or ("Revisa el correo electrónico." if not correo_de_alta_valido(correo.strip()) else None)
        or ("Introduce un número de teléfono válido." if not telefono else None)
        or ("Introduce tu fecha de nacimiento." if nacimiento is None else None)
        or validate_password(clave)
        or ("Las contraseñas no coinciden." if clave != repetir else None)
        or ("Marca la casilla de privacidad para continuar." if not consentimiento else None)
    )
    if error:
      st.error(error)
      return
    storage = almacenamiento_sesiones_navegador()
    if not storage:
      st.warning("Las altas están temporalmente indisponibles. Inténtalo más tarde.")
      return
    sal, huella = hash_password(clave)
    perfil = {
        "password_salt": sal, "password_hash": huella, "fecha": nacimiento.isoformat(),
        "telefono": telefono, "instrumento": instrumento,
        "consentimiento_en": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    try:
      resultado = altas_safara.registrar_solicitud_directa(storage, nombre, correo, perfil)
    except SupabaseStorageOperationError:
      st.warning("No pudimos registrar la solicitud. Inténtalo más tarde.")
      return
    if resultado == "pendiente":
      programar_avisos_altas(storage)
      st.session_state["_form_alta_directa"] = version + 1
      st.session_state["_confirmacion_alta_directa"] = True
      st.rerun()
    if resultado == "limitada":
      st.warning("Hay muchas solicitudes ahora mismo. Inténtalo más tarde.")
    else:
      st.warning("No se pudo registrar la solicitud. Si ya la enviaste o tienes una cuenta, contacta con Administración.")


def mostrar_enlace_alta():
  solicitud = st.session_state.get("_enlace_alta_safara")
  if not solicitud:
    return
  tipo, huella = solicitud
  st.markdown("### Alta en SAFARA")
  storage = almacenamiento_sesiones_navegador()
  if not storage:
    st.warning("No se pudo acceder al alta. Reintenta en unos momentos.")
    st.button("Reintentar", key="reintentar_enlace_alta")
    return
  if tipo == "safara_verificar":
    if st.button("Verificar mi correo"):
      try:
        verificado = verificar_correo(storage, huella)
      except SupabaseStorageOperationError:
        st.warning("No se pudo verificar el correo en este momento.")
        return
      st.session_state.pop("_enlace_alta_safara", None)
      if verificado:
        st.success("Correo verificado. Tu solicitud está pendiente de aprobación.")
      else:
        st.warning("Este enlace ya se usó o caducó. Puedes enviar otra solicitud.")
      st.button("Volver al acceso", key="volver_desde_verificacion")
    return
  try:
    ficha = solicitud_para_activar(storage, huella)
  except SupabaseStorageOperationError:
    st.warning("No se pudo cargar el enlace. Inténtalo otra vez.")
    st.button("Reintentar", key="reintentar_enlace_alta")
    return
  if not ficha:
    st.warning("Este enlace ya se usó o caducó. Puedes enviar otra solicitud.")
    if st.button("Volver al acceso"):
      st.session_state.pop("_enlace_alta_safara", None)
      st.rerun()
    return
  st.write(ficha["nombre"])
  with st.form("activar_socio_aprobado"):
    telefono = validate_phone(st.text_input("Teléfono móvil", max_chars=30, autocomplete="tel"))
    clave = st.text_input("Elige tu contraseña", type="password", max_chars=128, autocomplete="new-password")
    repetir = st.text_input("Repite tu contraseña", type="password", max_chars=128, autocomplete="new-password")
    nacimiento = st.date_input("Fecha de nacimiento", datetime.date(1998, 6, 15),
                               min_value=datetime.date(1950, 1, 1), max_value=datetime.date.today())
    instrumento = st.selectbox("Instrumento Principal", ["Repenike", "Caja", "Surdo", "Surdo de contra", "Ganza (bailarinas)"])
    st.caption("SAFARA PERCUSSION usa tus datos para la gestión interna del grupo y la gestión de la autorización de imagen.")
    consentimiento = st.checkbox("Acepto la política de privacidad y los derechos de imagen.")
    if st.form_submit_button("Activar mi cuenta"):
      problema = validate_password(clave)
      if problema or clave != repetir or not telefono or not consentimiento:
        st.error(problema or "Revisa las contraseñas, el teléfono y la casilla de privacidad.")
        return
      sal, huella_clave = hash_password(clave)
      try:
        estado = activar_alta(storage, huella, {
            "telefono": telefono, "password_salt": sal, "password_hash": huella_clave,
            "fecha": nacimiento, "instrumento": instrumento,
        })
      except SupabaseStorageOperationError:
        st.warning("No se pudo activar la cuenta. Inténtalo más tarde.")
        return
      if estado != "activada":
        st.warning("No se pudo activar el alta. Si ya tenías una cuenta, contacta con Administración.")
        return
      invalidar_usuarios_compartidos()
      actualizar_informes_y_copias_en_segundo_plano()
      st.session_state.pop("_enlace_alta_safara", None)
      st.success("¡Alta completada! Ya puedes entrar con tu nombre y contraseña.")
  if not st.session_state.get("_enlace_alta_safara"):
    st.button("Volver al acceso", key="volver_desde_activacion")


def mostrar_bandeja_altas(actor):
  st.markdown("#### Solicitudes pendientes")
  aprobacion = st.session_state.pop("_alta_aprobada_safara", None)
  storage = almacenamiento_sesiones_navegador()
  if not storage:
    st.warning("No se pueden aprobar altas mientras la base esté indisponible.")
    return
  try:
    pendientes = altas_safara.listar_solicitudes_para_aprobar(storage, actor)
  except SupabaseStorageOperationError:
    st.warning("No se pudo cargar la lista. Inténtalo más tarde.")
    return
  programar_avisos_altas(storage, bienvenida=True)
  if not pendientes:
    st.caption("No hay solicitudes pendientes.")
  if any(fila.get("aviso_admin_estado") in ("PENDIENTE", "ERROR", "ENVIANDO") for fila in pendientes):
    programar_avisos_altas(storage)
  filas = list(pendientes)
  if aprobacion:
    posicion, aprobada = aprobacion
    filas.insert(posicion, aprobada)
  for posicion, fila in enumerate(filas):
    with st.container(border=True):
      texto, accion = st.columns([3, 1], gap="small")
      with texto:
        st.markdown(
            f'<p class="safara-alta-nombre">{escapar_html(fila["nombre"])}</p>'
            f'<p class="safara-alta-correo">{escapar_html(fila["email"])}</p>',
            unsafe_allow_html=True,
        )
        if fila.get("aviso_admin_estado") == "ERROR":
          st.caption("Aviso por correo pendiente. Se reintentará automáticamente al consultar esta sección.")
      with accion:
        if aprobacion and fila["id"] == aprobada["id"]:
          st.button("Aprobado", key=f"alta_aprobada_{fila['id']}", disabled=True)
          st.success("Solicitud aprobada. La cuenta ya puede acceder. Correo de bienvenida programado." if fila["directa"] else
                     "Solicitud anterior aprobada. Correo de activación enviado.")
          continue
        if st.button("Aprobar", key=f"aprobar_alta_{fila['id']}"):
          if fila["directa"]:
            try:
              estado = altas_safara.aprobar_solicitud_directa(storage, fila["id"], actor)
            except SupabaseStorageOperationError:
              estado = "error"
            if estado == "activada":
              invalidar_usuarios_compartidos()
              programar_avisos_altas(storage, bienvenida=True)
              st.session_state["_alta_aprobada_safara"] = (posicion, fila)
              st.rerun()
            mensaje_error = {
                "conflicto": "Ya existe una cuenta con ese nombre o correo.",
                "denegada": "Tu cuenta no tiene permiso para aprobar solicitudes.",
                "no_disponible": "La solicitud ya se gestionó o se retiró. Actualiza la lista.",
            }.get(estado, "No se pudo completar la aprobación. Inténtalo de nuevo en unos momentos.")
            st.warning(mensaje_error)
            continue
          config = CorreoGastosConfig.from_secrets(st.secrets)
          if not config:
            st.warning("Falta configurar el correo para esta solicitud anterior.")
            continue
          try:
            entrega = aprobar_alta(storage, fila["id"], actor)
          except SupabaseStorageOperationError:
            st.warning("No se pudo tramitar la solicitud. Inténtalo más tarde.")
            continue
          if not entrega:
            st.rerun()
          if entregar_enlace_alta(storage, config, entrega, revertir_aprobacion=True):
            st.session_state["_alta_aprobada_safara"] = (posicion, fila)
            st.rerun()
          st.warning("No se pudo enviar el enlace. Puedes reintentar la aprobación.")



def mostrar_enlace_seguridad():
  for finalidad in ("verificar", "recuperar"):
    parametro = f"safara_{finalidad}_seguridad"
    if parametro in st.query_params:
      huella = session_token_hash(st.query_params.pop(parametro))
      st.session_state["_enlace_seguridad"] = (finalidad, huella)
      break
  enlace = st.session_state.get("_enlace_seguridad")
  if enlace is None:
    if aviso := st.session_state.pop("_resultado_enlace_seguridad", ""):
      st.info(aviso)
    return
  finalidad, huella = enlace
  storage = almacenamiento_sesiones_navegador()
  st.subheader("Nueva contraseña" if finalidad == "recuperar" else "Verificar mi correo")
  if st.button("Volver a SAFARA"):
    st.session_state.pop("_enlace_seguridad", None)
    st.rerun()
  if storage is None or not huella:
    st.warning("El enlace no está disponible.")
    st.stop()
  calcular_huellas = None
  if finalidad == "recuperar":
    with st.form("recuperar_clave", clear_on_submit=True):
      nueva = st.text_input("Nueva contraseña", type="password", max_chars=128, autocomplete="new-password")
      repetir = st.text_input("Confirmar nueva contraseña", type="password", max_chars=128, autocomplete="new-password")
      guardar = st.form_submit_button("GUARDAR NUEVA CONTRASEÑA")
    if not guardar:
      st.stop()
    problema = validate_password(nueva)
    if problema or nueva != repetir:
      st.error(problema or "Las contraseñas no coinciden.")
      st.stop()
    calcular_huellas = lambda: hash_password(nueva)
  elif not st.button("CONFIRMAR MI CORREO"):
    st.stop()
  try:
    resultado = consumir_enlace(storage, huella, finalidad, calcular_huellas)
  except SupabaseStorageOperationError:
    st.warning("No se pudo completar la operación. Inténtalo más tarde.")
    st.stop()
  st.session_state.pop("_enlace_seguridad", None)
  if resultado is None:
    mensaje = "Este enlace ha caducado o ya se ha utilizado. Solicita uno nuevo."
  elif finalidad == "verificar":
    invalidar_usuarios_compartidos()
    st.session_state.pop("usuarios_registrados", None)
    registrar_auditoria("correo_seguridad_verificado", resultado["nombre"])
    programar_avisos_operativos(forzar=True)
    mensaje = "Correo verificado. Ya puedes recuperar el acceso y recibir avisos y calendarios."
  else:
    invalidar_usuarios_compartidos()
    st.session_state.pop("usuarios_registrados", None)
    cerrar_sesion_navegador()
    registrar_auditoria("recuperacion_contrasena", resultado["nombre"])
    enviado = enviar_aviso_cambio_clave(CorreoGastosConfig.from_secrets(st.secrets), resultado["email"])
    mensaje = "Contraseña actualizada. Ya puedes entrar con la nueva contraseña."
    if not enviado:
      mensaje += " El servidor de correo no confirmó el envío del aviso."
  st.session_state["_resultado_enlace_seguridad"] = mensaje
  st.rerun()


mostrar_enlace_seguridad()
programar_avisos_operativos()

# ==============================================================================
if not st.session_state.usuario_autenticado:

  for tipo_alta in ("safara_verificar", "safara_activar"):
    if tipo_alta in st.query_params:
      huella_alta = session_token_hash(st.query_params.get(tipo_alta, ""))
      st.query_params.pop(tipo_alta, None)
      if huella_alta:
        st.session_state["_enlace_alta_safara"] = (tipo_alta, huella_alta)
      else:
        st.session_state["_resultado_alta_safara"] = "El enlace de alta no es válido."
      break
  if st.session_state.get("_enlace_alta_safara"):
    mostrar_enlace_alta()
    st.stop()
  if mensaje_alta := st.session_state.pop("_resultado_alta_safara", ""):
    st.info(mensaje_alta)

  if logo_fuego_file:
    html_logo = render_logo_png(logo_fuego_file, width=210)
    if html_logo:
      st.markdown(html_logo, unsafe_allow_html=True)

  frase_actual = random.choice(FRASES_SAFARA)
  st.markdown(
      f'<div class="frase-chapa-badge">"{frase_actual}"</div>',
      unsafe_allow_html=True,
  )

  aviso_seguridad = st.session_state.pop("_aviso_seguridad_personal", None)
  if aviso_seguridad:
    st.info(aviso_seguridad)
  tab_login, tab_registro = st.tabs(["ACCESO SAFARERS", "UNIRSE AL GRUPO"])

  with tab_login:
    st.markdown(
        """
        <div class="access-intro">
          <h2>Acceso Safarers</h2>
          <p>Escribe el nombre y los apellidos que usaste al registrarte.</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    with st.form("form_acceso_safarers", border=False):
      nombre_ingresado = st.text_input(
          "Nombre y apellidos",
          placeholder="Introduce tu usuario",
          autocomplete="username",
          max_chars=120,
          key="nombre_acceso_safara",
      )
      password_login = st.text_input(
          "Contraseña de Acceso",
          type="password",
          placeholder="Introduce tu contraseña",
          autocomplete="current-password",
          key="contrasena_acceso_safara",
      )
      iniciar_sesion = st.form_submit_button("ENTRAR A SAFARA", use_container_width=True)

    if iniciar_sesion:
      bloqueado_hasta = st.session_state.bloqueado_hasta
      if bloqueado_hasta and datetime.datetime.now() < bloqueado_hasta:
        segundos = int((bloqueado_hasta - datetime.datetime.now()).total_seconds()) + 1
        st.error(f"Espera {segundos} segundos antes de intentarlo de nuevo.")
      elif not normalize_display_name(nombre_ingresado):
        st.error("Introduce tu nombre y apellidos.")
      elif not password_login:
        st.error("Por favor, introduce tu contraseña.")
      else:
        try:
          usuarios_login = cargar_usuarios_seguro(estricto=True)
        except (StorageOperationError, SupabaseStorageOperationError):
          st.warning("No se puede verificar el acceso ahora. Vuelve a intentarlo en unos minutos.")
          st.stop()
        clave_login = normalized_name_key(nombre_ingresado)
        nombre_login = next(
            (nombre for nombre in usuarios_login if normalized_name_key(nombre) == clave_login),
            None,
        )
        base_acceso = None
        if supabase_storage_enabled(st.secrets):
          base_acceso = almacenamiento_sesiones_navegador()
          try:
            if base_acceso is None:
              raise SupabaseStorageOperationError("No se pudo verificar el acceso.")
            habilitado = reservar_acceso(base_acceso, nombre_login or "")
          except SupabaseStorageOperationError:
            st.warning("No se puede verificar el acceso ahora. Vuelve a intentarlo en unos minutos.")
            st.stop()
          if not habilitado:
            st.error("El nombre o la contraseña no son correctos.")
            st.stop()
        pendiente = {}
        if not nombre_login and base_acceso:
          try:
            pendiente = altas_safara.credenciales_solicitud_pendiente(base_acceso, nombre_ingresado)
          except SupabaseStorageOperationError:
            st.warning("No se puede verificar el acceso ahora. Vuelve a intentarlo en unos minutos.")
            st.stop()
        user_info = usuarios_login.get(nombre_login, pendiente)
        coincide = verify_password(
            password_login,
            user_info.get("password_salt", "AAAAAAAAAAAAAAAAAAAAAA=="),
            user_info.get("password_hash", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="),
        )
        if pendiente and coincide:
          st.info("Tu alta está pendiente de aprobación.")
        elif nombre_login and coincide:
          if supabase_storage_enabled(st.secrets) and not activar_sesion_navegador(
              nombre_login, password_hash_esperado=user_info["password_hash"],
          ):
            st.error("No se pudo verificar el acceso. Vuelve a intentarlo en unos instantes.")
            st.stop()
          st.session_state.usuarios_registrados = usuarios_login
          st.session_state.usuario_autenticado = nombre_login
          st.session_state.ultimo_acceso = datetime.datetime.now()
          st.session_state.pop("mantenimiento_google_comprobado", None)
          st.session_state.fallos_acceso = 0
          st.session_state.bloqueado_hasta = None
          registrar_auditoria_en_segundo_plano("inicio_sesion", nombre_login)
          st.success(f"¡Bienvenido de nuevo, {nombre_login}!")
          st.rerun()
        else:
          st.session_state.fallos_acceso += 1
          if st.session_state.fallos_acceso >= 5:
            st.session_state.bloqueado_hasta = datetime.datetime.now() + datetime.timedelta(
                minutes=1
            )
            st.session_state.fallos_acceso = 0
            st.error("Demasiados intentos. El acceso queda bloqueado durante un minuto.")
          else:
            st.error("El nombre o la contraseña no son correctos.")

    if not st.session_state.mostrar_recuperacion:
      if st.button(
          "Recuperar contraseña",
          key="btn_recuperar_toggle",
      ):
        st.session_state.mostrar_recuperacion = True
        st.rerun()

    if st.session_state.mostrar_recuperacion:
      with st.form("solicitar_recuperacion", clear_on_submit=True):
        correo = st.text_input("Correo electrónico registrado", max_chars=254, autocomplete="email")
        solicitar = st.form_submit_button("ENVIAR ENLACE DE RECUPERACIÓN")
      if solicitar:
        storage = almacenamiento_sesiones_navegador()
        config = CorreoGastosConfig.from_secrets(st.secrets)
        if storage and config:
          try:
            entrega = preparar_enlace(storage, correo)
          except SupabaseStorageOperationError:
            entrega = None
          if entrega:
            obtener_ejecutor_correo_gastos().submit(enviar_enlace, config, entrega)
        st.info("Si el correo está registrado y verificado, recibirás un enlace de recuperación.")
      if st.button("Cerrar"):
        st.session_state.mostrar_recuperacion = False
        st.rerun()

  with tab_registro:
    registro_supabase = supabase_storage_enabled(st.secrets)
    primer_usuario = not st.session_state.usuarios_registrados
    if primer_usuario and registro_supabase:
      storage_alta = almacenamiento_sesiones_navegador()
      try:
        primer_usuario = storage_alta is not None and storage_alta.fecha_primera_alta() is None
      except SupabaseStorageOperationError:
        primer_usuario = False
    if registro_supabase and not primer_usuario:
      mostrar_solicitud_alta()
    else:
      registro_version = st.session_state.get("registro_version", 0)
      registro_key = f"registro_{registro_version}"
      with st.form(f"form_{registro_key}", clear_on_submit=False):
        avisos = {}
        reg_nombre = st.text_input("Nombre y Apellidos *", autocomplete="name", key=f"{registro_key}_nombre")
        avisos["nombre"] = st.empty()
        reg_email = st.text_input("Correo Electrónico *", key=f"{registro_key}_email")
        avisos["email"] = st.empty()
        reg_tel = st.text_input("Teléfono Móvil de contacto *", key=f"{registro_key}_tel")
        avisos["tel"] = st.empty()
        reg_password = st.text_input(
            "Contraseña de Acceso *",
            type="password",
            key=f"{registro_key}_password",
            autocomplete="new-password",
            help="Mínimo 12 caracteres, con letras y números.",
        )
        avisos["password"] = st.empty()
        reg_password_confirm = st.text_input(
            "Repite la contraseña *", type="password", autocomplete="new-password",
            key=f"{registro_key}_confirm"
        )
        avisos["confirm"] = st.empty()

        token_bootstrap = ""
        codigo_invitacion = ""
        if primer_usuario:
          st.info(
              "Primera alta: se creará la persona administradora inicial."
          )
          token_bootstrap = st.text_input(
              "Secreto de configuración inicial *",
              type="password",
              key=f"{registro_key}_bootstrap",
              help="Solo está en Streamlit Secrets; no se guarda en la aplicación.",
          )
        else:
          st.info(
              "Para proteger al grupo, las nuevas altas requieren un código de invitación de un solo uso."
          )
          codigo_invitacion = st.text_input(
              "Código de invitación *", type="password", key=f"{registro_key}_invitacion"
          )
        avisos["codigo"] = st.empty()

        st.markdown("**Fecha de Nacimiento (Día / Mes / Año):**")
        col_d, col_m, col_a = st.columns(3)
        with col_d:
          reg_dia = st.number_input("Día", 1, 31, 15, key=f"{registro_key}_dia")
        with col_m:
          reg_mes = st.number_input("Mes", 1, 12, 6, key=f"{registro_key}_mes")
        with col_a:
          reg_anio = st.number_input("Año", 1950, 2018, 1998, key=f"{registro_key}_anio")

        avisos["fecha"] = st.empty()
        reg_instrumento = st.selectbox(
            "Instrumento Principal",
            ["Repenike", "Caja", "Surdo", "Surdo de contra", "Ganza (bailarinas)"],
            key=f"{registro_key}_instrumento",
        )

        st.markdown("---")
        st.markdown(
            """
                  <div style="background: rgba(18, 18, 18, 0.7); border: 1px solid rgba(231, 76, 60, 0.3); border-radius: 8px; padding: 10px; margin-bottom: 12px;">
                      <p style="color: #E74C3C; font-size: 0.75rem; font-weight: 700; margin: 0 0 4px 0;">Protección de Datos y Derechos de Imagen (RGPD)</p>
                      <p style="color: #AAAAAA; font-size: 0.7rem; margin: 0;">De conformidad con el RGPD (UE 2016/679) y LOPDGDD 3/2018, los datos recabados por SAFARA PERCUSSION serán utilizados para la gestión interna del grupo y autorización de imagen en redes oficiales.</p>
                  </div>
                  """,
            unsafe_allow_html=True,
        )

        reg_acepta_rgpd = st.checkbox(
            "Acepto la política de privacidad y autorizo derechos de imagen *",
            key=f"{registro_key}_rgpd",
        )
        avisos["rgpd"] = st.empty()

        btn_reg_submit = st.form_submit_button("SOLICITAR ALTA")

        if btn_reg_submit:
          nombre_limpio = normalize_display_name(reg_nombre)
          email_limpio = validate_email(reg_email)
          telefono_limpio = validate_phone(reg_tel)
          error_nombre = validate_display_name(nombre_limpio)
          error_password = validate_password(reg_password)
          ya_registrado = not registro_supabase and any(
              normalized_name_key(nombre_limpio) == normalized_name_key(nombre)
              for nombre in st.session_state.usuarios_registrados
          )
          errores = {}
          if error_nombre:
            errores["nombre"] = error_nombre
          elif ya_registrado:
            errores["nombre"] = "Este nombre ya está registrado en el sistema."
          if not email_limpio:
            errores["email"] = "Introduce un correo electrónico válido."
          if not telefono_limpio:
            errores["tel"] = (
                "Introduce un teléfono válido. El número español debe tener 9 dígitos. "
                "Para otros países, incluye el prefijo internacional."
            )
          if error_password:
            errores["password"] = error_password
          if not reg_password_confirm:
            errores["confirm"] = "Repite la contraseña."
          elif reg_password != reg_password_confirm:
            errores["confirm"] = "Las contraseñas no coinciden."
          try:
            fecha_nac = datetime.date(reg_anio, reg_mes, reg_dia)
          except ValueError:
            errores["fecha"] = "Introduce una fecha de nacimiento válida."
          if not reg_acepta_rgpd:
            errores["rgpd"] = "Debes aceptar la casilla de Protección de Datos e Imagen."

          error_invitacion = "El código de invitación no es válido, ya se ha usado o ha caducado."
          if primer_usuario and not verify_bootstrap_token(token_bootstrap, obtener_token_bootstrap()):
            errores["codigo"] = "El secreto de configuración inicial no es válido."
          elif not primer_usuario and not codigo_invitacion.strip():
            errores["codigo"] = "Introduce el código de invitación."
          elif not primer_usuario and not errores and not usar_almacenamiento_supabase():
            if not invitacion_valida(codigo_invitacion):
              errores["codigo"] = error_invitacion

          for campo, mensaje in errores.items():
            avisos[campo].error(mensaje)

          if not errores:
            fecha_nac_str = fecha_nac.strftime("%d/%m/%Y")
            alta_completada = False
            password_salt, password_hash = hash_password(reg_password)
            nuevo_usuario = {
                "rol": "admin" if primer_usuario else "usuario",
                "password_salt": password_salt,
                "password_hash": password_hash,
                "email": email_limpio,
                "tel": telefono_limpio,
                "fnac": fecha_nac_str,
                "instrumento": reg_instrumento,
                "rgpd": True,
            }
            storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
            if storage is not None and usar_almacenamiento_supabase(storage):
              try:
                alta_guardada = storage.registrar_usuario(
                    nombre_limpio, nuevo_usuario, codigo_invitacion,
                    bootstrap_autorizado=primer_usuario,
                )
              except SupabaseRegistrationConflict:
                alta_guardada = None
                mensaje_error_alta = (
                    "No se pudo crear el alta con esos datos. Si ya tenías una cuenta, "
                    "contacta con Administración para recuperarla. Tu código sigue disponible."
                )
              except SupabaseStorageOperationError:
                alta_guardada = None
                mensaje_error_alta = "No se pudo guardar el alta. Inténtalo de nuevo en unos instantes."
              if alta_guardada is None:
                avisos["codigo"].error(mensaje_error_alta)
              elif not alta_guardada:
                mensaje = (
                    "El acceso inicial ya no está disponible. Recarga la página."
                    if primer_usuario else error_invitacion
                )
                avisos["codigo"].error(mensaje)
              else:
                st.session_state.usuarios_registrados[nombre_limpio] = nuevo_usuario
                registrar_auditoria("alta_usuario", nombre_limpio, nuevo_usuario["rol"])
                actualizar_informes_y_copias_en_segundo_plano()
                alta_completada = True
            elif registro_supabase:
              avisos["codigo"].error("No se pudo guardar el alta. Inténtalo de nuevo en unos instantes.")
            else:
              st.session_state.usuarios_registrados[nombre_limpio] = nuevo_usuario
              if not guardar_usuarios_excel():
                del st.session_state.usuarios_registrados[nombre_limpio]
                st.error("No se ha podido guardar el alta. Inténtalo de nuevo.")
              elif not primer_usuario and not consumir_invitacion(
                  codigo_invitacion, nombre_limpio
              ):
                del st.session_state.usuarios_registrados[nombre_limpio]
                guardar_usuarios_excel()
                avisos["codigo"].error("No se ha podido confirmar el código. Inténtalo de nuevo.")
              else:
                registrar_auditoria("alta_usuario", nombre_limpio, nuevo_usuario["rol"])
                alta_completada = True

            if alta_completada:
              invalidar_usuarios_compartidos()
              st.session_state.registro_version = registro_version + 1
              st.session_state.registro_alta_confirmada = True
              st.rerun()
      if st.session_state.pop("registro_alta_confirmada", False):
        st.success("¡Alta creada! Ya puedes acceder con tu contraseña.")
      st.markdown("</div>", unsafe_allow_html=True)

  st.stop()

# ==============================================================================
# --- APLICACIÓN PRINCIPAL (POST-LOGIN) ----------------------------------------
# ==============================================================================
usuario_actual = st.session_state.usuario_autenticado

# La sincronización de Google se programa al cambiar datos o a petición de
# Administración. Nunca se ejecuta al entrar: el acceso solo valida la cuenta
# y muestra la pantalla de trabajo sin depender de servicios externos.

def fase_semanal(ahora):
  if st.session_state.get("seccion_principal_safara", "Nuestras Movidas") == "Nuestras Movidas":
    ensayo = resolver_ensayo_actual(ahora)
    visible = resolver_ensayo_actual(ahora, recordatorio=True)
  else:
    ensayo = informacion_ensayo(ahora)
    visible = informacion_ensayo_visible(ahora)
  return (ensayo["ciclo_id"], ensayo["votacion_abierta"], visible["ciclo_id"],
          ensayo.get("pausado", False), visible.get("pausado", False),
          visible.get("ubicacion_nombre"), visible.get("motivo_pausa", ""))


def siguiente_bolo_confirmado(ahora):
  candidatos = []
  for bolo in st.session_state.get("actuaciones", []):
    estado = str(bolo.get("estado", "")).upper()
    if estado == "ANULADA":
      continue
    try:
      texto_fecha = str(bolo.get("fecha"))
      if "/" in texto_fecha:
        fecha = datetime.datetime.strptime(texto_fecha, "%d/%m/%Y").date()
      else:
        fecha = datetime.date.fromisoformat(texto_fecha[:10])
    except ValueError:
      continue
    hora_texto = str(bolo.get("hora") or "").strip()
    m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)(?!\d)", hora_texto)
    hora = datetime.time(int(m[1]), int(m[2])) if m else datetime.time(23, 59)
    if datetime.datetime.combine(fecha, hora, tzinfo=ahora.tzinfo) < ahora:
      continue
    candidatos.append((fecha, hora, bolo))
  for fecha, hora, bolo in sorted(candidatos, key=lambda item: (item[0], item[1])):
    if str(bolo.get("estado", "")).upper() != "CONFIRMADA":
      continue
    return fecha, hora, bolo
  return None


def bolos_pendientes_de_responder(actuaciones, usuario, fecha_actual):
  """Identifica únicamente encuestas abiertas de bolos no pasados y sin respuesta."""
  pendientes = []
  vistos = set()
  for bolo in actuaciones:
    identificador = bolo.get("id")
    estado = str(bolo.get("estado", "")).strip().upper()
    if not identificador or identificador in vistos or estado not in {"CONFIRMADA", "EVALUACION", "STANDBY"}:
      continue
    fecha = bolo.get("fecha")
    if isinstance(fecha, datetime.datetime):
      fecha = fecha.date()
    elif not isinstance(fecha, datetime.date):
      try:
        fecha = datetime.date.fromisoformat(str(fecha))
      except (TypeError, ValueError):
        continue
    if fecha < fecha_actual:
      continue
    vistos.add(identificador)
    if obtener_voto_usuario(f"bolo_{identificador}", usuario) not in {"SI", "NO", "BAJA_ADMIN"}:
      pendientes.append(identificador)
  return pendientes


def mostrar_aviso_bolos_pendientes(usuario, ahora):
  """No muestra recuentos si no se ha podido obtener una lectura válida de votos."""
  if not usuario or not st.session_state.get("actuaciones"):
    return
  if usar_almacenamiento_google() and not recargar_votos_sin_bloquear():
    return
  if "votos_historial" not in st.session_state:
    return
  pendientes = bolos_pendientes_de_responder(st.session_state.actuaciones, usuario, ahora.date())
  cantidad = len(pendientes)
  if not cantidad:
    return
  texto = "Tienes 1 actuación pendiente de responder" if cantidad == 1 else f"Tienes {cantidad} actuaciones pendientes de responder"
  with st.container(key="aviso_bolos_pendientes"):
    if st.button(f"🥁 {texto} · RESPONDER AHORA ›", key="acceso_bolos_pendientes",
                 type="primary", use_container_width=True):
      st.session_state["_destino_recordatorio_safara"] = "Agenda & Bolos"
      st.rerun()


def texto_recordatorio_bolo(fecha, ahora, bolo):
  """Construye la tarjeta sin nuevas consultas y calcula días en hora local."""
  titulo = escapar_html(str(bolo.get("titulo") or "Actuación").strip())
  hora = escapar_html(str(bolo.get("hora") or "Hora por confirmar").strip())
  lugar = escapar_html(str(bolo.get("lugar") or "Ubicación por confirmar").strip())
  dias = max(0, (fecha - ahora.date()).days)
  cuenta = "¡Es hoy!" if dias == 0 else ("¡Mañana!" if dias == 1 else f"¡Quedan {dias} días!")
  return (
      f"🥁 **PRÓXIMO BOLO**  \n**{titulo}**  \n"
      f"📅 {fecha:%d/%m/%Y} · {hora}  \n📍 {lugar}  \n"
      f"⏳ **{cuenta}** ›"
  )


@st.fragment(run_every="15s")
def mostrar_recordatorio_superior():
  programar_avisos_operativos()
  ahora = datetime.datetime.now(ZoneInfo("Europe/Madrid"))
  fase = fase_semanal(ahora)
  if fase != st.session_state.get("_fase_semanal_dibujada"):
    if st.session_state.get("seccion_principal_safara") == "Nuestras Movidas":
      recargar_votos_sin_bloquear()
      st.rerun()
    st.session_state["_fase_semanal_dibujada"] = fase
  if supabase_storage_enabled(st.secrets):
    anteriores = st.session_state.get("actuaciones", [])
    actuales = cargar_bolos_compartidos()
    st.session_state.actuaciones = actuales
    if st.session_state.get("seccion_principal_safara") == "Agenda & Bolos" and anteriores != actuales:
      st.rerun()
  elif "actuaciones" not in st.session_state:
    st.session_state.actuaciones = cargar_actuaciones_desde_fuentes()
  mostrar_aviso_bolos_pendientes(st.session_state.get("usuario_autenticado"), ahora)
  siguiente = siguiente_bolo_confirmado(ahora)
  if siguiente:
    fecha, _, bolo = siguiente
    texto = texto_recordatorio_bolo(fecha, ahora, bolo)
    destino = "Agenda & Bolos"
  else:
    ensayo = resolver_ensayo_actual(ahora, recordatorio=True)
    encabezado = "Ensayo de hoy" if ensayo["fecha"] == ahora.date() else "Próximo ensayo"
    lugar = escapar_html(ensayo["ubicacion_nombre"]) if ensayo["plan_disponible"] else "Sede por comprobar"
    horario = f"{ensayo['fecha']:%d/%m} · {ensayo['hora']}"
    if ensayo["pausado"]:
      texto = f"**Ensayo en pausa** · {ensayo['fecha']:%d/%m} ›"
    else:
      texto = f"**{encabezado}** · {horario} · {lugar} · ¡Y luego se cena! ›"
    destino = "Nuestras Movidas"
  if st.button(
      texto, key="recordatorio_safara", type="primary" if siguiente else "secondary",
      use_container_width=True,
  ):
    st.session_state["_destino_recordatorio_safara"] = destino
    st.rerun()


@st.fragment(run_every="30s")
def mostrar_puntuacion_safarers(usuario):
  st.markdown("#### Puntuación asistencia Safarers")
  storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
  if not usar_almacenamiento_supabase(storage):
    st.caption("La puntuación estará disponible al recuperar la base segura.")
    return
  lectura = cargar_puntuacion_asistencia_remota(storage)
  if lectura.get("disponible"):
    st.session_state.puntuacion_asistencia_ultima_2027 = lectura["puntos"]
  puntos = st.session_state.get("puntuacion_asistencia_ultima_2027", [])
  if not puntos:
    st.caption("La puntuación se está actualizando." if not lectura.get("disponible") else "Todavía no hay puntos para mostrar.")
    return
  por_nombre = {p["nombre"]: p for p in puntos}
  propios = por_nombre.get(usuario)
  if propios:
    esta_semana = int((propios.get("semanas") or [0])[-1])
    st.caption(f"Tus puntos · {int(propios['puntos'])} · +{esta_semana} esta semana")
  if not st.toggle("Ver evolución", key="abrir_evolucion_safara"):
    return
  nombres = sorted(por_nombre, key=str.casefold)
  persona = st.selectbox("Safarer", nombres, index=nombres.index(usuario) if usuario in nombres else 0,
                         key="selector_puntuacion_asistencia")
  datos = por_nombre[persona]
  semanas = [int(p) for p in datos.get("semanas", [0, 0, 0, 0])]
  lunes = datetime.datetime.now(ZoneInfo("Europe/Madrid")).date()
  lunes -= datetime.timedelta(days=lunes.weekday())
  maximo = max(1, *semanas)
  barras = []
  for i, puntos_semana in enumerate(semanas):
    fecha = lunes - datetime.timedelta(weeks=3 - i)
    barras.append(
        f'<div class="safara-score-week">{fecha:%d/%m}'
        f'<progress max="{maximo}" value="{puntos_semana}" aria-label="Semana del {fecha:%d/%m}"></progress>'
        f'{puntos_semana} pt</div>'
    )
  st.markdown('<div class="safara-score-bars">' + "".join(barras) + '</div>', unsafe_allow_html=True)
  st.caption(f"{int(datos['puntos'])} puntos en total · {int(datos['ensayos'])} ensayos · "
             f"{int(datos['actuaciones'])} bolos. Evolución por semana de confirmación.")


@st.cache_data(ttl=600, show_spinner=False, max_entries=1)
def cargar_archivo_actuaciones(_storage):
  return _storage.leer_actuaciones_historicas()


@st.fragment
def mostrar_historico_actuaciones():
  st.markdown("### Histórico de actuaciones")
  storage = obtener_almacenamiento_google()
  if not usar_almacenamiento_supabase(storage):
    st.caption("El histórico estará disponible al conectar la base segura.")
    return
  try:
    actuaciones = cargar_archivo_actuaciones(storage)
  except SupabaseStorageOperationError:
    st.caption("No se pudo consultar el histórico. Inténtalo más tarde.")
    return
  if not actuaciones:
    st.caption("Todavía no hay actuaciones en el histórico.")
    return

  temporadas = {anio: [] for anio in (2024, 2025, 2026)}
  for actuacion in actuaciones:
    temporadas[actuacion["fecha"].year].append(actuacion)
  maximo = max(1, *(len(registros) for registros in temporadas.values()))
  barras = []
  for anio, registros in temporadas.items():
    confirmadas = sum(fila["estado"] == "CONFIRMADA" for fila in registros)
    anuladas = len(registros) - confirmadas
    etiqueta = f"{confirmadas} confirmadas · {anuladas} anuladas"
    totales = []
    for estado_resumen, nombre_resumen in (("CONFIRMADA", "Confirmadas"), ("ANULADA", "Anuladas")):
      importes = [fila["importe"] for fila in registros
                  if fila["estado"] == estado_resumen and fila.get("importe") is not None]
      total = f"{formato_espanol(sum(importes))} €" if importes else "sin importes registrados"
      totales.append(f"{nombre_resumen} · {total}")
    resumen_importes = " / ".join(totales)
    barras.append(
        f'<div class="safara-archivo-fila"><span class="safara-archivo-anio">{anio}</span>'
        '<div><div class="safara-archivo-pista" aria-hidden="true">'
        f'<div class="safara-archivo-si" style="width:{100 * confirmadas / maximo:.2f}%"></div>'
        f'<div class="safara-archivo-no" style="width:{100 * anuladas / maximo:.2f}%"></div>'
        f'</div><div class="safara-archivo-recuento">{etiqueta}</div>'
        f'<div class="safara-archivo-recuento">{resumen_importes}</div></div></div>'
    )
  st.markdown('<div class="safara-archivo">' + "".join(barras) + '</div>', unsafe_allow_html=True)

  anio = st.radio("Temporada", tuple(reversed(temporadas)), horizontal=True, key="historico_temporada")
  filtro = st.selectbox("Estado", ["Todas", "Confirmadas", "Anuladas"], key="historico_estado")
  estado = {"Confirmadas": "CONFIRMADA", "Anuladas": "ANULADA"}.get(filtro)
  visibles = [fila for fila in temporadas[anio] if estado is None or fila["estado"] == estado]
  if not visibles:
    st.caption("No hay actuaciones con ese estado en esta temporada.")
    return
  listado = []
  for fila in visibles:
    clase_estado = " safara-archivo-estado-anulada" if fila["estado"] == "ANULADA" else ""
    importe = fila.get("importe")
    importe_texto = f"{formato_espanol(importe)} €" if importe is not None else "Sin importe registrado"
    listado.append(
        f'<div class="safara-archivo-evento"><strong>{escapar_html(fila["evento"])}</strong><br>'
        f'{fila["fecha"]:%d/%m/%Y} · <span class="safara-archivo-estado{clase_estado}">'
        f'{fila["estado"].capitalize()}</span> · {importe_texto}</div>'
    )
  st.markdown("".join(listado), unsafe_allow_html=True)


st.session_state["_fase_semanal_dibujada"] = fase_semanal(datetime.datetime.now(ZoneInfo("Europe/Madrid")))

src_avatar = url_recurso_visual(logo_fuego_file) if logo_fuego_file else None
img_html = f'<img src="{src_avatar}" alt="">' if src_avatar else '<span aria-hidden="true">S</span>'

with st.container(key="cabecera_safara"):
  cabecera_saludo, cabecera_salida = st.columns([4, 1], gap="small", vertical_alignment="top")
  with cabecera_saludo:
    st.markdown(
        f'<div class="safara-cabecera"><div class="safara-cabecera-logo">{img_html}</div>'
        f'<div class="safara-cabecera-copy"><h3>¡Hola, {escapar_html(usuario_actual)}!</h3>'
        f'<p>{obtener_fecha_espanol()}</p></div></div>',
        unsafe_allow_html=True,
    )
  with cabecera_salida:
    if st.button("⏻ Me piro", key="btn_logout_piro", help="Cerrar sesión"):
      cerrar_sesion_navegador()
      st.session_state.mostrar_recuperacion = False
      st.rerun()

mostrar_aviso_verificacion_correo(usuario_actual)
mostrar_perfil_personal(usuario_actual)
mostrar_recordatorio_superior()

st.markdown(
    f'<div class="frase-chapa-badge safara-frase-cabecera">"{random.choice(FRASES_SAFARA)}"</div>',
    unsafe_allow_html=True,
)

seccion_activa = st.radio(
    "Sección principal",
    ["Nuestras Movidas", "Agenda & Bolos", "Caja & Finanzas", "Administración"],
    horizontal=True,
    label_visibility="collapsed",
    key="seccion_principal_safara",
)


@st.cache_data(ttl=15, show_spinner=False)
def cargar_extraordinarios(_storage):
  return operativa.listar_extraordinarios(_storage)


def mostrar_ensayos_extraordinarios(usuario, ahora):
  storage = almacenamiento_sesiones_navegador()
  if storage is None:
    return
  try:
    eventos = cargar_extraordinarios(storage)
  except SupabaseStorageOperationError:
    st.caption("Los avisos extraordinarios se están actualizando.")
    return
  for evento in eventos:
    if not evento["publicar"]:
      if evento["aviso"]:
        st.info(evento["aviso"])
      continue
    st.markdown(f"#### {escapar_html(evento['titulo'])}")
    st.caption(f"{evento['fecha']:%d/%m/%Y} · {evento['hora']:%H:%M} · {evento['lugar']}")
    if evento["aviso"]:
      st.info(evento["aviso"])
    if evento["apertura"] <= ahora < evento["cierre"]:
      render_control_encuesta_en_vivo(f"extra_{evento['id']}", usuario, f"extraordinario_{evento['id']}")
    elif ahora < evento["apertura"]:
      st.caption(f"Votación desde el {evento['apertura'].astimezone(ZoneInfo('Europe/Madrid')):%d/%m a las %H:%M}.")
    else:
      st.caption("Votación cerrada.")


def gestionar_extraordinarios(usuario):
  st.subheader("Ensayos extraordinarios")
  storage = almacenamiento_sesiones_navegador()
  if storage is None:
    st.warning("La conexión segura no está disponible.")
    return
  try:
    eventos = {e["id"]: e for e in operativa.listar_extraordinarios(storage, True)}
  except SupabaseStorageOperationError:
    st.warning("No se pudieron consultar los ensayos extraordinarios.")
    return
  id_evento = st.selectbox("Ensayo extraordinario", [None, *eventos], format_func=lambda i:
      "Nuevo ensayo extraordinario" if i is None else f"{eventos[i]['fecha']:%d/%m/%Y} · {eventos[i]['titulo']}")
  evento = eventos.get(id_evento, {})
  zona = ZoneInfo("Europe/Madrid")
  ahora = datetime.datetime.now(zona)
  fecha_base = evento.get("fecha") or ahora.date()
  hora_base = evento.get("hora") or datetime.time(19,30)
  apertura_base = evento.get("apertura") or ahora
  cierre_base = evento.get("cierre") or datetime.datetime.combine(fecha_base, hora_base, tzinfo=zona)
  with st.form(f"plan_extraordinario_{id_evento}"):
    titulo = st.text_input("Título", evento.get("titulo", "Ensayo extraordinario"), max_chars=150)
    fecha = st.date_input("Fecha", fecha_base)
    hora = st.time_input("Hora", hora_base)
    lugar = st.text_input("Lugar", evento.get("lugar") or "", max_chars=200)
    aviso = st.text_area("Aviso para los Safarers", evento.get("aviso") or "", max_chars=500)
    publicar = st.checkbox("Publicar encuesta", value=bool(evento.get("publicar")))
    st.caption("Completa hora, lugar y fechas de votación al confirmar el ensayo.")
    abrir_fecha = st.date_input("Fecha de apertura", apertura_base.astimezone(zona).date())
    abrir_hora = st.time_input("Hora de apertura", apertura_base.astimezone(zona).time())
    cerrar_fecha = st.date_input("Fecha de cierre", cierre_base.astimezone(zona).date())
    cerrar_hora = st.time_input("Hora de cierre", cierre_base.astimezone(zona).time())
    avisar = st.checkbox("Avisar por correo al abrir la encuesta", value=evento.get("avisar", True))
    guardar = st.form_submit_button("GUARDAR ENSAYO EXTRAORDINARIO")
    if guardar:
      datos = dict(titulo=titulo, fecha=fecha, hora=hora if publicar else None, lugar=lugar,
          apertura=datetime.datetime.combine(abrir_fecha, abrir_hora, tzinfo=zona) if publicar else None,
          cierre=datetime.datetime.combine(cerrar_fecha, cerrar_hora, tzinfo=zona) if publicar else None,
          aviso=aviso, publicar=publicar, avisar=avisar)
      try:
        resultado = operativa.guardar_extraordinario(storage, usuario, datos, id_evento)
      except SupabaseStorageOperationError:
        resultado = "error"
      if resultado == "guardado":
        cargar_extraordinarios.clear()
        programar_avisos_operativos(forzar=True)
        st.success("Ensayo extraordinario guardado.")
      else:
        st.error("No se pudo guardar. Revisa las fechas, el horario, el lugar y los permisos.")


def gestionar_contrato_y_participantes(actuacion, usuario):
  storage = almacenamiento_sesiones_navegador()
  if storage is None:
    return
  bid = actuacion["id"]
  st.markdown("#### Contrato de la actuación")
  estado_actual = actuacion.get("contrato_estado") or "PENDIENTE"
  with st.form(f"contrato_bolo_{bid}"):
    estado = st.selectbox("Estado del contrato", ["PENDIENTE", "FIRMADO"], index=int(estado_actual == "FIRMADO"))
    documento = st.file_uploader("Contrato PDF privado (opcional, máximo 5 MB)", type=["pdf"])
    guardar = st.form_submit_button("GUARDAR CONTRATO")
    if guardar:
      try:
        resultado = operativa.guardar_contrato(storage, bid, estado, usuario,
            (documento.name, documento.getvalue()) if documento else None)
      except SupabaseStorageOperationError:
        resultado = "error"
      if resultado == "guardado":
        cargar_bolos_compartidos.clear()
        actuacion["contrato_estado"] = estado
        programar_avisos_operativos(forzar=True)
        st.success("Contrato guardado.")
      else:
        st.error("No se pudo guardar el contrato. Comprueba el PDF y los permisos.")
  if st.toggle("Consultar contrato e historial", key=f"historial_contrato_{bid}"):
    try:
      documento = operativa.leer_contrato_privado(storage, bid, usuario)
      if documento:
        st.download_button("Descargar contrato privado", bytes(documento["contenido"]),
            file_name=documento["fichero"], mime="application/pdf", key=f"descargar_contrato_{bid}")
      for h in operativa.historial_contrato(storage, bid, usuario):
        st.caption(f"{h['realizado_en']:%d/%m/%Y %H:%M} · {h['anterior']} → {h['nuevo']} · {h['administrador']}")
    except SupabaseStorageOperationError:
      st.warning("No se pudo consultar el contrato.")
  if st.toggle("Gestionar bajas de participantes", key=f"bajas_bolo_{bid}"):
    try:
      participantes = operativa.listar_participantes(storage, bid, usuario)
    except SupabaseStorageOperationError:
      st.warning("No se pudieron consultar los participantes.")
      return
    activos = {p["uid"]: p for p in participantes if not p["realizada_en"]}
    for p in participantes:
      if p["realizada_en"]:
        st.caption(f"{p['nombre']} · Baja {p['realizada_en']:%d/%m/%Y} · {p['motivo']}")
    if not activos:
      st.caption("No hay asistentes confirmados disponibles para dar de baja.")
      return
    with st.form(f"baja_bolo_{bid}"):
      uid = st.selectbox("Safarer", list(activos), format_func=lambda i: activos[i]["nombre"])
      motivo = st.text_input("Motivo de la baja", max_chars=500)
      confirmacion = st.checkbox("Confirmo la baja de este participante")
      guardar = st.form_submit_button("REGISTRAR BAJA")
      if guardar:
        if not (confirmacion and motivo.strip()):
          st.error("Indica el motivo y confirma la baja.")
        else:
          try:
            ok = operativa.dar_baja_participante(storage, bid, uid, motivo, usuario)
          except SupabaseStorageOperationError:
            ok = False
          if ok:
            invalidar_votos_compartidos()
            cargar_bolos_compartidos.clear()
            programar_avisos_operativos(forzar=True)
            st.success("Baja registrada. Se conserva el voto original.")
          else:
            st.error("No se pudo registrar la baja.")


# --- PESTAÑA 1: NUESTRAS MOVIDAS ---
if seccion_activa == "Nuestras Movidas":
  cumpleaneros_hoy = []
  for nombre_u, u_data in st.session_state.usuarios_registrados.items():
    fnac = u_data.get("fnac")
    if fnac and isinstance(fnac, str) and "/" in fnac:
      try:
        p_dia, p_mes, _ = fnac.split("/")
        if int(p_dia) == hoy_m.day and int(p_mes) == hoy_m.month:
          cumpleaneros_hoy.append(nombre_u)
      except:
        pass

  if cumpleaneros_hoy:
    for c_nombre in cumpleaneros_hoy:
      st.markdown(
          f"""
                <div style="background: linear-gradient(135deg, #E74C3C 0%, #900C3F 100%); border-radius: 14px; padding: 14px; text-align: center; margin-bottom: 15px; color: #FFF; box-shadow: 0 4px 15px rgba(231, 76, 60, 0.4);">
                    <strong style="font-size: 16px; color: #FFF;">¡HOY ES EL CUMPLEAÑOS DE {c_nombre.upper()}!</strong><br>
                    <span style="font-size: 13px; font-style: italic; font-weight: 600; color: #DDD;">"{random.choice(FRASES_CUMPLE)}"</span>
                </div>
            """,
          unsafe_allow_html=True,
      )

  ahora_semana = datetime.datetime.now(ZoneInfo("Europe/Madrid"))
  mostrar_ensayos_extraordinarios(usuario_actual, ahora_semana)
  ensayo_info = resolver_ensayo_actual(ahora_semana)
  ensayo_visible = resolver_ensayo_actual(ahora_semana, recordatorio=True)
  url_maps = UBICACIONES_ENSAYO.get(ensayo_visible["ubicacion_nombre"])
  abierta = ensayo_info["votacion_abierta"]
  mostrar_cena = (ensayo_info["ciclo_id"] == ensayo_visible["ciclo_id"]
                  and not ensayo_info["pausado"])
  if not ensayo_info["plan_disponible"] or not ensayo_visible["plan_disponible"]:
    estado_semana = "La planificación se está actualizando."
  elif ensayo_visible["pausado"]:
    estado_semana = ensayo_visible["motivo_pausa"] or "Las encuestas están cerradas por pausa del ensayo."
  elif ensayo_info["pausado"]:
    estado_semana = ensayo_info["motivo_pausa"] or "Las encuestas están cerradas por pausa del ensayo."
  elif not abierta:
    estado_semana = "Próxima votación de ensayo: lunes a las 08:00."
  else:
    estado_semana = ""

  with st.container(key="viernes_safara", border=mostrar_cena):
    if mostrar_cena:
      st.markdown('<h3 class="safara-viernes-titulo">Este viernes en SAFARA</h3>', unsafe_allow_html=True)
    titulo_ensayo = "Ensayo de hoy" if ensayo_visible["fecha"] == ahora_semana.date() else "Próximo ensayo"
    if ensayo_visible["pausado"]:
      st.markdown(f"#### {titulo_ensayo}")
      st.caption(f"{ensayo_visible['fecha']:%d/%m} · En pausa.")
    else:
      fin_de_semana = not mostrar_cena
      sede = ensayo_visible["ubicacion_nombre"] if ensayo_visible["plan_disponible"] else "Sede por comprobar"
      fecha_larga = obtener_fecha_espanol(ensayo_visible["fecha"]).replace(",", "", 1).capitalize()
      clase = " fin-de-semana" if fin_de_semana else ""
      mapa = (
          f'<a class="safara-maps-link" href="{escapar_html(url_maps)}" target="_blank" '
          'rel="noopener noreferrer" aria-label="Cómo llegar en Google Maps">'
          '<span><i aria-hidden="true">📍</i> Cómo llegar ›</span></a>'
          if url_maps and ensayo_visible["plan_disponible"] else ""
      )
      apertura = (
          '<div class="safara-ensayo-apertura">Ensayo y cena · Votaciones desde el lunes a las 08:00</div>'
          if fin_de_semana and ensayo_visible["plan_disponible"] else ""
      )
      st.markdown(
          f'<div class="safara-ensayo-tarjeta{clase}"><h4>{titulo_ensayo}</h4>'
          f'<strong class="safara-ensayo-fecha">{fecha_larga} · {escapar_html(ensayo_visible["hora"].removesuffix("h"))}</strong>'
          f'<div class="safara-ensayo-sede"><span>{escapar_html(sede)}</span>{mapa}</div>'
          f'{apertura}</div>',
          unsafe_allow_html=True,
      )
    if abierta:
      render_control_encuesta_en_vivo(
          "ensayo_proximo", usuario_actual, "encuesta_ensayo_actual"
      )
    elif estado_semana and (mostrar_cena or not ensayo_visible["plan_disponible"] or ensayo_visible["pausado"]):
      st.caption(estado_semana)
    if mostrar_cena:
      st.markdown(
          '<h4 class="safara-viernes-cena">¿Hoy se cena después del ensayo?</h4>',
          unsafe_allow_html=True,
      )
      if abierta:
        render_control_encuesta_en_vivo(
            "cena_proxima", usuario_actual, "encuesta_cena_actual"
        )
      else:
        st.caption("Votación cerrada.")
  mostrar_puntuacion_safarers(usuario_actual)

  if st.button("Consultar historial de ensayos", key="consultar_historial_ensayos"):
    historial_ensayos = sincronizar_historial_ensayos()
    if historial_ensayos:
      ensayos_confirmados = sum(
          1 for ensayo in historial_ensayos if ensayo.get("estado") == "CONFIRMADO"
      )
      st.caption(
          f"Historial técnico: {ensayos_confirmados} ensayos confirmados de "
          f"{len(historial_ensayos)} semanas cerradas."
      )
      historial_visible = pd.DataFrame(historial_ensayos)
      columnas_historial = [
          columna for columna in (
              "fecha", "ubicacion", "estado", "asistentes_confirmados",
              "asistentes_reales", "motivo",
          ) if columna in historial_visible.columns
      ]
      st.dataframe(historial_visible[columnas_historial], use_container_width=True)
    else:
      st.info("Aún no hay ensayos cerrados en el historial.")

  st.markdown("---")

  st.markdown(
      "<h4 style='color: #E74C3C;'>Evolución de Actuaciones Safara</h4>",
      unsafe_allow_html=True,
  )

  actuaciones_validas = [
      actuacion for actuacion in st.session_state.get("actuaciones", [])
      if str(actuacion.get("estado", "")).upper() != "ANULADA"
  ]
  actuaciones_por_anio = {}
  for actuacion in actuaciones_validas:
    fecha_actuacion = actuacion.get("fecha")
    try:
      if isinstance(fecha_actuacion, datetime.date):
        anio_actuacion = fecha_actuacion.year
      else:
        texto_fecha = str(fecha_actuacion)
        anio_actuacion = int(
            texto_fecha.split("/")[-1] if "/" in texto_fecha
            else texto_fecha[:4]
        )
    except (TypeError, ValueError):
      continue
    actuaciones_por_anio[anio_actuacion] = actuaciones_por_anio.get(anio_actuacion, 0) + 1
  if actuaciones_por_anio:
    columnas_anios = st.columns(min(len(actuaciones_por_anio), 3))
    for indice, (anio, cantidad) in enumerate(sorted(actuaciones_por_anio.items())):
      columnas_anios[indice % len(columnas_anios)].metric(str(anio), f"{cantidad} bolos")
    st.caption(f"{len(actuaciones_validas)} actuaciones registradas sin anular.")
  else:
    st.info("Todavía no hay actuaciones registradas para mostrar.")

  st.markdown("---")

  st.markdown('<h4 class="safara-redes-titulo">Safara en redes sociales</h4>', unsafe_allow_html=True)
  st.markdown(
      '<a class="safara-web-card" href="https://safarapercussion.com/" '
      'target="_blank" rel="noopener noreferrer">'
      '<strong>SAFARA EN DIRECTO</strong><span>Actuaciones, fotos y contacto</span>'
      '<span class="safara-web-dominio">safarapercussion.com ↗</span></a>',
      unsafe_allow_html=True,
  )
  st.markdown(
      '<div class="safara-social-grid">'
      '<a class="safara-social-card" href="https://www.instagram.com/safarapercussion/" '
      'target="_blank" rel="noopener noreferrer">'
      '<img src="https://safarapercussion.com/wp-content/uploads/2024/04/img_7410.jpeg" alt="" loading="lazy">'
      '<strong>Instagram Oficial ↗</strong></a>'
      '<a class="safara-social-card" href="https://www.tiktok.com/@safarapercussion" '
      'target="_blank" rel="noopener noreferrer">'
      '<img src="https://safarapercussion.com/wp-content/uploads/2024/04/img_8808-2.jpg" alt="" loading="lazy">'
      '<strong>TikTok Oficial ↗</strong></a></div>',
      unsafe_allow_html=True,
  )

  st.markdown("---")

  st.markdown(
      "<h4 style='color: #E74C3C;'>El Confesionario</h4>",
      unsafe_allow_html=True,
  )
  with st.form("form_confesionario_directo", clear_on_submit=True):
    confesion_txt = st.text_area(
        "Tu mensaje confidencial para el grupo",
        placeholder="Escribe tu idea o propuesta aquí...",
        key="confesion_input_txt",
    )
    btn_enviar_conf = st.form_submit_button("ENVIAR AL CONFESIONARIO")

    if btn_enviar_conf:
      if confesion_txt and confesion_txt.strip():
        fecha_actual_str = datetime.datetime.now(
            ZoneInfo("Europe/Madrid")
        ).strftime("%d/%m/%Y %H:%M")
        nuevo_msg = {
            "fecha": fecha_actual_str,
            "usuario": usuario_actual,
            "mensaje": confesion_txt.strip(),
        }
        storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
        if usar_almacenamiento_supabase(storage):
          try:
            storage.guardar_confesion(usuario_actual, confesion_txt.strip())
            confesion_guardada = True
          except SupabaseStorageOperationError:
            confesion_guardada = False
        else:
          st.session_state.confesionario_mensajes.append(nuevo_msg)
          confesion_guardada = guardar_confesionario_excel()
        if confesion_guardada:
          if usar_almacenamiento_supabase(storage):
            st.session_state.confesionario_mensajes.append(nuevo_msg)
          registrar_auditoria("mensaje_confesionario", usuario_actual)
          st.success("¡Mensaje guardado con éxito en el confesionario!")
        else:
          if not usar_almacenamiento_supabase(storage):
            st.session_state.confesionario_mensajes.pop()
          st.error("No se ha podido guardar tu mensaje. Inténtalo de nuevo.")
      else:
        st.error("Por favor, escribe un mensaje antes de enviar.")

# ==============================================================================
# --- PESTAÑA 2: AGENDA & BOLOS (ENCUESTAS HORIZONTALES SIN REDIRECCIÓN) ------
# ==============================================================================
if seccion_activa == "Agenda & Bolos":
  st.markdown(
      "<h3 style='color: #E74C3C;'>Agenda de Actuaciones y Encuestas</h3>",
      unsafe_allow_html=True,
  )

  actuaciones_list = st.session_state.get("actuaciones", [])
  # Mantén el orden original dentro de cada grupo y deja las pendientes arriba.
  lectura_valida = recargar_votos_sin_bloquear() if usar_almacenamiento_google() else "votos_historial" in st.session_state
  if lectura_valida:
    pendientes_ids = set(bolos_pendientes_de_responder(actuaciones_list, usuario_actual, datetime.datetime.now(ZoneInfo("Europe/Madrid")).date()))
    actuaciones_list = sorted(actuaciones_list, key=lambda ev: ev.get("id") not in pendientes_ids)

  if not actuaciones_list:
    st.info("No hay actuaciones o bolos registrados por ahora.")
  else:
    for ev in actuaciones_list:
      bolo_id = ev["id"]
      encuesta_key = f"bolo_{bolo_id}"

      votos_bolo_df = obtener_todos_votos_encuesta(encuesta_key)
      confirmados_bolo = (
          votos_bolo_df[votos_bolo_df["respuesta"] == "SI"]["usuario_id"].tolist()
          if not votos_bolo_df.empty
          else []
      )
      num_conf = len(confirmados_bolo)

      estado_ev_raw = str(ev.get("estado", "")).upper()
      es_anulada = estado_ev_raw == "ANULADA"
      es_confirmada_oficial = estado_ev_raw == "CONFIRMADA"
      es_bolo_confirmado = es_confirmada_oficial and not es_anulada

      if es_anulada:
        estado_badge, color_badge = "Anulada", "#ff9e96"
      elif es_bolo_confirmado:
        estado_badge = "Confirmada"
        color_badge = "#9bdfab"
      elif estado_ev_raw == "STANDBY":
        estado_badge, color_badge = f"Standby · {num_conf} confirmaciones", "#eabe7f"
      else:
        estado_badge = f"En evaluación · {num_conf}/{QUORUM_BOLO_MINIMO} confirmaciones"
        color_badge = "#f4c378"

      f_ev_str = fecha_actuacion_visible(ev.get("fecha"))
      titulo_ev_html = escapar_html(ev.get("titulo"))
      hora_ev_html = escapar_html(ev.get("hora"))
      lugar_ev_html = escapar_html(ev.get("lugar"))

      fecha_y_hora = " · ".join(x for x in (escapar_html(f_ev_str), hora_ev_html) if x)
      lugar_html = f"<span>📍 {lugar_ev_html}</span>" if lugar_ev_html else ""
      importe_bolo = ev.get("importe")
      etiqueta_importe = "Importe acordado" if es_confirmada_oficial else "Importe propuesto"
      importe_html = (
          f'<p class="safara-bolo-importe"><strong>{etiqueta_importe}</strong> · {formato_espanol(importe_bolo)} €</p>'
          if importe_bolo is not None else ""
      )
      ropa_bolo = ev.get("ropa_actuacion") or {}
      prendas = [escapar_html(ropa_bolo[prenda]) for prenda in ("camiseta", "pantalon", "sudadera") if ropa_bolo.get(prenda)]
      ropa_html = (
          f'<p class="safara-bolo-ropa"><strong>Ropa actuación:</strong> {" · ".join(prendas)}</p>'
          if es_bolo_confirmado and prendas else ""
      )
      url_bolo = validar_enlace_maps(ev.get("enlace_maps"))
      mapa_bolo = (
          f'<a class="safara-maps-link" href="{escapar_html(url_bolo)}" target="_blank" '
          'rel="noopener noreferrer"><span>📍 Cómo llegar ›</span></a>'
          if url_bolo and not es_anulada else ""
      )
      aviso_bolo = (
          f'<p class="safara-bolo-meta">Actualizado · {escapar_html(ev["cambios_aviso"])}</p>'
          if ev.get("cambios_aviso") and not es_anulada else ""
      )
      firmado = ev.get("contrato_estado") == "FIRMADO"
      contrato_html = (f'<p class="safara-bolo-meta" style="color:{"#9bdfab" if firmado else "#eabe7f"}">'
                       f'{"🟢 Contrato firmado" if firmado else "🟠 Contrato pendiente de firmar"}</p>')
      encuentro_html = (f'<p class="safara-bolo-meta">Punto de encuentro · {escapar_html(ev["punto_encuentro"])}</p>'
                        if ev.get("punto_encuentro") else "")
      st.markdown(
          f'<article class="safara-bolo" style="--estado-bolo:{color_badge}">'
          f'<span class="safara-bolo-estado">{estado_badge}</span><h4>{titulo_ev_html}</h4>'
          f'<div class="safara-bolo-meta"><span>📅 {fecha_y_hora}</span>{lugar_html}</div>'
          f'{importe_html}{encuentro_html}{ropa_html}{contrato_html}{mapa_bolo}{aviso_bolo}</article>',
          unsafe_allow_html=True,
      )

      if es_anulada:
        st.markdown(
            """
                <div style="background: rgba(231, 76, 60, 0.15); border: 1px solid #E74C3C; border-radius: 10px; padding: 10px; text-align: center; margin: 10px 0;">
                    <p style="color: #E74C3C; font-weight: 800; font-size: 13px; margin: 0;">🚫 Esta actuación ha sido anulada. Votaciones cerradas.</p>
                </div>
            """,
            unsafe_allow_html=True,
        )
      else:
        render_control_encuesta_en_vivo(
            encuesta_key, usuario_actual, f"encuesta_bolo_{bolo_id}"
        )
        if es_confirmada_oficial and usuario_actual in confirmados_bolo:
          uid = st.session_state.usuarios_registrados.get(usuario_actual, {}).get("usuario_uuid")
          storage = almacenamiento_sesiones_navegador()
          if uid and storage:
            try:
              version = operativa.version_calendario(storage, bolo_id, uid)
              ics = operativa.crear_ics(operativa._datos_evento(ev), uid, version)
              with st.container(key=f"calendario_accion_{bolo_id}"):
                st.download_button("▣ Añadir a mi calendario", ics, file_name=f"SAFARA_{bolo_id}.ics",
                                   mime="text/calendar", key=f"calendario_bolo_{bolo_id}")
            except (SupabaseStorageOperationError, ValueError, TypeError):
              st.caption("El calendario estará disponible cuando la fecha y hora sean válidas.")

      st.markdown("---")

  st.divider()
  mostrar_historico_actuaciones()

# --- PESTAÑA 3: CAJA & FINANZAS ---
if seccion_activa == "Caja & Finanzas":
  if not preparar_finanzas("reintentar_finanzas_socio"):
    st.stop()
  gastos_abonados_total = (
      st.session_state.gastos[
          st.session_state.gastos["Reembolsado"] == "ABONADO"
      ]["Importe"].sum()
      if not st.session_state.gastos.empty
      else 0.0
  )
  saldo_dinamico_actual = st.session_state.saldo_caja - gastos_abonados_total
  saldo_formateado_es = formato_espanol(saldo_dinamico_actual)

  st.markdown(
      f"""
        <div style="background: linear-gradient(145deg, #180E00 0%, #261A00 50%, #0D0D0D 100%); border: 2px solid #E74C3C; border-radius: 20px; padding: 24px 18px; text-align: center; box-shadow: 0 15px 40px rgba(231, 76, 60, 0.3); margin-bottom: 20px;">
            <h2 style="color: #E74C3C !important; font-size: 11px; letter-spacing: 2px; text-transform: uppercase; margin-bottom: 6px;">Caja Rural de Navarra • Fondo Común</h2>
            <div style="font-size: 38px; font-weight: 800; color: #FFFFFF; margin: 6px 0;">{saldo_formateado_es} €</div>
            <p style="font-size: 12px; color: #888888;">Recaudación y gestión de fondos para ensayos, eventos y material.</p>
        </div>
    """,
      unsafe_allow_html=True,
  )

  total_gastos_registrados = (
      st.session_state.gastos["Importe"].sum()
      if not st.session_state.gastos.empty
      else 0.0
  )
  pend = (
      st.session_state.gastos[
          st.session_state.gastos["Reembolsado"] == "PENDIENTE ABONO"
      ]["Importe"].sum()
      if not st.session_state.gastos.empty
      else 0.0
  )

  m1, m2 = st.columns(2)
  with m1:
    st.metric(
        "Gastos Totales", f"{formato_espanol(total_gastos_registrados)} €"
    )
  with m2:
    st.metric("Pendiente Reembolso", f"{formato_espanol(pend)} €")

  st.write("")

  seccion_finanzas = st.radio(
      "Gastos", ["Registrar gasto", "Historial de gastos"],
      horizontal=True, label_visibility="collapsed", key="seccion_finanzas",
  )

  if seccion_finanzas == "Registrar gasto":
    # Los campos viven en un formulario: editar importe, fecha o adjunto no
    # vuelve a ejecutar toda la aplicación hasta la confirmación final.
    with st.form("form_registrar_gasto", border=False):
      categorias_safara = [
          "Parking",
          "Instrumentos (parches, mazas, repuestos)",
          "Bebidas",
          "Accesorios (Luces, complementos)",
          "Equipamiento (Ropa)",
          "Tasa Administración",
          "Restaurantes / Dietas",
          "Gasolina",
          "Otros",
      ]

      categoria_seleccionada = st.selectbox(
          "Categoría de Gasto *", categorias_safara
      )
      detalle_concepto = st.text_input(
          "Detalle adicional / Comercio",
          placeholder="Ej. Tam Tam, Bar Río, Parking Plaza Castillo...",
      )
      fichero = st.file_uploader(
          "Adjuntar Ticket (Imagen o PDF) *", type=["png", "jpg", "jpeg", "pdf"]
      )
      importe = st.number_input(
          "Importe (€) *", min_value=0.0, value=0.0, step=0.50, format="%.2f"
      )
      fecha = st.date_input(
          "Fecha del gasto *",
          datetime.date.today(),
          min_value=datetime.date(2023, 1, 1),
          max_value=datetime.date.today() + datetime.timedelta(days=1),
          format="DD/MM/YYYY",
      )
      guardar_gasto = st.form_submit_button("Guardar y Enviar Gasto")

    if guardar_gasto:
      if fichero is None:
        st.error(
            "❌ ES OBLIGATORIO ADJUNTAR EL TICKET O FOTO PARA REGISTRAR EL"
            " GASTO."
        )
      elif importe <= 0:
        st.error("Por favor, introduce un importe válido mayor a 0.")
      else:
        tamano_fichero = getattr(fichero, "size", 0)
        contenido_fichero = (
            fichero.getvalue()
            if isinstance(tamano_fichero, int) and tamano_fichero <= 10 * 1024 * 1024
            else b""
        )
        ext, error_fichero = validate_receipt_upload(
            fichero.name, tamano_fichero, contenido_fichero
        )
        if error_fichero:
          st.error(error_fichero)
        else:
          id_nuevo = (
              int(st.session_state.gastos["ID"].max() + 1)
              if not st.session_state.gastos.empty
              else 1
          )

          identificador_ticket = uuid.uuid4().hex[:16]
          nombre_fichero = (
              f"Gasto_{fecha}_{identificador_ticket}.{ext}"
          )
          mime_type = {
              "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "pdf": "application/pdf",
          }[ext]
          storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
          concepto_final = f"{categoria_seleccionada}" + (
              f" - {detalle_concepto}" if detalle_concepto else ""
          )
          nuevo_reg = {
              "ID": id_nuevo,
              "Fecha": str(fecha),
              "Usuario": usuario_actual,
              "Concepto": concepto_final,
              "Importe": float(importe),
              "Fichero": nombre_fichero,
              "Reembolsado": "PENDIENTE ABONO",
              "Enlace Ticket": "",
              "Drive File ID": "",
              "MIME Type": mime_type,
          }
          if usar_almacenamiento_supabase(storage):
            try:
              # La base segura confirma gasto y ticket antes de hablar con Drive.
              # Si Google falla, administración podrá reintentarlo sin pedir el archivo otra vez.
              nuevo_reg = storage.crear_gasto_con_justificante_pendiente(
                  nuevo_reg, contenido_fichero
              )
              gasto_guardado = True
            except SupabaseStorageOperationError:
              gasto_guardado = False
          else:
            # En pruebas, un gasto nunca puede caer en el guardado histórico.
            # Si la base segura no está lista, no se registra ni se pierde un
            # archivo local que pudiera dar una falsa sensación de éxito.
            st.error(
                "No se ha registrado el gasto: la base segura de Supabase no está disponible. "
                "La administración debe revisar el diagnóstico de conexión."
            )
            st.stop()
          if gasto_guardado:
            if usar_almacenamiento_supabase(storage):
              # El gasto y el archivo ya se confirmaron juntos en Supabase.
              # Drive se procesa por la cola privada en segundo plano: una
              # respuesta de Google lenta no bloquea a quien registra el gasto.
              nuevo_reg["Estado Justificante"] = "PENDIENTE_DRIVE"
              aviso_justificante = (
                  "Gasto y justificante protegidos. Se archivará automáticamente "
                  "en Drive sin bloquear esta pantalla."
              )
              st.session_state.gastos = pd.concat(
                  [st.session_state.gastos, pd.DataFrame([nuevo_reg])], ignore_index=True,
              )
            else:
              aviso_justificante = "El gasto queda pendiente de revisión en el panel de administración."
            st.success("¡Gasto registrado! Tesorero, devuélveme la pasta, que la vida está muy cara.")
            programar_aviso_gasto(storage, int(nuevo_reg["ID"]))
            st.session_state.pop("paquete_financiero", None)
            # Supabase ya confirmó el gasto y, si procede, el ticket. Ahora se
            # actualiza Sheets como vista de consulta; un fallo externo nunca
            # revierte el gasto ni interrumpe a la persona que lo registró.
            actualizar_informes_y_copias_en_segundo_plano()
            st.info(aviso_justificante)
          else:
            st.error("No se ha podido guardar el gasto. Inténtalo de nuevo.")

  else:
    def cambiar_pagina_gastos(pagina):
      st.session_state.historial_pagina_gastos = pagina

    @st.fragment(run_every="15s")
    def mostrar_historial_gastos():
      st.markdown("#### Historial de gastos")
      with st.form("filtros_historial_gastos", border=False):
        buscar = st.text_input(
            "Buscar gastos", placeholder="Concepto, comercio, referencia o Safarer",
            max_chars=100,
        )
        col_mes, col_estado = st.columns(2)
        with col_mes:
          mes = st.date_input("Mes del gasto", value=None, format="DD/MM/YYYY",
                              help="Elige cualquier día del mes que quieras consultar.")
        with col_estado:
          estado = st.selectbox("Estado", ("Todos", "Pendiente de abono", "Abonado"))
        filtrar = st.form_submit_button("Aplicar filtros")

      if filtrar:
        st.session_state.historial_filtros_gastos = (
            buscar.strip(), mes.replace(day=1) if mes else None, estado
        )
        st.session_state.historial_pagina_gastos = 0
      buscar, mes, estado = st.session_state.get("historial_filtros_gastos", ("", None, "Todos"))
      pagina = st.session_state.get("historial_pagina_gastos", 0)
      estado_guardado = {"Pendiente de abono": "PENDIENTE ABONO", "Abonado": "ABONADO"}
      database = obtener_almacenamiento_google()
      if not usar_almacenamiento_supabase(database):
        st.warning("El historial no está disponible en este momento.")
        return
      try:
        gastos, hay_mas = database.historial_gastos(
            buscar, mes, estado_guardado.get(estado, ""), pagina, 15
        )
      except SupabaseStorageOperationError:
        st.warning("No se ha podido cargar el historial. Inténtalo de nuevo.")
        return

      if not gastos:
        st.info("No hay gastos que coincidan con los filtros.")

      fecha_anterior = None
      admin = any(gasto.get("Aviso Correo") for gasto in gastos) and es_administrador(usuario_actual)
      for gasto in gastos:
        fecha = gasto["Fecha"].strftime("%d/%m/%Y")
        if fecha != fecha_anterior:
          st.markdown(
              f'<div class="historial-gasto-fecha">{fecha}</div>',
              unsafe_allow_html=True,
          )
          fecha_anterior = fecha

        abonado = gasto["Reembolsado"] == "ABONADO"
        estado_visual = "Abonado" if abonado else "Pendiente de abono"
        concepto = str(gasto["Concepto"])
        resumen = re.sub(r"([\\\x60*_{}\[\]<>:#~$|!])", r"\\\1", " ".join(concepto.split()))
        color_estado = "green" if abonado else "orange"
        cabecera = (
            f"**{resumen}**  \n"
            f"**{formato_espanol(gasto['Importe'])} €** · :{color_estado}[{estado_visual}]"
        )
        with st.container(key=f"historial_gasto_{gasto['ID']}"), st.expander(cabecera):
          categoria, _, detalle = concepto.partition(" - ")
          datos = [
              ("Registrado por", gasto["Usuario"]),
              ("Referencia", gasto["Referencia"] or gasto["ID"]),
              ("Fecha", fecha),
              ("Categoría", categoria),
          ]
          if detalle:
            datos.append(("Detalle", detalle))
          filas = "".join(
              f"<dt>{titulo}</dt><dd>{escapar_html(valor)}</dd>" for titulo, valor in datos
          )
          st.markdown(f'<dl class="historial-gasto-datos">{filas}</dl>', unsafe_allow_html=True)
          enlace = str(gasto.get("Enlace Ticket") or "")
          try:
            destino = urlsplit(enlace)
            enlace_valido = destino.scheme == "https" and destino.hostname == "drive.google.com"
          except ValueError:
            enlace_valido = False
          if enlace_valido:
            st.link_button("Ver justificante", enlace)
          elif gasto.get("Estado Justificante") == "PENDIENTE_DRIVE":
            st.caption("Justificante guardado. Pendiente de archivar en Drive.")
          else:
            st.caption("El justificante todavía no tiene un enlace disponible.")
          if admin and gasto["Aviso Correo"]:
            if gasto["Aviso Correo"] == "ENVIADO":
              st.caption("Aviso al tesorero enviado")
            elif gasto["Aviso En Curso"]:
              st.caption("Enviando aviso al tesorero")
            elif not abonado:
              st.caption("Correo pendiente de envío")
              if st.button("Reintentar aviso", key=f"reintentar_aviso_gasto_{gasto['ID']}"):
                if programar_aviso_gasto(database, gasto["ID"]):
                  st.info("Reintento programado.")
                else:
                  st.warning("Falta configurar el envío de correo de SAFARA.")

      if pagina or hay_mas:
        anterior, posicion, siguiente = st.columns(3)
        with anterior:
          st.button("Anterior", disabled=pagina == 0, key="gastos_pagina_anterior",
                    on_click=cambiar_pagina_gastos, args=(pagina - 1,))
        with posicion:
          st.caption(f"Página {pagina + 1}")
        with siguiente:
          st.button("Siguiente", disabled=not hay_mas, key="gastos_pagina_siguiente",
                    on_click=cambiar_pagina_gastos, args=(pagina + 1,))

    mostrar_historial_gastos()

# --- PESTAÑA 4: PANEL DE ADMINISTRACIÓN ---
if seccion_activa == "Administración":
  permisos_admin = consultar_permisos_administracion(usuario_actual)
  if not permisos_admin.get("administrador"):
    st.info("Esta sección está disponible solo para personas administradoras.")
  else:
    st.success("Acceso de Administración Autorizado")

    def seleccionar_area_administracion(area):
      st.session_state.area_administracion = area

    if st.session_state.get("area_administracion") not in ("Actividad", "Safarers", "Control"):
      st.session_state.area_administracion = "Actividad"
    for columna, area, clave in zip(
        st.columns(3, gap="small"),
        ("Actividad", "Safarers", "Control"),
        ("actividad", "safarers", "control"),
    ):
      with columna:
        st.button(
            area, key=f"admin_tab_{clave}", use_container_width=True,
            type="primary" if st.session_state.area_administracion == area else "secondary",
            on_click=seleccionar_area_administracion, args=(area,),
        )
    seccion_admin = st.session_state.area_administracion
    if seccion_admin == "Actividad":
      if "actuaciones" not in st.session_state:
        st.session_state.actuaciones = (
            cargar_bolos_compartidos() if supabase_storage_enabled(st.secrets)
            else cargar_actuaciones_desde_fuentes()
        )
      # Acción operativa principal: debe quedar visible antes de la gestión interna.
      tipo_evento_admin = st.radio("Tipo de evento", ("Actuación / bolo","Ensayo extraordinario"), horizontal=True)
      if tipo_evento_admin == "Ensayo extraordinario":
        gestionar_extraordinarios(usuario_actual)
      else:
        render_lanzador_bolo_prioritario(usuario_actual)
      st.markdown("---")

      st.markdown("#### Gestión del ensayo semanal")
      ensayo_admin = resolver_ensayo_actual()
      estado_ensayo_admin = "PAUSA PROGRAMADA" if ensayo_admin.get("pausado") else "ACTIVO"
      st.caption(
          f"{ensayo_admin['ciclo_id']} · {ensayo_admin['fecha'].strftime('%d/%m/%Y')} · "
          f"{estado_ensayo_admin}. Cambiar la ubicación reajusta la alternancia "
          "desde esta semana; una pausa no la altera."
      )
      with st.form("form_plan_ensayo_semanal"):
        viernes_planificado = st.date_input(
            "Viernes que quieres planificar", value=ensayo_admin["fecha"],
            min_value=ensayo_admin["fecha"],
            max_value=ensayo_admin["fecha"] + datetime.timedelta(weeks=12),
            format="DD/MM/YYYY",
        )
        opciones_ubicacion = list(UBICACIONES_ENSAYO.keys())
        indice_ubicacion = (
            opciones_ubicacion.index(ensayo_admin["ubicacion_nombre"])
            if ensayo_admin["ubicacion_nombre"] in opciones_ubicacion else 0
        )
        ubicacion_planificada = st.selectbox(
            "Ubicación del ensayo", opciones_ubicacion, index=indice_ubicacion
        )
        pausa_planificada = st.checkbox(
            "No hay ensayo en la fecha seleccionada", value=bool(ensayo_admin.get("pausado"))
        )
        semanas_pausa = st.number_input(
            "Semanas de pausa consecutivas (incluye la primera)", min_value=1,
            max_value=12, value=1, step=1,
            help="Solo se aplica si marcas que no hay ensayo.",
        )
        motivo_planificado = st.text_input(
            "Motivo o aviso de la pausa (opcional)",
            value=str(ensayo_admin.get("motivo_pausa") or ""),
            max_chars=500,
        )
        guardar_plan = st.form_submit_button("GUARDAR PLAN DEL ENSAYO")
        confirmacion_plan = st.session_state.pop("_plan_ensayo_guardado", None)
        if confirmacion_plan:
          st.success(confirmacion_plan)
        if guardar_plan:
          storage_plan = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
          if viernes_planificado.weekday() != 4:
            st.error("Selecciona un viernes para la planificación semanal.")
          elif not usar_almacenamiento_supabase(storage_plan):
            st.error("No se puede cambiar el plan mientras la base segura no esté disponible.")
          else:
            try:
              lunes_planificado = viernes_planificado - datetime.timedelta(days=4)
              plan_guardado = storage_plan.actualizar_plan_ensayo(
                  ciclo_id_para_lunes(lunes_planificado),
                  lunes_planificado,
                  ubicacion_planificada,
                  pausa_planificada,
                  motivo_planificado,
                  usuario_actual,
                  semanas_pausa=int(semanas_pausa),
              )
              if plan_guardado:
                st.session_state.pop("_historial_ensayos_cache", None)
                st.session_state.pop("_plan_ensayo_actual_cache", None)
                st.session_state.pop("_plan_ensayo_proximo_cache", None)
                invalidar_votos_compartidos()
                if pausa_planificada:
                  ultimo_viernes = viernes_planificado + datetime.timedelta(weeks=int(semanas_pausa)-1)
                  mensaje = (f"Pausa guardada del {viernes_planificado:%d/%m/%Y} "
                             f"al {ultimo_viernes:%d/%m/%Y}. La alternancia se mantiene.")
                else:
                  mensaje = f"Plan del {viernes_planificado:%d/%m/%Y} actualizado."
                st.session_state["_plan_ensayo_guardado"] = mensaje
                st.rerun()
              else:
                st.warning("Alguna semana seleccionada ya está cerrada. El plan no se ha modificado.")
            except SupabaseStorageOperationError:
              st.error("No se ha podido actualizar el plan del ensayo. Inténtalo de nuevo.")

      st.caption(
          "La puntuación se calcula automáticamente con los votos afirmativos: "
          "1 punto por ensayo y 2 por actuación. No requiere validación manual."
      )

      st.markdown("---")
      # GESTIÓN Y OPCIÓN DUAL: ANULAR O ELIMINAR ACTUACIONES
      st.markdown("#### Gestionar actuaciones")
      if st.session_state.actuaciones:
        filtro_contrato = st.selectbox("Filtrar por contrato",("Todas","Pendiente de firmar","Firmado"))
        actuaciones_por_id = {bolo["id"]: bolo for bolo in st.session_state.actuaciones
                              if filtro_contrato == "Todas" or
                              (bolo.get("contrato_estado") == "FIRMADO") == (filtro_contrato == "Firmado")}
        if not actuaciones_por_id:
          st.info("No hay actuaciones con ese estado de contrato.")
          st.stop()
        def etiqueta_bolo(id_bolo):
          bolo = actuaciones_por_id[id_bolo]
          return f"#{id_bolo} - {bolo['titulo']} ({bolo['fecha']}) [{bolo.get('estado', 'CONFIRMADA')}]"

        id_sel = st.selectbox(
            "Selecciona la actuación sobre la que deseas actuar:",
            list(actuaciones_por_id), format_func=etiqueta_bolo,
            key="seleccion_gestion_bolo",
        )
        seleccion = actuaciones_por_id[id_sel]
        gestionar_contrato_y_participantes(seleccion, usuario_actual)
        if str(seleccion.get("estado", "")).upper() in {"EVALUACION", "STANDBY"}:
          if st.button("CONFIRMAR ACTUACIÓN", key=f"confirmar_bolo_oficial_{id_sel}"):
            storage = almacenamiento_sesiones_navegador()
            try:
              if storage and storage.cambiar_estado_actuacion(id_sel, "CONFIRMADA", actor=usuario_actual):
                cargar_bolos_compartidos.clear()
                programar_avisos_operativos(forzar=True)
                st.session_state["_confirmacion_bolo_oficial"] = id_sel
                st.rerun()
              else:
                st.error("No se pudo confirmar la actuación.")
            except SupabaseStorageOperationError:
              st.error("No se pudo confirmar la actuación.")
        if st.session_state.pop("_confirmacion_bolo_oficial", None) == id_sel:
          st.success("Actuación confirmada. Avisos de calendario y contrato programados.")
        if str(seleccion.get("estado", "")).upper() != "ANULADA":
          guardado = st.session_state.pop("_confirmacion_bolo_edicion", None) == id_sel
          with st.container(key="editar_bolo"), st.expander("Editar actuación", expanded=guardado):
            ficha_edicion = st.session_state.get("_ficha_edicion_bolo")
            if not ficha_edicion or ficha_edicion["id"] != id_sel:
              ficha_edicion = seleccion.copy()
              st.session_state["_ficha_edicion_bolo"] = ficha_edicion
            version = ficha_edicion.get("actualizado_en")
            with st.form(f"editar_actuacion_{id_sel}_{version}"):
              titulo_editado = st.text_input("Título", value=ficha_edicion.get("titulo",""), max_chars=200)
              fecha_editada = st.date_input("Fecha", value=ficha_edicion.get("fecha"), format="DD/MM/YYYY")
              duracion_editada = st.number_input("Duración acordada (minutos)", min_value=1,max_value=1440,
                                                  value=ficha_edicion.get("duracion_minutos"),step=1)
              encuentro_editado = st.text_input("Punto de encuentro",value=ficha_edicion.get("punto_encuentro") or "",max_chars=300)
              recordatorio_editado = st.number_input("Recordatorio antes del bolo (minutos)",min_value=0,max_value=10080,
                                                     value=ficha_edicion.get("recordatorio_minutos"),step=15)
              hora_editada = st.text_input("Hora (HH:MM)", value=str(ficha_edicion.get("hora") or "").removesuffix("h"))
              lugar_editado = st.text_input("Lugar", value=ficha_edicion.get("lugar", ""), max_chars=200)
              mapa_editado = st.text_input("Enlace de Google Maps (opcional)", value=ficha_edicion.get("enlace_maps", ""), max_chars=2048)
              importe_anterior = ficha_edicion.get("importe")
              importe_editado = st.number_input(
                  "Importe de la actuación (€)", min_value=0.0, max_value=9999999999.99,
                  value=float(importe_anterior) if importe_anterior is not None else None,
                  step=0.01, format="%.2f", placeholder="Opcional",
              )
              st.caption("Ropa actuación · visible cuando el bolo está confirmado")
              ropa_actual = ficha_edicion.get("ropa_actuacion") or {}
              camisetas = (None, *CAMISETAS_ACTUACION)
              pantalones = (None, *PANTALONES_ACTUACION)
              camiseta = st.selectbox("Camiseta", camisetas, index=camisetas.index(ropa_actual.get("camiseta")), format_func=lambda prenda: prenda or "Sin indicar")
              pantalon = st.selectbox("Pantalón", pantalones, index=pantalones.index(ropa_actual.get("pantalon")), format_func=lambda prenda: prenda or "Sin indicar")
              sudadera = st.checkbox("Llevar la sudadera negra Safara", value=bool(ropa_actual.get("sudadera")))
              enviar_cambios = st.form_submit_button("Guardar cambios")
              if guardado:
                st.success("Actuación actualizada. Se han conservado los votos.")
              if enviar_cambios:
                url_mapa = validar_enlace_maps(mapa_editado)
                try:
                  hora_nueva = datetime.datetime.strptime(hora_editada.strip().lower().removesuffix("h"), "%H:%M").strftime("%H:%Mh")
                except ValueError:
                  hora_original = str(ficha_edicion.get("hora") or "")
                  hora_nueva = hora_original if hora_editada == hora_original.removesuffix("h") else None
                if hora_nueva is None or url_mapa is None:
                  st.error("Revisa la hora, el lugar y el enlace de Google Maps.")
                else:
                  storage = almacenamiento_sesiones_navegador()
                  try:
                    resultado = storage.editar_actuacion(id_sel, {
                        "hora": hora_nueva, "lugar": lugar_editado, "enlace_maps": url_mapa,
                        "actualizado_en": version, "importe": importe_editado,
                        "titulo": titulo_editado,"fecha": fecha_editada,"duracion_minutos": duracion_editada,
                        "punto_encuentro": encuentro_editado,"recordatorio_minutos": recordatorio_editado,
                        "ropa_actuacion": {
                            "camiseta": camiseta,
                            "pantalon": pantalon,
                            "sudadera": SUDADERA_ACTUACION if sudadera else None,
                        },
                    }, usuario_actual) if storage else ""
                  except SupabaseStorageOperationError:
                    resultado = ""
                  if resultado == "editada":
                    cargar_bolos_compartidos.clear()
                    st.session_state.pop("_ficha_edicion_bolo", None)
                    actualizar_informes_y_copias_en_segundo_plano()
                    programar_avisos_operativos(forzar=True)
                    st.session_state["_confirmacion_bolo_edicion"] = id_sel
                    st.rerun()
                  elif resultado == "desactualizada":
                    cargar_bolos_compartidos.clear()
                    st.session_state.pop("_ficha_edicion_bolo", None)
                    st.warning("Otra persona ha modificado la actuación. Vuelve a abrir la ficha antes de guardar.")
                  elif resultado == "sin_cambios":
                    st.info("La actuación ya tiene esos datos.")
                  else:
                    st.error("No se pudo guardar el cambio. Comprueba el acceso y vuelve a intentarlo.")

        col_a1, col_a2 = st.columns(2)
        with col_a1:
          anular_bolo = st.button("🚫 Marcar como ANULADA", disabled=seleccion.get("estado") == "ANULADA")
          if st.session_state.pop("_confirmacion_bolo_anulado", None) == id_sel:
            st.success("Actuación marcada como anulada.")
          if anular_bolo:
            storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
            if usar_almacenamiento_supabase(storage):
              try:
                actualizado = storage.cambiar_estado_actuacion(id_sel, "ANULADA", actor=usuario_actual)
              except SupabaseStorageOperationError:
                actualizado = False
              if not actualizado:
                st.error("No se ha podido actualizar la actuación.")
                st.stop()
            elif supabase_storage_enabled(st.secrets):
              st.error("No se puede anular la actuación mientras la base segura no esté disponible.")
              st.stop()
            estado_anterior = seleccion.get("estado")
            seleccion["estado"] = "ANULADA"
            sheet_col_target = seleccion.get("sheet_col")
            if not usar_almacenamiento_supabase(storage) and not guardar_actuaciones_excel():
              seleccion["estado"] = estado_anterior
              st.stop()
            cargar_bolos_compartidos.clear()
            cambiar_estado_bolo_en_sheets(sheet_col_target, "ANULADA")
            st.session_state["_confirmacion_bolo_anulado"] = id_sel
            programar_avisos_operativos(forzar=True)
            st.rerun()

        with col_a2:
          boton_eliminar = st.empty()
          if boton_eliminar.button("🗑️ Eliminar Definitivamente", key=f"eliminar_actuacion_{id_sel}"):
            storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
            if usar_almacenamiento_supabase(storage):
              try:
                eliminado = storage.eliminar_actuacion(id_sel, actor=usuario_actual)
              except SupabaseStorageOperationError:
                eliminado = False
              if not eliminado:
                st.error("No se ha podido eliminar. Una actuación con votos, contratos o avisos debe anularse para conservar su historial.")
                st.stop()
            elif supabase_storage_enabled(st.secrets):
              st.error("No se puede eliminar la actuación mientras la base segura no esté disponible.")
              st.stop()
            sheet_col_target = seleccion.get("sheet_col")
            actuaciones_anteriores = st.session_state.actuaciones
            st.session_state.actuaciones = [a for a in actuaciones_anteriores if a["id"] != id_sel]
            if not usar_almacenamiento_supabase(storage) and not guardar_actuaciones_excel():
              st.session_state.actuaciones = actuaciones_anteriores
              st.stop()
            cargar_bolos_compartidos.clear()
            eliminar_bolo_en_sheets(sheet_col_target)
            boton_eliminar.button("🗑️ Eliminar Definitivamente", disabled=True, key=f"actuacion_eliminada_{id_sel}")
            st.success("Actuación eliminada.")
      else:
        st.info("No hay actuaciones actualmente registradas.")

      st.markdown("---")

    if seccion_admin == "Safarers":
      st.markdown("## Altas y permisos")
      st.caption("Invitaciones y administración de accesos. Esta zona está separada de la operativa diaria.")
      if supabase_storage_enabled(st.secrets):
        mostrar_bandeja_altas(usuario_actual)

      st.markdown("---")
      st.markdown("#### Gestionar personas administradoras")
      nombre_maestro = permisos_admin.get("maestro_nombre")
      with st.container(key="acciones_roles"):
        agregar_col, retirar_col = st.columns(2, gap="small")
        with agregar_col:
          if st.button("Añadir admin", key="seleccionar_anadir_admin"):
            st.session_state["accion_roles"] = "admin"
        with retirar_col:
          if st.button("Retirar admin", key="seleccionar_retirar_admin"):
            st.session_state["accion_roles"] = "usuario"

      mensaje_rol = st.session_state.pop("_confirmacion_cambio_rol", "")
      accion_roles = st.session_state.get("accion_roles")
      if accion_roles in {"admin", "usuario"}:
        rol_anterior = "usuario" if accion_roles == "admin" else "admin"
        candidatos = [
            nombre for nombre, datos in st.session_state.usuarios_registrados.items()
            if datos.get("rol") == rol_anterior and nombre not in {usuario_actual, nombre_maestro}
        ]
        if candidatos or mensaje_rol:
          version_rol = st.session_state.get("_form_version_rol", 0)
          with st.form(f"cambio_rol_{accion_roles}_{version_rol}"):
            persona = st.selectbox("Persona", candidatos)
            confirmacion = st.checkbox("Confirmo el cambio de permisos.", disabled=not candidatos)
            confirmar_rol = st.form_submit_button("Confirmar cambio", disabled=not candidatos)
            if mensaje_rol:
              st.success(mensaje_rol)
            if confirmar_rol:
              if not confirmacion:
                st.warning("Marca la confirmación antes de guardar.")
              else:
                storage = almacenamiento_sesiones_navegador()
                try:
                  cambiado = storage.actualizar_rol_usuario(persona, accion_roles, usuario_actual) if storage else False
                except SupabaseStorageOperationError:
                  cambiado = False
                if cambiado:
                  st.session_state.usuarios_registrados[persona]["rol"] = accion_roles
                  invalidar_usuarios_compartidos()
                  st.session_state["_confirmacion_cambio_rol"] = (
                      f"{persona} ya tiene acceso a Administración." if accion_roles == "admin"
                      else f"Se ha retirado el acceso a Administración de {persona}."
                  )
                  st.session_state["_form_version_rol"] = version_rol + 1
                  st.rerun()
                st.error("No se pudo aplicar el cambio. Comprueba los permisos y vuelve a intentarlo.")
        else:
          st.info("No hay personas disponibles para esta acción.")

      st.markdown("---")
      # --- SUGERENCIAS SAFARERS ---
      st.markdown("#### Sugerencias Safarers desde el Confesionario")
      if st.session_state.confesionario_mensajes:
        for idx, m_conf in enumerate(
            reversed(st.session_state.confesionario_mensajes), 1
        ):
          st.markdown(
              f"""
                  <div style="background: #12141a; border-left: 4px solid #E74C3C; border: 1px solid #2a2a2a; border-radius: 10px; padding: 12px; margin-bottom: 10px;">
                      <div style="display: flex; justify-content: space-between; font-size: 11px; color: #E74C3C; font-weight: 700; margin-bottom: 4px;">
                          <span>👤 {escapar_html(m_conf.get('usuario', 'Anónimo'))}</span>
                          <span>📅 {escapar_html(m_conf.get('fecha', ''))}</span>
                      </div>
                      <div style="color: #FFFFFF; font-size: 13px; line-height: 1.4;">
                          "{escapar_html(m_conf.get('mensaje', ''))}"
                      </div>
                  </div>
              """,
              unsafe_allow_html=True,
          )
      else:
        st.info("No hay sugerencias registradas en el confesionario por ahora.")

      st.markdown("---")

      st.markdown("#### Listado Oficial de Socios Registrados")
      if st.session_state.usuarios_registrados:
        df_regs = pd.DataFrame.from_dict(
            st.session_state.usuarios_registrados, orient="index"
        ).drop(columns=["password_salt", "password_hash"], errors="ignore")
        st.dataframe(df_regs, use_container_width=True)

        csv_u = df_regs.reset_index().to_csv(index=False).encode("utf-8")
        st.download_button(
            label="📥 Descargar Registro de Socios (CSV)",
            data=csv_u,
            file_name=f"SAFARA_SOCIOS_{datetime.date.today()}.csv",
            mime="text/csv",
        )

        if permisos_admin.get("maestro"):
          st.markdown("---")
          st.markdown("#### Desactivar usuarios")
          mensaje_baja = st.session_state.pop("_confirmacion_desactivacion", "")
          otros_socios = [nombre for nombre in st.session_state.usuarios_registrados if nombre != usuario_actual]
          if otros_socios or mensaje_baja:
            version_baja = st.session_state.get("_form_version_baja", 0)
            with st.form(f"desactivar_socio_maestro_{version_baja}"):
              socio = st.selectbox("Persona a desactivar", otros_socios)
              confirmar_baja = st.checkbox("Confirmo que esta persona debe perder el acceso.", disabled=not otros_socios)
              desactivar_socio = st.form_submit_button("Desactivar usuario", disabled=not otros_socios)
              if mensaje_baja:
                st.success(mensaje_baja)
              if desactivar_socio:
                if not confirmar_baja:
                  st.warning("Marca la confirmación antes de desactivar.")
                else:
                  storage = almacenamiento_sesiones_navegador()
                  try:
                    desactivado = storage.desactivar_usuario(socio, actor=usuario_actual) if storage else False
                  except SupabaseStorageOperationError:
                    desactivado = False
                  if desactivado:
                    st.session_state.usuarios_registrados.pop(socio, None)
                    invalidar_usuarios_compartidos()
                    st.session_state["_confirmacion_desactivacion"] = f"{socio} ya no tiene acceso. Su historial se conserva."
                    st.session_state["_form_version_baja"] = version_baja + 1
                    st.rerun()
                  st.error("No se pudo desactivar a la persona seleccionada.")
      else:
        st.info("No hay socios registrados en el sistema.")

      st.markdown("---")
    if seccion_admin == "Control":
      # Estado breve y seguro: ayuda a comprobar el circuito completo sin
      # mostrar URLs privadas, tokens ni mensajes técnicos del proveedor.
      try:
        estado_seguro, _ = diagnostico_supabase_para_administracion()
        obtener_estado_google = getattr(estado_seguro, "estado_mantenimiento_google", None)
        estado_google = obtener_estado_google() if callable(obtener_estado_google) else {}
      except (AttributeError, SupabaseStorageOperationError):
        estado_google = {}
      if estado_google:
        informes_pendientes = (
            int(estado_google.get("sheets_revision", 0))
            != int(estado_google.get("sheets_synced_revision", 0))
        )
        if st.checkbox("Ver estado de seguridad y copias", key="mostrar_estado_control"):
          st.caption(
              "Resumen interno: comprueba que la base segura, los informes y las "
              "copias de tickets funcionan sin mostrar datos privados."
          )
          columnas_estado = st.columns(3)
          columnas_estado[0].metric("Base segura", "ACTIVA")
          columnas_estado[1].metric(
              "Informes Google", "PENDIENTES" if informes_pendientes else "ACTUALIZADOS"
          )
          columnas_estado[2].metric(
              "Copia Drive", "PENDIENTE" if estado_google.get("ultimo_error") else "AL DÍA"
          )

      st.markdown("#### Autorizar justificantes en Google Drive")
      st.caption(
          "Conecta una sola vez el Drive de SAFARA para que los tickets se guarden "
          "con su propio espacio, sin usar la cuota de la cuenta técnica."
      )
      try:
        configuracion_drive_oauth = GoogleDriveOAuthConfig.from_secrets(st.secrets)
      except GoogleDriveOAuthConfigurationError:
        st.info("La autorización de Drive se está preparando. No es necesaria ninguna acción todavía.")
      else:
        almacenamiento_seguro, error_supabase = diagnostico_supabase_para_administracion()
        if not almacenamiento_seguro:
          st.error(error_supabase)
        else:
          autorizacion_renovada = False
          codigo_google = str(st.query_params.get("code", "")).strip()
          estado_oauth_google = str(st.query_params.get("state", "")).strip()
          error_google = str(st.query_params.get("error", "")).strip()
          detalle_google = str(st.query_params.get("error_description", "")).strip()
          if error_google:
            # Google devuelve esta información en la URL de retorno. Se muestra
            # sin credenciales y se limpia para que no rompa sesiones posteriores.
            st.error(
                "Google no completó la autorización. "
                + (detalle_google[:300] if detalle_google else "Vuelve a iniciarla desde este panel.")
            )
            st.query_params.clear()
          if codigo_google or estado_oauth_google:
            if not (codigo_google and estado_oauth_google):
              st.error("Google no ha devuelto una autorización completa. Iníciala de nuevo.")
            elif returning_user_from_state(configuracion_drive_oauth, estado_oauth_google) != usuario_actual:
              st.error("La autorización de Google no corresponde a tu sesión. Iníciala de nuevo.")
              st.query_params.clear()
            else:
              try:
                permiso_cifrado = exchange_code_for_encrypted_token(
                    configuracion_drive_oauth, codigo_google, estado_oauth_google
                )
                credenciales_drive = credentials_from_encrypted_token(
                    configuracion_drive_oauth, permiso_cifrado
                )
                # Al renovar el permiso, se mantiene la carpeta existente y sus
                # tickets si Google confirma que sigue siendo accesible.
                autorizacion_anterior = almacenamiento_seguro.obtener_autorizacion_google_drive()
                carpeta_anterior = str(autorizacion_anterior.get("carpeta_id") or "")
                preparacion_drive = GoogleSafaraStorage(
                    GoogleStorageConfig.from_secrets(st.secrets),
                    drive_credentials=credenciales_drive,
                    receipts_folder_id=carpeta_anterior or None,
                )
                carpeta_id = (
                    carpeta_anterior
                    if preparacion_drive.reutilizar_carpeta_justificantes(carpeta_anterior)
                    else preparacion_drive.crear_carpeta_justificantes_propietaria()
                )
                almacenamiento_seguro.guardar_autorizacion_google_drive(
                    permiso_cifrado, carpeta_id, usuario_actual
                )
                reiniciar_almacenamiento_drive()
                st.query_params.clear()
                registrar_auditoria("google_drive_autorizado", usuario_actual)
                actualizar_informes_y_copias_en_segundo_plano()
                autorizacion_renovada = True
                st.success("Google Drive ha quedado autorizado para guardar justificantes.")
              except (GoogleDriveOAuthOperationError, SupabaseStorageOperationError,
                      StorageConfigurationError, StorageOperationError) as error:
                st.error(str(error))

          try:
            autorizacion_guardada = almacenamiento_seguro.obtener_autorizacion_google_drive()
            drive_autorizado = bool(
                autorizacion_guardada.get("token_cifrado")
                and autorizacion_guardada.get("carpeta_id")
            )
          except SupabaseStorageOperationError:
            drive_autorizado = False
          error_copia_drive = (
              "" if autorizacion_renovada else str(estado_google.get("ultimo_error") or "")
          )
          if autorizacion_renovada:
            st.info("Permiso renovado. La copia adicional se está comprobando.")
          elif drive_autorizado and not error_copia_drive:
            st.success("Drive está autorizado y listo para guardar justificantes.")
          elif drive_autorizado:
            st.warning(
                "El permiso de Drive está guardado, pero la última copia adicional "
                "no se completó. Los gastos y tickets ya registrados siguen protegidos."
            )
          if not drive_autorizado or error_copia_drive:
            if error_copia_drive:
              st.caption(
                  "Si Google Auth Platform sigue en estado Prueba, publica allí la "
                  "aplicación antes de renovar el permiso para evitar que vuelva "
                  "a caducar a los siete días."
              )
            url_autorizacion = google_drive_authorization_url(
                configuracion_drive_oauth, usuario_actual
            )
            st.markdown(
                f'<a href="{escapar_html(url_autorizacion)}" target="_self" rel="noreferrer" '
                'style="display:inline-block;background:#c62828;color:#ffffff;padding:10px 16px;'
                'border-radius:8px;font-weight:700;text-decoration:none;">'
                + ("RENOVAR AUTORIZACIÓN DE DRIVE" if drive_autorizado else "AUTORIZAR GOOGLE DRIVE")
                + "</a>",
                unsafe_allow_html=True,
            )
            st.caption(
                "Elige la cuenta propietaria de la carpeta de SAFARA. "
                "Al terminar, Google volverá a abrir SAFARA en esta misma pestaña."
            )

          if drive_autorizado:
            try:
              justificantes_pendientes = almacenamiento_seguro.listar_justificantes_pendientes()
            except SupabaseStorageOperationError:
              justificantes_pendientes = []
            if justificantes_pendientes:
              st.warning(
                  f"Hay {len(justificantes_pendientes)} justificante(s) protegidos pendientes de Drive."
              )
              if st.button("REINTENTAR JUSTIFICANTES PENDIENTES"):
                reintento_programado = reintentar_justificantes_pendientes_sin_interrumpir(
                    almacenamiento_seguro
                )
                if reintento_programado:
                  st.success(
                      "Reintento iniciado en segundo plano. Puedes continuar usando "
                      "la aplicación mientras los justificantes se archivan."
                  )
                else:
                  st.info("El reintento ya está en curso o Drive no está disponible todavía.")

      st.markdown("---")
      st.markdown("#### Sincronizar informes y copias")
      st.caption("Actualiza la vista de consulta de Google sin ralentizar la entrada del grupo.")
      if st.button("ACTUALIZAR INFORMES AHORA", key="sincronizar_informes_admin"):
        if actualizar_informes_y_copias_en_segundo_plano():
          st.success("Sincronización iniciada. Puedes seguir usando la aplicación.")
        else:
          st.info("No había cambios pendientes o Google no está disponible ahora mismo.")

      st.markdown("---")

      # --- GESTIÓN DE SALDO DE CAJA & FINANZAS ---
      if not preparar_finanzas("reintentar_finanzas_admin"):
        st.stop()
      st.markdown("#### Ajustar Saldo de Caja & Finanzas")
      render_ajuste_saldo_rapido(usuario_actual)

      st.markdown("---")

      st.markdown("#### Confirmar Reembolso a Colaboradores")
      pendientes_df = (
          st.session_state.gastos[
              st.session_state.gastos["Reembolsado"] == "PENDIENTE ABONO"
          ]
          if not st.session_state.gastos.empty
          else pd.DataFrame()
      )

      if pendientes_df.empty:
        st.info("No hay gastos pendientes de abono.")
      else:
        for idx, prow in pendientes_df.iterrows():
          col_ab1, col_ab2 = st.columns([3, 1])
          with col_ab1:
            st.write(
                f"**#{prow['ID']} - {prow['Usuario']}**:"
                f" {formato_espanol(prow['Importe'])} € ({prow['Concepto']})"
            )
          with col_ab2:
            boton_abono = st.empty()
            if boton_abono.button("Marcar ABONADO", key=f"abonar_{prow['ID']}"):
              estado_anterior = st.session_state.gastos.loc[
                  st.session_state.gastos["ID"] == prow["ID"], "Reembolsado"
              ].copy()
              st.session_state.gastos.loc[
                  st.session_state.gastos["ID"] == prow["ID"], "Reembolsado"
              ] = "ABONADO"
              storage = obtener_almacenamiento_google() if usar_almacenamiento_google() else None
              if usar_almacenamiento_supabase(storage):
                try:
                  gasto_guardado = storage.marcar_gasto_abonado(int(prow["ID"]), usuario_actual)
                except SupabaseStorageOperationError:
                  gasto_guardado = False
              else:
                gasto_guardado = guardar_gastos_persistentes()
              if gasto_guardado:
                st.session_state.pop("paquete_financiero", None)
                actualizar_informes_y_copias_en_segundo_plano()
                boton_abono.button("Marcar ABONADO", disabled=True, key=f"abonado_{prow['ID']}")
                st.success(f"Gasto #{prow['ID']} marcado como ABONADO")
              else:
                st.session_state.gastos.loc[
                    st.session_state.gastos["ID"] == prow["ID"], "Reembolsado"
                ] = estado_anterior
                st.error("No se ha podido actualizar el reembolso.")

      st.divider()

      st.markdown("#### Archivo financiero descargable")
      st.caption(
          "Genera una copia actual de gastos, caja y actuaciones. Cada gasto conserva "
          "su enlace al justificante original protegido en Google Drive."
      )
      if st.button("PREPARAR ARCHIVO FINANCIERO", key="preparar_archivo_financiero"):
        almacenamiento_exportacion, error_exportacion = diagnostico_supabase_para_administracion()
        if not almacenamiento_exportacion:
          st.error(error_exportacion or "No se puede preparar el archivo ahora mismo.")
        else:
          try:
            with st.spinner("Preparando la versión actualizada..."):
              paquete = crear_paquete_financiero_descargable(
                  almacenamiento_exportacion.obtener_archivo_financiero()
              )
            st.session_state.paquete_financiero = {
                "contenido": paquete,
                "nombre": (
                    f"SAFARA_Archivo_Financiero_{datetime.date.today().isoformat()}.zip"
                ),
                "generado_en": datetime.datetime.now(
                    ZoneInfo("Europe/Madrid")
                ).strftime("%d/%m/%Y %H:%M"),
            }
            registrar_auditoria("archivo_financiero_preparado", usuario_actual)
            st.success("Archivo preparado con datos actuales.")
          except SupabaseStorageOperationError:
            st.error("No se ha podido leer la base segura para preparar el archivo.")

      paquete_financiero = st.session_state.get("paquete_financiero")
      if paquete_financiero:
        st.caption(
            f"Versión preparada el {paquete_financiero['generado_en']}. "
            "Vuelve a prepararla antes de descargar si ha habido cambios."
        )
        with st.container(key="financial-download"):
          st.download_button(
              label="DESCARGAR ARCHIVO FINANCIERO (ZIP)",
              data=paquete_financiero["contenido"],
              file_name=paquete_financiero["nombre"],
              mime="application/zip",
              key="descargar_archivo_financiero",
              use_container_width=True,
          )

st.divider()

html_pie = render_logo_png(logo_delante_file, width=170) or ""
st.markdown(
    f'<div class="safara-footer">{html_pie}<div class="somos-fuego-footer">SOMOS FUEGO</div></div>',
    unsafe_allow_html=True,
)
