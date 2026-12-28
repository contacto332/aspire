"""Pre-cálculo de IVA mensual e ISR provisional a partir de los CFDI clasificados.

Todos los resultados son *papeles de trabajo* para revisión del contador; no
sustituyen el criterio profesional (p. ej. proporción de IVA acreditable,
deducciones sin CFDI, ajustes por inflación, PTU, estímulos, etc.).
"""

from __future__ import annotations

import json
from functools import lru_cache
from dataclasses import dataclass, asdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from .cfdi import CERO, IMPUESTO_ISR, IMPUESTO_IVA
from .clasificador import (
    COBRO, GASTO, INGRESO, NC_EMITIDA, NC_RECIBIDA, PAGO, Clasificado, filtrar_periodo,
)

DOS = Decimal("0.01")
TASA_ISR_PM = Decimal("0.30")


def _r(x: Decimal) -> Decimal:
    return x.quantize(DOS, rounding=ROUND_HALF_UP)


def _iva_pago(k: Clasificado) -> tuple[Decimal, Decimal]:
    """(IVA trasladado, IVA retenido) de un complemento Pagos 2.0 a partir de su nodo Totales."""
    t = k.cfdi.pagos_totales
    iva = t.get("TotalTrasladosImpuestoIVA16", CERO) + t.get("TotalTrasladosImpuestoIVA8", CERO)
    return iva, t.get("TotalRetencionesIVA", CERO)


def _base_pago(k: Clasificado) -> Decimal:
    """Valor de los actos (sin IVA) cobrados/pagados en un complemento de pago."""
    t = k.cfdi.pagos_totales
    claves = ("TotalTrasladosBaseIVA16", "TotalTrasladosBaseIVA8", "TotalTrasladosBaseIVA0",
              "TotalTrasladosBaseIVAExento")
    base = sum((t.get(c, CERO) for c in claves), CERO)
    if base == CERO:
        # Pagos de facturas "no objeto de impuesto" (ObjetoImpDR=01) no generan Totales de base.
        base = sum((p.monto_mxn for p in k.cfdi.pagos), CERO)
    return base


@dataclass
class ResultadoIVA:
    anio: int
    mes: int
    iva_trasladado_cobrado: Decimal
    iva_retenido_por_clientes: Decimal
    iva_acreditable_pagado: Decimal
    iva_no_acreditable: Decimal
    saldo_a_favor_aplicado: Decimal
    iva_a_cargo: Decimal
    iva_saldo_a_favor: Decimal
    iva_retenido_a_terceros_por_enterar: Decimal

    def como_dict(self) -> dict:
        return asdict(self)


def calcular_iva(clasificados: list[Clasificado], anio: int, mes: int,
                 saldo_a_favor_anterior: Decimal = CERO) -> ResultadoIVA:
    """IVA mensual con base en flujo de efectivo (arts. 1-B y 5-D LIVA).

    - Facturas PUE: se consideran cobradas/pagadas en el mes de emisión.
    - Facturas PPD: el IVA se toma de los complementos de pago del mes.
    - Notas de crédito disminuyen el IVA del mes en que se emiten/reciben, salvo las que
      sólo bajan el saldo de una factura (forma 99, o forma 30 sobre una PPD); ver
      ``clasificador._regla_notas_credito``.
    - IVA de gastos marcados como no deducibles se reporta como no acreditable.
    """
    trasladado = ret_clientes = acreditable = no_acreditable = ret_terceros = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        c = k.cfdi
        if k.categoria == INGRESO and c.metodo_pago != "PPD":
            trasladado += c.iva_trasladado()
            ret_clientes += c.retenido(IMPUESTO_IVA)
        elif k.categoria == NC_EMITIDA and k.afecta_flujo:
            trasladado -= c.iva_trasladado()
            ret_clientes -= c.retenido(IMPUESTO_IVA)
        elif k.categoria == COBRO:
            iva, ret = _iva_pago(k)
            trasladado += iva
            ret_clientes += ret
        elif k.categoria == GASTO and c.metodo_pago != "PPD":
            if k.deducible:
                acreditable += c.iva_trasladado()
            else:
                no_acreditable += c.iva_trasladado()
            ret_terceros += c.retenido(IMPUESTO_IVA)
        elif k.categoria == NC_RECIBIDA and k.afecta_flujo:
            acreditable -= c.iva_trasladado()
        elif k.categoria == PAGO:
            iva, ret = _iva_pago(k)
            no_acred = _r(iva * k.fraccion_no_deducible)
            acreditable += iva - no_acred
            no_acreditable += no_acred
            ret_terceros += ret

    # Se redondea antes de restar para que la póliza de cierre de IVA cuadre al centavo.
    trasladado, ret_clientes, acreditable = _r(trasladado), _r(ret_clientes), _r(acreditable)
    neto = trasladado - ret_clientes - acreditable
    aplicado = min(_r(saldo_a_favor_anterior), neto) if neto > 0 else CERO
    neto -= aplicado
    return ResultadoIVA(
        anio, mes,
        trasladado, ret_clientes, acreditable, _r(no_acreditable), _r(aplicado),
        _r(max(neto, CERO)), _r(max(-neto, CERO)), _r(ret_terceros),
    )


