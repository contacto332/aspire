"""Generador de CFDI 4.0 sintéticos para pruebas y ejemplos (NO son comprobantes reales, no están sellados)."""

from __future__ import annotations

import uuid as _uuid
from decimal import Decimal

NS = 'xmlns:cfdi="http://www.sat.gob.mx/cfd/4" xmlns:tfd="http://www.sat.gob.mx/TimbreFiscalDigital"'


def _u(semilla: str) -> str:
    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, semilla)).upper()


def _imp(iva: Decimal, base: Decimal, ret_isr=Decimal(0), ret_iva=Decimal(0), tasa="0.160000",
         ieps=Decimal(0)) -> str:
    ret = ""
    if ret_isr or ret_iva:
        partes = []
        if ret_isr:
            partes.append(f'<cfdi:Retencion Impuesto="001" Importe="{ret_isr:.2f}"/>')
        if ret_iva:
            partes.append(f'<cfdi:Retencion Impuesto="002" Importe="{ret_iva:.2f}"/>')
        ret = f'<cfdi:Retenciones>{"".join(partes)}</cfdi:Retenciones>'
    t_ieps = (f'<cfdi:Traslado Base="{base:.2f}" Impuesto="003" TipoFactor="Cuota" TasaOCuota="1.000000" '
              f'Importe="{ieps:.2f}"/>' if ieps else "")
    return (f'<cfdi:Impuestos TotalImpuestosTrasladados="{iva + ieps:.2f}">{ret}<cfdi:Traslados>'
            f'<cfdi:Traslado Base="{base:.2f}" Impuesto="002" TipoFactor="Tasa" TasaOCuota="{tasa}" Importe="{iva:.2f}"/>'
            f'{t_ieps}</cfdi:Traslados></cfdi:Impuestos>')


def comprobante(*, semilla: str, tipo: str, fecha: str, emisor: str, receptor: str, subtotal: str,
                metodo="PUE", forma="03", uso="G03", tasa="0.16", ret_isr="0", ret_iva="0",
                nombre_emisor="EMISOR", nombre_receptor="RECEPTOR", folio="1", moneda="MXN",
                tipo_cambio="1", relacionado: str | None = None, ieps="0", descripcion="Servicio",
                tipo_relacion="01", exento=False, no_objeto=False) -> tuple[str, bytes]:
    """``exento``: el concepto lleva IVA con TipoFactor "Exento" en vez de tasa.

    ``no_objeto``: el concepto lleva ObjetoImp="01" y el comprobante no trae nodo de impuestos,
    como un donativo o una cuota de asociado.
    """
    sub = Decimal(subtotal)
    tasa = "0" if exento or no_objeto else tasa
    imp_ieps = Decimal(ieps)
    iva = (sub * Decimal(tasa)).quantize(Decimal("0.01"))
    r_isr, r_iva = Decimal(ret_isr), Decimal(ret_iva)
    total = sub + iva + imp_ieps - r_isr - r_iva
    impuestos = _imp(iva, sub, r_isr, r_iva, f"{Decimal(tasa):.6f}", imp_ieps)
    if exento:
        impuestos = impuestos.replace('TipoFactor="Tasa" TasaOCuota="0.000000" Importe="0.00"', 'TipoFactor="Exento"')
    objeto_imp = "02"
    if no_objeto:
        impuestos, objeto_imp = "", "01"
    u = _u(semilla)
    rel = (f'<cfdi:CfdiRelacionados TipoRelacion="{tipo_relacion}"><cfdi:CfdiRelacionado UUID="{relacionado}"/>'
           f'</cfdi:CfdiRelacionados>'
           if relacionado else "")
    tc = f' TipoCambio="{tipo_cambio}"' if moneda != "MXN" else ""
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><cfdi:Comprobante {NS} Version="4.0" Serie="A" Folio="{folio}" '
           f'Fecha="{fecha}" FormaPago="{forma}" SubTotal="{sub:.2f}" Moneda="{moneda}"{tc} Total="{total:.2f}" '
           f'TipoDeComprobante="{tipo}" Exportacion="01" MetodoPago="{metodo}" LugarExpedicion="64000">{rel}'
           f'<cfdi:Emisor Rfc="{emisor}" Nombre="{nombre_emisor}" RegimenFiscal="601"/>'
           f'<cfdi:Receptor Rfc="{receptor}" Nombre="{nombre_receptor}" DomicilioFiscalReceptor="64000" '
           f'RegimenFiscalReceptor="601" UsoCFDI="{uso}"/>'
           f'<cfdi:Conceptos><cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="E48" '
           f'Descripcion="{descripcion}" ValorUnitario="{sub:.2f}" Importe="{sub:.2f}" ObjetoImp="{objeto_imp}"/>'
           f'</cfdi:Conceptos>'
           f'{impuestos}'
           f'<cfdi:Complemento><tfd:TimbreFiscalDigital Version="1.1" UUID="{u}" FechaTimbrado="{fecha}"/>'
           f'</cfdi:Complemento></cfdi:Comprobante>')
    return u, xml.encode("utf-8")


