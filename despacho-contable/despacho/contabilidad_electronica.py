"""XML de contabilidad electrónica (Anexo 24 RMF, versión 1.3): catálogo y balanza.

Esquemas:
- http://www.sat.gob.mx/esquemas/ContabilidadE/1_3/CatalogoCuentas/CatalogoCuentas_1_3.xsd
- http://www.sat.gob.mx/esquemas/ContabilidadE/1_3/BalanzaComprobacion/BalanzaComprobacion_1_3.xsd

Los archivos se envían comprimidos en .zip mediante el Buzón Tributario. Antes de
enviarlos conviene validarlos con el validador del SAT.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path

NS_CATALOGO = "http://www.sat.gob.mx/esquemas/ContabilidadE/1_3/CatalogoCuentas"
NS_BALANZA = "http://www.sat.gob.mx/esquemas/ContabilidadE/1_3/BalanzaComprobacion"
XSI = "http://www.w3.org/2001/XMLSchema-instance"


def _fmt(x: Decimal) -> str:
    return f"{x:.2f}"


def _naturaleza_mayores(catalogo: dict[str, tuple[str, str, str, str]]) -> dict[str, str]:
    """Naturaleza de cada cuenta de mayor: la de su subcuenta con el número más bajo."""
    mayores: dict[str, str] = {}
    for num, _desc, _agrup, natur in sorted(catalogo.values(), key=lambda c: c[0]):
        mayores.setdefault(num.split("-")[0], natur)
    return mayores


def generar_catalogo_xml(rfc: str, anio: int, mes: int, catalogo: dict[str, tuple[str, str, str, str]],
                         destino: str | Path) -> Path:
    ET.register_namespace("catalogocuentas", NS_CATALOGO)
    ET.register_namespace("xsi", XSI)
    raiz = ET.Element(f"{{{NS_CATALOGO}}}Catalogo", {
        f"{{{XSI}}}schemaLocation": f"{NS_CATALOGO} {NS_CATALOGO}/CatalogoCuentas_1_3.xsd",
        "Version": "1.3", "RFC": rfc.upper(), "Mes": f"{mes:02d}", "Anio": str(anio),
    })
    cuentas = sorted(catalogo.values(), key=lambda c: c[0])
    # Se generan las cuentas de mayor (nivel 1) a partir del prefijo "NNN" de cada subcuenta.
    mayores: dict[str, tuple[str, str]] = {}
    for num, _desc, agrup, natur in cuentas:
        mayor = num.split("-")[0]
        mayores.setdefault(mayor, (agrup.split(".")[0], natur))
    for mayor, (agrup, natur) in sorted(mayores.items()):
        ET.SubElement(raiz, f"{{{NS_CATALOGO}}}Ctas", {
            "CodAgrup": agrup, "NumCta": mayor, "Desc": f"Cuenta {mayor}", "Nivel": "1", "Natur": natur})
    for num, desc, agrup, natur in cuentas:
        ET.SubElement(raiz, f"{{{NS_CATALOGO}}}Ctas", {
            "CodAgrup": agrup, "NumCta": num, "Desc": desc, "SubCtaDe": num.split("-")[0],
            "Nivel": "2", "Natur": natur})
    destino = Path(destino)
    ET.ElementTree(raiz).write(destino, encoding="UTF-8", xml_declaration=True)
    return destino


def generar_balanza_xml(rfc: str, anio: int, mes: int, filas_balanza: list[dict], destino: str | Path,
                        tipo_envio: str = "N", fecha_mod_bal: str | None = None,
                        catalogo: dict[str, tuple[str, str, str, str]] | None = None) -> Path:
    """``tipo_envio``: N normal, C complementaria (requiere ``fecha_mod_bal`` AAAA-MM-DD).

    ``mes`` 13 es la balanza de cierre del ejercicio. ``catalogo`` da la naturaleza de las
    cuentas de mayor; sin él se toma la de la primera subcuenta con movimientos.
    """
    ET.register_namespace("BCE", NS_BALANZA)
    ET.register_namespace("xsi", XSI)
    attrs = {
        f"{{{XSI}}}schemaLocation": f"{NS_BALANZA} {NS_BALANZA}/BalanzaComprobacion_1_3.xsd",
        "Version": "1.3", "RFC": rfc.upper(), "Mes": f"{mes:02d}", "Anio": str(anio), "TipoEnvio": tipo_envio,
    }
    if tipo_envio == "C":
        if not fecha_mod_bal:
            raise ValueError("La balanza complementaria requiere FechaModBal")
        attrs["FechaModBal"] = fecha_mod_bal
    raiz = ET.Element(f"{{{NS_BALANZA}}}Balanza", attrs)
    # La balanza debe incluir también las cuentas de mayor que declara el catálogo; sus
    # importes son la suma de sus subcuentas. Una subcuenta de naturaleza contraria a la de
    # su mayor (p. ej. 304-02 pérdidas dentro de 304) resta en los saldos.
    naturalezas = _naturaleza_mayores(catalogo or {})
    mayores: dict[str, dict] = {}
    for f in filas_balanza:
        m = mayores.setdefault(f["num_cta"].split("-")[0], {
            "num_cta": f["num_cta"].split("-")[0], "saldo_inicial": Decimal(0), "debe": Decimal(0),
            "haber": Decimal(0), "saldo_final": Decimal(0)})
        natur = naturalezas.setdefault(m["num_cta"], f["naturaleza"])
        signo = 1 if f["naturaleza"] == natur else -1
        for campo in ("saldo_inicial", "saldo_final"):
            m[campo] += signo * f[campo]
        for campo in ("debe", "haber"):
            m[campo] += f[campo]
    filas = sorted([*mayores.values(), *filas_balanza], key=lambda f: f["num_cta"])
    for f in filas:
        ET.SubElement(raiz, f"{{{NS_BALANZA}}}Ctas", {
            "NumCta": f["num_cta"], "SaldoIni": _fmt(f["saldo_inicial"]), "Debe": _fmt(f["debe"]),
            "Haber": _fmt(f["haber"]), "SaldoFin": _fmt(f["saldo_final"])})
    destino = Path(destino)
    ET.ElementTree(raiz).write(destino, encoding="UTF-8", xml_declaration=True)
    return destino
