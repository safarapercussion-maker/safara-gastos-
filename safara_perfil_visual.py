"""Presentación accesible y adaptable del perfil personal."""

from html import escape


_ESTILOS = """
<style>
.st-key-perfil_entrada button {
    min-height:44px !important; padding:10px 14px !important;
    background:#241819 !important; border:1px solid #9a5c55 !important;
    border-radius:10px !important; box-shadow:none !important;
    text-transform:none !important; letter-spacing:0 !important;
}
.st-key-perfil_entrada button p {
    color:#fff5ee !important; font-size:1rem !important; line-height:1.35 !important;
}
.st-key-perfil_entrada button:focus-visible,
.st-key-perfil_personal button:focus-visible {
    outline:2px solid #ffc2b4 !important; outline-offset:2px;
}
.st-key-perfil_personal {
    background:#201516 !important; border:1px solid #744743 !important;
    border-radius:14px !important; padding:clamp(12px,3vw,20px) !important;
    color:#fff5ee !important;
}
.st-key-perfil_personal :is(h3,h4,label,p) { color:#fff5ee !important; }
.st-key-perfil_personal [data-testid="stCaptionContainer"] p { color:#ead3cb !important; }
.st-key-perfil_personal button p { font-size:.875rem !important; line-height:1.3 !important; }
.st-key-perfil_personal .stButton button,
.st-key-perfil_personal [data-testid="stFormSubmitButton"] button { min-height:44px; }
.st-key-perfil_personal .stButton button:disabled {
    background:#4a3e3d !important; border-color:#76625e !important; box-shadow:none !important;
}
.st-key-perfil_personal div[data-baseweb="base-input"] { background:#171011 !important; }
.safara-perfil-datos { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin:0; }
.safara-perfil-datos > div { background:#2e2021; border:1px solid #65413d; border-radius:9px; min-width:0; padding:10px 12px; }
.safara-perfil-datos dt { color:#f0cbc1; font-size:.84rem; line-height:1.4; }
.safara-perfil-datos dd { color:#fff5ee; margin:3px 0 0; font-size:1rem; line-height:1.45; font-weight:600; overflow-wrap:anywhere; }
@media (max-width:560px) { .safara-perfil-datos { grid-template-columns:minmax(0,1fr); } }
</style>
"""


def abrir_perfil(st):
    """Ofrece un botón textual que no depende de la fuente de iconos."""
    estado = st.session_state
    abierto = estado.get("_perfil_abierto", False)
    st.markdown(_ESTILOS, unsafe_allow_html=True)
    if st.button("Cerrar mi perfil" if abierto else "Mi perfil", key="perfil_entrada"):
        abierto = not abierto
        estado["_perfil_abierto"] = abierto
        st.rerun()
    return abierto


def presentar_datos(st, nombre, datos):
    campos = (
        ("Nombre y apellidos", nombre), ("Correo electrónico", datos.get("email")),
        ("Teléfono", datos.get("tel")), ("Fecha de nacimiento", datos.get("fnac")),
        ("Instrumento", datos.get("instrumento")),
    )
    fichas = "".join(
        f"<div><dt>{escape(etiqueta)}</dt><dd>{escape(str(valor or '—'))}</dd></div>"
        for etiqueta, valor in campos
    )
    st.markdown(f'<dl class="safara-perfil-datos">{fichas}</dl>', unsafe_allow_html=True)
