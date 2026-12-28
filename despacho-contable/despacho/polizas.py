"""Generación automática de pólizas contables a partir de CFDI.

Cada CFDI produce una póliza cuadrada (cargos = abonos). Las cuentas se toman de
un catálogo configurable (``CATALOGO_BASE`` o un JSON propio del cliente) que
también lleva el código agrupador del SAT para la contabilidad electrónica.

Las pólizas se exportan en un CSV genérico que se puede adaptar al layout de
importación del sistema contable que use el despacho (COI, CONTPAQi, etc.).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .cfdi import CERO, IMPUESTO_IEPS, IMPUESTO_ISR, IMPUESTO_IVA
from .clasificador import (
    COBRO, GASTO, INGRESO, NC_EMITIDA, NC_RECIBIDA, NOMINA, PAGO, Clasificado,
)

# clave interna -> (número de cuenta, descripción, código agrupador SAT, naturaleza D/A)
# Códigos agrupadores tomados del Anexo 24 (catálogo de código agrupador). Ajústelos a su catálogo.
CATALOGO_BASE: dict[str, tuple[str, str, str, str]] = {
    "bancos":                 ("102-01", "Bancos nacionales", "102.01", "D"),
    "clientes":               ("105-01", "Clientes nacionales", "105.01", "D"),
    "iva_acreditable_pagado": ("118-01", "IVA acreditable pagado", "118.01", "D"),
    "iva_pendiente_pago":     ("119-01", "IVA pendiente de pago", "119.01", "D"),
    "anticipo_proveedores":   ("120-01", "Anticipo a proveedores nacional", "120.01", "D"),
    "isr_retenido_clientes":  ("113-02", "ISR retenido por clientes (a favor)", "113.02", "D"),
    "iva_retenido_clientes":  ("113-01", "IVA retenido por clientes (a favor)", "113.01", "D"),
    "anticipo_clientes":      ("206-01", "Anticipo de clientes nacional", "206.01", "A"),
    "proveedores":            ("201-01", "Proveedores nacionales", "201.01", "A"),
    "acreedores":             ("205-01", "Acreedores diversos", "205.01", "A"),
    "iva_trasladado_cobrado": ("208-01", "IVA trasladado cobrado", "208.01", "A"),
    "iva_trasladado_no_cobrado": ("209-01", "IVA trasladado no cobrado", "209.01", "A"),
    "ieps_trasladado":        ("208-02", "IEPS trasladado cobrado", "208.02", "A"),
    "isr_retenido_sueldos":   ("216-01", "ISR retenido por sueldos y salarios", "216.01", "A"),
    "isr_retenido_terceros":  ("216-03", "ISR retenido por servicios profesionales", "216.03", "A"),
    "iva_retenido_terceros":  ("216-10", "IVA retenido", "216.10", "A"),
    "ventas":                 ("401-01", "Ventas y/o servicios gravados", "401.01", "A"),
    "devoluciones_ventas":    ("402-01", "Devoluciones, descuentos o bonificaciones sobre ventas", "402.01", "D"),
    "gastos_generales":       ("601-84", "Otros gastos generales", "601.84", "D"),
    "gastos_no_deducibles":   ("601-83", "Gastos no deducibles", "601.83", "D"),
    "sueldos":                ("601-01", "Sueldos y salarios", "601.01", "D"),
    # Cierre mensual de IVA y cierre anual (ver cierres.py).
    "iva_a_favor":            ("113-10", "IVA a favor", "113.01", "D"),
    "iva_por_pagar":          ("213-01", "IVA por pagar", "213.01", "A"),
    "utilidades_anteriores":  ("304-01", "Utilidad de ejercicios anteriores", "304.01", "A"),
    "perdidas_anteriores":    ("304-02", "Pérdida de ejercicios anteriores", "304.02", "D"),
    "resultado_ejercicio":    ("305-01", "Utilidad del ejercicio", "305.01", "A"),
}

DOS = Decimal("0.01")


@dataclass
class Movimiento:
    cuenta: str
    cargo: Decimal = CERO
    abono: Decimal = CERO


@dataclass
class Poliza:
    tipo: str  # I ingresos, E egresos, D diario
    numero: int
    fecha: str
    concepto: str
    uuid: str
    movimientos: list[Movimiento] = field(default_factory=list)

    def cargo(self, cuenta: str, importe: Decimal) -> None:
        if importe:
            self.movimientos.append(Movimiento(cuenta, cargo=importe.quantize(DOS)))

    def abono(self, cuenta: str, importe: Decimal) -> None:
        if importe:
            self.movimientos.append(Movimiento(cuenta, abono=importe.quantize(DOS)))

    @property
    def diferencia(self) -> Decimal:
        return sum((m.cargo - m.abono for m in self.movimientos), CERO)


def _gasto(k: Clasificado, cuentas_por_proveedor: dict[str, str]) -> str:
    if not k.deducible:
        return "gastos_no_deducibles"
    return cuentas_por_proveedor.get(k.contraparte_rfc, "gastos_generales")


def generar_polizas(clasificados: list[Clasificado],
                    cuentas_por_proveedor: dict[str, str] | None = None) -> list[Poliza]:
    """``cuentas_por_proveedor``: RFC -> clave del catálogo (p. ej. renta, luz, gasolina).

    Este mapeo es lo que en un despacho se "aprende" con el tiempo; guardarlo por
    cliente hace que cada mes la contabilización sea automática.
    """
    cuentas_por_proveedor = cuentas_por_proveedor or {}
    polizas: list[Poliza] = []
    consecutivo = {"I": 0, "E": 0, "D": 0}

    def nueva(tipo: str, k: Clasificado, concepto: str) -> Poliza:
        consecutivo[tipo] += 1
        f = k.cfdi.fecha.date().isoformat() if k.cfdi.fecha else ""
        p = Poliza(tipo, consecutivo[tipo], f, f"{concepto} {k.contraparte_rfc} {k.cfdi.serie}{k.cfdi.folio}".strip(),
                   k.cfdi.uuid)
        polizas.append(p)
        return p

    for k in sorted(clasificados, key=lambda x: (x.cfdi.fecha or 0, x.cfdi.uuid)):
        c = k.cfdi
        iva = c.iva_trasladado()
        if k.categoria == INGRESO:
            p = nueva("D", k, "Anticipo de cliente" if c.es_anticipo else "Factura emitida")
            # Igual que con proveedores: el anticipo cobrado es un pasivo hasta la factura final,
            # que lo cancela y sólo lleva el IVA que falta.
            iva_factura = iva - k.anticipo_aplicado_iva
            neto = c.total_mxn - k.anticipo_aplicado_base - k.anticipo_aplicado_iva
            p.cargo("clientes", neto)
            p.cargo("anticipo_clientes", k.anticipo_aplicado_base)
            p.cargo("isr_retenido_clientes", c.retenido(IMPUESTO_ISR))
            p.cargo("iva_retenido_clientes", c.retenido(IMPUESTO_IVA))
            p.abono("anticipo_clientes" if c.es_anticipo else "ventas", c.subtotal_neto_mxn)
            p.abono("iva_trasladado_no_cobrado" if c.metodo_pago == "PPD" else "iva_trasladado_cobrado", iva_factura)
            p.abono("ieps_trasladado", c.trasladado(IMPUESTO_IEPS))
            if c.metodo_pago != "PPD":
                # PUE: se considera cobrada en el acto, se salda contra bancos.
                p.cargo("bancos", neto)
                p.abono("clientes", neto)
        elif k.categoria == NC_EMITIDA:
            if k.aplicacion_en_factura:
                # Su efecto ya está en el asiento de la factura final (cargo al anticipo).
                continue
            p = nueva("D", k, "Nota de crédito emitida")
            p.cargo("devoluciones_ventas", c.subtotal_neto_mxn)
            p.cargo("iva_trasladado_cobrado" if k.afecta_flujo else "iva_trasladado_no_cobrado", iva)
            p.cargo("ieps_trasladado", c.trasladado(IMPUESTO_IEPS))
            p.abono("clientes", c.total_mxn)
        elif k.categoria == GASTO:
            p = nueva("D", k, "Anticipo a proveedor" if c.es_anticipo else "Factura recibida")
            # La factura del anticipo no va a la cuenta del gasto: queda en anticipo a
            # proveedores hasta que llega la factura del bien o servicio.
            cuenta = "anticipo_proveedores" if c.es_anticipo else _gasto(k, cuentas_por_proveedor)
            # El IEPS trasladado sólo es acreditable para quien también causa IEPS; para la
            # mayoría de los clientes del despacho forma parte del costo del gasto.
            p.cargo(cuenta, c.subtotal_neto_mxn + c.trasladado(IMPUESTO_IEPS))
            # Factura final que aplica un anticipo (opción A): el IVA del anticipo ya se
            # acreditó al pagarlo, así que aquí sólo va la diferencia, y se abona el anticipo
            # por su valor antes de impuestos. Lo que queda es el saldo real con el proveedor.
            iva_factura = iva - k.anticipo_aplicado_iva
            neto = c.total_mxn - k.anticipo_aplicado_base - k.anticipo_aplicado_iva
            if c.metodo_pago == "PPD":
                # El IVA queda pendiente hasta el pago; el complemento decide si se acredita.
                p.cargo("iva_pendiente_pago", iva_factura)
            else:
                # IVA de un gasto no deducible no es acreditable (art. 5 fr. I LIVA): es costo.
                p.cargo("iva_acreditable_pagado" if k.deducible else "gastos_no_deducibles", iva_factura)
            p.abono("anticipo_proveedores", k.anticipo_aplicado_base)
            p.abono("isr_retenido_terceros", c.retenido(IMPUESTO_ISR))
            p.abono("iva_retenido_terceros", c.retenido(IMPUESTO_IVA))
            p.abono("proveedores", neto)
            if c.metodo_pago != "PPD":
                p.cargo("proveedores", neto)
                p.abono("bancos", neto)
        elif k.categoria == NC_RECIBIDA:
            if k.aplicacion_en_factura:
                # Su efecto ya está en el asiento de la factura final (abono al anticipo).
                continue
            p = nueva("D", k, "Nota de crédito recibida")
            p.cargo("proveedores", c.total_mxn)
            p.abono(_gasto(k, cuentas_por_proveedor), c.subtotal_neto_mxn + c.trasladado(IMPUESTO_IEPS))
            # Si la nota sólo baja el saldo de una PPD, el IVA sale de lo pendiente de pago.
            p.abono("iva_acreditable_pagado" if k.afecta_flujo else "iva_pendiente_pago", iva)
        elif k.categoria == COBRO:
            p = nueva("I", k, "Cobro (complemento de pago)")
            monto = sum((x.monto_mxn for x in c.pagos), CERO)
            iva_cobrado = (c.pagos_totales.get("TotalTrasladosImpuestoIVA16", CERO)
                           + c.pagos_totales.get("TotalTrasladosImpuestoIVA8", CERO))
            p.cargo("bancos", monto)
            p.abono("clientes", monto)
            # Reclasificación del IVA: pasa de "no cobrado" a "cobrado" en el momento del pago.
            p.cargo("iva_trasladado_no_cobrado", iva_cobrado)
            p.abono("iva_trasladado_cobrado", iva_cobrado)
        elif k.categoria == PAGO:
            p = nueva("E", k, "Pago a proveedor (complemento)")
            monto = sum((x.monto_mxn for x in c.pagos), CERO)
            iva_pagado = (c.pagos_totales.get("TotalTrasladosImpuestoIVA16", CERO)
                          + c.pagos_totales.get("TotalTrasladosImpuestoIVA8", CERO))
            p.cargo("proveedores", monto)
            p.abono("bancos", monto)
            iva_no_acreditable = (iva_pagado * k.fraccion_no_deducible).quantize(DOS)
            p.cargo("iva_acreditable_pagado", iva_pagado - iva_no_acreditable)
            p.cargo("gastos_no_deducibles", iva_no_acreditable)
            p.abono("iva_pendiente_pago", iva_pagado)
        elif k.categoria == NOMINA:
            n = c.nomina
            if n is None:
                continue
            percepciones = n.total_percepciones + n.total_otros_pagos
            isr = n.isr_retenido
            otras = n.total_deducciones - isr
            p = nueva("E", k, "Nómina")
            p.cargo("sueldos", c.mxn(percepciones))
            p.abono("isr_retenido_sueldos", c.mxn(isr))
            p.abono("acreedores", c.mxn(otras))
            p.abono("bancos", c.total_mxn)
    return polizas


def balanza(polizas: list[Poliza], catalogo: dict[str, tuple[str, str, str, str]],
            saldos_iniciales: dict[str, Decimal] | None = None) -> list[dict]:
    """Balanza de comprobación por cuenta (saldo inicial, debe, haber, saldo final).

    El saldo final respeta la naturaleza: deudora = inicial + debe - haber;
    acreedora = inicial - debe + haber.
    """
    saldos_iniciales = saldos_iniciales or {}
    acum: dict[str, list[Decimal]] = {}
    for p in polizas:
        for m in p.movimientos:
            a = acum.setdefault(m.cuenta, [CERO, CERO])
            a[0] += m.cargo
            a[1] += m.abono
    filas = []
    for clave in sorted(set(acum) | set(saldos_iniciales), key=lambda x: catalogo[x][0]):
        num, desc, agrup, natur = catalogo[clave]
        debe, haber = acum.get(clave, [CERO, CERO])
        ini = saldos_iniciales.get(clave, CERO)
        fin = ini + debe - haber if natur == "D" else ini - debe + haber
        filas.append({"clave": clave, "num_cta": num, "descripcion": desc, "codigo_agrupador": agrup,
                      "naturaleza": natur, "saldo_inicial": ini, "debe": debe, "haber": haber, "saldo_final": fin})
    return filas


def polizas_a_filas(polizas: list[Poliza], catalogo: dict[str, tuple[str, str, str, str]]) -> list[dict]:
    return [
        {"tipo": p.tipo, "numero": p.numero, "fecha": p.fecha, "concepto": p.concepto, "uuid": p.uuid,
         "cuenta": catalogo[m.cuenta][0], "nombre_cuenta": catalogo[m.cuenta][1],
         "cargo": m.cargo, "abono": m.abono}
        for p in polizas for m in p.movimientos
    ]
