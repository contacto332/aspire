"""Catálogo de cuentas por periodo: validación, cambios con fecha de vigencia y reemplazos.

El JSON del cliente agrega o sobrescribe cuentas de ``CATALOGO_BASE`` y, opcionalmente,
lleva en ``_cambios`` lo que cambia a partir de cierto mes::

    {
      "renta": ["601-45", "Arrendamiento", "601.45", "D"],
      "_cambios": [
        {"desde": "2026-12", "clave": "bancos", "cuenta": ["102-05", "Bancos BBVA", "102.01", "D"]},
        {"desde": "2027-01", "clave": "renta", "reemplazada_por": "gastos_generales"}
      ]
    }

Así, recalcular un mes anterior usa las cuentas que estaban vigentes en ese mes.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .polizas import CATALOGO_BASE

Cuenta = tuple[str, str, str, str]  # número, descripción, código agrupador, naturaleza

ULTIMO_PERIODO = "9999-13"
# El mes 13 es el periodo de ajustes y cierre del ejercicio (Anexo 24 RMF).
_PERIODO = re.compile(r"\d{4}-(0[1-9]|1[0-3])")
_AGRUPADOR = re.compile(r"\d{3}(\.\d{2})?")


class ErrorCierre(ValueError):
    """Dato de configuración que haría incorrecto el cierre; el mensaje explica cómo corregirlo."""


def periodo(anio: int, mes: int) -> str:
    return f"{anio}-{mes:02d}"


@dataclass
class CatalogoVigente:
    cuentas: dict[str, Cuenta]
    # clave retirada -> clave que la sustituye, y la definición que tenía la retirada.
    reemplazos: dict[str, str] = field(default_factory=dict)
    retiradas: dict[str, Cuenta] = field(default_factory=dict)
    # Claves que existen en el archivo, pero cuya vigencia empieza después del periodo.
    futuras: set[str] = field(default_factory=set)

    def resolver(self, clave: str) -> str:
        """Clave vigente que corresponde a ``clave`` (sigue los reemplazos encadenados).

        También acepta el número de cuenta del cliente (``1120-001-000``) en lugar de la clave, para
        que ``cuentas_por_proveedor`` pueda usar los números de un catálogo importado de Excel aunque
        esa cuenta esté ligada a una clave de la herramienta, como ``bancos``.
        """
        while clave in self.reemplazos:
            clave = self.reemplazos[clave]
        if clave not in self.cuentas:
            clave = next((k for k, c in self.cuentas.items() if c[0] == clave), clave)
        return clave


def _cuenta(clave: str, valor: Any, problemas: list[str]) -> Cuenta | None:
    if not (isinstance(valor, (list, tuple)) and len(valor) == 4 and all(isinstance(v, str) for v in valor)):
        problemas.append(f"'{clave}': debe ser [número, descripción, código agrupador, naturaleza], todo como texto")
        return None
    num, desc, agrup, natur = (v.strip() for v in valor)
    if not num or not desc:
        problemas.append(f"'{clave}': faltan el número o la descripción")
    if not _AGRUPADOR.fullmatch(agrup):
        problemas.append(f"'{clave}': código agrupador '{agrup}' inválido (ejemplo: 601.45)")
    if natur not in ("D", "A"):
        problemas.append(f"'{clave}': la naturaleza debe ser D (deudora) o A (acreedora), no '{natur}'")
    return num, desc, agrup, natur


def catalogo_vigente(ruta: str | Path | None, hasta: str = ULTIMO_PERIODO) -> CatalogoVigente:
    """Catálogo que aplica en el periodo ``hasta`` (AAAA-MM). Lanza ``ErrorCierre`` con todos los problemas."""
    datos: Any = json.loads(Path(ruta).read_text(encoding="utf-8")) if ruta else {}
    if not isinstance(datos, dict):
        raise ErrorCierre("Catálogo inválido: el JSON debe ser un objeto {clave: [número, descripción, ...]}")
    cambios = datos.pop("_cambios", [])
    # Metadatos de ``despacho importar-catalogo`` (asignaciones a mano): no son cuentas.
    datos.pop("_importado", None)
    problemas: list[str] = []
    cat = CatalogoVigente(dict(CATALOGO_BASE))
    for clave, valor in datos.items():
        if cuenta := _cuenta(clave, valor, problemas):
            cat.cuentas[clave] = cuenta

    validos = []
    for c in cambios if isinstance(cambios, list) else [None]:
        if (not isinstance(c, dict) or not isinstance(c.get("clave"), str)
                or not _PERIODO.fullmatch(str(c.get("desde", "")))
                or ("cuenta" in c) == ("reemplazada_por" in c)):
            problemas.append(f"_cambios: {c!r} debe llevar 'desde' (AAAA-MM), 'clave' y 'cuenta' o 'reemplazada_por'")
        else:
            validos.append(c)
    # sorted es estable: los cambios del mismo mes se aplican en el orden del archivo.
    for c in sorted(validos, key=lambda c: c["desde"]):
        clave = c["clave"]
        if "cuenta" in c:
            cuenta = _cuenta(clave, c["cuenta"], problemas)
            if c["desde"] > hasta:
                if clave not in cat.cuentas:
                    cat.futuras.add(clave)
            elif cuenta:
                cat.cuentas[clave] = cuenta
                cat.reemplazos.pop(clave, None)
                cat.retiradas.pop(clave, None)
        elif c["desde"] <= hasta:
            if clave not in cat.cuentas:
                problemas.append(f"_cambios: se reemplaza '{clave}', que no existe en {c['desde']}")
                continue
            cat.retiradas[clave] = cat.cuentas.pop(clave)
            cat.reemplazos[clave] = c["reemplazada_por"]

    for clave in cat.reemplazos:
        vistos, actual = {clave}, cat.reemplazos[clave]
        while actual in cat.reemplazos and actual not in vistos:
            vistos.add(actual)
            actual = cat.reemplazos[actual]
        if actual not in cat.cuentas:
            problemas.append(f"_cambios: '{clave}' se reemplaza por '{actual}', que no existe en el catálogo vigente")

    por_numero: dict[str, str] = {}
    for clave, (num, *_resto) in cat.cuentas.items():
        otra = por_numero.setdefault(num, clave)
        if otra != clave:
            problemas.append(f"el número {num} está repetido en '{otra}' y '{clave}'; usa una sola clave para esa cuenta")
    if problemas:
        raise ErrorCierre("Catálogo de cuentas inválido: " + "; ".join(problemas))
    return cat


def cargar_catalogo(ruta: str | Path | None) -> dict[str, Cuenta]:
    """Catálogo más reciente, con todos los cambios aplicados."""
    return catalogo_vigente(ruta).cuentas
