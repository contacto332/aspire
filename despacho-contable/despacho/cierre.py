"""Orquestador del cierre mensual de un cliente (y de toda la cartera en lote).

Un solo comando hace lo que normalmente toma horas por cliente:
leer XML -> clasificar y revisar -> IVA -> ISR -> DIOT -> pólizas -> balanza ->
XML de contabilidad electrónica -> conciliación bancaria -> libro de Excel.
"""

from __future__ import annotations

import json
from calendar import monthrange
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from . import impuestos
from .catalogo import CatalogoVigente, ErrorCierre, catalogo_vigente, periodo
from .cfdi import CERO, leer_carpeta
from .cierres import (
    MES_AJUSTES, agregar_manuales, cerrar_iva, cerrar_resultados, preparar_saldos, traspasar_retiradas,
)
from .clasificador import INGRESO, NC_EMITIDA, clasificar, filtrar_periodo, saldos_ppd
from .coi import escribir_importable, generar_terceros
from .conciliacion import candidatos_desde_cfdi, conciliar, leer_estado_cuenta
from .contabilidad_electronica import generar_balanza_xml, generar_catalogo_xml
from .inversiones import deduccion_inversiones, facturas_sin_registrar
from .diot import escribir_txt_diot, generar_diot, generar_txt_diot
from .polizas import Poliza, balanza, generar_polizas, polizas_a_filas
from .reportes import escribir_libro


@dataclass
class ConfigCliente:
    rfc: str
    carpeta_xml: str
    nombre: str = ""
    regimen: str = "pm"  # pm | pf_empresarial | resico_pf | resico_pm | no_lucrativa
    estado_cuenta: str | None = None
    columnas_banco: dict[str, str] = field(default_factory=dict)
    catalogo: str | None = None
    cuentas_por_proveedor: dict[str, str] = field(default_factory=dict)
    tipos_operacion_diot: dict[str, str] = field(default_factory=dict)
    # RFC -> "norte" | "sur": región fronteriza de los actos al 8% (por defecto "norte").
    regiones_frontera_diot: dict[str, str] = field(default_factory=dict)
    # Campo 54 del TXT de la DIOT: manifiesto de que se dio efectos fiscales a los comprobantes.
    diot_efectos_fiscales: bool = True
    # JSON con pólizas que no nacen de un CFDI (ver cierres.agregar_manuales).
    polizas_manuales: str | None = None
    # JSON {clave de cuenta: saldo} para el primer mes que se procesa.
    saldos_iniciales: str | None = None
    # Sólo para el primer mes: después se toma del saldo de la cuenta "iva_a_favor".
    saldo_iva_a_favor: str = "0"
    coeficiente_utilidad: str = "0"
    perdidas_pendientes: str = "0"
    # Acumulados del ejercicio hasta el mes anterior para el ISR provisional. Sin valor (None), se
    # toman de acumulados_isr.json del mes anterior; en enero son 0. Un valor aquí manda sobre el
    # arrastrado: sirve para el primer mes que se procesa o para capturar lo que de verdad se pagó.
    ingresos_acumulados_previos: str | None = None
    deducciones_acumuladas_previas: str | None = None
    pagos_provisionales_previos: str | None = None
    retenciones_isr_previas: str | None = None
    # PTU pagada en el ejercicio hasta el mes anterior. La del mes sale de los CFDI de nómina
    # (percepción 003); este dato sólo hace falta en el primer mes que se procesa.
    ptu_pagada_previa: str | None = None
    # Sólo no_lucrativa (Título III). Acumulados del ejercicio hasta el mes anterior, como los de arriba.
    ingresos_gravados_previos: str | None = None
    remanente_ficto_previo: str | None = None
    # Donataria autorizada: el tope de ingresos por actividades distintas a sus fines es 10%, no 5%.
    donataria_autorizada: bool = False
    # Sólo pf_empresarial y resico_pm. Activos que se deducen por porcentajes anuales (ver inversiones.py) y parte
    # deducible de la nómina exenta: "0.47", o "0.53" si no disminuyeron las prestaciones.
    inversiones: list[dict] = field(default_factory=list)
    factor_nomina_exenta: str = "0.47"


