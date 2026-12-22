"""Presentación compartida de personas confirmadas por instrumento."""

INSTRUMENTOS = (
    "Repenike",
    "Caja",
    "Surdo",
    "Surdo de contra",
    "Ganza (bailarinas)",
)


def agrupar_por_instrumento(confirmados, usuarios):
    """Devuelve todos los instrumentos y sus personas, sin duplicar votos."""
    grupos = {instrumento: [] for instrumento in INSTRUMENTOS}
    for nombre in dict.fromkeys(str(item) for item in confirmados):
        instrumento = str(usuarios.get(nombre, {}).get("instrumento") or "").strip()
        if instrumento not in grupos:
            instrumento = "Sin instrumento asignado"
        grupos.setdefault(instrumento, []).append(nombre)
    return {nombre: sorted(personas, key=str.casefold) for nombre, personas in grupos.items()}

def nombres_visibles(usuarios):
    """Nombre de pila; iniciales de apellido para homónimos, sin revelar apellidos."""
    grupos = {}
    for nombre in usuarios:
        partes = str(nombre).split()
        if not partes:
            continue
        grupos.setdefault(partes[0].casefold(), []).append((nombre, partes))
    resultado = {}
    for grupo in grupos.values():
        if len(grupo) == 1:
            original, partes = grupo[0]
            resultado[original] = partes[0]
            continue
        base = {}
        for original, partes in grupo:
            for n in range(1, max(2, len(partes))):
                iniciales = " ".join(p[0].upper() + "." for p in partes[1:n+1])
                etiqueta = f"{partes[0]} {iniciales}".strip()
                otros = [x for x in grupo if x[0] != original and
                         f"{x[1][0]} {' '.join(p[0].upper()+'.' for p in x[1][1:n+1])}".strip().casefold() == etiqueta.casefold()]
                if not otros:
                    break
            base.setdefault(etiqueta, []).append(original)
        for etiqueta, originales in base.items():
            orden = sorted(originales, key=lambda x: str(usuarios[x].get("usuario_uuid") or x))
            for i, original in enumerate(orden, 1):
                resultado[original] = etiqueta if len(orden)==1 else f"{etiqueta} · {i}"
    return resultado
