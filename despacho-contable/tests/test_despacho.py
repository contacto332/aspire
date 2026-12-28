import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from despacho import impuestos
from despacho.cfdi import leer_carpeta, leer_cfdi
from despacho.cierre import ConfigCliente, cierre_mensual
from despacho.clasificador import COBRO, GASTO, INGRESO, NC_EMITIDA, NOMINA, clasificar, saldos_ppd
from despacho.conciliacion import candidatos_desde_cfdi, conciliar, leer_estado_cuenta
from despacho.diot import generar_diot
from despacho.polizas import CATALOGO_BASE, balanza, generar_polizas
from despacho.reportes import escribir_csv, escribir_libro
from despacho.sat import cargar_lista_69b

from tests.fabrica import (
    CLIENTE, ESTADO_CUENTA_NOV_2026, LISTA_69B, PROV_69B, PROV_HONORARIOS, PROV_PAPELERIA,
    comprobante, escenario_noviembre_2026, pago,
)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        for nombre, contenido in escenario_noviembre_2026().items():
            ruta = self.dir / "xml" / nombre
            ruta.parent.mkdir(parents=True, exist_ok=True)
            ruta.write_bytes(contenido)
        (self.dir / "banco.csv").write_text(ESTADO_CUENTA_NOV_2026, encoding="utf-8")
        (self.dir / "69b.csv").write_text(LISTA_69B, encoding="latin-1")
        self.cfdis, self.errores = leer_carpeta(self.dir / "xml")
        self.lista = cargar_lista_69b(self.dir / "69b.csv")
        self.clas, self.alertas = clasificar(self.cfdis, CLIENTE, lista_69b=self.lista)

    def tearDown(self):
        self.tmp.cleanup()


class LecturaTests(Base):
    def test_lee_todos_los_tipos(self):
        self.assertEqual(self.errores, [])
        self.assertEqual(sorted(c.tipo for c in self.cfdis), ["E", "I", "I", "I", "I", "I", "N", "P"])

    def test_impuestos_y_retenciones(self):
        h = next(c for c in self.cfdis if c.emisor_rfc == PROV_HONORARIOS)
        self.assertEqual(h.iva_trasladado(), D("800.00"))
        self.assertEqual(h.retenido("001"), D("500.00"))
        self.assertEqual(h.retenido("002"), D("533.33"))
        self.assertEqual(h.total, D("4766.67"))

    def test_complemento_pago_y_nomina(self):
        p = next(c for c in self.cfdis if c.tipo == "P")
        self.assertEqual(p.pagos_totales["TotalTrasladosImpuestoIVA16"], D("1600.00"))
        self.assertEqual(p.pagos[0].documentos[0].saldo_insoluto, D("0.00"))
        n = next(c for c in self.cfdis if c.tipo == "N")
        self.assertEqual(n.nomina.isr_retenido, D("1000.00"))

    def test_duplicados_se_reportan(self):
        original = next((self.dir / "xml" / "emitidos").glob("A120.xml"))
        (self.dir / "xml" / "copia.xml").write_bytes(original.read_bytes())
        _, errores = leer_carpeta(self.dir / "xml")
        self.assertEqual(len(errores), 1)
        self.assertIn("duplicado", errores[0][1])

    def test_moneda_extranjera_se_convierte(self):
        _, x = comprobante(semilla="usd", tipo="I", fecha="2026-11-01T00:00:00", emisor=CLIENTE,
                           receptor="XEXX010101000", subtotal="100", moneda="USD", tipo_cambio="18.50")
        c = leer_cfdi(x)
        self.assertEqual(c.total_mxn, D("2146.00"))
        self.assertEqual(c.iva_trasladado(), D("296.00"))


class ClasificacionTests(Base):
    def test_categorias(self):
        cat = {k.categoria for k in self.clas}
        self.assertTrue({INGRESO, GASTO, NC_EMITIDA, COBRO, NOMINA} <= cat)

    def test_alertas(self):
        mensajes = [(a.nivel, a.rfc_contraparte, a.mensaje.split(":")[0]) for a in self.alertas]
        self.assertIn(("advertencia", PROV_PAPELERIA, "No deducible"), mensajes)
        self.assertIn(("error", PROV_69B, "Proveedor en lista 69-B"), mensajes)
        self.assertTrue(any(n == "error" and "PPD con forma de pago 03" in m
                            for n, _, m in [(a.nivel, a.rfc_contraparte, a.mensaje) for a in self.alertas]))

    def test_saldos_ppd(self):
        pendientes = saldos_ppd(self.clas)
        self.assertEqual([(f["rfc"], f["saldo"]) for f in pendientes], [(PROV_69B, D("2320.00"))])

    def test_cfdi_cancelado_se_excluye(self):
        h = next(c for c in self.cfdis if c.emisor_rfc == PROV_HONORARIOS)
        clas, _ = clasificar(self.cfdis, CLIENTE, cancelados={h.uuid})
        self.assertNotIn(h.uuid, [k.cfdi.uuid for k in clas])


