"""Pre-cálculo de IVA mensual e ISR provisional a partir de los CFDI clasificados.

Todos los resultados son *papeles de trabajo* para revisión del contador; no
sustituyen el criterio profesional (p. ej. valores que excluye el art. 5-C LIVA,
deducciones sin CFDI, ajustes por inflación, estímulos, etc.). La PTU pagada sí se
resta en los pagos provisionales (``ptu_pagada``).
"""

from __future__ import annotations

import json
from functools import lru_cache
from dataclasses import dataclass, asdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from .cfdi import CERO, IMPUESTO_ISR, IMPUESTO_IVA
from .clasificador import (
    COBRO, GASTO, INGRESO, NC_EMITIDA, NC_RECIBIDA, NOMINA, PAGO, Clasificado, es_inversion, filtrar_periodo,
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
    # Sólo si hubo ingresos exentos cobrados en el mes (art. 5 fr. V LIVA); si no, None y cero.
    proporcion_acreditamiento: Decimal | None = None
    iva_no_acreditable_proporcion: Decimal = CERO

    def como_dict(self) -> dict:
        return asdict(self)


def _no_objeto(c) -> Decimal:
    """Importe de los conceptos "no objeto de impuesto" (ObjetoImp 01) de un CFDI, en MXN.

    Un donativo o una cuota llega así::

        <cfdi:Concepto ClaveProdServ="84101600" Descripcion="Donativo" Importe="50000.00" ObjetoImp="01"/>

    Toma el Importe sin restar descuentos por concepto, que estos comprobantes casi nunca traen.
    """
    return c.mxn(sum((Decimal(x["importe"] or "0") for x in c.conceptos if x.get("objeto_imp") == "01"), CERO))


def _no_objeto_pago(k: Clasificado) -> Decimal:
    """Monto de un complemento que paga sólo facturas no objeto (sin Totales de base; ver ``_base_pago``)."""
    t = k.cfdi.pagos_totales
    if any(t.get(f"TotalTrasladosBaseIVA{x}", CERO) for x in ("16", "8", "0", "Exento")):
        return CERO
    return sum((p.monto_mxn for p in k.cfdi.pagos), CERO)


def proporcion_acreditamiento(clasificados: list[Clasificado], anio: int, mes: int,
                              incluir_no_objeto: bool = False) -> Decimal | None:
    """Actos gravados / (gravados + exentos [+ no objeto]) cobrados en el mes, a cuatro decimales.

    Criterio del despacho: sólo se calcula si hubo ingresos exentos; si no, devuelve ``None``. La
    tasa 0% cuenta como gravada. No distingue los valores que el art. 5-C LIVA excluye (venta de
    activos fijos, por ejemplo).

    Con ``incluir_no_objeto`` (personas morales con fines no lucrativos) también cuentan en el total
    los ingresos no objeto del impuesto, como donativos y cuotas: el art. 5o. fr. V inciso c) LIVA
    los incluye por remisión al art. 4o.-A. Si no hay actos gravados la proporción es 0 y todo el
    IVA de los gastos se va al gasto, que es lo que pasa en una entidad sólo con donativos.
    """
    gravado = exento = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        c = k.cfdi
        if k.categoria == INGRESO and c.metodo_pago != "PPD":
            gravado += c.base_iva()
            exento += c.base_iva(exento=True) + (_no_objeto(c) if incluir_no_objeto else CERO)
        elif k.categoria == NC_EMITIDA and k.afecta_flujo:
            gravado -= c.base_iva()
            exento -= c.base_iva(exento=True) + (_no_objeto(c) if incluir_no_objeto else CERO)
        elif k.categoria == COBRO:
            t = c.pagos_totales
            gravado += sum((t.get(f"TotalTrasladosBaseIVA{x}", CERO) for x in ("16", "8", "0")), CERO)
            exento += t.get("TotalTrasladosBaseIVAExento", CERO) + (_no_objeto_pago(k) if incluir_no_objeto else CERO)
    if exento <= CERO:
        return None
    gravado = max(gravado, CERO)
    return (gravado / (gravado + exento)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def calcular_iva(clasificados: list[Clasificado], anio: int, mes: int,
                 saldo_a_favor_anterior: Decimal = CERO, incluir_no_objeto: bool = False) -> ResultadoIVA:
    """IVA mensual con base en flujo de efectivo (arts. 1-B y 5-D LIVA).

    - Facturas PUE: se consideran cobradas/pagadas en el mes de emisión.
    - Facturas PPD: el IVA se toma de los complementos de pago del mes.
    - Notas de crédito disminuyen el IVA del mes en que se emiten/reciben, salvo las que
      sólo bajan el saldo de una factura (forma 99, o forma 30 sobre una PPD); ver
      ``clasificador._regla_notas_credito``.
    - IVA de gastos marcados como no deducibles se reporta como no acreditable.
    - Con ingresos exentos en el mes, el acreditable se multiplica por la proporción. Se aplica
      a todos los gastos: el CFDI no dice cuáles son exclusivos de actos gravados o exentos.
      ``incluir_no_objeto`` suma a esos ingresos los no objeto (ver ``proporcion_acreditamiento``).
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
    proporcion = proporcion_acreditamiento(clasificados, anio, mes, incluir_no_objeto)
    por_proporcion = CERO
    if proporcion is not None:
        por_proporcion = acreditable - _r(acreditable * proporcion)
        acreditable -= por_proporcion
    neto = trasladado - ret_clientes - acreditable
    aplicado = min(_r(saldo_a_favor_anterior), neto) if neto > 0 else CERO
    neto -= aplicado
    return ResultadoIVA(
        anio, mes,
        trasladado, ret_clientes, acreditable, _r(no_acreditable), _r(aplicado),
        _r(max(neto, CERO)), _r(max(-neto, CERO)), _r(ret_terceros),
        proporcion, _r(por_proporcion),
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
    """Gastos con CFDI pagados en el mes (sólo deducibles).

    No incluye nómina (``nomina_deducible``) ni compras de activos, que se deducen por
    porcentajes anuales (``inversiones.deduccion_inversiones``).
    """
    total = CERO
    activos = {k.cfdi.uuid for k in clasificados if k.categoria == GASTO and k.deducible and es_inversion(k.cfdi)}
    for k in filtrar_periodo(clasificados, anio, mes):
        c = k.cfdi
        if k.categoria == GASTO and c.metodo_pago != "PPD" and k.deducible:
            if c.uuid not in activos:
                total += c.subtotal_neto_mxn
        elif k.categoria == NC_RECIBIDA and k.afecta_flujo and not activos.intersection(c.relacionados):
            total -= c.subtotal_neto_mxn
        elif k.categoria == PAGO:
            documentos = [d for p in c.pagos for d in p.documentos]
            pagado = sum((d.imp_pagado for d in documentos), CERO)
            de_activos = sum((d.imp_pagado for d in documentos if d.uuid in activos), CERO)
            fraccion_activos = de_activos / pagado if pagado else CERO
            total += _base_pago(k) * max(1 - k.fraccion_no_deducible - fraccion_activos, CERO)
    return _r(total)


def nomina_deducible(clasificados: list[Clasificado], anio: int, mes: int,
                     factor_exento: Decimal = Decimal("0.47")) -> Decimal:
    """Nómina pagada en el mes, según la FechaPago del complemento.

    De los pagos exentos para el trabajador sólo se deduce el 47%, o el 53% si las prestaciones
    no disminuyeron respecto del ejercicio anterior (art. 28 fr. XXX LISR). No incluye "otros
    pagos" (subsidio al empleo, reembolsos), que no son sueldo, ni la PTU, que no es deducible
    (art. 28 fr. XXVI LISR) y se resta aparte en el pago provisional (``ptu_pagada``).
    """
    total = CERO
    for k in clasificados:
        n = k.cfdi.nomina
        if k.categoria == NOMINA and n and n.fecha_pago[:7] == f"{anio}-{mes:02d}":
            total += (n.total_percepciones - n.ptu) - (n.total_exento - n.ptu_exento) * (1 - factor_exento)
    return _r(total)


def ptu_pagada(clasificados: list[Clasificado], anio: int, mes: int) -> Decimal:
    """PTU pagada en el mes según los CFDI de nómina (percepción 003), por su FechaPago."""
    total = CERO
    for k in clasificados:
        n = k.cfdi.nomina
        if k.categoria == NOMINA and n and n.fecha_pago[:7] == f"{anio}-{mes:02d}":
            total += n.ptu
    return _r(total)


def ingresos_gravados_iva(clasificados: list[Clasificado], anio: int, mes: int) -> Decimal:
    """Valor de los actos gravados de IVA (16%, 8% y 0%) cobrados en el mes, sin IVA."""
    total = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        c = k.cfdi
        if k.categoria == INGRESO and c.metodo_pago != "PPD":
            total += c.base_iva()
        elif k.categoria == NC_EMITIDA and k.afecta_flujo:
            total -= c.base_iva()
        elif k.categoria == COBRO:
            total += sum((c.pagos_totales.get(f"TotalTrasladosBaseIVA{x}", CERO) for x in ("16", "8", "0")), CERO)
    return _r(total)


def erogaciones_no_deducibles(clasificados: list[Clasificado], anio: int, mes: int) -> Decimal:
    """Gastos pagados en el mes que no cumplen requisitos de deducción, con su IVA.

    Para una persona moral con fines no lucrativos son remanente distribuible ficto (art. 79,
    penúltimo párrafo LISR). Se suma el IVA porque en esas entidades sigue la suerte del gasto.
    """
    total = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        c = k.cfdi
        if k.categoria == GASTO and c.metodo_pago != "PPD" and not k.deducible:
            total += c.subtotal_neto_mxn + c.iva_trasladado()
        elif k.categoria == PAGO and k.fraccion_no_deducible:
            total += (_base_pago(k) + _iva_pago(k)[0]) * k.fraccion_no_deducible
    return _r(total)


# Art. 80 LISR, párrafos quinto y sexto: tope de ingresos por actividades distintas a sus fines.
LIMITE_ACTIVIDADES_DISTINTAS = Decimal("0.05")
LIMITE_ACTIVIDADES_DISTINTAS_DONATARIA = Decimal("0.10")


def isr_no_lucrativa(ingresos_acumulados: Decimal, gravados_acumulados: Decimal, remanente_ficto: Decimal,
                     *, anio: int, donataria: bool = False) -> dict:
    """Papel de trabajo mensual de una persona moral con fines no lucrativos (Título III LISR).

    No hay pago provisional de ISR. El cálculo vigila dos cosas del ejercicio:

    - Remanente distribuible ficto (art. 79, penúltimo y último párrafos): los gastos no deducibles
      causan ISR a la tasa máxima de la tarifa del art. 152, como impuesto definitivo que se entera a
      más tardar en febrero del año siguiente. Se muestra como estimación acumulada.
    - Ingresos por actividades distintas a sus fines (art. 80): si pasan del 5% de los ingresos
      del ejercicio (10% en donatarias autorizadas), esa utilidad paga ISR conforme al Título II.
      El CFDI no dice qué ingreso es ajeno a los fines; se usan los ingresos gravados de IVA como
      aproximación, que el contador confirma.
    """
    # El último renglón de la tarifa de art. 96 lleva la misma tasa máxima que la del art. 152.
    tasa_maxima = max(cargar_tarifa(anio))[2]
    limite = LIMITE_ACTIVIDADES_DISTINTAS_DONATARIA if donataria else LIMITE_ACTIVIDADES_DISTINTAS
    porcentaje = (gravados_acumulados / ingresos_acumulados).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP) \
        if ingresos_acumulados > 0 else CERO
    return {
        "regimen": "PM con fines no lucrativos (Título III LISR)",
        "ingresos_acumulados": _r(ingresos_acumulados),
        "ingresos_gravados_iva_acumulados": _r(gravados_acumulados),
        "porcentaje_gravados": porcentaje,
        "limite_actividades_distintas": limite,
        # Se comparan los importes: el porcentaje redondeado a cuatro decimales esconde un excedente mínimo.
        "excede_limite": gravados_acumulados > ingresos_acumulados * limite,
        "remanente_ficto_acumulado": _r(remanente_ficto),
        "tasa_remanente_ficto": tasa_maxima,
        "isr_remanente_ficto_estimado": _r(remanente_ficto * tasa_maxima),
        "ptu_pagada": CERO,
        # Sin pago provisional: el remanente ficto se entera en febrero del año siguiente.
        "isr_a_pagar": CERO,
    }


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


# Art. 14 fr. II inciso a) LISR: la PTU pagada se disminuye en partes iguales de mayo a diciembre.
_MESES_PTU_PM = 8


def isr_pm_provisional(ingresos_acumulados: Decimal, coeficiente_utilidad: Decimal,
                       pagos_provisionales_previos: Decimal = CERO,
                       perdidas_pendientes: Decimal = CERO,
                       retenciones: Decimal = CERO,
                       ptu_pagada: Decimal = CERO, mes: int = 12) -> dict:
    """Pago provisional de personas morales del régimen general (art. 14 LISR).

    ``ptu_pagada`` es la PTU pagada en el ejercicio hasta el mes del pago. Se disminuye de forma
    acumulativa en octavos de mayo a diciembre (en mayo 1/8, en diciembre 8/8), hasta el monto de
    la utilidad fiscal y antes de las pérdidas, en el orden de los incisos a) y c) de la fr. II.
    """
    utilidad = _r(ingresos_acumulados * coeficiente_utilidad)
    ptu = min(_r(ptu_pagada * max(mes - 4, 0) / _MESES_PTU_PM), utilidad)
    base = max(utilidad - ptu - perdidas_pendientes, CERO)
    causado = _r(base * TASA_ISR_PM)
    pagar = causado - pagos_provisionales_previos - retenciones
    return {
        "regimen": "PM régimen general (art. 14 LISR)",
        "ingresos_acumulados": _r(ingresos_acumulados),
        "coeficiente_utilidad": coeficiente_utilidad,
        "utilidad_fiscal_estimada": utilidad,
        "ptu_pagada": _r(ptu_pagada),
        "ptu_aplicada": ptu,
        "perdidas_aplicadas": min(perdidas_pendientes, utilidad - ptu),
        "base": base,
        "isr_causado_acumulado": causado,
        "pagos_provisionales_previos": _r(pagos_provisionales_previos),
        "retenciones": _r(retenciones),
        "isr_a_pagar": max(_r(pagar), CERO),
    }


_RUTA_TARIFAS = Path(__file__).parent / "datos" / "tarifa_isr_mensual.json"


@lru_cache(maxsize=1)
def _tarifas() -> dict:
    # Se cachea: en lote se aplica cientos de veces por cartera.
    return json.loads(_RUTA_TARIFAS.read_text(encoding="utf-8"))


@lru_cache(maxsize=16)
def cargar_tarifa(anio: int) -> tuple[tuple[Decimal, Decimal, Decimal], ...]:
    """Renglones (límite inferior, cuota fija, tasa) de la tarifa mensual del ejercicio."""
    vigentes = [t for t in _tarifas()["tarifas"] if t["desde"] <= anio]
    if not vigentes:
        raise ValueError(f"No hay tarifa de ISR capturada para {anio}")
    return tuple(
        (Decimal(r["limite_inferior"]), Decimal(r["cuota_fija"]), Decimal(r["porcentaje"]) / 100)
        for r in max(vigentes, key=lambda t: t["desde"])["renglones"]
    )


def aviso_tarifa(anio: int) -> str:
    """Advertencia si el ejercicio es posterior al último revisado; vacío si no la hay."""
    ultimo = _tarifas()["verificado_hasta"]
    return (f"El ISR usa la tarifa de {ultimo}: revisa si el Anexo 8 de la RMF {anio} la cambió"
            if anio > ultimo else "")


def aplicar_tarifa(base: Decimal, meses: int = 1, *, anio: int) -> Decimal:
    """Aplica la tarifa mensual elevada a ``meses`` (art. 106 LISR, pagos provisionales PF)."""
    tarifa = cargar_tarifa(anio)
    if base <= 0:
        return CERO
    # Se toma el renglón con el mayor límite inferior (×meses) que no excede la base.
    renglon = max(((li * meses, cuota * meses, pct) for li, cuota, pct in tarifa if li * meses <= base),
                  key=lambda r: r[0], default=(tarifa[0][0], CERO, tarifa[0][2]))
    li, cuota, pct = renglon
    return _r(cuota + (base - li) * pct)


# Art. 206 LISR, párrafo reformado DOF 13-11-2026 (antes 35 millones).
LIMITE_INGRESOS_RESICO_PM = Decimal("50000000")


def isr_resico_pm(ingresos_acumulados: Decimal, deducciones_acumuladas: Decimal,
                  pagos_provisionales_previos: Decimal = CERO, retenciones_acumuladas: Decimal = CERO,
                  perdidas_pendientes: Decimal = CERO, ptu_pagada: Decimal = CERO) -> dict:
    """Pago provisional de personas morales en RESICO (art. 211 LISR).

    Flujo de efectivo: ingresos cobrados del ejercicio menos deducciones pagadas (art. 208), la PTU
    pagada y las pérdidas pendientes, por la tasa del art. 9 (30%). Se acreditan los pagos
    provisionales anteriores y las retenciones del art. 54 (intereses bancarios).
    """
    base = max(ingresos_acumulados - deducciones_acumuladas - ptu_pagada - perdidas_pendientes, CERO)
    causado = _r(base * TASA_ISR_PM)
    pagar = causado - pagos_provisionales_previos - retenciones_acumuladas
    return {
        "regimen": "PM en RESICO (art. 211 LISR)",
        "ingresos_acumulados": _r(ingresos_acumulados),
        "deducciones_acumuladas": _r(deducciones_acumuladas),
        "ptu_pagada": _r(ptu_pagada),
        "perdidas_aplicadas": _r(min(perdidas_pendientes, max(ingresos_acumulados - deducciones_acumuladas
                                                               - ptu_pagada, CERO))),
        "base": _r(base),
        "tasa": TASA_ISR_PM,
        "isr_causado_acumulado": causado,
        "pagos_provisionales_previos": _r(pagos_provisionales_previos),
        "retenciones_acumuladas": _r(retenciones_acumuladas),
        # Al pasar el tope deja el régimen a partir del ejercicio siguiente (art. 206, segundo párrafo).
        "excede_limite_resico": ingresos_acumulados > LIMITE_INGRESOS_RESICO_PM,
        "isr_a_pagar": max(_r(pagar), CERO),
    }


def isr_pf_actividad_empresarial(ingresos_acumulados: Decimal, deducciones_acumuladas: Decimal, mes: int,
                                 pagos_provisionales_previos: Decimal = CERO,
                                 retenciones_acumuladas: Decimal = CERO,
                                 perdidas_pendientes: Decimal = CERO, *, anio: int,
                                 ptu_pagada: Decimal = CERO) -> dict:
    """Pago provisional PF actividad empresarial / profesional (art. 106 LISR).

    ``ptu_pagada`` es la PTU pagada en el ejercicio hasta el mes del pago; se resta completa.
    """
    base = max(ingresos_acumulados - deducciones_acumuladas - ptu_pagada - perdidas_pendientes, CERO)
    causado = aplicar_tarifa(base, meses=mes, anio=anio)
    pagar = causado - pagos_provisionales_previos - retenciones_acumuladas
    return {
        "regimen": "PF actividad empresarial y profesional (art. 106 LISR)",
        "ingresos_acumulados": _r(ingresos_acumulados),
        "deducciones_acumuladas": _r(deducciones_acumuladas),
        "ptu_pagada": _r(ptu_pagada),
        "base": _r(base),
        "isr_causado_acumulado": causado,
        "pagos_provisionales_previos": _r(pagos_provisionales_previos),
        "retenciones_acumuladas": _r(retenciones_acumuladas),
        "isr_a_pagar": max(_r(pagar), CERO),
    }
