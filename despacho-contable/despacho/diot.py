"""Papel de trabajo de la DIOT (Declaración Informativa de Operaciones con Terceros).

Agrupa por proveedor los actos *efectivamente pagados* en el mes (PUE del mes +
complementos de pago recibidos), separando tasa 16%, 8% (frontera), 0% y exentos,
IVA retenido y devoluciones.

Importante: desde 2025 el SAT usa un nuevo layout TXT de 54 campos (UTF-8,
separado por "|", sin encabezados), obligatorio desde agosto de 2025. Aquí se
genera el papel de trabajo con los importes ya calculados; el acomodo exacto de
los 54 campos debe hacerse contra el documento oficial "Especificaciones de los
campos para crear el archivo .txt" del SAT, por eso no se fija en código.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from decimal import Decimal

from .cfdi import CERO, IMPUESTO_IVA
from .clasificador import GASTO, NC_RECIBIDA, PAGO, Clasificado, filtrar_periodo

RFC_GENERICO_NACIONAL = "XAXX010101000"
RFC_GENERICO_EXTRANJERO = "XEXX010101000"
T16, T8, T0 = Decimal("0.160000"), Decimal("0.080000"), Decimal("0.000000")


def tipo_tercero(rfc: str) -> str:
    """04 proveedor nacional, 05 extranjero, 15 proveedor global."""
    if rfc == RFC_GENERICO_EXTRANJERO:
        return "05"
    if rfc == RFC_GENERICO_NACIONAL:
        return "15"
    return "04"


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
    iva_retenido: Decimal = CERO
    devoluciones: Decimal = CERO
    iva_no_acreditable: Decimal = CERO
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


def generar_diot(clasificados: list[Clasificado], anio: int, mes: int,
                 tipos_operacion: dict[str, str] | None = None) -> list[RenglonDIOT]:
    """``tipos_operacion``: RFC -> clave de operación para sobrescribir la heurística."""
    tipos_operacion = tipos_operacion or {}
    renglones: dict[str, RenglonDIOT] = {}

    def renglon(k: Clasificado) -> RenglonDIOT:
        rfc = k.contraparte_rfc
        if rfc not in renglones:
            renglones[rfc] = RenglonDIOT(rfc, k.contraparte_nombre, tipo_tercero(rfc))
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
            r.iva_retenido += c.retenido(IMPUESTO_IVA)
            if not k.deducible:
                r.iva_no_acreditable += c.iva_trasladado()
            # Heurística: retención de ISR al 10% + IVA retenido suele ser honorarios o arrendamiento.
            if c.retenido("001") > CERO and r.tipo_operacion == "85":
                r.tipo_operacion = "03"
            r.uuids.append(c.uuid)
        elif k.categoria == PAGO:
            r = renglon(k)
            _sumar_pago(r, k)
            t = c.pagos_totales
            iva = t.get("TotalTrasladosImpuestoIVA16", CERO) + t.get("TotalTrasladosImpuestoIVA8", CERO)
            r.iva_no_acreditable += (iva * k.fraccion_no_deducible).quantize(Decimal("0.01"))
            r.uuids.append(c.uuid)
        elif k.categoria == NC_RECIBIDA:
            r = renglon(k)
            r.devoluciones += c.subtotal_neto_mxn
            r.uuids.append(c.uuid)

    for rfc, clave in tipos_operacion.items():
        if rfc in renglones:
            renglones[rfc].tipo_operacion = clave
    return sorted(renglones.values(), key=lambda r: r.rfc)
