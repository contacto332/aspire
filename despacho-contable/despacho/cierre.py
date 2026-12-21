"""Orquestador del cierre mensual de un cliente (y de toda la cartera en lote).

Un solo comando hace lo que normalmente toma horas por cliente:
leer XML -> clasificar y revisar -> IVA -> ISR -> DIOT -> pólizas -> balanza ->
XML de contabilidad electrónica -> conciliación bancaria -> libro de Excel.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from . import impuestos
from .cfdi import CERO, leer_carpeta
from .clasificador import INGRESO, NC_EMITIDA, clasificar, filtrar_periodo, saldos_ppd
from .conciliacion import candidatos_desde_cfdi, conciliar, leer_estado_cuenta
from .contabilidad_electronica import generar_balanza_xml, generar_catalogo_xml
from .diot import escribir_txt_diot, generar_diot, generar_txt_diot
from .polizas import balanza, cargar_catalogo, generar_polizas, polizas_a_filas
from .reportes import escribir_libro


@dataclass
class ConfigCliente:
    rfc: str
    carpeta_xml: str
    nombre: str = ""
    regimen: str = "pm"  # pm | pf_empresarial | resico_pf
    estado_cuenta: str | None = None
    columnas_banco: dict[str, str] = field(default_factory=dict)
    catalogo: str | None = None
    cuentas_por_proveedor: dict[str, str] = field(default_factory=dict)
    tipos_operacion_diot: dict[str, str] = field(default_factory=dict)
    # RFC -> "norte" | "sur": región fronteriza de los actos al 8% (por defecto "norte").
    regiones_frontera_diot: dict[str, str] = field(default_factory=dict)
    # Campo 54 del TXT de la DIOT: manifiesto de que se dio efectos fiscales a los comprobantes.
    diot_efectos_fiscales: bool = True
    saldo_iva_a_favor: str = "0"
    # Datos acumulados de meses anteriores para ISR provisional:
    coeficiente_utilidad: str = "0"
    ingresos_acumulados_previos: str = "0"
    deducciones_acumuladas_previas: str = "0"
    pagos_provisionales_previos: str = "0"
    retenciones_isr_previas: str = "0"
    perdidas_pendientes: str = "0"


def ingresos_facturados(clasificados, anio, mes) -> Decimal:
    """Ingresos devengados (personas morales acumulan al facturar, no al cobrar)."""
    total = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        if k.categoria == INGRESO:
            total += k.cfdi.subtotal_neto_mxn
        elif k.categoria == NC_EMITIDA:
            total -= k.cfdi.subtotal_neto_mxn
    return total


def _saldos_mes_anterior(salida_mes: Path, anio: int, mes: int) -> dict[str, Decimal]:
    anterior = (anio - 1, 12) if mes == 1 else (anio, mes - 1)
    ruta = salida_mes.parent / f"{anterior[0]}-{anterior[1]:02d}" / "saldos_finales.json"
    if not ruta.exists():
        return {}
    return {k: Decimal(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}


def _isr(cfg: ConfigCliente, clasificados, anio, mes) -> dict:
    D = Decimal
    if cfg.regimen == "resico_pf":
        return impuestos.isr_resico_pf(impuestos.ingresos_cobrados(clasificados, anio, mes),
                                       impuestos.isr_retenido_por_clientes(clasificados, anio, mes))
    if cfg.regimen == "pf_empresarial":
        return impuestos.isr_pf_actividad_empresarial(
            D(cfg.ingresos_acumulados_previos) + impuestos.ingresos_cobrados(clasificados, anio, mes),
            D(cfg.deducciones_acumuladas_previas) + impuestos.deducciones_pagadas(clasificados, anio, mes),
            mes,
            D(cfg.pagos_provisionales_previos),
            D(cfg.retenciones_isr_previas) + impuestos.isr_retenido_por_clientes(clasificados, anio, mes),
            D(cfg.perdidas_pendientes),
        )
    return impuestos.isr_pm_provisional(
        D(cfg.ingresos_acumulados_previos) + ingresos_facturados(clasificados, anio, mes),
        D(cfg.coeficiente_utilidad),
        D(cfg.pagos_provisionales_previos),
        D(cfg.perdidas_pendientes),
        D(cfg.retenciones_isr_previas) + impuestos.isr_retenido_por_clientes(clasificados, anio, mes),
    )


def _fila_cfdi(k) -> dict:
    c = k.cfdi
    return {
        "categoria": k.categoria, "uuid": c.uuid, "fecha": c.fecha.isoformat() if c.fecha else "",
        "serie_folio": f"{c.serie}{c.folio}", "tipo": c.tipo, "rfc_contraparte": k.contraparte_rfc,
        "nombre_contraparte": k.contraparte_nombre, "uso_cfdi": c.uso_cfdi, "metodo_pago": c.metodo_pago,
        "forma_pago": c.forma_pago, "moneda": c.moneda, "tipo_cambio": c.tipo_cambio,
        "subtotal_mxn": c.subtotal_neto_mxn, "iva_mxn": c.iva_trasladado(),
        "isr_retenido": c.retenido("001"), "iva_retenido": c.retenido("002"), "total_mxn": c.total_mxn,
        "deducible": "SI" if k.deducible else "NO", "motivos": "; ".join(k.motivos_no_deducible),
        "archivo": c.archivo,
    }


def cierre_mensual(cfg: ConfigCliente, anio: int, mes: int, salida: str | Path,
                   lista_69b: dict[str, str] | None = None, cancelados: set[str] | None = None) -> dict:
    salida = Path(salida) / cfg.rfc / f"{anio}-{mes:02d}"
    salida.mkdir(parents=True, exist_ok=True)

    cfdis, errores = leer_carpeta(cfg.carpeta_xml)
    # Se clasifica TODO lo leído (no sólo el mes) para poder ligar complementos de pago
    # con facturas PPD de meses anteriores; los cálculos filtran por periodo después.
    clasificados, alertas = clasificar(cfdis, cfg.rfc, cancelados, lista_69b)
    del_mes = filtrar_periodo(clasificados, anio, mes)

    iva = impuestos.calcular_iva(clasificados, anio, mes, Decimal(cfg.saldo_iva_a_favor))
    isr = _isr(cfg, clasificados, anio, mes)
    diot = generar_diot(clasificados, anio, mes, cfg.tipos_operacion_diot)
    catalogo = cargar_catalogo(cfg.catalogo)
    polizas = generar_polizas(del_mes, cfg.cuentas_por_proveedor)
    descuadres = [p for p in polizas if p.diferencia != 0]
    filas_balanza = balanza(polizas, catalogo, _saldos_mes_anterior(salida, anio, mes))
    # Se guardan los saldos finales para que el siguiente mes los tome como saldos iniciales.
    (salida / "saldos_finales.json").write_text(
        json.dumps({f["clave"]: str(f["saldo_final"]) for f in filas_balanza}, indent=2), encoding="utf-8")

    generar_catalogo_xml(cfg.rfc, anio, mes, catalogo, salida / f"{cfg.rfc}{anio}{mes:02d}CT.xml")
    generar_balanza_xml(cfg.rfc, anio, mes, filas_balanza, salida / f"{cfg.rfc}{anio}{mes:02d}BN.xml")

    txt_diot, problemas_diot = generar_txt_diot(diot, cfg.diot_efectos_fiscales, cfg.regiones_frontera_diot)
    escribir_txt_diot(txt_diot, salida / f"DIOT_{cfg.rfc}_{anio}{mes:02d}.txt")

    hojas: dict[str, list[dict]] = {}
    conc = None
    if cfg.estado_cuenta:
        movs = leer_estado_cuenta(cfg.estado_cuenta, **cfg.columnas_banco)
        conc = conciliar(movs, candidatos_desde_cfdi(del_mes))
        hojas["Conciliacion"] = (
            [{"estatus": "conciliado", "fecha_banco": m.fecha.isoformat(), "descripcion": m.descripcion,
              "importe_banco": m.importe, "uuid": c.uuid, "rfc": c.rfc, "importe_cfdi": c.importe}
             for m, c in conc["conciliados"]]
            + [{"estatus": "movimiento sin CFDI", "fecha_banco": m.fecha.isoformat(), "descripcion": m.descripcion,
                "importe_banco": m.importe, "uuid": "", "rfc": "", "importe_cfdi": ""}
               for m in conc["movimientos_sin_cfdi"]]
            + [{"estatus": "CFDI sin movimiento", "fecha_banco": c.fecha.isoformat(), "descripcion": c.nombre,
                "importe_banco": "", "uuid": c.uuid, "rfc": c.rfc, "importe_cfdi": c.importe}
               for c in conc["cfdi_sin_movimiento"]]
        )

    resumen = {
        "rfc": cfg.rfc, "nombre": cfg.nombre, "periodo": f"{anio}-{mes:02d}",
        "xml_leidos": len(cfdis), "xml_con_error": len(errores), "cfdi_del_mes": len(del_mes),
        "alertas_error": sum(a.nivel == "error" for a in alertas) + len(problemas_diot),
        "alertas_advertencia": sum(a.nivel == "advertencia" for a in alertas),
        "iva_a_cargo": iva.iva_a_cargo, "iva_saldo_a_favor": iva.iva_saldo_a_favor,
        "iva_retenido_por_enterar": iva.iva_retenido_a_terceros_por_enterar,
        "isr_a_pagar": isr["isr_a_pagar"], "proveedores_diot": len(diot),
        "polizas": len(polizas), "polizas_descuadradas": len(descuadres),
        "movimientos_sin_cfdi": len(conc["movimientos_sin_cfdi"]) if conc else "",
    }
    hojas = {
        "Resumen": [{"concepto": k, "valor": v} for k, v in resumen.items()],
        "Alertas": [vars(a) for a in alertas] + [
            {"nivel": "error", "uuid": "", "rfc_contraparte": "", "mensaje": f"{r}: {m}"} for r, m in errores] + [
            # Una póliza descuadrada suele indicar impuestos que el generador no reconoce
            # (p. ej. impuestos locales, complemento ImpuestosLocales): requiere revisión manual.
            {"nivel": "error", "uuid": p.uuid, "rfc_contraparte": "",
             "mensaje": f"Póliza {p.tipo}-{p.numero} descuadrada por {p.diferencia}"} for p in descuadres] + [
            # El SAT rechaza el TXT completo si un renglón no cumple el instructivo: se revisa antes de subirlo.
            {"nivel": "error", "uuid": "", "rfc_contraparte": "", "mensaje": f"DIOT TXT: {m}"}
            for m in problemas_diot],
        "CFDI": [_fila_cfdi(k) for k in del_mes],
        "IVA": [{"concepto": k, "importe": v} for k, v in iva.como_dict().items()],
        "ISR": [{"concepto": k, "valor": v} for k, v in isr.items()],
        "DIOT": [r.como_dict() for r in diot],
        "PPD_pendientes": saldos_ppd(clasificados),
        "Polizas": polizas_a_filas(polizas, catalogo),
        "Balanza": filas_balanza,
        **hojas,
    }
    archivos = escribir_libro(hojas, salida / f"papeles_{cfg.rfc}_{anio}{mes:02d}.xlsx")
    resumen["archivos"] = [str(a) for a in archivos]
    return resumen


def cierre_lote(ruta_config: str | Path, anio: int | None = None, mes: int | None = None) -> list[dict]:
    """Procesa todos los clientes de un JSON de cartera (ver ejemplos/cartera.json)."""
    ruta_config = Path(ruta_config)
    base = ruta_config.parent
    datos = json.loads(ruta_config.read_text(encoding="utf-8"))
    anio = anio or datos["anio"]
    mes = mes or datos["mes"]
    lista = None
    if datos.get("lista_69b"):
        from .sat import cargar_lista_69b
        lista = cargar_lista_69b(base / datos["lista_69b"])
    resultados = []
    for c in datos["clientes"]:
        # Rutas relativas al archivo de configuración, para poder mover la carpeta completa.
        for clave in ("carpeta_xml", "estado_cuenta", "catalogo"):
            if c.get(clave):
                c[clave] = str(base / c[clave])
        cfg = ConfigCliente(**c)
        try:
            resultados.append(cierre_mensual(cfg, anio, mes, base / datos.get("salida", "salida"), lista))
        except Exception as ex:  # noqa: BLE001 - un cliente con error no debe detener la cartera
            resultados.append({"rfc": cfg.rfc, "error": str(ex)})
    return resultados
