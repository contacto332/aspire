"""Genera una cartera de ejemplo (XML sintéticos, estado de cuenta y lista 69-B) en esta carpeta.

Uso:  python ejemplos/generar_ejemplos.py   y luego   python -m despacho lote ejemplos/cartera.json
"""

import sys
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI.parent))

from tests.fabrica import ESTADO_CUENTA_NOV_2026, LISTA_69B, escenario_noviembre_2026  # noqa: E402

for nombre, contenido in escenario_noviembre_2026().items():
    ruta = AQUI / "xml" / "EKU9003173C9" / nombre
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_bytes(contenido)
(AQUI / "bancos").mkdir(exist_ok=True)
(AQUI / "bancos" / "EKU9003173C9_2026-11.csv").write_text(ESTADO_CUENTA_NOV_2026, encoding="utf-8")
(AQUI / "Listado_Completo_69-B.csv").write_text(LISTA_69B, encoding="utf-8")
print("Ejemplos generados en", AQUI)
