"""Lectura de CFDI (3.3 y 4.0) desde XML, sin dependencias externas.

Soporta los tipos de comprobante I (ingreso), E (egreso), P (pago, complemento
Pagos 2.0), N (nómina 1.2) y T (traslado). Los importes se manejan con
``Decimal`` para evitar errores de redondeo de punto flotante.

Ejemplo del XML que se interpreta (resumido, CFDI 4.0):

    <cfdi:Comprobante Version="4.0" Fecha="2026-11-05T10:00:00" TipoDeComprobante="I"
        SubTotal="1000.00" Total="1160.00" Moneda="MXN" MetodoPago="PUE" FormaPago="03">
      <cfdi:Emisor Rfc="EKU9003173C9" Nombre="..." RegimenFiscal="601"/>
      <cfdi:Receptor Rfc="XAXX010101000" UsoCFDI="G03" .../>
      <cfdi:Conceptos>...</cfdi:Conceptos>
      <cfdi:Impuestos TotalImpuestosTrasladados="160.00">
        <cfdi:Traslados><cfdi:Traslado Base="1000.00" Impuesto="002" TipoFactor="Tasa"
            TasaOCuota="0.160000" Importe="160.00"/></cfdi:Traslados>
      </cfdi:Impuestos>
      <cfdi:Complemento><tfd:TimbreFiscalDigital UUID="..." FechaTimbrado="..."/></cfdi:Complemento>
    </cfdi:Comprobante>

La búsqueda de nodos se hace por *nombre local* (sin namespace) para aceptar
indistintamente CFDI 3.3 y 4.0, y complementos de distintas versiones.
Referencia: Anexo 20 de la RMF (http://omawww.sat.gob.mx/tramitesyservicios/Paginas/anexo_20.htm).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from pathlib import Path

try:
    # Los XML vienen de terceros (proveedores, clientes, portales). defusedxml bloquea
    # entidades externas y la expansión exponencial de entidades ("billion laughs").
    # Si no está instalado se usa la biblioteca estándar, que no resuelve entidades
    # externas pero depende de los límites de expat para la expansión.
    from defusedxml.ElementTree import fromstring as _fromstring, parse as _parse
except ImportError:  # pragma: no cover - dependencia opcional
    _fromstring, _parse = ET.fromstring, ET.parse

CERO = Decimal("0")
IMPUESTO_ISR = "001"
IMPUESTO_IVA = "002"
IMPUESTO_IEPS = "003"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _dec(valor: str | None) -> Decimal:
    if valor is None or valor.strip() == "":
        return CERO
    return Decimal(valor.strip())


def _hijo(nodo: ET.Element | None, nombre: str) -> ET.Element | None:
    if nodo is None:
        return None
    for h in nodo:
        if _local(h.tag) == nombre:
            return h
    return None


def _hijos(nodo: ET.Element | None, nombre: str) -> list[ET.Element]:
    if nodo is None:
        return []
    return [h for h in nodo if _local(h.tag) == nombre]


def _descendiente(nodo: ET.Element, nombre: str) -> ET.Element | None:
    for e in nodo.iter():
        if _local(e.tag) == nombre:
            return e
    return None


def _fecha(valor: str | None) -> datetime | None:
    if not valor:
        return None
    # Formato ISO 8601 sin zona horaria: 2026-11-05T10:00:00 (algunos PAC agregan fracciones).
    return datetime.fromisoformat(valor.strip()[:19])


@dataclass
class Traslado:
    impuesto: str
    tipo_factor: str
    tasa: Decimal | None
    base: Decimal
    importe: Decimal


@dataclass
class Retencion:
    impuesto: str
    importe: Decimal


@dataclass
class DoctoRelacionado:
    uuid: str
    imp_pagado: Decimal
    num_parcialidad: int
    saldo_anterior: Decimal
    saldo_insoluto: Decimal
    moneda: str
    equivalencia: Decimal


@dataclass
class Pago:
    fecha: datetime | None
    forma_pago: str
    moneda: str
    tipo_cambio: Decimal
    monto: Decimal
    documentos: list[DoctoRelacionado] = field(default_factory=list)

    @property
    def monto_mxn(self) -> Decimal:
        return self.monto if self.moneda in ("MXN", "XXX", "") else self.monto * self.tipo_cambio


@dataclass
class Nomina:
    fecha_pago: str = ""
    total_percepciones: Decimal = CERO
    total_deducciones: Decimal = CERO
    total_otros_pagos: Decimal = CERO
    total_exento: Decimal = CERO  # parte de las percepciones exenta de ISR para el trabajador
    isr_retenido: Decimal = CERO
    curp: str = ""
    num_empleado: str = ""
    # Percepciones con TipoPercepcion 003 (PTU). No es deducible (art. 28 fr. XXVI LISR), pero la
    # PTU pagada se resta en los pagos provisionales (arts. 14 fr. II y 106 LISR).
    ptu: Decimal = CERO
    ptu_exento: Decimal = CERO


@dataclass
class CFDI:
    version: str
    uuid: str
    fecha: datetime | None
    fecha_timbrado: datetime | None
    serie: str
    folio: str
    tipo: str
    emisor_rfc: str
    emisor_nombre: str
    emisor_regimen: str
    receptor_rfc: str
    receptor_nombre: str
    uso_cfdi: str
    metodo_pago: str
    forma_pago: str
    moneda: str
    tipo_cambio: Decimal
    subtotal: Decimal
    descuento: Decimal
    total: Decimal
    total_str: str
    traslados: list[Traslado] = field(default_factory=list)
    retenciones: list[Retencion] = field(default_factory=list)
    pagos: list[Pago] = field(default_factory=list)
    pagos_totales: dict[str, Decimal] = field(default_factory=dict)
    nomina: Nomina | None = None
    conceptos: list[dict[str, str]] = field(default_factory=list)
    relacionados: list[str] = field(default_factory=list)
    # (TipoRelacion, UUID) de cada CfdiRelacionado, p. ej. ("07", "...") para aplicación de anticipo.
    relaciones: list[tuple[str, str]] = field(default_factory=list)
    archivo: str = ""

    @property
    def es_anticipo(self) -> bool:
        """Factura de anticipo según la guía de llenado del Anexo 20 (apéndice 6).

        El SAT pide un solo concepto con ClaveProdServ 84111506 y descripción "Anticipo del
        bien o servicio". La clave sola no basta: 84111506 ("Servicios de facturación") también
        se usa en otros comprobantes, así que se exige que la descripción diga "anticipo".
        """
        return self.tipo == "I" and bool(self.conceptos) and all(
            x.get("clave_prod_serv") == "84111506" and "anticip" in x.get("descripcion", "").lower()
            for x in self.conceptos
        )

    def relacionados_tipo(self, tipo_relacion: str) -> list[str]:
        return [u for t, u in self.relaciones if t == tipo_relacion]

    # --- Conversión a moneda nacional -------------------------------------------------
    @property
    def factor_mxn(self) -> Decimal:
        if self.moneda in ("MXN", "XXX", "") or self.tipo_cambio == CERO:
            return Decimal("1")
        return self.tipo_cambio

    def mxn(self, importe: Decimal) -> Decimal:
        return (importe * self.factor_mxn).quantize(Decimal("0.01"))

    # --- Impuestos agregados (en MXN) -------------------------------------------------
    def iva_trasladado(self, tasa: Decimal | None = None) -> Decimal:
        return self.mxn(sum(
            (t.importe for t in self.traslados
             if t.impuesto == IMPUESTO_IVA and (tasa is None or t.tasa == tasa)),
            CERO,
        ))

    def trasladado(self, impuesto: str) -> Decimal:
        """Total trasladado de un impuesto (p. ej. IEPS "003"), en MXN."""
        return self.mxn(sum((t.importe for t in self.traslados if t.impuesto == impuesto), CERO))

    def base_iva(self, tasa: Decimal | None = None, exento: bool = False) -> Decimal:
        return self.mxn(sum(
            (t.base for t in self.traslados
             if t.impuesto == IMPUESTO_IVA
             and ((exento and t.tipo_factor == "Exento")
                  or (not exento and t.tipo_factor != "Exento" and (tasa is None or t.tasa == tasa)))),
            CERO,
        ))

    def retenido(self, impuesto: str) -> Decimal:
        return self.mxn(sum((r.importe for r in self.retenciones if r.impuesto == impuesto), CERO))

    @property
    def subtotal_neto_mxn(self) -> Decimal:
        return self.mxn(self.subtotal - self.descuento)

    @property
    def total_mxn(self) -> Decimal:
        return self.mxn(self.total)

    @property
    def periodo(self) -> tuple[int, int] | None:
        return (self.fecha.year, self.fecha.month) if self.fecha else None


def _leer_impuestos(raiz: ET.Element) -> tuple[list[Traslado], list[Retencion]]:
    # Sólo el nodo Impuestos hijo directo del Comprobante: los conceptos también
    # tienen su propio nodo Impuestos y sumarlos duplicaría los importes.
    imp = _hijo(raiz, "Impuestos")
    traslados = [
        Traslado(
            impuesto=t.get("Impuesto", ""),
            tipo_factor=t.get("TipoFactor", ""),
            tasa=_dec(t.get("TasaOCuota")) if t.get("TasaOCuota") else None,
            base=_dec(t.get("Base")),
            importe=_dec(t.get("Importe")),
        )
        for t in _hijos(_hijo(imp, "Traslados"), "Traslado")
    ]
    retenciones = [
        Retencion(impuesto=r.get("Impuesto", ""), importe=_dec(r.get("Importe")))
        for r in _hijos(_hijo(imp, "Retenciones"), "Retencion")
    ]
    # CFDI 3.3: el nodo Traslado global no trae Base. Se reconstruye de los conceptos
    # para poder llenar la DIOT (que pide valor de los actos, no sólo el IVA).
    if traslados and all(t.base == CERO for t in traslados):
        bases: dict[tuple[str, Decimal | None], Decimal] = {}
        for c in (_hijos(_hijo(raiz, "Conceptos"), "Concepto")):
            for nodo in _hijos(_hijo(_hijo(c, "Impuestos"), "Traslados"), "Traslado"):
                tasa = nodo.get("TasaOCuota")
                clave = (nodo.get("Impuesto", ""), _dec(tasa) if tasa else None)
                bases[clave] = bases.get(clave, CERO) + _dec(nodo.get("Base"))
        for t in traslados:
            t.base = bases.get((t.impuesto, t.tasa), CERO)
    return traslados, retenciones


def _leer_pagos(raiz: ET.Element) -> tuple[list[Pago], dict[str, Decimal]]:
    nodo = _descendiente(raiz, "Pagos")
    if nodo is None:
        return [], {}
    pagos = []
    for p in _hijos(nodo, "Pago"):
        docs = [
            DoctoRelacionado(
                uuid=d.get("IdDocumento", "").upper(),
                imp_pagado=_dec(d.get("ImpPagado")),
                num_parcialidad=int(d.get("NumParcialidad", "1") or 1),
                saldo_anterior=_dec(d.get("ImpSaldoAnt")),
                saldo_insoluto=_dec(d.get("ImpSaldoInsoluto")),
                moneda=d.get("MonedaDR", ""),
                equivalencia=_dec(d.get("EquivalenciaDR") or "1"),
            )
            for d in _hijos(p, "DoctoRelacionado")
        ]
        pagos.append(Pago(
            fecha=_fecha(p.get("FechaPago")),
            forma_pago=p.get("FormaDePagoP", ""),
            moneda=p.get("MonedaP", "MXN"),
            tipo_cambio=_dec(p.get("TipoCambioP") or "1"),
            monto=_dec(p.get("Monto")),
            documentos=docs,
        ))
    # Pagos 2.0: el nodo Totales ya trae base e IVA en MXN, que es justo lo que se
    # necesita para IVA en flujo de efectivo y DIOT.
    totales_nodo = _hijo(nodo, "Totales")
    totales = {k: _dec(v) for k, v in (totales_nodo.attrib.items() if totales_nodo is not None else [])}
    return pagos, totales


def _leer_nomina(raiz: ET.Element) -> Nomina | None:
    nom = _descendiente(raiz, "Nomina")
    if nom is None:
        return None
    deducciones = _hijo(nom, "Deducciones")
    percepciones = _hijo(nom, "Percepciones")
    receptor = _hijo(nom, "Receptor")
    # <nomina12:Percepcion TipoPercepcion="003" Clave="..." Concepto="PTU" ImporteGravado="1200.00"
    #                      ImporteExento="3000.00"/>  (catálogo c_TipoPercepcion: 003 = PTU)
    ptu = [p for p in _hijos(percepciones, "Percepcion") if p.get("TipoPercepcion") == "003"]
    ptu_exento = sum((_dec(p.get("ImporteExento")) for p in ptu), CERO)
    return Nomina(
        fecha_pago=nom.get("FechaPago", ""),
        total_percepciones=_dec(nom.get("TotalPercepciones")),
        total_deducciones=_dec(nom.get("TotalDeducciones")),
        total_otros_pagos=_dec(nom.get("TotalOtrosPagos")),
        total_exento=_dec(percepciones.get("TotalExento")) if percepciones is not None else CERO,
        isr_retenido=_dec(deducciones.get("TotalImpuestosRetenidos")) if deducciones is not None else CERO,
        curp=receptor.get("Curp", "") if receptor is not None else "",
        num_empleado=receptor.get("NumEmpleado", "") if receptor is not None else "",
        ptu=sum((_dec(p.get("ImporteGravado")) for p in ptu), CERO) + ptu_exento,
        ptu_exento=ptu_exento,
    )


def leer_cfdi(origen: str | Path | bytes) -> CFDI:
    """Lee un CFDI desde una ruta o desde bytes del XML."""
    if isinstance(origen, bytes):
        raiz = _fromstring(origen)
        archivo = ""
    else:
        raiz = _parse(origen).getroot()
        archivo = str(origen)
    if _local(raiz.tag) != "Comprobante":
        raise ValueError(f"No es un CFDI (nodo raíz {_local(raiz.tag)!r})")

    g = raiz.get
    emisor = _hijo(raiz, "Emisor")
    receptor = _hijo(raiz, "Receptor")
    timbre = _descendiente(raiz, "TimbreFiscalDigital")
    traslados, retenciones = _leer_impuestos(raiz)
    pagos, pagos_totales = _leer_pagos(raiz)
    # CFDI 4.0 admite varios nodos CfdiRelacionados, cada uno con su TipoRelacion:
    #   <cfdi:CfdiRelacionados TipoRelacion="07"><cfdi:CfdiRelacionado UUID="..."/></cfdi:CfdiRelacionados>
    # En 3.3 sólo hay uno; el atributo va en el mismo lugar.
    relaciones = [
        (rel.get("TipoRelacion", ""), r.get("UUID", "").upper())
        for rel in _hijos(raiz, "CfdiRelacionados")
        for r in _hijos(rel, "CfdiRelacionado")
    ]
    relacionados = [u for _, u in relaciones]
    conceptos = [
        {
            "clave_prod_serv": c.get("ClaveProdServ", ""),
            "descripcion": c.get("Descripcion", ""),
            "cantidad": c.get("Cantidad", ""),
            "importe": c.get("Importe", ""),
            "objeto_imp": c.get("ObjetoImp", ""),
        }
        for c in _hijos(_hijo(raiz, "Conceptos"), "Concepto")
    ]
    return CFDI(
        version=g("Version", g("version", "")),
        uuid=(timbre.get("UUID", "") if timbre is not None else "").upper(),
        fecha=_fecha(g("Fecha")),
        fecha_timbrado=_fecha(timbre.get("FechaTimbrado")) if timbre is not None else None,
        serie=g("Serie", ""),
        folio=g("Folio", ""),
        tipo=g("TipoDeComprobante", ""),
        emisor_rfc=(emisor.get("Rfc", "") if emisor is not None else "").upper(),
        emisor_nombre=emisor.get("Nombre", "") if emisor is not None else "",
        emisor_regimen=emisor.get("RegimenFiscal", "") if emisor is not None else "",
        receptor_rfc=(receptor.get("Rfc", "") if receptor is not None else "").upper(),
        receptor_nombre=receptor.get("Nombre", "") if receptor is not None else "",
        uso_cfdi=receptor.get("UsoCFDI", "") if receptor is not None else "",
        metodo_pago=g("MetodoPago", ""),
        forma_pago=g("FormaPago", ""),
        moneda=g("Moneda", "MXN"),
        tipo_cambio=_dec(g("TipoCambio") or "1"),
        subtotal=_dec(g("SubTotal")),
        descuento=_dec(g("Descuento")),
        total=_dec(g("Total")),
        total_str=g("Total", "0"),
        traslados=traslados,
        retenciones=retenciones,
        pagos=pagos,
        pagos_totales=pagos_totales,
        nomina=_leer_nomina(raiz),
        conceptos=conceptos,
        relacionados=relacionados,
        relaciones=relaciones,
        archivo=archivo,
    )


def iterar_xml(carpeta: str | Path) -> Iterator[Path]:
    yield from sorted(p for p in Path(carpeta).rglob("*") if p.suffix.lower() == ".xml")


def leer_carpeta(carpeta: str | Path) -> tuple[list[CFDI], list[tuple[str, str]]]:
    """Lee todos los XML de una carpeta (recursivo).

    Devuelve ``(cfdis, errores)``. Los duplicados (mismo UUID, muy común cuando se
    mezclan descargas del portal y del web service) se descartan y se reportan.
    """
    cfdis: list[CFDI] = []
    errores: list[tuple[str, str]] = []
    vistos: set[str] = set()
    for ruta in iterar_xml(carpeta):
        try:
            c = leer_cfdi(ruta)
        except Exception as ex:  # noqa: BLE001 - se reporta cualquier XML ilegible sin detener el lote
            errores.append((str(ruta), f"XML inválido: {ex}"))
            continue
        if c.uuid and c.uuid in vistos:
            errores.append((str(ruta), f"UUID duplicado {c.uuid}"))
            continue
        vistos.add(c.uuid)
        cfdis.append(c)
    return cfdis, errores


def por_uuid(cfdis: Iterable[CFDI]) -> dict[str, CFDI]:
    return {c.uuid: c for c in cfdis if c.uuid}
