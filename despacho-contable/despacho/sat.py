"""Servicios del SAT: estado de CFDI (vigente/cancelado) y lista de EFOS (art. 69-B CFF)."""

from __future__ import annotations

import csv
import io
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

from .cfdi import CFDI, _fromstring

URL_CONSULTA = "https://consultaqr.facturaelectronica.sat.gob.mx/ConsultaCFDIService.svc"
SOAP_ACTION = "http://tempuri.org/IConsultaCFDIService/Consulta"


def _sobre(c: CFDI) -> bytes:
    # expresionImpresa con el mismo formato del QR del CFDI: ?re=RFC_EMISOR&rr=RFC_RECEPTOR&tt=TOTAL&id=UUID
    expresion = f"?re={c.emisor_rfc}&rr={c.receptor_rfc}&tt={c.total_str}&id={c.uuid}"
    return (
        '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:tem="http://tempuri.org/">'
        "<soapenv:Header/><soapenv:Body><tem:Consulta>"
        f"<tem:expresionImpresa>{escape(expresion)}</tem:expresionImpresa>"
        "</tem:Consulta></soapenv:Body></soapenv:Envelope>"
    ).encode()


def consultar_estado(c: CFDI, timeout: float = 20) -> dict[str, str]:
    """Consulta el estado de un CFDI en el servicio público del SAT.

    Respuesta típica (campos dentro de ConsultaResult):
        CodigoEstatus="S - Comprobante obtenido satisfactoriamente."
        Estado="Vigente" | "Cancelado" | "No Encontrado"
        EsCancelable="Cancelable sin aceptación" ; EstatusCancelacion="" ; ValidacionEFOS="200"
    """
    req = urllib.request.Request(URL_CONSULTA, data=_sobre(c), method="POST", headers={
        "Content-Type": "text/xml; charset=utf-8", "SOAPAction": SOAP_ACTION})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raiz = _fromstring(r.read())
    resultado = {}
    for e in raiz.iter():
        nombre = e.tag.rsplit("}", 1)[-1]
        if nombre in ("CodigoEstatus", "Estado", "EsCancelable", "EstatusCancelacion", "ValidacionEFOS"):
            resultado[nombre] = (e.text or "").strip()
    return resultado


def uuids_cancelados(cfdis: list[CFDI]) -> tuple[set[str], list[tuple[str, str]]]:
    """Consulta todos los CFDI y devuelve los cancelados y los errores de consulta."""
    cancelados, errores = set(), []
    for c in cfdis:
        try:
            if consultar_estado(c).get("Estado", "").lower() == "cancelado":
                cancelados.add(c.uuid)
        except Exception as ex:  # noqa: BLE001 - el servicio del SAT falla de forma intermitente
            errores.append((c.uuid, str(ex)))
    return cancelados, errores


def cargar_lista_69b(ruta: str | Path) -> dict[str, str]:
    """Lee el CSV "Listado completo 69-B" publicado por el SAT.

    El archivo trae varias líneas de leyenda antes del encabezado, y suele venir en
    Latin-1. Ejemplo (simplificado):

        INFORMACIÓN ACTUALIZADA AL 30 DE NOVIEMBRE DE 2026
        No,RFC,Nombre del Contribuyente,Situación del contribuyente,...
        1,AAA120730823,"EMPRESA, S.A. DE C.V.",Definitivo,...

    Se busca la primera línea que contenga la columna RFC y una de "Situación".
    """
    datos = Path(ruta).read_bytes()
    try:
        texto = datos.decode("utf-8-sig")
    except UnicodeDecodeError:
        texto = datos.decode("latin-1")
    lineas = texto.splitlines()
    inicio = next(
        (i for i, linea in enumerate(lineas) if "RFC" in linea.upper() and "SITUACI" in linea.upper()), None)
    if inicio is None:
        raise ValueError("No se encontró el encabezado RFC/Situación en el archivo 69-B")
    lector = csv.DictReader(io.StringIO("\n".join(lineas[inicio:])))
    columnas = lector.fieldnames or []
    col_rfc = next(c for c in columnas if c.strip().upper() == "RFC")
    col_sit = next(c for c in columnas if "SITUACI" in c.upper())
    return {
        (f[col_rfc] or "").strip().upper(): (f[col_sit] or "").strip()
        for f in lector if f.get(col_rfc)
    }