# ------------------------------------------------------------------------------------
# Ingresos y deducciones en flujo de efectivo (base para ISR de personas físicas/RESICO)
# ------------------------------------------------------------------------------------

def ingresos_cobrados(clasificados: list[Clasificado], anio: int, mes: int) -> Decimal:
    total = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        c = k.cfdi
        if k.categoria == INGRESO and c.metodo_pago != "PPD":
            total += c.subtotal_neto_mxn
        elif k.categoria == NC_EMITIDA and k.afecta_flujo:
            total -= c.subtotal_neto_mxn
        elif k.categoria == COBRO:
            total += _base_pago(k)
    return _r(total)


def deducciones_pagadas(clasificados: list[Clasificado], anio: int, mes: int) -> Decimal:
    """Gastos con CFDI pagados en el mes (sólo deducibles). No incluye nómina ni inversiones."""
    total = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        c = k.cfdi
        if k.categoria == GASTO and c.metodo_pago != "PPD" and k.deducible:
            total += c.subtotal_neto_mxn
        elif k.categoria == NC_RECIBIDA and k.afecta_flujo:
            total -= c.subtotal_neto_mxn
        elif k.categoria == PAGO:
            total += _base_pago(k) * (1 - k.fraccion_no_deducible)
    return _r(total)


def isr_retenido_por_clientes(clasificados: list[Clasificado], anio: int, mes: int) -> Decimal:
    total = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        if k.categoria == INGRESO and k.cfdi.metodo_pago != "PPD":
            total += k.cfdi.retenido(IMPUESTO_ISR)
        elif k.categoria == COBRO:
            total += k.cfdi.pagos_totales.get("TotalRetencionesISR", CERO)
    return _r(total)


# ------------------------------------------------------------------------------------
# ISR
# ------------------------------------------------------------------------------------

# Art. 113-E LISR (RESICO personas físicas): tasa según ingresos del mes, sin deducciones.
TABLA_RESICO_PF = [
    (Decimal("25000.00"), Decimal("0.0100")),
    (Decimal("50000.00"), Decimal("0.0110")),
    (Decimal("83333.33"), Decimal("0.0150")),
    (Decimal("208333.33"), Decimal("0.0200")),
    (Decimal("3500000.00"), Decimal("0.0250")),
]


def isr_resico_pf(ingresos_mes: Decimal, isr_retenido: Decimal = CERO) -> dict:
    tasa = next((t for limite, t in TABLA_RESICO_PF if ingresos_mes <= limite), TABLA_RESICO_PF[-1][1])
    isr = _r(ingresos_mes * tasa)
    return {
        "regimen": "RESICO PF (art. 113-E LISR)",
        "ingresos": _r(ingresos_mes),
        "tasa": tasa,
        "isr_causado": isr,
        "isr_retenido": _r(isr_retenido),
        "isr_a_pagar": max(isr - isr_retenido, CERO),
        "nota": "Si los ingresos acumulados del año superan $3,500,000 se sale del RESICO.",
    }