def pago(*, semilla: str, fecha: str, emisor: str, receptor: str, uuid_factura: str, monto: str,
         base16: str, iva16: str, saldo_anterior: str | None = None,
         fecha_segundo_pago: str | None = None, base_exenta: str | None = None) -> tuple[str, bytes]:
    """``fecha_segundo_pago`` agrega otro nodo Pago igual con esa fecha (REP mal emitido)."""
    u = _u(semilla)
    ant = Decimal(saldo_anterior or monto)
    doc = (f'<pago20:DoctoRelacionado IdDocumento="{uuid_factura}" MonedaDR="MXN" EquivalenciaDR="1" '
           f'NumParcialidad="1" ImpSaldoAnt="{ant:.2f}" ImpPagado="{monto}" '
           f'ImpSaldoInsoluto="{ant - Decimal(monto):.2f}" ObjetoImpDR="02"/>')
    nodos = "".join(
        f'<pago20:Pago FechaPago="{f}" FormaDePagoP="03" MonedaP="MXN" TipoCambioP="1" Monto="{monto}">{doc}'
        f'</pago20:Pago>'
        for f in [fecha] + ([fecha_segundo_pago] if fecha_segundo_pago else [])
    )
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><cfdi:Comprobante {NS} '
           f'xmlns:pago20="http://www.sat.gob.mx/Pagos20" Version="4.0" Serie="P" Folio="1" Fecha="{fecha}" '
           f'SubTotal="0" Moneda="XXX" Total="0" TipoDeComprobante="P" Exportacion="01" LugarExpedicion="64000">'
           f'<cfdi:Emisor Rfc="{emisor}" Nombre="EMISOR" RegimenFiscal="601"/>'
           f'<cfdi:Receptor Rfc="{receptor}" Nombre="RECEPTOR" DomicilioFiscalReceptor="64000" '
           f'RegimenFiscalReceptor="601" UsoCFDI="CP01"/>'
           f'<cfdi:Conceptos><cfdi:Concepto ClaveProdServ="84111506" Cantidad="1" ClaveUnidad="ACT" '
           f'Descripcion="Pago" ValorUnitario="0" Importe="0" ObjetoImp="01"/></cfdi:Conceptos>'
           f'<cfdi:Complemento><pago20:Pagos Version="2.0">'
           f'<pago20:Totales TotalTrasladosBaseIVA16="{base16}" TotalTrasladosImpuestoIVA16="{iva16}" '
           f'{f"""TotalTrasladosBaseIVAExento="{base_exenta}" """ if base_exenta else ""}'
           f'MontoTotalPagos="{monto}"/>'
           f'{nodos}</pago20:Pagos>'
           f'<tfd:TimbreFiscalDigital Version="1.1" UUID="{u}" FechaTimbrado="{fecha}"/>'
           f'</cfdi:Complemento></cfdi:Comprobante>')
    return u, xml.encode("utf-8")


def nomina(*, semilla: str, fecha: str, emisor: str, empleado_rfc: str, percepciones: str,
           isr: str, otras_deducciones: str, exento: str = "0",
           fecha_pago: str | None = None, ptu: str = "0", ptu_exento: str = "0") -> tuple[str, bytes]:
    """``ptu``: parte de ``percepciones`` que es PTU (percepción 003); ``ptu_exento``, su parte exenta."""
    u = _u(semilla)
    p, i, o = Decimal(percepciones), Decimal(isr), Decimal(otras_deducciones)
    ded = i + o
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><cfdi:Comprobante {NS} '
           f'xmlns:nomina12="http://www.sat.gob.mx/nomina12" Version="4.0" Fecha="{fecha}" SubTotal="{p:.2f}" '
           f'Descuento="{ded:.2f}" Moneda="MXN" Total="{p - ded:.2f}" TipoDeComprobante="N" Exportacion="01" '
           f'MetodoPago="PUE" LugarExpedicion="64000">'
           f'<cfdi:Emisor Rfc="{emisor}" Nombre="EMISOR" RegimenFiscal="601"/>'
           f'<cfdi:Receptor Rfc="{empleado_rfc}" Nombre="EMPLEADO" DomicilioFiscalReceptor="64000" '
           f'RegimenFiscalReceptor="605" UsoCFDI="CN01"/>'
           f'<cfdi:Conceptos><cfdi:Concepto ClaveProdServ="84111505" Cantidad="1" ClaveUnidad="ACT" '
           f'Descripcion="Pago de nómina" ValorUnitario="{p:.2f}" Importe="{p:.2f}" Descuento="{ded:.2f}" '
           f'ObjetoImp="01"/></cfdi:Conceptos>'
           f'<cfdi:Complemento><nomina12:Nomina Version="1.2" TipoNomina="O" FechaPago="{fecha_pago or fecha[:10]}" '
           f'TotalPercepciones="{p:.2f}" TotalDeducciones="{ded:.2f}">'
           f'<nomina12:Receptor Curp="XEXX010101HNEXXXA4" NumEmpleado="1"/>'
           f'<nomina12:Percepciones TotalGravado="{p - Decimal(exento):.2f}" TotalExento="{Decimal(exento):.2f}">'
           + (f'<nomina12:Percepcion TipoPercepcion="003" Clave="003" Concepto="PTU" '
              f'ImporteGravado="{Decimal(ptu) - Decimal(ptu_exento):.2f}" ImporteExento="{Decimal(ptu_exento):.2f}"/>'
              if Decimal(ptu) else '')
           + '</nomina12:Percepciones>'
           f'<nomina12:Deducciones TotalOtrasDeducciones="{o:.2f}" TotalImpuestosRetenidos="{i:.2f}"/>'
           f'</nomina12:Nomina><tfd:TimbreFiscalDigital Version="1.1" UUID="{u}" FechaTimbrado="{fecha}"/>'
           f'</cfdi:Complemento></cfdi:Comprobante>')
    return u, xml.encode("utf-8")


