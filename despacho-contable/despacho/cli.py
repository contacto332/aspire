"""Línea de comandos: ``python -m despacho <comando> ...``"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from . import impuestos
from .catalogo import ErrorCierre
from .cierre import ConfigCliente, cierre_anual, cierre_lote, cierre_mensual
from .reportes import escribir_libro


def _json(o):
    return str(o) if isinstance(o, Decimal) else o


def _imprimir(d) -> None:
    print(json.dumps(d, default=_json, ensure_ascii=False, indent=2))


def _argumentos_contables(p: argparse.ArgumentParser) -> None:
    p.add_argument("--catalogo", help="JSON del catálogo de cuentas del cliente")
    p.add_argument("--polizas-manuales", help="JSON con pólizas que no nacen de un CFDI")
    p.add_argument("--salida", default="salida")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="despacho", description="Automatización de cierre mensual para despachos contables (México).")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("cierre", help="Cierre mensual de un cliente")
    p.add_argument("--rfc", required=True)
    p.add_argument("--xml", required=True, help="Carpeta con XML emitidos y recibidos")
    p.add_argument("--anio", type=int, required=True)
    p.add_argument("--mes", type=int, required=True)
    p.add_argument("--regimen", default="pm", choices=["pm", "pf_empresarial", "resico_pf", "resico_pm", "no_lucrativa"])
    p.add_argument("--banco", help="CSV del estado de cuenta")
    p.add_argument("--coeficiente", default="0", help="Coeficiente de utilidad (PM)")
    p.add_argument("--lista-69b", help="CSV del listado completo 69-B del SAT")
    p.add_argument("--validar-sat", action="store_true", help="Consultar estado (vigente/cancelado) en el SAT")
    p.add_argument("--saldos-iniciales", help="JSON {clave: saldo} para el primer mes que se procesa")
    p.add_argument("--iva-a-favor", default="0", help="Saldo de IVA a favor al abrir el primer mes")
    _argumentos_contables(p)

    p = sub.add_parser("cierre-anual", help="Cierre del ejercicio de un cliente (después de diciembre)")
    p.add_argument("--rfc", required=True)
    p.add_argument("--anio", type=int, required=True)
    _argumentos_contables(p)

    p = sub.add_parser("lote", help="Cierre de toda la cartera desde un JSON")
    p.add_argument("config")
    p.add_argument("--anio", type=int)
    p.add_argument("--mes", type=int, help="1 a 12, o 13 para el cierre anual")

    p = sub.add_parser("isr-resico", help="ISR mensual RESICO personas físicas")
    p.add_argument("ingresos")
    p.add_argument("--retenido", default="0")

    p = sub.add_parser("isr-pm", help="Pago provisional ISR persona moral")
    p.add_argument("ingresos_acumulados")
    p.add_argument("coeficiente")
    p.add_argument("--pagos-previos", default="0")
    p.add_argument("--perdidas", default="0")
    p.add_argument("--retenciones", default="0")
    p.add_argument("--ptu", default="0", help="PTU pagada en el ejercicio hasta el mes")
    p.add_argument("--mes", type=int, default=12, help="Mes del pago; la PTU se aplica en octavos de mayo a diciembre")

    p = sub.add_parser("isr-pf", help="Pago provisional ISR PF actividad empresarial")
    p.add_argument("ingresos_acumulados")
    p.add_argument("deducciones_acumuladas")
    p.add_argument("mes", type=int)
    p.add_argument("--anio", type=int, default=date.today().year, help="Ejercicio de la tarifa (por defecto, el actual)")
    p.add_argument("--pagos-previos", default="0")
    p.add_argument("--retenciones", default="0")
    p.add_argument("--perdidas", default="0")
    p.add_argument("--ptu", default="0", help="PTU pagada en el ejercicio hasta el mes")

    p = sub.add_parser("sugerir-cuentas",
                       help="Sugiere con Claude la cuenta contable de proveedores nuevos (requiere el extra [ia])")
    p.add_argument("--rfc", required=True)
    p.add_argument("--xml", required=True, help="Carpeta con los XML del cliente")
    p.add_argument("--anio", type=int, help="Limitar a un año (con --mes)")
    p.add_argument("--mes", type=int, help="Limitar a un mes")
    p.add_argument("--cuentas", help="JSON {RFC: clave_de_cuenta} con las asignaciones ya hechas")
    p.add_argument("--catalogo", help="JSON del catálogo de cuentas del cliente")
    p.add_argument("--giro", default="", help="Actividad del cliente, mejora la clasificación")
    p.add_argument("--sin-nombres", action="store_true",
                   help="No enviar el nombre del proveedor, sólo los conceptos de las facturas")
    p.add_argument("--modelo", default=None, help="Modelo de Claude (por defecto claude-opus-5-6)")
    p.add_argument("--aplicar", action="store_true",
                   help="Agrega al JSON de --cuentas las sugerencias de confianza alta")
    p.add_argument("--salida", default="salida")

    p = sub.add_parser("coi-terceros",
                       help="Importable del catálogo de terceros de Aspel COI (de un mes o del ejercicio)")
    p.add_argument("--rfc", required=True)
    p.add_argument("--xml", required=True, help="Carpeta con los XML del cliente")
    p.add_argument("--anio", type=int, required=True)
    p.add_argument("--mes", type=int, help="Un mes; sin él, enero a diciembre (o hasta --hasta-mes)")
    p.add_argument("--hasta-mes", type=int, default=12, help="Último mes cuando no se da --mes (por defecto 12)")
    p.add_argument("--cuentas", help="JSON {RFC: clave_de_cuenta}, el mismo de cuentas_por_proveedor")
    p.add_argument("--operaciones", help="JSON {RFC: 85|03|06}, el mismo de tipos_operacion_diot")
    p.add_argument("--catalogo", help="JSON del catálogo de cuentas del cliente")
    p.add_argument("--salida", default="salida")

    p = sub.add_parser("importar-catalogo",
                       help="Convierte el catálogo de cuentas del cliente (Excel o CSV) al JSON de --catalogo")
    p.add_argument("excel", help=".xlsx, .xls o .csv con columnas Num cuenta, Nombre y Agrupador SAT")
    p.add_argument("--salida", required=True, help="JSON a escribir; se usa como 'catalogo' en la cartera")
    p.add_argument("--asignar", action="append", default=[], metavar="CLAVE=NUMERO",
                   help="Liga a mano una clave de la herramienta con una cuenta (repetible), "
                        "p. ej. --asignar bancos=1120-001-000; con '-' la clave no aplica al cliente")
    p.add_argument("--forzar", action="store_true",
                   help="Sobrescribe --salida aunque tenga _cambios o cuentas que el Excel no trae")

    a = ap.parse_args(argv)
    try:
        return _ejecutar(a)
    except ErrorCierre as ex:
        print(f"Error: {ex}", file=sys.stderr)
        return 1


def _ejecutar(a: argparse.Namespace) -> int:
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
                            estado_cuenta=a.banco, coeficiente_utilidad=a.coeficiente, catalogo=a.catalogo,
                            polizas_manuales=a.polizas_manuales, saldos_iniciales=a.saldos_iniciales,
                            saldo_iva_a_favor=a.iva_a_favor)
        _imprimir(cierre_mensual(cfg, a.anio, a.mes, a.salida, lista, cancelados))
    elif a.cmd == "cierre-anual":
        cfg = ConfigCliente(rfc=a.rfc.upper(), carpeta_xml="", catalogo=a.catalogo, polizas_manuales=a.polizas_manuales)
        _imprimir(cierre_anual(cfg, a.anio, a.salida))
    elif a.cmd == "lote":
        resultados = cierre_lote(a.config, a.anio, a.mes)
        destino = Path(a.config).parent / "salida" / "resumen_cartera.xlsx"
        escribir_libro({"Cartera": [{k: v for k, v in r.items() if k != "archivos"} for r in resultados]}, destino)
        _imprimir(resultados)
    elif a.cmd == "isr-resico":
        _imprimir(impuestos.isr_resico_pf(D(a.ingresos), D(a.retenido)))
    elif a.cmd == "isr-pm":
        _imprimir(impuestos.isr_pm_provisional(D(a.ingresos_acumulados), D(a.coeficiente), D(a.pagos_previos),
                                               D(a.perdidas), D(a.retenciones), D(a.ptu), a.mes))
    elif a.cmd == "isr-pf":
        _imprimir(impuestos.isr_pf_actividad_empresarial(D(a.ingresos_acumulados), D(a.deducciones_acumuladas),
                                                         a.mes, D(a.pagos_previos), D(a.retenciones),
                                                         D(a.perdidas), anio=a.anio, ptu_pagada=D(a.ptu)))
    elif a.cmd == "sugerir-cuentas":
        return _sugerir_cuentas(a)
    elif a.cmd == "coi-terceros":
        return _coi_terceros(a)
    elif a.cmd == "importar-catalogo":
        from .importar_catalogo import importar
        manuales = {}
        for par in a.asignar:
            clave, igual, numero = par.partition("=")
            if not igual or not clave or not numero:
                raise ErrorCierre(f"--asignar {par!r}: usa CLAVE=NUMERO, p. ej. bancos=1120-001-000")
            manuales[clave.strip()] = numero.strip()
        reporte = importar(a.excel, a.salida, manuales, forzar=a.forzar)
        _imprimir(reporte)
        # Código 3: el JSON se escribió, pero hay claves que siguen con la cuenta genérica o no carga.
        return 0 if reporte["listo_para_cierre"] else 3
    return 0


def _coi_terceros(a: argparse.Namespace) -> int:
    from .catalogo import catalogo_vigente, periodo
    from .cfdi import leer_carpeta
    from .clasificador import clasificar
    from .coi import escribir_importable, generar_terceros

    rfc = a.rfc.upper()
    desde, hasta = ((a.anio, a.mes), (a.anio, a.mes)) if a.mes else ((a.anio, 1), (a.anio, a.hasta_mes))
    if not (1 <= desde[1] <= hasta[1] <= 12):
        print("El mes debe estar entre 1 y 12", file=sys.stderr)
        return 2

    def leer(ruta: str | None) -> dict[str, str]:
        return json.loads(Path(ruta).read_text(encoding="utf-8")) if ruta else {}

    # Catálogo del último mes del rango: es con el que se importa a COI.
    vigente = catalogo_vigente(a.catalogo, periodo(*hasta))
    cuentas = {r: vigente.resolver(c) for r, c in leer(a.cuentas).items()}
    clasificados, _alertas = clasificar(leer_carpeta(a.xml)[0], rfc)
    terceros = generar_terceros(clasificados, desde, hasta, cuentas, vigente.cuentas, leer(a.operaciones),
                                vigente.resolver("gastos_generales"))
    sufijo = f"{a.anio}{a.mes:02d}" if a.mes else (f"{a.anio}" if hasta[1] == 12 else f"{a.anio}01-{hasta[1]:02d}")
    destino = escribir_importable(terceros, Path(a.salida) / rfc / f"COI_terceros_{rfc}_{sufijo}.xlsx")
    _imprimir({"terceros": len(terceros), "sin_cuenta_asignada": sum(t.sin_asignar for t in terceros),
               "archivo": str(destino)})
    return 0


def _sugerir_cuentas(a: argparse.Namespace) -> int:
    from .catalogo import cargar_catalogo
    from .cfdi import leer_carpeta
    from .clasificador import clasificar, filtrar_periodo
    from .clasificador_ia import MODELO_POR_DEFECTO, ErrorClasificacionIA, aplicar_sugerencias, sugerir_cuentas

    if (a.anio is None) != (a.mes is None):
        print("--anio y --mes van juntos", file=sys.stderr)
        return 2
    rfc = a.rfc.upper()
    ruta_cuentas = Path(a.cuentas) if a.cuentas else None
    cuentas: dict[str, str] = (json.loads(ruta_cuentas.read_text(encoding="utf-8"))
                               if ruta_cuentas and ruta_cuentas.exists() else {})
    clasificados, _alertas = clasificar(leer_carpeta(a.xml)[0], rfc)
    if a.anio is not None:
        clasificados = filtrar_periodo(clasificados, a.anio, a.mes)
    try:
        sugerencias = sugerir_cuentas(clasificados, cargar_catalogo(a.catalogo), cuentas,
                                      modelo=a.modelo or MODELO_POR_DEFECTO, enviar_nombres=not a.sin_nombres,
                                      giro=a.giro)
    except ErrorClasificacionIA as ex:
        print(f"Error: {ex}", file=sys.stderr)
        return 1
    except Exception as ex:
        # Errores tipados del SDK (anthropic.AuthenticationError, RateLimitError, APIConnectionError...).
        # Se importan aquí para que la CLI funcione sin el extra [ia] en los demás comandos.
        import anthropic
        if isinstance(ex, anthropic.AuthenticationError):
            print("Sin credenciales válidas de Claude: ejecuta `ant auth login` o define ANTHROPIC_API_KEY",
                  file=sys.stderr)
            return 1
        if isinstance(ex, anthropic.APIError):
            print(f"Error de la API de Claude: {ex}", file=sys.stderr)
            return 1
        raise
    filas = [s.como_dict() for s in sugerencias]
    destino = Path(a.salida) / rfc / "sugerencias_cuentas.xlsx"
    archivos = escribir_libro({"Sugerencias_IA": filas}, destino) if filas else []
    resultado: dict = {"proveedores_sugeridos": len(filas), "archivos": [str(x) for x in archivos],
                       "sugerencias": filas}
    if a.aplicar:
        if not ruta_cuentas:
            print("--aplicar necesita --cuentas para saber dónde guardar", file=sys.stderr)
            return 2
        nuevo = aplicar_sugerencias(cuentas, sugerencias)
        ruta_cuentas.write_text(json.dumps(nuevo, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        resultado["aplicadas"] = len(nuevo) - len(cuentas)
    _imprimir(resultado)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