def isr_pm_provisional(ingresos_acumulados: Decimal, coeficiente_utilidad: Decimal,
                       pagos_provisionales_previos: Decimal = CERO,
                       perdidas_pendientes: Decimal = CERO,
                       retenciones: Decimal = CERO) -> dict:
    """Pago provisional de personas morales del régimen general (art. 14 LISR)."""
    utilidad = _r(ingresos_acumulados * coeficiente_utilidad)
    base = max(utilidad - perdidas_pendientes, CERO)
    causado = _r(base * TASA_ISR_PM)
    pagar = causado - pagos_provisionales_previos - retenciones
    return {
        "regimen": "PM régimen general (art. 14 LISR)",
        "ingresos_acumulados": _r(ingresos_acumulados),
        "coeficiente_utilidad": coeficiente_utilidad,
        "utilidad_fiscal_estimada": utilidad,
        "perdidas_aplicadas": min(perdidas_pendientes, utilidad),
        "base": base,
        "isr_causado_acumulado": causado,
        "pagos_provisionales_previos": _r(pagos_provisionales_previos),
        "retenciones": _r(retenciones),
        "isr_a_pagar": max(_r(pagar), CERO),
    }


@lru_cache(maxsize=8)
def _tarifa_cacheada(ruta: str) -> tuple[tuple[Decimal, Decimal, Decimal], ...]:
    return tuple(cargar_tarifa(ruta))


def cargar_tarifa(ruta: str | Path | None = None) -> list[tuple[Decimal, Decimal, Decimal]]:
    ruta = Path(ruta) if ruta else Path(__file__).parent / "datos" / "tarifa_isr_mensual.json"
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    return [
        (Decimal(r["limite_inferior"]), Decimal(r["cuota_fija"]), Decimal(r["porcentaje"]) / 100)
        for r in datos["renglones"]
    ]


def aplicar_tarifa(base: Decimal, meses: int = 1, tarifa=None) -> Decimal:
    """Aplica la tarifa mensual elevada a ``meses`` (art. 106 LISR, pagos provisionales PF)."""
    # Se cachea la tarifa por defecto: en lote se aplica cientos de veces por cartera.
    tarifa = tarifa or _tarifa_cacheada(str(Path(__file__).parent / "datos" / "tarifa_isr_mensual.json"))
    if base <= 0:
        return CERO
    # Se toma el renglón con el mayor límite inferior (×meses) que no excede la base.
    renglon = max(((li * meses, cuota * meses, pct) for li, cuota, pct in tarifa if li * meses <= base),
                  key=lambda r: r[0], default=(tarifa[0][0], CERO, tarifa[0][2]))
    li, cuota, pct = renglon
    return _r(cuota + (base - li) * pct)


def isr_pf_actividad_empresarial(ingresos_acumulados: Decimal, deducciones_acumuladas: Decimal, mes: int,
                                 pagos_provisionales_previos: Decimal = CERO,
                                 retenciones_acumuladas: Decimal = CERO,
                                 perdidas_pendientes: Decimal = CERO) -> dict:
    """Pago provisional PF actividad empresarial / profesional (art. 106 LISR)."""
    base = max(ingresos_acumulados - deducciones_acumuladas - perdidas_pendientes, CERO)
    causado = aplicar_tarifa(base, meses=mes)
    pagar = causado - pagos_provisionales_previos - retenciones_acumuladas
    return {
        "regimen": "PF actividad empresarial y profesional (art. 106 LISR)",
        "ingresos_acumulados": _r(ingresos_acumulados),
        "deducciones_acumuladas": _r(deducciones_acumuladas),
        "base": _r(base),
        "isr_causado_acumulado": causado,
        "pagos_provisionales_previos": _r(pagos_provisionales_previos),
        "retenciones_acumuladas": _r(retenciones_acumuladas),
        "isr_a_pagar": max(_r(pagar), CERO),
    }