class ImpuestosTests(Base):
    def test_iva_flujo_efectivo(self):
        r = impuestos.calcular_iva(self.clas, 2026, 11)
        # 160 (PUE) + 1600 (cobro PPD) - 16 (nota de crédito)
        self.assertEqual(r.iva_trasladado_cobrado, D("1744.00"))
        self.assertEqual(r.iva_acreditable_pagado, D("800.00"))
        self.assertEqual(r.iva_no_acreditable, D("480.00"))
        self.assertEqual(r.iva_a_cargo, D("944.00"))
        self.assertEqual(r.iva_retenido_a_terceros_por_enterar, D("533.33"))

    def test_saldo_a_favor_se_aplica(self):
        r = impuestos.calcular_iva(self.clas, 2026, 11, saldo_a_favor_anterior=D("1000"))
        self.assertEqual((r.saldo_a_favor_aplicado, r.iva_a_cargo), (D("944.00"), D("0.00")))

    def test_resico_pf(self):
        r = impuestos.isr_resico_pf(D("40000"), D("100"))
        self.assertEqual((r["tasa"], r["isr_causado"], r["isr_a_pagar"]), (D("0.0110"), D("440.00"), D("340.00")))

    def test_pm_provisional(self):
        r = impuestos.isr_pm_provisional(D("850900"), D("0.1250"), D("31500"))
        self.assertEqual(r["isr_a_pagar"], D("408.75"))

    def test_tarifa_pf(self):
        # Base mensual 10,000: 371.83 + (10,000 - 6,332.06) * 10.88% = 770.90
        self.assertEqual(impuestos.aplicar_tarifa(D("10000"), anio=2025), D("770.90"))
        # Mismo cálculo acumulado a 2 meses: límites y cuota ×2.
        self.assertEqual(impuestos.aplicar_tarifa(D("20000"), meses=2, anio=2025), D("1541.80"))


class DiotPolizasTests(Base):
    def test_diot(self):
        diot = {r.rfc: r for r in generar_diot(self.clas, 2026, 11)}
        self.assertEqual(set(diot), {PROV_HONORARIOS, PROV_PAPELERIA})  # el PPD sin pago no se declara
        h = diot[PROV_HONORARIOS]
        self.assertEqual((h.tipo_operacion, h.base_16, h.iva_16, h.iva_retenido), ("03", D("5000.00"), D("800.00"), D("533.33")))
        self.assertEqual(diot[PROV_PAPELERIA].iva_no_acreditable, D("480.00"))

    def test_polizas_cuadradas_y_balanza(self):
        polizas = generar_polizas(self.clas)
        self.assertTrue(polizas)
        self.assertTrue(all(p.diferencia == 0 for p in polizas))
        filas = balanza(polizas, CATALOGO_BASE)
        self.assertEqual(sum(f["debe"] for f in filas), sum(f["haber"] for f in filas))


