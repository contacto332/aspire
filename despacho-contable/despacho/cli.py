"""Línea de comandos: ``python -m despacho <comando> ...``"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path

from . import impuestos
from .cierre import ConfigCliente, cierre_lote, cierre_mensual
from .reportes import escribir_libro


def _json(o):
    return str(o) if isinstance(o, Decimal) else o


def _imprimir(d) -> None:
    print(json.dumps(d, default=_json, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="despacho", description="Automatización de cierre mensual para despachos contables (México).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("cierre", help="Cierre mensual de un cliente")
    p.add_argument("--rfc", required=True)
    p.add_argument("--xml", required=True, help="Carpeta con XML emitidos y recibidos")
    p.add_argument("--anio", type=int, required=True)
    p.add_argument("--mes", type=int, required=True)
    p.add_argument("--regimen", default="pm", choices=["pm", "pf_empresarial", "resico_pf"])
    p.add_argument("--banco", help="CSV del estado de cuenta")
    p.add_argument("--coeficiente", default="0", help="Coeficiente de utilidad (PM)")
    p.add_argument("--lista-69b", help="CSV del listado completo 69-B del SAT")
    p.add_argument("--validar-sat", action="store_true", help="Consultar estado (vigente/cancelado) en el SAT")
    p.add_argument("--salida", default="salida")

    p = sub.add_parser("lote", help="Cierre de toda la cartera desde un JSON")
    p.add_argument("config")
    p.add_argument("--anio", type=int)
    p.add_argument("--mes", type=int)

    p = sub.add_parser("isr-resico", help="ISR mensual RESICO personas físicas")
    p.add_argument("ingresos")
    p.add_argument("--retenido", default="0")

    p = sub.add_parser("isr-pm", help="Pago provisional ISR persona moral")
    p.add_argument("ingresos_acumulados")
    p.add_argument("coeficiente")
    p.add_argument("--pagos-previos", default="0")
    p.add_argument("--perdidas", default="0")
    p.add_argument("--retenciones", default="0")

    p = sub.add_parser("isr-pf", help="Pago provisional ISR PF actividad empresarial")
    p.add_argument("ingresos_acumulados")
    p.add_argument("deducciones_acumuladas")
    p.add_argument("mes", type=int)
    p.add_argument("--pagos-previos", default="0")
    p.add_argument("--retenciones", default="0")

    a = ap.parse_args(argv)
    D = Decimal
    if a.cmd == "cierre":
        lista = cancelados = None
        if a.lista_69b:
            from .sat import cargar_lista_69b
            lista = cargar_lista_69b(a.lista_69b)
        if a.validar_sat:
            from .cfdi import leer_carpeta
            from .sat import uuids_cancelados
            cancelados, errores = uuids_cancelados(leer_carpeta(a.xml)[0])
            for uuid, err in errores:
                print(f"No se pudo validar {uuid}: {err}", file=sys.stderr)
        cfg = ConfigCliente(rfc=a.rfc.upper(), carpeta_xml=a.xml, regimen=a.regimen,
                            estado_cuenta=a.banco, coeficiente_utilidad=a.coeficiente)
        _imprimir(cierre_mensual(cfg, a.anio, a.mes, a.salida, lista, cancelados))
    elif a.cmd == "lote":
        resultados = cierre_lote(a.config, a.anio, a.mes)
        destino = Path(a.config).parent / "salida" / "resumen_cartera.xlsx"
        escribir_libro({"Cartera": [{k: v for k, v in r.items() if k != "archivos"} for r in resultados]}, destino)
        _imprimir(resultados)
    elif a.cmd == "isr-resico":
        _imprimir(impuestos.isr_resico_pf(D(a.ingresos), D(a.retenido)))
    elif a.cmd == "isr-pm":
        _imprimir(impuestos.isr_pm_provisional(D(a.ingresos_acumulados), D(a.coeficiente), D(a.pagos_previos),
                                               D(a.perdidas), D(a.retenciones)))
    elif a.cmd == "isr-pf":
        _imprimir(impuestos.isr_pf_actividad_empresarial(D(a.ingresos_acumulados), D(a.deducciones_acumuladas),
                                                         a.mes, D(a.pagos_previos), D(a.retenciones)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
