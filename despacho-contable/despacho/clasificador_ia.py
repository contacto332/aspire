"""Sugerencia de cuenta contable para proveedores nuevos usando Claude.

Problema que resuelve: ``cuentas_por_proveedor`` (RFC -> cuenta) hace que la
contabilización mensual sea automática, pero cada proveedor nuevo cae en
"gastos_generales" hasta que alguien lo clasifica a mano. Este módulo manda a
Claude, por proveedor nuevo, los conceptos de sus facturas (descripción, clave
de producto/servicio del SAT, uso CFDI) y el catálogo del cliente, y recibe una
cuenta sugerida con su nivel de confianza y justificación.

Diseño:
- **Nunca modifica la contabilidad por sí mismo.** Devuelve sugerencias; el
  contador las revisa y sólo con ``aplicar_sugerencias`` (o ``--aplicar`` en la
  CLI) se agregan las de confianza alta a ``cuentas_por_proveedor``.
- **Salida estructurada** (``output_config.format`` con JSON Schema): la cuenta
  viene restringida a un ``enum`` con las claves del catálogo, así que Claude no
  puede inventar cuentas ni códigos agrupadores.
- **Privacidad:** el RFC del proveedor nunca se envía (se usa un índice local).
  El nombre del proveedor sí, porque ayuda mucho ("CFE" -> energía eléctrica);
  con ``enviar_nombres=False`` se omite y sólo viajan los conceptos.
- Requiere el paquete ``anthropic`` (extra ``[ia]``) y credenciales: ``ant auth
  login`` o la variable ``ANTHROPIC_API_KEY``.

Referencias: structured outputs y stop reasons en
https://platform.claude.com/docs/en/build-with-claude/structured-outputs
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any

from .cfdi import CERO
from .clasificador import GASTO, NC_RECIBIDA, Clasificado

MODELO_POR_DEFECTO = "claude-opus-5-6"
# Clasificar con un catálogo cerrado es una tarea acotada: esfuerzo bajo da buena
# calidad con menos tokens y latencia. Se puede subir con el parámetro ``esfuerzo``.
ESFUERZO_POR_DEFECTO = "low"
# Proveedores por solicitud. Lotes grandes abaratan (el catálogo va una sola vez) pero
# una respuesta fallida obliga a repetir más trabajo; 40 es un equilibrio razonable.
PROVEEDORES_POR_LOTE = 40
MAX_CONCEPTOS_POR_PROVEEDOR = 8
CONFIANZAS = ("alta", "media", "baja")
# Fallback del lado del servidor: si el modelo principal declina por una política de
# seguridad, la API reintenta en otro modelo dentro de la misma llamada.
BETA_FALLBACK = "server-side-fallback-2026-07-01"

INSTRUCCIONES = """Eres un contador público mexicano que clasifica gastos para la contabilidad \
de un cliente. Para cada proveedor recibes los conceptos de sus facturas (CFDI): descripción, \
clave de producto o servicio del catálogo c_ClaveProdServ del SAT, uso CFDI e importe.