class RegresionTests(Base):
    def _con_pago_a_69b(self):
        """Agrega el pago en diciembre de la factura PPD del proveedor 69-B."""
        factura = next(c for c in self.cfdis if c.emisor_rfc == PROV_69B)
        _, x = pago(semilla="pago69b", fecha="2026-12-05T10:00:00", emisor=PROV_69B, receptor=CLIENTE,
                    uuid_factura=factura.uuid, monto="2320.00", base16="2000.00", iva16="320.00")
        cfdis = [*self.cfdis, leer_cfdi(x)]
        return clasificar(cfdis, CLIENTE, lista_69b=self.lista)[0]

    def test_iva_de_complemento_que_paga_factura_no_deducible_no_se_acredita(self):
        r = impuestos.calcular_iva(self._con_pago_a_69b(), 2026, 12)
        self.assertEqual((r.iva_acreditable_pagado, r.iva_no_acreditable), (D("0.00"), D("320.00")))

    def test_complemento_hereda_no_deducibilidad_aunque_el_proveedor_no_este_en_69b(self):
        # Sin lista 69-B la factura PPD es deducible; si el mismo pago liquidara una factura
        # en efectivo no deducible, la fracción se calcula por importe pagado.
        factura = next(c for c in self.cfdis if c.emisor_rfc == PROV_PAPELERIA)
        _, x = pago(semilla="pago-efectivo", fecha="2026-12-05T10:00:00", emisor=PROV_PAPELERIA, receptor=CLIENTE,
                    uuid_factura=factura.uuid, monto="3480.00", base16="3000.00", iva16="480.00")
        clas, _ = clasificar([*self.cfdis, leer_cfdi(x)], CLIENTE)
        k = next(k for k in clas if k.categoria == "pago_efectuado")
        self.assertEqual(k.fraccion_no_deducible, D("1"))

    def test_polizas_con_complemento_no_deducible_cuadran(self):
        polizas = generar_polizas(self._con_pago_a_69b())
        self.assertTrue(all(p.diferencia == 0 for p in polizas))
        movs = {m.cuenta: m for p in polizas if p.concepto.startswith("Pago a proveedor") for m in p.movimientos}
        self.assertEqual(movs["gastos_no_deducibles"].cargo, D("320.00"))

    def test_iva_de_gasto_pue_no_deducible_va_a_gasto(self):
        polizas = generar_polizas(self.clas)
        papeleria = next(p for p in polizas if PROV_PAPELERIA in p.concepto)
        cuentas = {m.cuenta for m in papeleria.movimientos}
        self.assertIn("gastos_no_deducibles", cuentas)
        self.assertNotIn("iva_acreditable_pagado", cuentas)

    def test_ieps_cuadra_polizas(self):
        _, venta = comprobante(semilla="ieps-v", tipo="I", fecha="2026-11-03T10:00:00", emisor=CLIENTE,
                               receptor=PROV_PAPELERIA, subtotal="1000", ieps="80")
        _, compra = comprobante(semilla="ieps-c", tipo="I", fecha="2026-11-03T10:00:00", emisor=PROV_PAPELERIA,
                                receptor=CLIENTE, subtotal="500", ieps="40")
        clas, _ = clasificar([leer_cfdi(venta), leer_cfdi(compra)], CLIENTE)
        polizas = generar_polizas(clas)
        self.assertEqual([p.diferencia for p in polizas], [D("0"), D("0")])

    def test_textos_que_parecen_formula_no_se_ejecutan(self):
        filas = [{"nombre": "=HYPERLINK(\"http://x\")", "importe": D("-1.00")}]
        csv_ruta = escribir_csv(filas, self.dir / "f.csv")
        self.assertIn("'=HYPERLINK", csv_ruta.read_text(encoding="utf-8-sig"))
        (xlsx,) = escribir_libro({"H": filas}, self.dir / "f.xlsx")
        if xlsx.suffix == ".xlsx":
            from openpyxl import load_workbook
            celda = load_workbook(xlsx)["H"]["A2"]
            self.assertEqual((celda.value, celda.data_type), ("=HYPERLINK(\"http://x\")", "s"))


class ConciliacionTests(Base):
    def test_conciliacion(self):
        movs = leer_estado_cuenta(self.dir / "banco.csv")
        noviembre = [k for k in self.clas if k.cfdi.fecha.month == 11]
        r = conciliar(movs, candidatos_desde_cfdi(noviembre))
        self.assertEqual(len(r["conciliados"]), 5)
        self.assertEqual([m.descripcion for m in r["movimientos_sin_cfdi"]], ["COMISION POR MANEJO DE CUENTA"])


class CierreTests(Base):
    def test_cierre_genera_archivos(self):
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), estado_cuenta=str(self.dir / "banco.csv"),
                            coeficiente_utilidad="0.1250", ingresos_acumulados_previos="850000",
                            pagos_provisionales_previos="31500")
        r = cierre_mensual(cfg, 2026, 11, self.dir / "salida", self.lista)
        self.assertEqual((r["iva_a_cargo"], r["isr_a_pagar"], r["polizas_descuadradas"]), (D("944.00"), D("408.75"), 0))
        carpeta = self.dir / "salida" / CLIENTE / "2026-11"
        self.assertTrue((carpeta / f"{CLIENTE}202611BN.xml").exists())
        self.assertTrue((carpeta / f"{CLIENTE}202611CT.xml").exists())
        self.assertTrue(all(Path(a).exists() for a in r["archivos"]))


if __name__ == "__main__":
    unittest.main()
