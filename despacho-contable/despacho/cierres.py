"""Pólizas que no nacen de un CFDI: manuales, traspasos entre cuentas, cierre de IVA y cierre anual."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .catalogo import CatalogoVigente, Cuenta, ErrorCierre
from .cfdi import CERO
from .impuestos import ResultadoIVA
from .polizas import Poliza

MES_AJUSTES = 13


def nueva_poliza(polizas: list[Poliza], tipo: str, fecha: str, concepto: str) -> Poliza:
    """Agrega una póliza vacía con el siguiente consecutivo de su tipo."""
    numero = max((p.numero for p in polizas if p.tipo == tipo), default=0) + 1
    p = Poliza(tipo, numero, fecha, concepto, "")
    polizas.append(p)
    return p


def _mover(p: Poliza, cuenta: str, deudor: Decimal) -> None:
    """Cargo si el importe es positivo; abono si es negativo."""
    if deudor > 0:
        p.cargo(cuenta, deudor)
    elif deudor < 0:
        p.abono(cuenta, -deudor)


def _deudor(saldo: Decimal, cuenta: Cuenta) -> Decimal:
    return saldo if cuenta[3] == "D" else -saldo


def es_resultado(cuenta: Cuenta) -> bool:
    """Ingresos, costos, gastos y resultado financiero: grupos 4 a 7 del código agrupador del SAT."""
    return cuenta[2][0] in "4567"


# ------------------------------------------------------------------------------------
# Pólizas manuales
# ------------------------------------------------------------------------------------

def _importe(valor, donde: str) -> Decimal:
    try:
        d = Decimal(str(valor))
    except InvalidOperation:
        raise ErrorCierre(f"{donde}: importe inválido '{valor}'") from None
    if not d.is_finite() or d < 0 or d != d.quantize(Decimal("0.01")):
        raise ErrorCierre(f"{donde}: el importe '{valor}' debe ser positivo y con máximo dos decimales")
    return d


def agregar_manuales(polizas: list[Poliza], ruta: str | Path | None, catalogo: CatalogoVigente,
                     anio: int, mes: int) -> None:
    """Agrega las pólizas manuales del periodo (pago de impuestos, depreciación, ajustes...).

    El archivo es una lista; ``ajuste_anual`` manda la póliza al periodo 13 en vez de a su mes::

        [{"fecha": "2026-12-17", "tipo": "E", "concepto": "Pago de IVA de noviembre",
          "movimientos": [{"cuenta": "iva_por_pagar", "cargo": "944.00"},
                          {"cuenta": "bancos", "abono": "944.00"}]}]
    """
    if not ruta:
        return
    datos = json.loads(Path(ruta).read_text(encoding="utf-8"))
    if not isinstance(datos, list):
        raise ErrorCierre("Pólizas manuales: el JSON debe ser una lista")
    for i, d in enumerate(datos, start=1):
        donde = f"Póliza manual {i}"
        try:
            fecha, concepto, movimientos = date.fromisoformat(d["fecha"]), str(d["concepto"]), list(d["movimientos"])
            cuentas = [str(m["cuenta"]) for m in movimientos]
        except (KeyError, TypeError, ValueError) as ex:
            raise ErrorCierre(f"{donde}: necesita fecha AAAA-MM-DD, concepto y movimientos con cuenta ({ex})") from None
        periodo_poliza = (fecha.year, MES_AJUSTES if d.get("ajuste_anual") else fecha.month)
        if periodo_poliza != (anio, mes):
            continue
        tipo = d.get("tipo", "D")
        if tipo not in ("I", "E", "D"):
            raise ErrorCierre(f"{donde}: el tipo debe ser I, E o D, no '{tipo}'")
        p = nueva_poliza(polizas, tipo, fecha.isoformat(), concepto)
        for m, cuenta in zip(movimientos, cuentas, strict=True):
            if catalogo.resolver(cuenta) not in catalogo.cuentas:
                raise ErrorCierre(f"{donde}: la cuenta '{cuenta}' no existe en el catálogo vigente")
            p.cargo(cuenta, _importe(m.get("cargo", "0"), donde))
            p.abono(cuenta, _importe(m.get("abono", "0"), donde))
        if not p.movimientos or p.diferencia:
            raise ErrorCierre(f"{donde} ({concepto}): no cuadra, cargos menos abonos = {p.diferencia}")


# ------------------------------------------------------------------------------------
# Cambios de cuentas
# ------------------------------------------------------------------------------------

def preparar_saldos(saldos: dict[str, Decimal], catalogo: CatalogoVigente,
                    catalogo_anterior: dict[str, list[str]]) -> dict[str, Decimal]:
    """Revisa que cada saldo inicial tenga cuenta y descarta las cuentas retiradas que ya están en cero."""
    problemas: list[str] = []
    vigentes: dict[str, Decimal] = {}
    for original, saldo in saldos.items():
        clave = original
        if clave not in catalogo.cuentas and clave not in catalogo.retiradas:
            # Saldos capturados (o guardados en un mes anterior) con el número de cuenta del cliente:
            # si ese número ahora está ligado a una clave, como ``bancos`` tras importar el catálogo
            # de Excel, el saldo pasa a esa clave.
            clave = catalogo.resolver(clave)
        cuenta = catalogo.cuentas.get(clave) or catalogo.retiradas.get(clave)
        if cuenta is None:
            if saldo:
                problemas.append(f"'{clave}' tiene saldo {saldo} y ya no está en el catálogo; consérvala y agrega en "
                                 f"_cambios {{\"desde\": \"AAAA-MM\", \"clave\": \"{clave}\", "
                                 "\"reemplazada_por\": \"...\"}")
            continue
        anterior = catalogo_anterior.get(original)
        if saldo and anterior and anterior[3] != cuenta[3]:
            problemas.append(f"'{clave}' cambió de naturaleza {anterior[3]} a {cuenta[3]} con saldo {saldo}; crea otra "
                             "clave con la naturaleza correcta y usa 'reemplazada_por'")
        if saldo or clave in catalogo.cuentas:
            # Dos entradas pueden caer en la misma clave (el número y la clave): se suman.
            vigentes[clave] = vigentes.get(clave, Decimal(0)) + saldo
    if problemas:
        raise ErrorCierre("Cambio de cuentas sin resolver: " + "; ".join(problemas))
    return vigentes


def traspasar_retiradas(polizas: list[Poliza], saldos: dict[str, Decimal], catalogo: CatalogoVigente,
                        fecha: str) -> set[str]:
    """Pasa el saldo de cada cuenta retirada a la que la sustituye. Devuelve las claves traspasadas."""
    claves = {c for c in saldos if c in catalogo.retiradas}
    numeros = {c[0] for c in catalogo.cuentas.values()}
    for clave in sorted(claves):
        nueva = catalogo.resolver(clave)
        if catalogo.retiradas[clave][0] in numeros:
            raise ErrorCierre(f"La cuenta retirada '{clave}' y una vigente usan el número "
                              f"{catalogo.retiradas[clave][0]}; da a la nueva un número distinto")
        p = nueva_poliza(polizas, "D", fecha, f"Traspaso de saldo de {catalogo.retiradas[clave][0]} "
                                              f"a {catalogo.cuentas[nueva][0]}")
        deudor = _deudor(saldos[clave], catalogo.retiradas[clave])
        _mover(p, nueva, deudor)
        _mover(p, clave, -deudor)
    return claves


# ------------------------------------------------------------------------------------
# Cierre mensual de IVA
# ------------------------------------------------------------------------------------

def cerrar_iva(polizas: list[Poliza], iva: ResultadoIVA, fecha: str) -> None:
    """Cancela el IVA cobrado y acreditable del mes contra IVA por pagar o IVA a favor.

    Usa los importes del papel de trabajo, así la contabilidad coincide con la declaración.
    """
    movimientos = [
        ("iva_trasladado_cobrado", iva.iva_trasladado_cobrado),
        ("iva_retenido_clientes", -iva.iva_retenido_por_clientes),
        ("iva_acreditable_pagado", -iva.iva_acreditable_pagado - iva.iva_no_acreditable_proporcion),
        # El IVA que no se acredita por la proporción es costo.
        ("gastos_generales", iva.iva_no_acreditable_proporcion),
        ("iva_a_favor", iva.iva_saldo_a_favor - iva.saldo_a_favor_aplicado),
        ("iva_por_pagar", -iva.iva_a_cargo),
    ]
    if any(importe for _cuenta, importe in movimientos):
        p = nueva_poliza(polizas, "D", fecha, f"Cierre de IVA {iva.anio}-{iva.mes:02d}")
        for cuenta, importe in movimientos:
            _mover(p, cuenta, importe)


# ------------------------------------------------------------------------------------
# Cierre anual
# ------------------------------------------------------------------------------------

def cerrar_resultados(polizas: list[Poliza], filas_balanza: list[dict], catalogo: CatalogoVigente,
                      anio: int) -> Decimal:
    """Cancela las cuentas de resultados y traspasa el resultado a ejercicios anteriores.

    Devuelve la utilidad contable del ejercicio (negativa si hubo pérdida).
    """
    cierre = nueva_poliza(polizas, "D", f"{anio}-12-31", f"Cierre de cuentas de resultados {anio}")
    utilidad = CERO
    for f in filas_balanza:
        cuenta = catalogo.cuentas.get(f["clave"])
        if cuenta and es_resultado(cuenta):
            deudor = _deudor(f["saldo_final"], cuenta)
            _mover(cierre, f["clave"], -deudor)
            utilidad -= deudor
    resultado = catalogo.resolver("resultado_ejercicio")
    _mover(cierre, resultado, -utilidad)
    if not cierre.movimientos:
        polizas.remove(cierre)
    if utilidad:
        apertura = nueva_poliza(polizas, "D", f"{anio + 1}-01-01", f"Traspaso del resultado del ejercicio {anio}")
        _mover(apertura, resultado, utilidad)
        _mover(apertura, catalogo.resolver("utilidades_anteriores" if utilidad > 0 else "perdidas_anteriores"), -utilidad)
    return utilidad