def ingresos_facturados(clasificados, anio, mes) -> Decimal:
    """Ingresos devengados (personas morales acumulan al facturar, no al cobrar)."""
    total = CERO
    for k in filtrar_periodo(clasificados, anio, mes):
        if k.categoria == INGRESO:
            total += k.cfdi.subtotal_neto_mxn
        elif k.categoria == NC_EMITIDA:
            total -= k.cfdi.subtotal_neto_mxn
    return total


@dataclass
class _Apertura:
    saldos: dict[str, Decimal]
    # Cuentas con las que se guardaron los saldos, para detectar cambios de naturaleza.
    catalogo: dict[str, list[str]] = field(default_factory=dict)
    avisos: list[str] = field(default_factory=list)


def _leer_saldos(carpeta: Path) -> _Apertura | None:
    ruta = carpeta / "saldos_finales.json"
    if not ruta.exists():
        return None
    ruta_catalogo = carpeta / "catalogo.json"
    return _Apertura(
        {k: Decimal(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()},
        json.loads(ruta_catalogo.read_text(encoding="utf-8")) if ruta_catalogo.exists() else {})


def _guardar_saldos(carpeta: Path, filas_balanza: list[dict]) -> None:
    """Guarda los saldos finales para que el siguiente periodo los tome como iniciales."""
    (carpeta / "saldos_finales.json").write_text(
        json.dumps({f["clave"]: str(f["saldo_final"]) for f in filas_balanza}, indent=2), encoding="utf-8")
    (carpeta / "catalogo.json").write_text(
        json.dumps({f["clave"]: [f["num_cta"], f["descripcion"], f["codigo_agrupador"], f["naturaleza"]]
                    for f in filas_balanza}, ensure_ascii=False, indent=2), encoding="utf-8")


def _apertura(cfg: ConfigCliente, carpeta_cliente: Path, anio: int, mes: int) -> _Apertura:
    """Saldos iniciales del mes. Enero parte del cierre anual, no de los saldos de diciembre."""
    if mes > 1:
        previa = _leer_saldos(carpeta_cliente / periodo(anio, mes - 1))
    else:
        previa = _leer_saldos(carpeta_cliente / periodo(anio - 1, MES_AJUSTES))
        diciembre = None if previa else _leer_saldos(carpeta_cliente / periodo(anio - 1, 12))
        if diciembre:
            anual = _calcular_anual(cfg, anio - 1, diciembre)
            previa = _Apertura(
                {f["clave"]: f["saldo_final"] for f in anual.filas_cierre},
                {f["clave"]: [f["num_cta"], f["descripcion"], f["codigo_agrupador"], f["naturaleza"]]
                 for f in anual.filas_cierre},
                [f"No se ha corrido el cierre anual de {anio - 1}: los saldos iniciales usan un cierre provisional. "
                 "Al terminar el cierre anual vuelve a correr este mes."])
    if previa:
        return previa
    if cfg.saldos_iniciales:
        datos = json.loads(Path(cfg.saldos_iniciales).read_text(encoding="utf-8"))
        return _Apertura({k: Decimal(str(v)) for k, v in datos.items()})
    return _Apertura({}, avisos=["No hay saldos del mes anterior: la balanza parte de cero. Si el cliente ya tenía "
                                 "contabilidad, captura sus saldos en 'saldos_iniciales'."])


def _periodos_posteriores(carpeta_cliente: Path, actual: str, filas_balanza: list[dict]) -> list[str]:
    """Periodos ya calculados que parten de saldos que este recálculo va a cambiar."""
    previa = _leer_saldos(carpeta_cliente / actual)
    nuevos = {f["clave"]: f["saldo_final"] for f in filas_balanza if f["saldo_final"]}
    if previa and {k: v for k, v in previa.saldos.items() if v} == nuevos:
        return []
    return sorted(r.parent.name for r in carpeta_cliente.glob("*/saldos_finales.json") if r.parent.name > actual)


def _aviso_posteriores(posteriores: list[str]) -> list[str]:
    return [f"Cambiaron los saldos finales: vuelve a correr, en orden, {', '.join(posteriores)}"] if posteriores else []


def _resolver_cuentas(polizas: list[Poliza], catalogo: CatalogoVigente) -> None:
    """Cambia las cuentas retiradas por la que las sustituye."""
    for p in polizas:
        for m in p.movimientos:
            m.cuenta = catalogo.resolver(m.cuenta)


def _cuentas_por_proveedor(cfg: ConfigCliente, catalogo: CatalogoVigente) -> tuple[dict[str, str], list[str]]:
    """Asignaciones válidas en el periodo. Una clave que no existe en ningún periodo es un error."""
    validas, avisos, faltantes = {}, [], []
    for rfc, clave in cfg.cuentas_por_proveedor.items():
        if catalogo.resolver(clave) in catalogo.cuentas:
            validas[rfc] = clave
        elif clave in catalogo.futuras:
            avisos.append(f"La cuenta '{clave}' de {rfc} aún no estaba vigente: se usa gastos_generales")
        else:
            faltantes.append(f"{rfc} usa '{clave}'")
    if faltantes:
        raise ErrorCierre("cuentas_por_proveedor: hay cuentas que no existen en el catálogo: " + "; ".join(faltantes))
    return validas, avisos


@dataclass
class _Anual:
    catalogo: dict[str, tuple[str, str, str, str]]
    polizas: list[Poliza]
    filas_ajustada: list[dict]  # con los ajustes, antes de cancelar resultados
    filas_cierre: list[dict]    # después de cancelar resultados: apertura del siguiente ejercicio
    utilidad: Decimal


def _calcular_anual(cfg: ConfigCliente, anio: int, diciembre: _Apertura) -> _Anual:
    vigente = catalogo_vigente(cfg.catalogo, periodo(anio, MES_AJUSTES))
    saldos = preparar_saldos(diciembre.saldos, vigente, diciembre.catalogo)
    polizas: list[Poliza] = []
    agregar_manuales(polizas, cfg.polizas_manuales, vigente, anio, MES_AJUSTES)
    _resolver_cuentas(polizas, vigente)
    traspasadas = traspasar_retiradas(polizas, saldos, vigente, f"{anio}-12-31")
    cuentas = vigente.cuentas | {c: vigente.retiradas[c] for c in traspasadas}
    ajustada = balanza(polizas, cuentas, saldos)
    utilidad = cerrar_resultados(polizas, ajustada, vigente, anio)
    return _Anual(cuentas, polizas, ajustada, balanza(polizas, cuentas, saldos), utilidad)


# Campo de la cartera -> clave en acumulados_isr.json (acumulado del ejercicio al cierre del mes).
_ACUMULADOS = {
    "ingresos_acumulados_previos": "ingresos",
    "deducciones_acumuladas_previas": "deducciones",
    "pagos_provisionales_previos": "pagos_provisionales",
    "retenciones_isr_previas": "retenciones_isr",
    "ptu_pagada_previa": "ptu_pagada",
    "ingresos_gravados_previos": "ingresos_gravados_iva",
    "remanente_ficto_previo": "remanente_ficto",
}
# Sin cierre anterior, un faltante de estos se avisa. La PTU no: casi ningún mes la trae.
_ACUMULADOS_OBLIGATORIOS = set(_ACUMULADOS) - {"ptu_pagada_previa"}
# Campos que arrastra cada régimen. El RESICO PF paga sobre los ingresos del mes: no acumula.
_CAMPOS_POR_REGIMEN = {
    "pm": ["ingresos_acumulados_previos", "pagos_provisionales_previos", "retenciones_isr_previas",
           "ptu_pagada_previa"],
    # Las deducciones sólo entran en los pagos provisionales sobre flujo de efectivo.
    "pf_empresarial": ["ingresos_acumulados_previos", "deducciones_acumuladas_previas", "pagos_provisionales_previos",
                       "retenciones_isr_previas", "ptu_pagada_previa"],
    "resico_pm": ["ingresos_acumulados_previos", "deducciones_acumuladas_previas", "pagos_provisionales_previos",
                  "retenciones_isr_previas", "ptu_pagada_previa"],
    "no_lucrativa": ["ingresos_acumulados_previos", "ingresos_gravados_previos", "remanente_ficto_previo"],
}
_REGIMENES_ACUMULATIVOS = set(_CAMPOS_POR_REGIMEN)
# Pagos provisionales sobre flujo de efectivo que restan gastos, nómina e inversiones.
_REGIMENES_CON_DEDUCCIONES = {"pf_empresarial", "resico_pm"}


def _acumulados_previos(cfg: ConfigCliente, carpeta_cliente: Path, anio: int, mes: int
                        ) -> tuple[dict[str, Decimal], list[str]]:
    """Acumulados del ejercicio hasta el mes anterior: de la cartera o del mes anterior ya cerrado.

    acumulados_isr.json se guarda en la carpeta de cada mes, por ejemplo::

        {"ingresos": "1250000.00", "deducciones": "0", "pagos_provisionales": "46875.00",
         "retenciones_isr": "0"}
    """
    previos = dict.fromkeys(_ACUMULADOS.values(), CERO)
    if cfg.regimen not in _REGIMENES_ACUMULATIVOS:
        return previos, []
    ruta = carpeta_cliente / periodo(anio, mes - 1) / "acumulados_isr.json"
    anterior = ({k: Decimal(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}
                if mes > 1 and ruta.exists() else None)
    campos = _CAMPOS_POR_REGIMEN[cfg.regimen]
    avisos, faltan = [], []
    for campo in campos:
        clave, capturado = _ACUMULADOS[campo], getattr(cfg, campo)
        if capturado is not None:
            previos[clave] = Decimal(capturado)
            if anterior is not None and anterior.get(clave, CERO) != previos[clave]:
                avisos.append(f"{campo}: se usó {previos[clave]} de la cartera; el cierre de {periodo(anio, mes - 1)} "
                              f"deja {anterior.get(clave, CERO)}")
        elif anterior is not None:
            previos[clave] = anterior.get(clave, CERO)
        elif mes > 1 and campo in _ACUMULADOS_OBLIGATORIOS:
            faltan.append(campo)
    if faltan:
        avisos.append(f"No hay cierre de {periodo(anio, mes - 1)} ni valor en la cartera para {', '.join(faltan)}: "
                      "el ISR los toma como 0. Cierra los meses en orden o captúralos en la cartera")
    return previos, avisos


def _acumulados_al_cierre(regimen: str, isr: dict, previos: dict[str, Decimal]) -> dict[str, Decimal]:
    """Acumulados del ejercicio incluyendo este mes: los previos del mes siguiente."""
    if regimen == "no_lucrativa":
        return {
            "ingresos": isr["ingresos_acumulados"],
            "ingresos_gravados_iva": isr["ingresos_gravados_iva_acumulados"],
            "remanente_ficto": isr["remanente_ficto_acumulado"],
        }
    return {
        "ingresos": isr["ingresos_acumulados"],
        "deducciones": isr.get("deducciones_acumuladas", previos["deducciones"]),
        # Lo que se calculó pagar en el mes; si se presentó otro importe, se captura en la cartera siguiente.
        "pagos_provisionales": previos["pagos_provisionales"] + isr["isr_a_pagar"],
        "retenciones_isr": isr.get("retenciones_acumuladas", isr.get("retenciones", CERO)),
        "ptu_pagada": isr["ptu_pagada"],
    }


def _isr(cfg: ConfigCliente, clasificados, anio, mes, previos: dict[str, Decimal]) -> dict:
    D = Decimal
    ptu = previos["ptu_pagada"] + impuestos.ptu_pagada(clasificados, anio, mes)
    if cfg.regimen == "no_lucrativa":
        del_mes = {
            "ingresos_del_mes": impuestos.ingresos_cobrados(clasificados, anio, mes),
            "ingresos_gravados_iva_del_mes": impuestos.ingresos_gravados_iva(clasificados, anio, mes),
            "remanente_ficto_del_mes": impuestos.erogaciones_no_deducibles(clasificados, anio, mes),
        }
        return impuestos.isr_no_lucrativa(
            previos["ingresos"] + del_mes["ingresos_del_mes"],
            previos["ingresos_gravados_iva"] + del_mes["ingresos_gravados_iva_del_mes"],
            previos["remanente_ficto"] + del_mes["remanente_ficto_del_mes"],
            anio=anio, donataria=cfg.donataria_autorizada,
        ) | del_mes
    if cfg.regimen == "resico_pf":
        return impuestos.isr_resico_pf(impuestos.ingresos_cobrados(clasificados, anio, mes),
                                       impuestos.isr_retenido_por_clientes(clasificados, anio, mes))
    if cfg.regimen in _REGIMENES_CON_DEDUCCIONES:
        if cfg.factor_nomina_exenta not in ("0.47", "0.53"):
            raise ErrorCierre(f"factor_nomina_exenta debe ser \"0.47\" o \"0.53\", no {cfg.factor_nomina_exenta!r}")
        del_mes = {
            "gastos_del_mes": impuestos.deducciones_pagadas(clasificados, anio, mes),
            "nomina_del_mes": impuestos.nomina_deducible(clasificados, anio, mes, D(cfg.factor_nomina_exenta)),
            "inversiones_del_mes": deduccion_inversiones(cfg.inversiones, anio, mes),
        }
    if cfg.regimen == "resico_pm":
        return impuestos.isr_resico_pm(
            previos["ingresos"] + impuestos.ingresos_cobrados(clasificados, anio, mes),
            previos["deducciones"] + sum(del_mes.values(), CERO),
            previos["pagos_provisionales"],
            previos["retenciones_isr"] + impuestos.isr_retenido_por_clientes(clasificados, anio, mes),
            D(cfg.perdidas_pendientes),
            ptu_pagada=ptu,
        ) | del_mes
    if cfg.regimen == "pf_empresarial":
        return impuestos.isr_pf_actividad_empresarial(
            previos["ingresos"] + impuestos.ingresos_cobrados(clasificados, anio, mes),
            previos["deducciones"] + sum(del_mes.values(), CERO),
            mes,
            previos["pagos_provisionales"],
            previos["retenciones_isr"] + impuestos.isr_retenido_por_clientes(clasificados, anio, mes),
            D(cfg.perdidas_pendientes),
            anio=anio,
            ptu_pagada=ptu,
        ) | del_mes
    return impuestos.isr_pm_provisional(
        previos["ingresos"] + ingresos_facturados(clasificados, anio, mes),
        D(cfg.coeficiente_utilidad),
        previos["pagos_provisionales"],
        D(cfg.perdidas_pendientes),
        previos["retenciones_isr"] + impuestos.isr_retenido_por_clientes(clasificados, anio, mes),
        ptu_pagada=ptu,
        mes=mes,
    )


def _avisos_no_lucrativa(isr: dict, anio: int) -> list[str]:
    avisos = []
    if isr["remanente_ficto_del_mes"] > 0:
        avisos.append(f"Gastos no deducibles por {isr['remanente_ficto_del_mes']}: en el Título III son remanente "
                      f"distribuible ficto (art. 79 LISR) y causan ISR del {isr['tasa_remanente_ficto'] * 100:.0f}% "
                      f"a enterar a más tardar en febrero de {anio + 1}. Revisa si cumplen requisitos")
    if isr["excede_limite"]:
        avisos.append(f"Los ingresos gravados de IVA son {isr['porcentaje_gravados'] * 100:.2f}% de los ingresos del "
                      f"año, más del {isr['limite_actividades_distintas'] * 100:.0f}% del art. 80 LISR: si son por "
                      "actividades distintas a sus fines, esa utilidad paga ISR conforme al Título II")
    return avisos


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
    if not 1 <= mes <= 12:
        raise ErrorCierre(f"Mes inválido: {mes}. Para el cierre del ejercicio usa cierre-anual")
    carpeta_cliente = Path(salida) / cfg.rfc
    salida = carpeta_cliente / periodo(anio, mes)
    fin_de_mes = f"{anio}-{mes:02d}-{monthrange(anio, mes)[1]}"

    # Las cuentas se validan primero: si hay un problema, no se escribe ningún archivo.
    vigente = catalogo_vigente(cfg.catalogo, periodo(anio, mes))
    por_proveedor, avisos = _cuentas_por_proveedor(cfg, vigente)
    apertura = _apertura(cfg, carpeta_cliente, anio, mes)
    avisos += apertura.avisos
    saldos = preparar_saldos(apertura.saldos, vigente, apertura.catalogo)
    # El saldo a favor vive en la contabilidad; el de la configuración sólo abre el primer mes.
    clave_favor = vigente.resolver("iva_a_favor")
    saldo_config = Decimal(cfg.saldo_iva_a_favor)
    en_saldos = next((saldos[c] for c in ("iva_a_favor", clave_favor) if c in saldos), None)
    if en_saldos is None:
        if saldo_config:
            saldos[clave_favor] = saldo_config
        a_favor = saldo_config
    else:
        a_favor = en_saldos
        if saldo_config and saldo_config != en_saldos:
            avisos.append(f"saldo_iva_a_favor de la configuración ({saldo_config}) no se usó: la contabilidad trae "
                          f"{en_saldos}")

    cfdis, errores = leer_carpeta(cfg.carpeta_xml)
    # Se clasifica TODO lo leído (no sólo el mes) para poder ligar complementos de pago
    # con facturas PPD de meses anteriores; los cálculos filtran por periodo después.
    clasificados, alertas = clasificar(cfdis, cfg.rfc, cancelados, lista_69b)
    del_mes = filtrar_periodo(clasificados, anio, mes)

    no_lucrativa = cfg.regimen == "no_lucrativa"
    iva = impuestos.calcular_iva(clasificados, anio, mes, max(a_favor, CERO), incluir_no_objeto=no_lucrativa)
    previos_isr, avisos_isr = _acumulados_previos(cfg, carpeta_cliente, anio, mes)
    avisos += avisos_isr
    isr = _isr(cfg, clasificados, anio, mes, previos_isr)
    if no_lucrativa:
        avisos += _avisos_no_lucrativa(isr, anio)
    if iva.proporcion_acreditamiento is not None:
        avisos.append(f"Hubo ingresos exentos{' o no objeto' if no_lucrativa else ''}: el IVA acreditable se "
                      f"multiplicó por la proporción "
                      f"{iva.proporcion_acreditamiento}. Se aplicó a todos los gastos; revisa si alguno es exclusivo de "
                      "actos gravados o exentos, o si hay ingresos que excluye el art. 5-C LIVA")
    if cfg.regimen == "pf_empresarial" and (aviso := impuestos.aviso_tarifa(anio)):
        avisos.append(aviso)
    if cfg.regimen == "resico_pm" and isr["excede_limite_resico"]:
        avisos.append(f"Los ingresos cobrados del año ({isr['ingresos_acumulados']}) pasan de "
                      f"{impuestos.LIMITE_INGRESOS_RESICO_PM:,.0f} (art. 206 LISR): el cliente deja el RESICO y tributa "
                      f"en el Título II a partir de {anio + 1}. Presenta el aviso de actualización a más tardar el "
                      f"31 de enero de {anio + 1}")
    if cfg.regimen in _REGIMENES_CON_DEDUCCIONES:
        avisos += [f"Compra de activo {k.cfdi.uuid} de {k.contraparte_rfc} (uso {k.cfdi.uso_cfdi}) sin registrar en "
                   "'inversiones': no se está deduciendo en ISR"
                   for k in facturas_sin_registrar(clasificados, anio, mes, cfg.inversiones)]
    diot = generar_diot(clasificados, anio, mes, cfg.tipos_operacion_diot, iva.proporcion_acreditamiento)
    polizas = generar_polizas(del_mes, por_proveedor)
    descuadres = [p for p in polizas if p.diferencia != 0]
    agregar_manuales(polizas, cfg.polizas_manuales, vigente, anio, mes)
    cerrar_iva(polizas, iva, fin_de_mes)
    _resolver_cuentas(polizas, vigente)
    traspasadas = traspasar_retiradas(polizas, saldos, vigente, f"{anio}-{mes:02d}-01")
    # La cuenta retirada sigue en el catálogo del mes en que se traspasa su saldo.
    catalogo = vigente.cuentas | {c: vigente.retiradas[c] for c in traspasadas}
    filas_balanza = balanza(polizas, catalogo, saldos)
    for f in filas_balanza:
        # Tolerancia de un peso por redondeos de moneda extranjera.
        if (f["clave"] in {vigente.resolver(c) for c in ("iva_trasladado_cobrado", "iva_acreditable_pagado")}
                and abs(f["saldo_final"]) > 1):
            avisos.append(f"Después del cierre de IVA, {f['num_cta']} {f['descripcion']} queda con saldo "
                          f"{f['saldo_final']}: revisa meses anteriores sin cierre de IVA o pólizas manuales")
    posteriores = _periodos_posteriores(carpeta_cliente, periodo(anio, mes), filas_balanza)
    avisos += _aviso_posteriores(posteriores)
    acumulados = (_acumulados_al_cierre(cfg.regimen, isr, previos_isr)
                  if cfg.regimen in _REGIMENES_ACUMULATIVOS else None)
    ruta_acumulados = salida / "acumulados_isr.json"
    if acumulados and not posteriores and ruta_acumulados.exists():
        anteriores = {k: Decimal(v) for k, v in json.loads(ruta_acumulados.read_text(encoding="utf-8")).items()}
        # Enero vuelve a empezar en 0: sólo importan los meses siguientes del mismo ejercicio.
        siguientes = sorted(r.parent.name for r in carpeta_cliente.glob(f"{anio}-*/acumulados_isr.json")
                            if r.parent.name > periodo(anio, mes))
        if anteriores != acumulados and siguientes:
            avisos.append(f"Cambiaron los acumulados de ISR: vuelve a correr, en orden, {', '.join(siguientes)}")

    salida.mkdir(parents=True, exist_ok=True)
    _guardar_saldos(salida, filas_balanza)
    if acumulados:
        ruta_acumulados.write_text(json.dumps({k: str(v) for k, v in acumulados.items()}, indent=2),
                                   encoding="utf-8")
    generar_catalogo_xml(cfg.rfc, anio, mes, catalogo, salida / f"{cfg.rfc}{anio}{mes:02d}CT.xml")
    generar_balanza_xml(cfg.rfc, anio, mes, filas_balanza, salida / f"{cfg.rfc}{anio}{mes:02d}BN.xml",
                        catalogo=catalogo)

    terceros_coi = generar_terceros(clasificados, (anio, mes), (anio, mes),
                                    {r: vigente.resolver(c) for r, c in por_proveedor.items()}, catalogo,
                                    cfg.tipos_operacion_diot, vigente.resolver("gastos_generales"))
    escribir_importable(terceros_coi, salida / f"COI_terceros_{cfg.rfc}_{anio}{mes:02d}.xlsx")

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
        "alertas_advertencia": sum(a.nivel == "advertencia" for a in alertas) + len(avisos),
        "iva_a_cargo": iva.iva_a_cargo, "iva_saldo_a_favor": iva.iva_saldo_a_favor,
        "iva_retenido_por_enterar": iva.iva_retenido_a_terceros_por_enterar,
        "isr_a_pagar": isr["isr_a_pagar"], "proveedores_diot": len(diot), "terceros_coi": len(terceros_coi),
        "polizas": len(polizas), "polizas_descuadradas": len(descuadres),
        "movimientos_sin_cfdi": len(conc["movimientos_sin_cfdi"]) if conc else "",
        "avisos": avisos,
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
            for m in problemas_diot] + [
            {"nivel": "advertencia", "uuid": "", "rfc_contraparte": "", "mensaje": m} for m in avisos],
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


def cierre_anual(cfg: ConfigCliente, anio: int, salida: str | Path) -> dict:
    """Cierre del ejercicio (periodo 13), a partir de los saldos de diciembre.

    Registra los ajustes anuales, cancela las cuentas de resultados y deja los saldos con los
    que abre enero. La balanza XML lleva los ajustes, pero no la cancelación de resultados.
    No calcula el ISR anual ni la PTU: se capturan como pólizas manuales con ``ajuste_anual``.
    """
    carpeta_cliente = Path(salida) / cfg.rfc
    diciembre = _leer_saldos(carpeta_cliente / periodo(anio, 12))
    if diciembre is None:
        raise ErrorCierre(f"No hay saldos de diciembre de {anio}: corre primero el cierre de ese mes")
    anual = _calcular_anual(cfg, anio, diciembre)
    faltan = [periodo(anio, m) for m in range(1, 13)
              if not (carpeta_cliente / periodo(anio, m) / "saldos_finales.json").exists()]
    avisos = [f"Meses del ejercicio sin cierre: {', '.join(faltan)}"] if faltan else []
    actual = periodo(anio, MES_AJUSTES)
    avisos += _aviso_posteriores(_periodos_posteriores(carpeta_cliente, actual, anual.filas_cierre))

    destino = carpeta_cliente / actual
    destino.mkdir(parents=True, exist_ok=True)
    _guardar_saldos(destino, anual.filas_cierre)
    generar_balanza_xml(cfg.rfc, anio, MES_AJUSTES, anual.filas_ajustada,
                        destino / f"{cfg.rfc}{anio}{MES_AJUSTES}BN.xml", catalogo=anual.catalogo)
    resumen: dict = {"rfc": cfg.rfc, "nombre": cfg.nombre, "periodo": actual,
                     "utilidad_contable": anual.utilidad, "polizas": len(anual.polizas), "avisos": avisos}
    archivos = escribir_libro({
        "Resumen": [{"concepto": k, "valor": v} for k, v in resumen.items()],
        "Polizas": polizas_a_filas(anual.polizas, anual.catalogo),
        "Balanza_ajustada": anual.filas_ajustada,
        "Balanza_cierre": anual.filas_cierre,
    }, destino / f"cierre_anual_{cfg.rfc}_{anio}.xlsx")
    resumen["archivos"] = [str(a) for a in archivos]
    return resumen


def cierre_lote(ruta_config: str | Path, anio: int | None = None, mes: int | None = None) -> list[dict]:
    """Procesa todos los clientes de un JSON de cartera (ver ejemplos/cartera.json). Mes 13 = cierre anual."""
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
        for clave in ("carpeta_xml", "estado_cuenta", "catalogo", "polizas_manuales", "saldos_iniciales"):
            if c.get(clave):
                c[clave] = str(base / c[clave])
        cfg = ConfigCliente(**c)
        try:
            destino = base / datos.get("salida", "salida")
            resultados.append(cierre_anual(cfg, anio, destino) if mes == MES_AJUSTES
                              else cierre_mensual(cfg, anio, mes, destino, lista))
        except Exception as ex:  # noqa: BLE001 - un cliente con error no debe detener la cartera
            resultados.append({"rfc": cfg.rfc, "error": str(ex)})
    return resultados
