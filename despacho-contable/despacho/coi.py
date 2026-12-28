"""Importable del catálogo de terceros de Aspel COI y su papel de trabajo.

Reproduce la plantilla que usa el despacho para COI ("COI - RFC_<cliente>_Actualizado.xlsx"):

* ``Hoja1``: la fila 1 lleva la instrucción de cada columna y la fila 2 los encabezados que COI
  reconoce; desde la fila 3, un proveedor por renglón. Ejemplo de renglón::

      CCO8605231N4 | 04 | CADENA COMERCIAL OXXO | | | 85 | | 6100-011-000 | S | | | 01 | ...

  Todo va como texto para que Excel no quite los ceros a la izquierda (``04``, ``01``).
* ``Detalle_Asignacion``: por proveedor, la cuenta asignada, CFDI, importes y conceptos, para
  que el contador revise la asignación antes de importar.
* ``Resumen_Cuentas``: el gasto del periodo agrupado por cuenta.

Toma los CFDI de ingreso **recibidos** (facturas de proveedores) emitidos en el periodo, PUE y PPD.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .cfdi import CERO
from .clasificador import GASTO, Clasificado
from .diot import EXTRANJERO, GLOBAL, tipo_tercero

COLUMNAS = [
    "RFC", "TIPO DE TERCERO", "NOMBRE", "PAIS", "NACIONALIDAD", "TIPO DE OPERACIÓN", "CLAVE DE SAE",
    "CUENTA DE GASTOS ASOCIADA", "¿ES PROVEEDOR?", "CUENTA BANCARIA", "BANCO", "METODO DE PAGO",
    "BANCO EXTRANJERO", "ID FISCAL", "CUENTA PROVEEDOR MASIVO", "CUENTA CLIENTE MASIVO", "CUENTA BANCO COBRO",
    "CUENTA BANCO PAGO", "ZONA FRONTERIZA", "JURISDICCIÓN",
]
# Texto de la fila 1 de la plantilla del despacho, columna por columna (las últimas seis no lo traen).
INSTRUCCIONES = [
    "RFC del tercero, dato obligatorio. ",
    "Conforme al catalogo de clasificaciones de proveedores. Solo se llenará si el tercero es un proveedor. "
    "Puede ser 04= Proveedor Nacional, 05= Proveedor extranjero o 15=Proveedor Global. ",
    "Nombre o Razón social. Dato requerido. ",
    "Solo se llenará si es un proveedor extranjero. El país se indicará con 2 caracteres. Ejemplo: US =Estados Unidos.",
    "Campo abierto para capturar la nacionalidad del proveedor cuando no sea mexicano. ",
    "Campo requerido si el tercero es un proveedor. Deberá llenarse con las claves 85= Otros, 03 = Prestación de "
    "servicios profesionales y 06= arrendamiento de inmuebles.",
    "No se llena",
    "Campo opcional. Este campo forma parte del funcionameinto de la contabilización automatica, indica la cuenta de "
    "gastos, ventas, almacen o en general la cuenta de contrapartida común para el tercero durante el registro de "
    "provisiones. ",
    "Campo Obligatorio. Indica si el tercero es o no un proveedor, se llena con 1 carácter. S=Si o N= No",
    "Campo Opcional. Cuenta Bancaria del tercero para el registro de la contabilidad electronica, de no llenarse, "
    "este dato debera introducirse manual en las polizas. ",
    "Campo Opcional. Banco del tercero para el registro de la contabilidad electronica, de no llenarse, este dato "
    "debera introducirse manual en las polizas. Se lleba con 3 digitos que corresponden a la clave oficial del Banco. ",
    "Campo Opcional. Metodo en que usualmente se paga o cobra al tercero para el registro de la contabilidad "
    "electronica, de no llenarse, este dato debera introducirse manual en las polizas. Se llena con 2 digitos de "
    "acuerdo al catalogo oficial de Metodos de Pago para la Contabilidad electronica. ",
    "Campo Opcional, se llena unicamente si el Banco del proovedor es extranjero. Deberá colocarse el nombre del "
    "banco. ",
    "Campo Requerido si el tercero es Extranjero, al no tener un RFC debe introducirse el ID fiscal de acuerdo al "
    "país al que pertenece. ",
    "", "", "", "", "", "",
]
# COI sólo acepta estas claves de operación en el catálogo de terceros (fila 1 de la plantilla).
OPERACIONES_COI = {"85", "03", "06"}
_MAX_CONCEPTOS = 3


@dataclass
class TerceroCOI:
    rfc: str
    nombre: str
    tipo_tercero: str
    tipo_operacion: str
    clave_cuenta: str
    num_cuenta: str
    nombre_cuenta: str
    forma_pago: str
    cfdis: int = 0
    subtotal: Decimal = CERO
    iva: Decimal = CERO
    total: Decimal = CERO
    conceptos: list[str] = field(default_factory=list)
    observaciones: list[str] = field(default_factory=list)
    # Sin cuenta en cuentas_por_proveedor: lleva la cuenta general, como en las pólizas.
    sin_asignar: bool = False

    def fila_coi(self) -> dict[str, str]:
        fila = dict.fromkeys(COLUMNAS, "")
        fila |= {
            "RFC": self.rfc, "TIPO DE TERCERO": self.tipo_tercero, "NOMBRE": self.nombre,
            "TIPO DE OPERACIÓN": self.tipo_operacion, "CUENTA DE GASTOS ASOCIADA": self.num_cuenta,
            "¿ES PROVEEDOR?": "S", "METODO DE PAGO": self.forma_pago,
        }
        return fila

    def fila_detalle(self, numero: int) -> dict:
        extra = len(self.conceptos) - _MAX_CONCEPTOS
        conceptos = "; ".join(self.conceptos[:_MAX_CONCEPTOS]) + (f" (+{extra} conceptos más)" if extra > 0 else "")
        return {
            "#": numero, "RFC": self.rfc, "Proveedor / Emisor": self.nombre, "Cuenta Asignada": self.num_cuenta,
            "Nombre Cuenta": self.nombre_cuenta, "Tipo Op.": self.tipo_operacion, "Forma Pago": self.forma_pago,
            "CFDIs": self.cfdis, "Subtotal / Importe": self.subtotal, "IVA Trasladado": self.iva,
            "Total Facturado": self.total, "Conceptos Principales": conceptos,
            "Criterio / Observación Contable": "; ".join(self.observaciones),
        }


def _forma_mas_usada(formas: list[tuple[str, Decimal]]) -> str:
    """Forma de pago con más CFDI; en empate, la de mayor importe. ``formas`` = [(forma, total)]."""
    conteo = Counter(f for f, _ in formas)
    importe: dict[str, Decimal] = {}
    for f, t in formas:
        importe[f] = importe.get(f, CERO) + t
    return max(conteo, key=lambda f: (conteo[f], importe[f], f)) if conteo else ""


def generar_terceros(clasificados: list[Clasificado], desde: tuple[int, int], hasta: tuple[int, int],
                     cuentas_por_proveedor: dict[str, str], catalogo: dict[str, tuple[str, str, str, str]],
                     tipos_operacion: dict[str, str] | None = None,
                     cuenta_general: str = "gastos_generales") -> list[TerceroCOI]:
    """Proveedores con facturas emitidas entre ``desde`` y ``hasta`` ((año, mes), inclusive).

    ``cuentas_por_proveedor`` y ``tipos_operacion`` son los mismos de la cartera
    (``cuentas_por_proveedor``, ``tipos_operacion_diot``), así COI, las pólizas y la DIOT coinciden.
    """
    tipos_operacion = tipos_operacion or {}
    grupos: dict[str, list[Clasificado]] = {}
    for k in clasificados:
        c = k.cfdi
        if k.categoria == GASTO and c.fecha and desde <= (c.fecha.year, c.fecha.month) <= hasta:
            grupos.setdefault(k.contraparte_rfc, []).append(k)

    terceros = []
    for rfc, facturas in sorted(grupos.items()):
        observaciones: list[str] = []
        asignada = cuentas_por_proveedor.get(rfc)
        sin_asignar = asignada is None or asignada not in catalogo
        if asignada is not None and sin_asignar:
            observaciones.append(f"La cuenta '{asignada}' no está en el catálogo")
        clave = cuenta_general if asignada is None or sin_asignar else asignada
        if sin_asignar:
            observaciones.append("Sin cuenta asignada en cuentas_por_proveedor: se usó la cuenta general, igual que "
                                 "en las pólizas")
        num, desc = catalogo[clave][0], catalogo[clave][1]
        tipo = tipo_tercero(rfc)
        if rfc in tipos_operacion:
            operacion = tipos_operacion[rfc]
        else:
            # Misma regla que la DIOT: la retención de ISR suele indicar honorarios o arrendamiento.
            operacion = "03" if any(k.cfdi.retenido("001") > CERO for k in facturas) else "85"
        if operacion not in OPERACIONES_COI:
            observaciones.append(f"COI sólo acepta las operaciones 85, 03 y 06; se cambió {operacion} por 85")
            operacion = "85"
        if tipo == EXTRANJERO:
            observaciones.append("Proveedor extranjero: captura PAIS e ID FISCAL antes de importar")
        elif tipo == GLOBAL:
            observaciones.append("RFC genérico: revisa si debe darse de alta como tercero")
        t = TerceroCOI(rfc, facturas[0].contraparte_nombre, tipo, operacion, clave, num, desc,
                       _forma_mas_usada([(k.cfdi.forma_pago, k.cfdi.total_mxn) for k in facturas]),
                       observaciones=observaciones, sin_asignar=sin_asignar)
        motivos: list[str] = []
        for k in facturas:
            t.cfdis += 1
            t.subtotal += k.cfdi.subtotal_neto_mxn
            t.iva += k.cfdi.iva_trasladado()
            t.total += k.cfdi.total_mxn
            t.conceptos += [d for x in k.cfdi.conceptos if (d := x.get("descripcion", "")) and d not in t.conceptos]
            motivos += [m for m in k.motivos_no_deducible if m not in motivos]
        t.observaciones += [f"No deducible: {m}" for m in motivos]
        terceros.append(t)
    return terceros


def resumen_por_cuenta(terceros: list[TerceroCOI]) -> list[dict]:
    total = sum((t.subtotal for t in terceros), CERO)
    cuentas: dict[str, dict] = {}
    for t in terceros:
        r = cuentas.setdefault(t.num_cuenta, {"Cuenta": t.num_cuenta, "Descripción de la Cuenta": t.nombre_cuenta,
                                              "Proveedores": 0, "CFDIs": 0, "Subtotal / Importe": CERO})
        r["Proveedores"] += 1
        r["CFDIs"] += t.cfdis
        r["Subtotal / Importe"] += t.subtotal
    filas = sorted(cuentas.values(), key=lambda r: r["Cuenta"])
    for r in filas:
        r["% del Gasto"] = f"{r['Subtotal / Importe'] / total:.1%}" if total else ""
    return filas


def escribir_importable(terceros: list[TerceroCOI], destino: Path) -> Path:
    """Libro con la plantilla de COI; sin openpyxl, un CSV con la hoja de importación."""
    from .reportes import Workbook, escribir_csv

    destino.parent.mkdir(parents=True, exist_ok=True)
    if Workbook is None:
        return escribir_csv([t.fila_coi() for t in terceros], destino.with_suffix(".csv"))

    wb = Workbook()
    hoja = wb.active
    hoja.title = "Hoja1"
    hoja.append(INSTRUCCIONES)
    hoja.append(COLUMNAS)
    for t in terceros:
        hoja.append(list(t.fila_coi().values()))
    # Texto en todas las celdas: COI espera "04" y "01", no números. Los nombres vienen de los
    # CFDI de terceros; forzar texto también evita que uno que empiece con "=" se lea como fórmula.
    for fila in hoja.iter_rows(min_row=3):
        for celda in fila:
            celda.data_type = "s"
            celda.number_format = "@"
    for hoja_nombre, filas in (("Detalle_Asignacion", [t.fila_detalle(i) for i, t in enumerate(terceros, 1)]),
                               ("Resumen_Cuentas", resumen_por_cuenta(terceros))):
        ws = wb.create_sheet(hoja_nombre)
        if not filas:
            ws.append(["(sin datos)"])
            continue
        ws.append(list(filas[0]))
        for f in filas:
            ws.append(list(f.values()))
            for celda in ws[ws.max_row]:
                if isinstance(celda.value, str):
                    celda.data_type = "s"
                elif isinstance(celda.value, Decimal):
                    celda.number_format = "#,##0.00"
    wb.save(destino)
    return destino
