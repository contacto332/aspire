"""DIOT (Declaración Informativa de Operaciones con Terceros): papel de trabajo y TXT.

Agrupa por proveedor los actos *efectivamente pagados* en el mes (PUE del mes +
complementos de pago recibidos), separando tasa 16%, 8% (frontera), 0%, exentos y
no objeto, IVA retenido, devoluciones e IVA no acreditable.

``generar_txt_diot`` arma el archivo de carga masiva para ejercicios 2025 en
adelante (54 campos), según el "Instructivo para el armado del archivo de carga
masiva de la DIOT" del SAT, enero de 2025, sección 3:
https://wu1pteprostadeclara.blob.core.windows.net/plantillas-imagenes/AyudaCargaMasiva77.pdf
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from .cfdi import CERO, IMPUESTO_IVA
from .clasificador import GASTO, NC_RECIBIDA, PAGO, Clasificado, filtrar_periodo

RFC_GENERICO_NACIONAL = "XAXX010101000"
RFC_GENERICO_EXTRANJERO = "XEXX010101000"
T16, T8, T0 = Decimal("0.160000"), Decimal("0.080000"), Decimal("0.000000")

NACIONAL, EXTRANJERO, GLOBAL = "04", "05", "15"
# Claves de tipo de operación válidas para cada tipo de tercero (instructivo, sección 3.1).
OPERACIONES_VALIDAS = {
    NACIONAL: {"02", "03", "06", "08", "85"},
    EXTRANJERO: {"02", "03", "07"},
    GLOBAL: {"87"},
}
NUM_CAMPOS = 54
MAX_DIGITOS = 14


def tipo_tercero(rfc: str) -> str:
    """04 proveedor nacional, 05 extranjero, 15 proveedor global."""
    if rfc == RFC_GENERICO_EXTRANJERO:
        return EXTRANJERO
    if rfc == RFC_GENERICO_NACIONAL:
        return GLOBAL
    return NACIONAL


@dataclass
class RenglonDIOT:
    rfc: str
    nombre: str
    tipo_tercero: str
    tipo_operacion: str = "85"  # 85 otros; 03 servicios profesionales; 06 arrendamiento
    base_16: Decimal = CERO
    iva_16: Decimal = CERO
    base_8: Decimal = CERO
    iva_8: Decimal = CERO
    base_0: Decimal = CERO
    exento: Decimal = CERO
    no_objeto: Decimal = CERO
    iva_retenido: Decimal = CERO
    devoluciones: Decimal = CERO
    iva_no_acreditable: Decimal = CERO
    # Desglose por tasa que pide el TXT 2025 (las sumas de arriba se conservan para el papel de trabajo).
    devoluciones_16: Decimal = CERO
    devoluciones_8: Decimal = CERO
    iva_devoluciones_16: Decimal = CERO
    iva_devoluciones_8: Decimal = CERO
    iva_no_acreditable_16: Decimal = CERO
    iva_no_acreditable_8: Decimal = CERO
    # Proporción de acreditamiento del mes; None si no hubo ingresos exentos.
    proporcion: Decimal | None = None
    # Sólo para proveedores extranjeros (tipo 05); los CFDI no traen estos datos.
    nif: str = ""
    pais: str = ""
    jurisdiccion: str = ""
    uuids: list[str] = field(default_factory=list)

    def como_dict(self) -> dict:
        d = asdict(self)
        d["uuids"] = len(self.uuids)
        return d


def _sumar_pago(r: RenglonDIOT, k: Clasificado) -> None:
    t = k.cfdi.pagos_totales
    r.base_16 += t.get("TotalTrasladosBaseIVA16", CERO)
    r.iva_16 += t.get("TotalTrasladosImpuestoIVA16", CERO)
    r.base_8 += t.get("TotalTrasladosBaseIVA8", CERO)
    r.iva_8 += t.get("TotalTrasladosImpuestoIVA8", CERO)
    r.base_0 += t.get("TotalTrasladosBaseIVA0", CERO)
    r.exento += t.get("TotalTrasladosBaseIVAExento", CERO)
    r.iva_retenido += t.get("TotalRetencionesIVA", CERO)
    # Fracción del pago que liquida facturas no deducibles (ver clasificador._propagar_deducibilidad_a_pagos).
    centavo = Decimal("0.01")
    na16 = (t.get("TotalTrasladosImpuestoIVA16", CERO) * k.fraccion_no_deducible).quantize(centavo)
    na8 = (t.get("TotalTrasladosImpuestoIVA8", CERO) * k.fraccion_no_deducible).quantize(centavo)
    r.iva_no_acreditable_16 += na16
    r.iva_no_acreditable_8 += na8
    r.iva_no_acreditable += na16 + na8


def generar_diot(clasificados: list[Clasificado], anio: int, mes: int,
                 tipos_operacion: dict[str, str] | None = None,
                 proporcion: Decimal | None = None) -> list[RenglonDIOT]:
    """``tipos_operacion``: RFC -> clave de operación para sobrescribir la heurística."""
    tipos_operacion = tipos_operacion or {}
    renglones: dict[str, RenglonDIOT] = {}

    def renglon(k: Clasificado) -> RenglonDIOT:
        rfc = k.contraparte_rfc
        if rfc not in renglones:
            renglones[rfc] = RenglonDIOT(rfc, k.contraparte_nombre, tipo_tercero(rfc), proporcion=proporcion)
        return renglones[rfc]

    for k in filtrar_periodo(clasificados, anio, mes):
        c = k.cfdi
        if k.categoria == GASTO and c.metodo_pago != "PPD":
            r = renglon(k)
            r.base_16 += c.base_iva(T16)
            r.iva_16 += c.iva_trasladado(T16)
            r.base_8 += c.base_iva(T8)
            r.iva_8 += c.iva_trasladado(T8)
            r.base_0 += c.base_iva(T0)
            r.exento += c.base_iva(exento=True)
            # ObjetoImp "01" = no objeto de impuesto (catálogo c_ObjetoImp del Anexo 20).
            r.no_objeto += c.mxn(sum((Decimal(x["importe"] or "0") for x in c.conceptos
                                      if x.get("objeto_imp") == "01"), CERO))
            r.iva_retenido += c.retenido(IMPUESTO_IVA)
            if not k.deducible:
                r.iva_no_acreditable += c.iva_trasladado()
                r.iva_no_acreditable_16 += c.iva_trasladado(T16)
                r.iva_no_acreditable_8 += c.iva_trasladado(T8)
            # Heurística: retención de ISR al 10% + IVA retenido suele ser honorarios o arrendamiento.
            if c.retenido("001") > CERO and r.tipo_operacion == "85":
                r.tipo_operacion = "03"
            r.uuids.append(c.uuid)
        elif k.categoria == PAGO:
            r = renglon(k)
            _sumar_pago(r, k)
            r.uuids.append(c.uuid)
        elif k.categoria == NC_RECIBIDA and k.afecta_flujo:
            # Una nota que sólo baja el saldo de una PPD (forma 99, o forma 30 sobre PPD) no es
            # devolución de actos pagados: el REP ya ampara únicamente el saldo neto.
            r = renglon(k)
            r.devoluciones += c.subtotal_neto_mxn
            r.devoluciones_16 += c.base_iva(T16)
            r.devoluciones_8 += c.base_iva(T8)
            r.iva_devoluciones_16 += c.iva_trasladado(T16)
            r.iva_devoluciones_8 += c.iva_trasladado(T8)
            r.uuids.append(c.uuid)

    for rfc, clave in tipos_operacion.items():
        if rfc in renglones:
            renglones[rfc].tipo_operacion = clave
    for r in renglones.values():
        # El proveedor global sólo admite la operación 87 (instructivo, sección 3.1).
        if r.tipo_tercero == GLOBAL:
            r.tipo_operacion = "87"
    return sorted(renglones.values(), key=lambda r: r.rfc)


def _pesos(valor: Decimal) -> int:
    """El instructivo exige importes sin decimales: se redondea al peso (mitad hacia arriba)."""
    return int(valor.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def renglon_a_campos(r: RenglonDIOT, region_8: str = "norte") -> tuple[list[str], list[str]]:
    """Devuelve los 54 campos del renglón y la lista de problemas encontrados.

    ``region_8``: región fronteriza ("norte" o "sur") a la que corresponden los actos a la
    tasa del 8%. El CFDI sólo dice la tasa, no la región, así que se configura por proveedor.

    Mapeo (número de campo del instructivo, sección 3):
      1-7    tipo de tercero, tipo de operación, RFC, NIF, nombre del extranjero, país,
             jurisdicción
      8-17   valor de los actos pagados y sus devoluciones: frontera norte, frontera sur,
             16%, importación por aduana 16%, importación de intangibles y servicios 16%
      18-27  IVA acreditable: "exclusivamente de actividades gravadas" y "asociado a
             actividades por las que se aplicó una proporción", por cada uno de esos 5 rubros
      28-47  IVA no acreditable: proporción, no cumple requisitos, exentas y no objeto,
             por cada uno de esos 5 rubros
      48-53  IVA retenido, importación exenta, exentos, tasa 0%, no objeto en territorio
             nacional, no objeto sin establecimiento en territorio nacional
      54     manifiesto de efectos fiscales (se completa en ``generar_txt_diot``)

    Si el mes tiene proporción de acreditamiento, todo el IVA que cumple requisitos se reporta en
    los campos "por proporción"; el CFDI no dice qué gastos son exclusivos de actos gravados.
    Lo que este sistema no calcula (importaciones con pedimento,
    actividades exentas o no objeto del contribuyente) se deja vacío.
    """
    problemas: list[str] = []
    c: list[str] = [""] * NUM_CAMPOS

    def poner(numero: int, valor: Decimal) -> None:
        if valor == CERO:
            return
        if valor < CERO:
            problemas.append(f"campo {numero}: importe negativo ({valor})")
        entero = _pesos(valor)
        if len(str(abs(entero))) > MAX_DIGITOS:
            problemas.append(f"campo {numero}: excede {MAX_DIGITOS} dígitos")
        c[numero - 1] = str(entero)

    c[0] = r.tipo_tercero
    # El proveedor global sólo admite la operación 87; los renglones capturados a mano
    # suelen traer el valor por defecto (85), así que se corrige en vez de rechazarlo.
    c[1] = "87" if r.tipo_tercero == GLOBAL else r.tipo_operacion
    if c[1] not in OPERACIONES_VALIDAS.get(r.tipo_tercero, set()):
        problemas.append(f"tipo de operación {c[1]} no válido para tipo de tercero {r.tipo_tercero}")
    if r.tipo_tercero == EXTRANJERO:
        # El RFC es opcional para extranjeros; el genérico XEXX no identifica a nadie, se omite.
        c[2] = "" if r.rfc == RFC_GENERICO_EXTRANJERO else r.rfc.upper()
        c[3], c[4], c[5] = r.nif, r.nombre, r.pais.upper()
        c[6] = r.jurisdiccion if r.pais.upper() == "ZZZ" else ""
        for numero, dato, nombre in ((4, r.nif, "NIF"), (5, r.nombre, "nombre"), (6, r.pais, "país")):
            if not dato:
                problemas.append(f"campo {numero}: falta {nombre} del proveedor extranjero")
        if r.pais.upper() == "ZZZ" and not r.jurisdiccion:
            problemas.append("campo 7: país ZZZ requiere especificar la jurisdicción fiscal")
    else:
        c[2] = r.rfc.upper()
        if len(c[2]) not in (12, 13):
            problemas.append(f"campo 3: RFC {c[2]} debe tener 12 o 13 caracteres")

    if region_8 not in ("norte", "sur"):
        raise ValueError(f"región fronteriza desconocida: {region_8!r}")
    # Campos de cada región: (valor, devoluciones, IVA acreditable, IVA no acreditable "no cumple requisitos").
    frontera = {"norte": (8, 9, 18, 29), "sur": (10, 11, 20, 33)}[region_8]

    for (valor, dev, acred, no_cumple), base, devol, iva, iva_dev, no_acred in (
        (frontera, r.base_8, r.devoluciones_8, r.iva_8, r.iva_devoluciones_8, r.iva_no_acreditable_8),
        ((12, 13, 22, 37), r.base_16, r.devoluciones_16, r.iva_16, r.iva_devoluciones_16, r.iva_no_acreditable_16),
    ):
        poner(valor, base)
        poner(dev, devol)
        if devol > base:
            problemas.append(f"campo {dev}: devoluciones ({devol}) mayores que el valor de los actos ({base})")
        # IVA acreditable = IVA pagado - IVA de devoluciones - IVA que no cumple requisitos
        # (no deducible, 69-B, efectivo > $2,000), consistente con impuestos.calcular_iva.
        acreditable = iva - iva_dev - no_acred
        if acreditable != CERO and base == CERO:
            problemas.append(f"campo {acred}: IVA acreditable sin valor de actos en el campo {valor}")
        if r.proporcion is None:
            poner(acred, acreditable)
        else:
            por_proporcion = (acreditable * r.proporcion).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            poner(acred + 1, por_proporcion)
            poner(no_cumple - 1, acreditable - por_proporcion)
        poner(no_cumple, no_acred)

    poner(48, r.iva_retenido)
    poner(50, r.exento)
    poner(51, r.base_0)
    poner(52, r.no_objeto)
    return c, problemas


def generar_txt_diot(renglones: list[RenglonDIOT], efectos_fiscales: bool = True,
                     regiones_8: dict[str, str] | None = None) -> tuple[str, list[str]]:
    """Arma el contenido del TXT de carga masiva y la lista de problemas por proveedor.

    El archivo se debe guardar en UTF-8 (ver ``escribir_txt_diot``). Formato de cada línea,
    tomado del ejemplo del instructivo (sección 3.6): 54 campos separados por "|", los
    vacíos se dejan sin contenido y la línea no termina en "|":

        04|02|RFC111111XXX|||||1000|10|0|0|1000|10|...|100|100|01

    ``efectos_fiscales``: campo 54, "01" sí / "02" no se dio efectos fiscales a los
    comprobantes. ``regiones_8``: RFC -> "norte" | "sur" para los actos al 8%.
    """
    regiones_8 = regiones_8 or {}
    lineas, problemas = [], []
    for r in renglones:
        campos, errores = renglon_a_campos(r, regiones_8.get(r.rfc, "norte"))
        campos[53] = "01" if efectos_fiscales else "02"
        if not any(campos[7:53]):
            problemas.append(f"{r.rfc} {r.nombre}: sin importes que declarar, se omite del TXT")
            continue
        for campo in campos:
            if "|" in campo:
                errores.append("un campo contiene el carácter '|', que es el separador")
        problemas.extend(f"{r.rfc} {r.nombre}: {e}" for e in errores)
        lineas.append("|".join(campos))
    # CRLF porque el instructivo indica preparar el archivo en el Bloc de notas de Windows.
    return "".join(f"{x}\r\n" for x in lineas), problemas


def escribir_txt_diot(contenido: str, destino) -> None:
    """UTF-8 sin BOM, como pide el instructivo (sección 2: cambiar "ANSI" por UTF-8)."""
    with open(destino, "w", encoding="utf-8", newline="") as f:
        f.write(contenido)