CLIENTE = "EKU9003173C9"     # RFC de pruebas publicado por el SAT
CLIENTE_A = "CACX7605101P8"  # RFC de pruebas
PROV_HONORARIOS = "XOJI740919U48"
PROV_PAPELERIA = "AAA010101AAA"
PROV_69B = "EFO120101AB1"     # RFC ficticio usado como "EFO definitivo" en el ejemplo


def escenario_noviembre_2026() -> dict[str, bytes]:
    """Mes completo de un cliente persona moral, con casos que deben generar alertas."""
    archivos = {}
    u_ppd, x = comprobante(semilla="ppd", tipo="I", fecha="2026-10-20T09:00:00", emisor=CLIENTE, receptor=CLIENTE_A,
                           subtotal="10000", metodo="PPD", forma="99", folio="99")
    archivos["emitidos/A99_ppd_octubre.xml"] = x
    _, archivos["emitidos/A120.xml"] = comprobante(semilla="i1", tipo="I", fecha="2026-11-05T10:00:00",
                                                   emisor=CLIENTE, receptor=CLIENTE_A, subtotal="1000", folio="120")
    _, archivos["emitidos/P1_pago_A99.xml"] = pago(semilla="p1", fecha="2026-11-10T12:00:00", emisor=CLIENTE,
                                                   receptor=CLIENTE_A, uuid_factura=u_ppd, monto="11600.00",
                                                   base16="10000.00", iva16="1600.00")
    _, archivos["emitidos/A121_nc.xml"] = comprobante(semilla="nc", tipo="E", fecha="2026-11-20T10:00:00",
                                                      emisor=CLIENTE, receptor=CLIENTE_A, subtotal="100",
                                                      folio="121", uso="G02")
    _, archivos["emitidos/nomina_1.xml"] = nomina(semilla="n1", fecha="2026-11-15T08:00:00", emisor=CLIENTE,
                                                  empleado_rfc="PEMJ800101AB1", percepciones="10000",
                                                  isr="1000", otras_deducciones="200")
    _, archivos["recibidos/honorarios.xml"] = comprobante(
        semilla="h1", tipo="I", fecha="2026-11-12T10:00:00", emisor=PROV_HONORARIOS, receptor=CLIENTE,
        subtotal="5000", ret_isr="500", ret_iva="533.33", nombre_emisor="CONTADOR EXTERNO")
    _, archivos["recibidos/papeleria_efectivo.xml"] = comprobante(
        semilla="e1", tipo="I", fecha="2026-11-08T10:00:00", emisor=PROV_PAPELERIA, receptor=CLIENTE,
        subtotal="3000", forma="01", nombre_emisor="PAPELERIA")
    _, archivos["recibidos/proveedor_69b.xml"] = comprobante(
        semilla="b1", tipo="I", fecha="2026-11-18T10:00:00", emisor=PROV_69B, receptor=CLIENTE,
        subtotal="2000", metodo="PPD", forma="03", nombre_emisor="EMPRESA FACTURERA")
    return archivos


ESTADO_CUENTA_NOV_2026 = """Fecha,Descripcion,Cargo,Abono
05/11/2026,SPEI RECIBIDO CACX7605101P8 FACT A120,,"1,160.00"
08/11/2026,PAGO PAPELERIA EFECTIVO,"3,480.00",
10/11/2026,SPEI RECIBIDO CACX7605101P8,,"11,600.00"
12/11/2026,SPEI ENVIADO XOJI740919U48 HONORARIOS,"4,766.67",
15/11/2026,DISPERSION NOMINA,"8,800.00",
30/11/2026,COMISION POR MANEJO DE CUENTA,250.00,
"""

LISTA_69B = """INFORMACION ACTUALIZADA AL 30 DE NOVIEMBRE DE 2026 (archivo de ejemplo, no oficial)
No,RFC,Nombre del Contribuyente,Situacion del contribuyente
1,EFO120101AB1,"EMPRESA FACTURERA, S.A. DE C.V.",Definitivo
2,DES010101AAA,"DESVIRTUADA, S.A.",Desvirtuado
"""
