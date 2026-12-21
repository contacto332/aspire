"""Exportación de papeles de trabajo a Excel (openpyxl) o, si no está instalado, a CSV."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path

try:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
except ImportError:  # openpyxl es opcional: sin él se generan CSV.
    Workbook = None


# Textos que Excel/LibreOffice interpretan como fórmula. Los nombres de proveedores,
# conceptos de CFDI y descripciones bancarias vienen de terceros: un nombre como
# "=HYPERLINK(...)" se ejecutaría al abrir el libro (CSV/formula injection).
# Ver https://owasp.org/www-community/attacks/CSV_Injection
_INICIO_FORMULA = ("=", "+", "-", "@", "\t", "\r")


def _plano(v):
    if isinstance(v, (list, tuple, set)):
        return ", ".join(map(str, v))
    return v


def _valor_csv(v):
    v = _plano(v)
    if isinstance(v, str) and v.startswith(_INICIO_FORMULA):
        # En CSV la única defensa portable es el apóstrofo inicial (texto literal).
        return "'" + v
    return v


def escribir_libro(hojas: dict[str, list[dict]], destino: Path) -> list[Path]:
    """Escribe cada hoja; devuelve los archivos generados."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    if Workbook is None:
        rutas = []
        for nombre, filas in hojas.items():
            ruta = destino.with_name(f"{destino.stem}_{nombre}.csv")
            escribir_csv(filas, ruta)
            rutas.append(ruta)
        return rutas

    wb = Workbook()
    wb.remove(wb.active)
    encabezado = PatternFill("solid", fgColor="1F4E78")
    for nombre, filas in hojas.items():
        ws = wb.create_sheet(nombre[:31])
        if not filas:
            ws.append(["(sin datos)"])
            continue
        columnas = list(filas[0].keys())
        ws.append(columnas)
        for celda in ws[1]:
            celda.font = Font(bold=True, color="FFFFFF")
            celda.fill = encabezado
        for f in filas:
            ws.append([_plano(f.get(c)) for c in columnas])
            for celda in ws[ws.max_row]:
                # openpyxl guarda como fórmula cualquier texto que empiece con "=". Se fuerza
                # el tipo texto para conservar el valor tal cual sin que se ejecute.
                if isinstance(celda.value, str) and celda.value.startswith(_INICIO_FORMULA):
                    celda.data_type = "s"
        for i, c in enumerate(columnas, start=1):
            ancho = max(len(str(c)), *(len(str(_plano(f.get(c)) or "")) for f in filas[:200]))
            ws.column_dimensions[get_column_letter(i)].width = min(ancho + 2, 60)
            if any(isinstance(f.get(c), Decimal) for f in filas[:50]):
                for fila in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                    fila[0].number_format = "#,##0.00"
        ws.freeze_panes = "A2"
    wb.save(destino)
    return [destino]


def escribir_csv(filas: list[dict], ruta: Path) -> Path:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig para que Excel en español abra acentos correctamente.
    with open(ruta, "w", newline="", encoding="utf-8-sig") as f:
        if not filas:
            f.write("(sin datos)\n")
            return ruta
        w = csv.DictWriter(f, fieldnames=list(filas[0].keys()))
        w.writeheader()
        for fila in filas:
            w.writerow({k: _valor_csv(v) for k, v in fila.items()})
    return ruta
