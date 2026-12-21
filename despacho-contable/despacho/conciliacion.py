"""Conciliación automática estado de cuenta bancario vs. CFDI.

Lee el CSV que exportan los portales bancarios y empareja cada movimiento con
un CFDI (o un pago dentro de un complemento) por importe, cercanía de fecha y,
si aparece, el RFC de la contraparte en la descripción del movimiento.

Formato esperado del CSV (los nombres de columna son configurables):

    Fecha,Descripcion,Cargo,Abono
    05/11/2026,SPEI RECIBIDO EKU9003173C9 FACT A-120,,"1,160.00"
    07/11/2026,PAGO PROVEEDOR XYZ,580.00,

Se aceptan fechas dd/mm/aaaa, aaaa-mm-dd y dd-mm-aaaa, e importes con comas de
miles y signo "$". Algunos bancos exportan una sola columna "Importe" con signo;
para eso se usa ``columna_importe``.
"""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .cfdi import CERO
from .clasificador import COBRO, GASTO, INGRESO, NOMINA, PAGO, Clasificado


@dataclass
class Movimiento:
    fecha: date
    descripcion: str
    importe: Decimal  # positivo = abono (entrada), negativo = cargo (salida)
    renglon: int


@dataclass
class Candidato:
    uuid: str
    fecha: date
    importe: Decimal  # mismo signo que el movimiento esperado
    rfc: str
    nombre: str
    referencia: str


def _importe(texto: str | None) -> Decimal:
    if not texto:
        return CERO
    limpio = texto.replace("$", "").replace(",", "").replace(" ", "").strip()
    if limpio.startswith("(") and limpio.endswith(")"):
        limpio = "-" + limpio[1:-1]
    try:
        return Decimal(limpio) if limpio else CERO
    except InvalidOperation:
        return CERO


def _fecha(texto: str) -> date:
    texto = texto.strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(texto, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Fecha no reconocida: {texto!r}")


def leer_estado_cuenta(ruta: str | Path, columna_fecha="Fecha", columna_descripcion="Descripcion",
                       columna_cargo="Cargo", columna_abono="Abono",
                       columna_importe: str | None = None, encoding="utf-8-sig") -> list[Movimiento]:
    movimientos = []
    with open(ruta, newline="", encoding=encoding) as f:
        for i, fila in enumerate(csv.DictReader(f), start=2):
            if not (fila.get(columna_fecha) or "").strip():
                continue
            if columna_importe:
                importe = _importe(fila.get(columna_importe))
            else:
                importe = _importe(fila.get(columna_abono)) - _importe(fila.get(columna_cargo))
            if importe == CERO:
                continue
            movimientos.append(Movimiento(_fecha(fila[columna_fecha]), fila.get(columna_descripcion, ""), importe, i))
    return movimientos


def candidatos_desde_cfdi(clasificados: list[Clasificado]) -> list[Candidato]:
    """Genera los importes que deberían verse en el banco.

    - Ingresos/gastos PUE: total del CFDI.
    - Complementos de pago: cada nodo Pago por separado (un depósito = un Pago).
    - Nómina: neto pagado (Total del CFDI) como salida.
    Facturas PPD no se incluyen: su flujo se refleja en los complementos.
    """
    cands = []
    for k in clasificados:
        c = k.cfdi
        if c.fecha is None:
            continue
        ref = f"{c.serie}{c.folio}".strip()
        if k.categoria in (INGRESO, GASTO) and c.metodo_pago != "PPD":
            signo = 1 if k.categoria == INGRESO else -1
            cands.append(Candidato(c.uuid, c.fecha.date(), signo * c.total_mxn, k.contraparte_rfc,
                                   k.contraparte_nombre, ref))
        elif k.categoria in (COBRO, PAGO):
            signo = 1 if k.categoria == COBRO else -1
            for p in c.pagos:
                cands.append(Candidato(c.uuid, (p.fecha or c.fecha).date(), signo * p.monto_mxn.quantize(Decimal("0.01")),
                                       k.contraparte_rfc, k.contraparte_nombre, ref))
        elif k.categoria == NOMINA:
            cands.append(Candidato(c.uuid, c.fecha.date(), -c.total_mxn, k.contraparte_rfc,
                                   k.contraparte_nombre, "nomina"))
    return cands


def conciliar(movimientos: list[Movimiento], candidatos: list[Candidato],
              dias_tolerancia: int = 5, tolerancia_importe: Decimal = Decimal("1.00")) -> dict:
    """Emparejamiento uno a uno.

    Para cada movimiento se elige, entre los CFDI no usados con importe dentro de la
    tolerancia y fecha dentro de ±``dias_tolerancia``, el que (1) tenga su RFC o folio
    en la descripción y (2) esté más cerca en fecha y luego en importe.
    """
    # Índice por importe en pesos enteros: un movimiento sólo se compara contra los CFDI
    # cuyos importes caen dentro de la tolerancia, en vez de contra todos (O(n·m)).
    radio = int(math.ceil(tolerancia_importe))
    indice: dict[int, list[Candidato]] = defaultdict(list)
    for c in candidatos:
        indice[int(c.importe)].append(c)
    conciliados, sin_cfdi = [], []
    for m in sorted(movimientos, key=lambda x: x.fecha):
        desc = m.descripcion.upper()
        base = int(m.importe)
        opciones = [
            c
            for llave in range(base - radio, base + radio + 1)
            for c in indice.get(llave, ())
            if abs(c.importe - m.importe) <= tolerancia_importe and abs((c.fecha - m.fecha).days) <= dias_tolerancia
        ]
        if not opciones:
            sin_cfdi.append(m)
            continue
        mejor = min(opciones, key=lambda c: (
            not (c.rfc and c.rfc in desc) and not (c.referencia and c.referencia.upper() in desc),
            abs((c.fecha - m.fecha).days),
            abs(c.importe - m.importe),
        ))
        indice[int(mejor.importe)].remove(mejor)
        conciliados.append((m, mejor))
    libres = [c for lista in indice.values() for c in lista]
    return {"conciliados": conciliados, "movimientos_sin_cfdi": sin_cfdi, "cfdi_sin_movimiento": libres}
