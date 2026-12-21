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
    alertas.extend(_ppd_sin_complemento(resultado))
    return resultado, alertas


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


def saldos_ppd(clasificados: list[Clasificado]) -> list[dict]:
    """Facturas PPD con saldo pendiente según los complementos de pago encontrados.

    Sirve como auxiliar de clientes / proveedores (cuentas por cobrar y por pagar).
    """
    pagado: dict[str, Decimal] = {}
    for k in clasificados:
        if k.categoria in (COBRO, PAGO):
            for p in k.cfdi.pagos:
                for d in p.documentos:
                    pagado[d.uuid] = pagado.get(d.uuid, CERO) + d.imp_pagado
    filas = []
    for k in clasificados:
        c = k.cfdi
        if c.tipo == "I" and c.metodo_pago == "PPD":
            abonado = pagado.get(c.uuid, CERO)
            saldo = c.total - abonado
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