Elige para cada proveedor la cuenta del catálogo que mejor describa la naturaleza del gasto. \
Reglas:
- Usa únicamente las claves de cuenta listadas en el catálogo.
- La clave de producto o servicio del SAT es la señal más confiable; la descripción la complementa.
- Si los conceptos son mixtos o ambiguos, elige la cuenta del gasto predominante por importe y \
usa confianza "media" o "baja".
- Confianza "alta" sólo cuando la naturaleza del gasto es inequívoca.
- Marca posible_no_deducible cuando el gasto parezca personal o ajeno a la actividad del \
cliente (por ejemplo, consumos personales), para que el contador lo revise.
- La justificación debe ser una sola oración en español, citando la clave del SAT o el \
concepto que la sustenta.
- Devuelve exactamente una sugerencia por cada id recibido."""


@dataclass
class Sugerencia:
    rfc: str
    nombre: str
    cuenta: str
    confianza: str
    posible_no_deducible: bool
    justificacion: str
    facturas: int
    importe_total: Decimal

    def como_dict(self) -> dict:
        return asdict(self)


class ErrorClasificacionIA(RuntimeError):
    """La API respondió, pero sin una clasificación utilizable (rechazo, esquema, corte)."""


def _cuentas_de_gasto(catalogo: dict[str, tuple[str, str, str, str]]) -> dict[str, str]:
    """Claves del catálogo que son cuentas de gasto o costo: código agrupador 5xx o 6xx."""
    return {
        clave: desc for clave, (_num, desc, agrupador, _natur) in catalogo.items()
        if agrupador.startswith(("5", "6"))
    }


def proveedores_sin_cuenta(clasificados: list[Clasificado],
                           cuentas_por_proveedor: dict[str, str]) -> dict[str, list[Clasificado]]:
    """Agrupa por RFC las facturas recibidas de proveedores que aún no tienen cuenta asignada."""
    grupos: dict[str, list[Clasificado]] = {}
    for k in clasificados:
        if k.categoria in (GASTO, NC_RECIBIDA) and k.contraparte_rfc not in cuentas_por_proveedor:
            grupos.setdefault(k.contraparte_rfc, []).append(k)
    return grupos


def _describir_proveedor(id_local: int, facturas: list[Clasificado], enviar_nombres: bool) -> dict[str, Any]:
    conceptos: list[dict[str, str]] = []
    usos = sorted({k.cfdi.uso_cfdi for k in facturas if k.cfdi.uso_cfdi})
    # Se mandan los conceptos de mayor importe primero: definen la naturaleza del gasto.
    todos = sorted(
        ((c, k) for k in facturas for c in k.cfdi.conceptos),
        key=lambda par: Decimal(par[0].get("importe") or "0"), reverse=True)
    vistos = set()
    for c, _k in todos:
        llave = (c.get("clave_prod_serv"), c.get("descripcion"))
        if llave in vistos:
            continue
        vistos.add(llave)
        conceptos.append({"clave_sat": c.get("clave_prod_serv", ""), "descripcion": c.get("descripcion", ""),
                          "importe": c.get("importe", "")})
        if len(conceptos) >= MAX_CONCEPTOS_POR_PROVEEDOR:
            break
    datos: dict[str, Any] = {"id": id_local, "usos_cfdi": usos, "conceptos": conceptos}
    if enviar_nombres:
        datos["nombre"] = facturas[0].contraparte_nombre
    return datos


def _esquema(claves: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "sugerencias": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "integer"},
                        "cuenta": {"type": "string", "enum": claves},
                        "confianza": {"type": "string", "enum": list(CONFIANZAS)},
                        "posible_no_deducible": {"type": "boolean"},
                        "justificacion": {"type": "string"},
                    },
                    "required": ["id", "cuenta", "confianza", "posible_no_deducible", "justificacion"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["sugerencias"],
        "additionalProperties": False,
    }


def _solicitud(lote: list[dict[str, Any]], cuentas: dict[str, str], modelo: str, esfuerzo: str,
               giro: str) -> dict[str, Any]:
    """Arma los parámetros de la llamada. El catálogo va en el system prompt (estable entre
    lotes del mismo cliente, lo que permite reutilizar el caché de prompts) y los proveedores
    en el mensaje del usuario."""
    catalogo_txt = "\n".join(f"- {clave}: {desc}" for clave, desc in sorted(cuentas.items()))
    system = f"{INSTRUCCIONES}\n\nCatálogo de cuentas de gasto del cliente:\n{catalogo_txt}"
    if giro:
        system += f"\n\nGiro o actividad del cliente: {giro}"
    return {
        "model": modelo,
        "max_tokens": 16000,
        "system": system,
        "cache_control": {"type": "ephemeral"},
        "output_config": {"effort": esfuerzo, "format": {"type": "json_schema", "schema": _esquema(sorted(cuentas))}},
        "betas": [BETA_FALLBACK],
        "fallbacks": "default",
        "messages": [{"role": "user", "content": "Clasifica estos proveedores:\n"
                      + json.dumps(lote, ensure_ascii=False, indent=1)}],
    }


def _llamar(cliente: Any, params: dict[str, Any]) -> list[dict[str, Any]]:
    # Se reintenta una sola vez si la salida no cumplió el esquema: la API lo reporta con
    # stop_reason="schema_enforcement_failed" (HTTP 200) y reenviar puede funcionar.
    # Los errores HTTP (límite de uso, red) ya los reintenta el SDK por su cuenta.
    for intento in range(2):
        respuesta = cliente.beta.messages.create(**params)
        motivo = respuesta.stop_reason
        if motivo == "end_turn":
            texto = next(b.text for b in reversed(respuesta.content) if b.type == "text")
            return json.loads(texto)["sugerencias"]
        if motivo == "schema_enforcement_failed" and intento == 0:
            continue
        if motivo == "refusal":
            detalle = getattr(getattr(respuesta, "stop_details", None), "category", None)
            raise ErrorClasificacionIA(f"Claude declinó la solicitud (categoría: {detalle})")
        raise ErrorClasificacionIA(f"Respuesta sin clasificación utilizable (stop_reason={motivo})")
    raise ErrorClasificacionIA("La salida no cumplió el esquema después de reintentar")


def sugerir_cuentas(clasificados: list[Clasificado], catalogo: dict[str, tuple[str, str, str, str]],
                    cuentas_por_proveedor: dict[str, str], *, cliente: Any = None,
                    modelo: str = MODELO_POR_DEFECTO, esfuerzo: str = ESFUERZO_POR_DEFECTO,
                    enviar_nombres: bool = True, giro: str = "") -> list[Sugerencia]:
    """Sugiere cuenta para cada proveedor sin cuenta asignada.

    ``cliente``: un ``anthropic.Anthropic()`` ya construido; si se omite se crea uno que toma
    las credenciales del entorno. Se acepta inyectado para pruebas y para reutilizar la
    conexión al procesar toda la cartera.
    """
    cuentas = _cuentas_de_gasto(catalogo)
    if not cuentas:
        raise ValueError("El catálogo no tiene cuentas de gasto (código agrupador 5xx o 6xx)")
    grupos = proveedores_sin_cuenta(clasificados, cuentas_por_proveedor)
    if not grupos:
        return []
    if cliente is None:
        try:
            import anthropic
        except ImportError as ex:  # pragma: no cover - depende del entorno
            raise ErrorClasificacionIA("Instala el extra de IA: pip install -e '.[ia]'") from ex
        cliente = anthropic.Anthropic()

    rfcs = sorted(grupos)
    sugerencias: list[Sugerencia] = []
    for inicio in range(0, len(rfcs), PROVEEDORES_POR_LOTE):
        bloque = rfcs[inicio:inicio + PROVEEDORES_POR_LOTE]
        lote = [_describir_proveedor(i, grupos[rfc], enviar_nombres) for i, rfc in enumerate(bloque)]
        respuesta = _llamar(cliente, _solicitud(lote, cuentas, modelo, esfuerzo, giro))
        por_id = {s.get("id"): s for s in respuesta}
        for i, rfc in enumerate(bloque):
            s = por_id.get(i)
            facturas = grupos[rfc]
            # Doble validación local: el esquema ya restringe la cuenta, pero una respuesta
            # incompleta o un id omitido no debe asignar nada en silencio.
            if not s or s.get("cuenta") not in cuentas or s.get("confianza") not in CONFIANZAS:
                continue
            sugerencias.append(Sugerencia(
                rfc=rfc, nombre=facturas[0].contraparte_nombre, cuenta=s["cuenta"], confianza=s["confianza"],
                posible_no_deducible=bool(s.get("posible_no_deducible")),
                justificacion=str(s.get("justificacion", "")), facturas=len(facturas),
                importe_total=sum((k.cfdi.subtotal_neto_mxn for k in facturas), CERO)))
    return sugerencias


def aplicar_sugerencias(cuentas_por_proveedor: dict[str, str], sugerencias: list[Sugerencia],
                        confianza_minima: str = "alta") -> dict[str, str]:
    """Devuelve un nuevo mapeo con las sugerencias de confianza suficiente agregadas.

    No sobrescribe asignaciones existentes (las hizo una persona) ni aplica sugerencias
    marcadas como posible no deducible: esas requieren revisión humana.
    """
    umbral = CONFIANZAS.index(confianza_minima)
    nuevo = dict(cuentas_por_proveedor)
    for s in sugerencias:
        if (s.rfc not in nuevo and not s.posible_no_deducible
                and CONFIANZAS.index(s.confianza) <= umbral):
            nuevo[s.rfc] = s.cuenta
    return nuevo
