"""Deducción de inversiones (activos) en los pagos provisionales de personas físicas.

La compra de un activo no se deduce completa cuando se paga: se deduce un porcentaje anual
(arts. 31 a 38 LISR) en proporción a los meses completos de uso. Cada activo se captura en la
configuración del cliente::

    "inversiones": [{"descripcion": "Laptop", "uuid": "...", "fecha_inicio": "2026-01-15",
                     "monto": "24000.00", "tasa": "0.30"}]

``monto`` es el monto original deducible sin IVA (con el tope que aplique, p. ej. automóviles) y
``tasa`` el porcentaje anual; ambos los define el contador. Opcionales: ``fecha_baja`` y
``factor_actualizacion`` (INPC), que por defecto es 1.
"""

from __future__ import annotations

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .catalogo import ErrorCierre
from .cfdi import CERO
from .clasificador import GASTO, PAGO, Clasificado, es_inversion, filtrar_periodo

_OBLIGATORIOS = {"descripcion", "fecha_inicio", "monto", "tasa"}
_CAMPOS = _OBLIGATORIOS | {"uuid", "fecha_baja", "factor_actualizacion"}


def _leer(i: int, d: dict) -> tuple[date, date | None, Decimal, Decimal, Decimal]:
    donde = f"Inversión {i} ({d.get('descripcion', 'sin descripción')})"
    if sobran := set(d) - _CAMPOS:
        raise ErrorCierre(f"{donde}: campos desconocidos: {', '.join(sorted(sobran))}")
    if faltan := _OBLIGATORIOS - set(d):
        raise ErrorCierre(f"{donde}: faltan {', '.join(sorted(faltan))}")
    try:
        inicio = date.fromisoformat(d["fecha_inicio"])
        baja = date.fromisoformat(d["fecha_baja"]) if d.get("fecha_baja") else None
        monto, tasa = Decimal(str(d["monto"])), Decimal(str(d["tasa"]))
        factor = Decimal(str(d.get("factor_actualizacion", "1")))
    except (InvalidOperation, TypeError, ValueError):
        raise ErrorCierre(f"{donde}: usa fechas AAAA-MM-DD e importes numéricos") from None
    if not (monto.is_finite() and monto > 0 and factor.is_finite() and factor > 0 and CERO < tasa <= 1):
        raise ErrorCierre(f"{donde}: el monto y el factor deben ser positivos y la tasa ir de 0 a 1 (30% = 0.30)")
    return inicio, baja, monto, tasa, factor


def deduccion_inversiones(inversiones: list[dict], anio: int, mes: int) -> Decimal:
    """Deducción del mes: monto x tasa / 12 por cada activo en uso el mes completo, hasta agotar su monto."""
    total = CERO
    actual = anio * 12 + mes
    for i, d in enumerate(inversiones, start=1):
        inicio, baja, monto, tasa, factor = _leer(i, d)
        # El primer mes completo es el de inicio sólo si empezó a usarse el día 1.
        primero = inicio.year * 12 + inicio.month + (inicio.day > 1)
        if actual < primero or (baja and actual >= baja.year * 12 + baja.month):
            continue
        mensual = monto * tasa / 12
        pendiente = max(monto - mensual * (actual - primero), CERO)
        total += (min(mensual, pendiente) * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return total.quantize(Decimal("0.01"))


def facturas_sin_registrar(clasificados: list[Clasificado], anio: int, mes: int,
                           inversiones: list[dict]) -> list[Clasificado]:
    """Facturas de activos pagadas en el mes que no aparecen en ``inversiones`` (no se están deduciendo)."""
    registradas = {str(d.get("uuid", "")).upper() for d in inversiones}
    activos = {k.cfdi.uuid: k for k in clasificados if k.categoria == GASTO and k.deducible and es_inversion(k.cfdi)}
    pagadas: dict[str, Clasificado] = {}
    for k in filtrar_periodo(clasificados, anio, mes):
        if k.cfdi.uuid in activos and k.cfdi.metodo_pago != "PPD":
            pagadas[k.cfdi.uuid] = k
        elif k.categoria == PAGO:
            pagadas |= {d.uuid: activos[d.uuid] for p in k.cfdi.pagos for d in p.documentos if d.uuid in activos}
    return [k for u, k in pagadas.items() if u not in registradas]
