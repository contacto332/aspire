"""Clasificación de CFDI respecto al RFC del cliente y revisión de "cruces" fiscales.

Es el trabajo que en un despacho se hace a mano en Excel cada mes: separar
emitidas/recibidas, detectar facturas mal emitidas, gastos no deducibles,
facturas PPD sin complemento de pago y proveedores en la lista 69-B.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .cfdi import CFDI, CERO

# Categorías contables/fiscales que usan el resto de los módulos.
INGRESO = "ingreso"
GASTO = "gasto"
NC_EMITIDA = "nota_credito_emitida"
NC_RECIBIDA = "nota_credito_recibida"
COBRO = "pago_recibido"          # complemento de pago emitido por el cliente
PAGO = "pago_efectuado"          # complemento de pago recibido de un proveedor
NOMINA = "nomina"
NOMINA_RECIBIDA = "nomina_recibida"
TRASLADO = "traslado"
AJENO = "ajeno"                  # ni emisor ni receptor es el cliente

USOS_SIN_EFECTOS = {"S01", "P01"}  # P01 sólo existió en 3.3 ("Por definir")
# Usos I01 a I08 del catálogo c_UsoCFDI: construcciones, mobiliario, transporte, cómputo, etc.
USOS_INVERSION = {f"I0{n}" for n in range(1, 9)}
LIMITE_EFECTIVO = Decimal("2000")  # Art. 27 fr. III LISR


@dataclass
class Alerta:
    nivel: str  # "error" | "advertencia" | "info"
    uuid: str
    rfc_contraparte: str
    mensaje: str


@dataclass
class Clasificado:
    cfdi: CFDI
    categoria: str
    contraparte_rfc: str
    contraparte_nombre: str
    deducible: bool = True
    motivos_no_deducible: list[str] = field(default_factory=list)
    # Sólo para complementos de pago recibidos: parte del pago (0 a 1) que liquida facturas
    # no deducibles. Su IVA no es acreditable aunque el complemento en sí no tenga defectos.
    fraccion_no_deducible: Decimal = Decimal("0")
    # Sólo notas de crédito: si disminuyen el IVA (y el ISR en flujo) del mes. Ver
    # ``_regla_notas_credito``.
    afecta_flujo: bool = True
    # Sólo facturas que aplican un anticipo (TipoRelacion 07): valor antes de
    # impuestos e IVA del anticipo aplicado, tomados de la nota de crédito con forma 30.
    anticipo_aplicado_base: Decimal = Decimal("0")
    anticipo_aplicado_iva: Decimal = Decimal("0")
    # Sólo notas de crédito con forma 30 cuya aplicación ya quedó en el asiento de
    # la factura final: no generan póliza propia.
    aplicacion_en_factura: bool = False


def es_inversion(c: CFDI) -> bool:
    return c.tipo == "I" and c.uso_cfdi in USOS_INVERSION


def categorizar(c: CFDI, rfc: str) -> Clasificado:
    rfc = rfc.upper()
    emitido = c.emisor_rfc == rfc
    recibido = c.receptor_rfc == rfc
    tabla = {
        ("I", True): INGRESO, ("I", False): GASTO,
        ("E", True): NC_EMITIDA, ("E", False): NC_RECIBIDA,
        ("P", True): COBRO, ("P", False): PAGO,
        ("N", True): NOMINA, ("N", False): NOMINA_RECIBIDA,
        ("T", True): TRASLADO, ("T", False): TRASLADO,
    }
    categoria = tabla.get((c.tipo, emitido), AJENO) if (emitido or recibido) else AJENO
    if emitido:
        return Clasificado(c, categoria, c.receptor_rfc, c.receptor_nombre)
    return Clasificado(c, categoria, c.emisor_rfc, c.emisor_nombre)


def clasificar(
    cfdis: list[CFDI],
    rfc: str,
    cancelados: set[str] | None = None,
    lista_69b: dict[str, str] | None = None,
) -> tuple[list[Clasificado], list[Alerta]]:
    """Clasifica y genera alertas de revisión.

    ``cancelados``: UUID que el SAT reporta como cancelados (ver ``sat.py``); se excluyen.
    ``lista_69b``: RFC -> situación (Definitivo, Presunto, ...), ver ``sat.cargar_lista_69b``.
    """
    cancelados = cancelados or set()
    lista_69b = lista_69b or {}
    resultado: list[Clasificado] = []
    alertas: list[Alerta] = []

    for c in cfdis:
        if c.uuid in cancelados:
            alertas.append(Alerta("info", c.uuid, c.emisor_rfc, "CFDI cancelado ante el SAT: se excluye del cálculo"))
            continue
        k = categorizar(c, rfc)
        if k.categoria == AJENO:
            alertas.append(Alerta("error", c.uuid, c.emisor_rfc,
                                  f"El RFC {rfc} no es emisor ni receptor (¿XML de otro cliente?)"))
            continue

        # --- Reglas de método/forma de pago (Guía de llenado Anexo 20) ---
        if c.tipo in ("I", "E"):
            if c.metodo_pago == "PPD" and c.forma_pago not in ("99", ""):
                alertas.append(Alerta("error", c.uuid, k.contraparte_rfc,
                                      f"Método PPD con forma de pago {c.forma_pago}; debe ser 99 'Por definir'"))
            if c.metodo_pago == "PUE" and c.forma_pago == "99":
                alertas.append(Alerta("advertencia", c.uuid, k.contraparte_rfc,
                                      "Método PUE con forma de pago 99: el SAT espera la forma real de pago"))

        # --- Deducibilidad de gastos recibidos ---
        if k.categoria == GASTO:
            if c.uso_cfdi in USOS_SIN_EFECTOS:
                k.deducible = False
                k.motivos_no_deducible.append(f"Uso CFDI {c.uso_cfdi} (sin efectos fiscales)")
            if c.forma_pago == "01" and c.total_mxn > LIMITE_EFECTIVO:
                k.deducible = False
                k.motivos_no_deducible.append("Pago en efectivo mayor a $2,000 (art. 27 fr. III LISR)")
            if c.uso_cfdi == "CP01":
                k.deducible = False
                k.motivos_no_deducible.append("Uso CP01 en factura de ingreso")
            for m in k.motivos_no_deducible:
                alertas.append(Alerta("advertencia", c.uuid, k.contraparte_rfc, f"No deducible: {m}"))

        situacion = lista_69b.get(k.contraparte_rfc)
        if situacion and k.categoria in (GASTO, PAGO):
            nivel = "error" if situacion.lower().startswith(("definitiv", "presunt")) else "advertencia"
            alertas.append(Alerta(nivel, c.uuid, k.contraparte_rfc,
                                  f"Proveedor en lista 69-B: {situacion}"))
            if nivel == "error":
                k.deducible = False
                k.motivos_no_deducible.append(f"Proveedor 69-B ({situacion})")

        resultado.append(k)

    _propagar_deducibilidad_a_pagos(resultado)
    alertas.extend(_regla_notas_credito(resultado))
    alertas.extend(_aplicar_anticipos(resultado))
    alertas.extend(_revisar_reps(resultado))
    alertas.extend(_ppd_sin_complemento(resultado))
    return resultado, alertas


FORMA_APLICACION_ANTICIPO = "30"
FORMA_POR_DEFINIR = "99"
TOLERANCIA_REP = Decimal("1.00")


def _facturas_de_nota(c: CFDI, facturas: dict[str, CFDI]) -> list[CFDI]:
    """Facturas del lote que disminuye una nota de crédito.

    Si la nota con forma 30 se relacionó con la factura del anticipo, la que cuenta es la
    factura final que a su vez se relaciona (07) con ese anticipo.
    """
    relacionadas = [facturas[u] for u in c.relacionados if u in facturas]
    if c.forma_pago != FORMA_APLICACION_ANTICIPO:
        return relacionadas
    finales = [f for f in relacionadas if not f.es_anticipo]
    for a in (f for f in relacionadas if f.es_anticipo):
        finales += [f for f in facturas.values() if a.uuid in f.relacionados_tipo("07")]
    return finales


def _regla_notas_credito(clasificados: list[Clasificado]) -> list[Alerta]:
    """Decide si cada nota de crédito disminuye el IVA (y el ISR en flujo) del mes.

    Criterio del despacho:
      - Forma 99 (por definir): no; sólo disminuye el saldo de la factura relacionada.
      - Forma 30 (aplicación de anticipos): sí si la factura relacionada es PUE, porque esa
        factura ya se tomó completa en el mes y el IVA del anticipo se tomó cuando se pagó;
        sin la nota se contaría dos veces. No si es PPD: el REP sólo ampara el saldo neto.
      - Cualquier otra forma de pago: sí.
    Si la factura relacionada no está en el lote, una forma 30 se trata como "no" (no reduce
    IVA ni deducciones: es la opción conservadora) y se deja una alerta para revisarla.
    """
    alertas: list[Alerta] = []
    facturas = {k.cfdi.uuid: k.cfdi for k in clasificados if k.cfdi.tipo == "I"}
    for k in clasificados:
        if k.categoria not in (NC_EMITIDA, NC_RECIBIDA):
            continue
        c = k.cfdi
        if c.forma_pago == FORMA_POR_DEFINIR:
            k.afecta_flujo = False
        elif c.forma_pago == FORMA_APLICACION_ANTICIPO:
            finales = _facturas_de_nota(c, facturas)
            if not finales:
                k.afecta_flujo = False
                alertas.append(Alerta("advertencia", c.uuid, k.contraparte_rfc,
                                      "Nota de crédito por aplicación de anticipo: la factura relacionada no "
                                      "está en el lote; no se resta IVA hasta revisarla"))
            else:
                k.afecta_flujo = finales[0].metodo_pago != "PPD"
    return alertas


def _aplicar_anticipos(clasificados: list[Clasificado]) -> list[Alerta]:
    """Liga la nota de crédito de aplicación de anticipo (forma 30) con la factura final.

    Mecánica acordada con el despacho (opción A), igual para proveedores y clientes: el asiento
    de la factura final ya cancela el anticipo (valor antes de impuestos) y sólo lleva como IVA
    el de la factura menos el del anticipo, que se acreditó o causó cuando se pagó. Por eso la
    nota de crédito no genera póliza propia. Ejemplo de proveedor: anticipo 10,000 + 1,600;
    factura final 50,000 + 8,000 PPD:
      cargo gasto 50,000 / cargo IVA pendiente 6,400 / abono anticipo 10,000 /
      abono proveedores 46,400.
    """
    return (_aplicar_anticipos_de(clasificados, GASTO, NC_RECIBIDA)
            + _aplicar_anticipos_de(clasificados, INGRESO, NC_EMITIDA))


def _aplicar_anticipos_de(clasificados: list[Clasificado], categoria: str, categoria_nota: str) -> list[Alerta]:
    alertas: list[Alerta] = []
    facturas = {k.cfdi.uuid: k for k in clasificados if k.categoria == categoria}
    for k in clasificados:
        c = k.cfdi
        if k.categoria != categoria_nota or c.forma_pago != FORMA_APLICACION_ANTICIPO:
            continue
        destino = None
        for u in c.relacionados:
            f = facturas.get(u)
            if f is None:
                continue
            # Si la nota se relacionó con la factura del anticipo, el destino es la factura
            # final que a su vez se relaciona (07) con ese anticipo.
            destino = (next((x for x in facturas.values() if u in x.cfdi.relacionados_tipo("07")), None)
                       if f.cfdi.es_anticipo else f)
            if destino is not None:
                break
        if destino is None:
            continue
        destino.anticipo_aplicado_base += c.subtotal_neto_mxn
        destino.anticipo_aplicado_iva += c.iva_trasladado()
        k.aplicacion_en_factura = True

    for k in facturas.values():
        if k.cfdi.relacionados_tipo("07") and not k.anticipo_aplicado_base:
            alertas.append(Alerta("advertencia", k.cfdi.uuid, k.contraparte_rfc,
                                  "Factura con anticipo (relación 07) sin la nota de crédito de aplicación "
                                  "(forma 30) en el lote: se registró completa, sin aplicar el anticipo"))
    return alertas


def _revisar_reps(clasificados: list[Clasificado]) -> list[Alerta]:
    """Revisa que cada REP sea coherente consigo mismo.

    1. Una sola fecha de pago: si un REP trae varios nodos Pago, todos deben llevar la misma
       FechaPago. Si no, el REP está mal emitido y no se reparte entre meses.
    2. Impuestos contra lo pagado, con el nodo Totales de Pagos 2.0:
         <pago20:Totales TotalTrasladosBaseIVA16="10000.00" TotalTrasladosImpuestoIVA16="1600.00"
                         MontoTotalPagos="11600.00"/>
       El IVA debe ser la tasa sobre la base, y base + IVA - retenciones debe dar el monto
       pagado. Se tolera $1 por redondeos por documento. Los pagos de facturas no objeto de
       impuesto no traen base; si no hay ninguna base no hay nada que comparar.
    """
    alertas: list[Alerta] = []
    for k in clasificados:
        if k.categoria not in (COBRO, PAGO):
            continue
        c = k.cfdi
        fechas = {p.fecha.date() for p in c.pagos if p.fecha}
        if len(fechas) > 1:
            alertas.append(Alerta("error", c.uuid, k.contraparte_rfc,
                                  "REP mal emitido: trae fechas de pago distintas "
                                  f"({', '.join(sorted(f.isoformat() for f in fechas))})"))
        t = c.pagos_totales
        for tasa, sufijo in ((Decimal("0.16"), "16"), (Decimal("0.08"), "8")):
            base = t.get(f"TotalTrasladosBaseIVA{sufijo}", CERO)
            iva = t.get(f"TotalTrasladosImpuestoIVA{sufijo}", CERO)
            if base and abs(base * tasa - iva) > TOLERANCIA_REP:
                alertas.append(Alerta("error", c.uuid, k.contraparte_rfc,
                                      f"REP con IVA {sufijo}% de {iva} sobre base {base}: "
                                      f"debería ser {(base * tasa).quantize(Decimal('0.01'))}"))
        bases = sum((t.get(x, CERO) for x in ("TotalTrasladosBaseIVA16", "TotalTrasladosBaseIVA8",
                                                "TotalTrasladosBaseIVA0", "TotalTrasladosBaseIVAExento")), CERO)
        monto = t.get("MontoTotalPagos", CERO)
        if bases and monto:
            esperado = (bases + t.get("TotalTrasladosImpuestoIVA16", CERO)
                        + t.get("TotalTrasladosImpuestoIVA8", CERO) - t.get("TotalRetencionesIVA", CERO)
                        - t.get("TotalRetencionesISR", CERO) - t.get("TotalRetencionesIEPS", CERO))
            if abs(esperado - monto) > TOLERANCIA_REP:
                alertas.append(Alerta("advertencia", c.uuid, k.contraparte_rfc,
                                      f"REP: base + impuestos ({esperado.quantize(Decimal('0.01'))}) no cuadra "
                                      f"con el monto pagado ({monto}); revisar impuestos o documentos no objeto"))
    return alertas


def _propagar_deducibilidad_a_pagos(clasificados: list[Clasificado]) -> None:
    """Hereda a cada complemento de pago recibido la deducibilidad de las facturas que liquida.

    Ejemplo: una factura PPD de un proveedor en la lista 69-B se paga el mes siguiente con un
    complemento. El complemento no tiene defecto propio, pero el IVA que ampara viene de una
    operación no deducible. Se calcula la proporción por importe pagado (ImpPagado de cada
    DoctoRelacionado). Si la factura original no está en el lote, se respeta lo que diga el
    propio complemento (p. ej. proveedor 69-B).
    """
    facturas = {k.cfdi.uuid: k for k in clasificados if k.categoria == GASTO}
    for k in clasificados:
        if k.categoria != PAGO:
            continue
        if not k.deducible:
            k.fraccion_no_deducible = Decimal("1")
            continue
        total = no_deducible = CERO
        for p in k.cfdi.pagos:
            for d in p.documentos:
                total += d.imp_pagado
                original = facturas.get(d.uuid)
                if original is not None and not original.deducible:
                    no_deducible += d.imp_pagado
                    for m in original.motivos_no_deducible:
                        if m not in k.motivos_no_deducible:
                            k.motivos_no_deducible.append(f"Paga factura no deducible: {m}")
        if total > CERO and no_deducible > CERO:
            k.fraccion_no_deducible = no_deducible / total
            k.deducible = no_deducible < total


def _notas_por_factura(clasificados: list[Clasificado], pagado: dict[str, Decimal]) -> dict[str, Decimal]:
    """UUID de factura PPD -> importe de notas de crédito que la disminuyen, en su moneda.

    El CFDI no dice cuánto toca a cada factura cuando una nota relaciona varias: se aplica en
    el orden en que vienen, hasta agotar el saldo de cada una.
    """
    facturas = {k.cfdi.uuid: k.cfdi for k in clasificados if k.cfdi.tipo == "I"}
    notas: dict[str, Decimal] = {}
    for k in clasificados:
        if k.categoria not in (NC_EMITIDA, NC_RECIBIDA):
            continue
        c = k.cfdi
        resto = c.total
        for f in _facturas_de_nota(c, facturas):
            if f.metodo_pago != "PPD" or resto <= CERO:
                continue
            # Unidades de la moneda de la nota por cada unidad de la moneda de la factura.
            cambio = Decimal(1) if f.moneda == c.moneda else f.factor_mxn / c.factor_mxn
            saldo = f.total - pagado.get(f.uuid, CERO) - notas.get(f.uuid, CERO)
            aplicado = min((resto / cambio).quantize(Decimal("0.01")), max(saldo, CERO))
            notas[f.uuid] = notas.get(f.uuid, CERO) + aplicado
            resto -= aplicado * cambio
    return notas


def saldos_ppd(clasificados: list[Clasificado]) -> list[dict]:
    """Facturas PPD con saldo pendiente después de complementos de pago y notas de crédito.

    Sirve como auxiliar de clientes / proveedores (cuentas por cobrar y por pagar).
    """
    pagado: dict[str, Decimal] = {}
    for k in clasificados:
        if k.categoria in (COBRO, PAGO):
            for p in k.cfdi.pagos:
                for d in p.documentos:
                    pagado[d.uuid] = pagado.get(d.uuid, CERO) + d.imp_pagado
    notas = _notas_por_factura(clasificados, pagado)
    filas = []
    for k in clasificados:
        c = k.cfdi
        if c.tipo == "I" and c.metodo_pago == "PPD":
            abonado = pagado.get(c.uuid, CERO)
            acreditado = notas.get(c.uuid, CERO)
            saldo = c.total - abonado - acreditado
            if saldo > Decimal("0.01"):
                filas.append({
                    "tipo": "por_cobrar" if k.categoria == INGRESO else "por_pagar",
                    "uuid": c.uuid,
                    "fecha": c.fecha.date().isoformat() if c.fecha else "",
                    "rfc": k.contraparte_rfc,
                    "nombre": k.contraparte_nombre,
                    "moneda": c.moneda,
                    "total": c.total,
                    "pagado": abonado,
                    "notas_credito": acreditado,
                    "saldo": saldo,
                })
    return filas


def _ppd_sin_complemento(clasificados: list[Clasificado]) -> list[Alerta]:
    return [
        Alerta("info", f["uuid"], f["rfc"],
               f"Factura PPD con saldo {f['saldo']} {f['moneda']} sin complemento de pago "
               f"({'cobrar' if f['tipo'] == 'por_cobrar' else 'pagar'})")
        for f in saldos_ppd(clasificados)
    ]


def filtrar_periodo(clasificados: list[Clasificado], anio: int, mes: int) -> list[Clasificado]:
    """Filtra por el mes de la fecha del CFDI.

    Para complementos de pago se usa la fecha del primer pago (FechaPago), porque el
    IVA en flujo de efectivo se causa cuando se cobra/paga, no cuando se timbra.
    """
    def periodo(k: Clasificado):
        c = k.cfdi
        if c.tipo == "P" and c.pagos and c.pagos[0].fecha:
            f = c.pagos[0].fecha
            return f.year, f.month
        return c.periodo
    return [k for k in clasificados if periodo(k) == (anio, mes)]
