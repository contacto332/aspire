import json
import xml.etree.ElementTree as ET
from decimal import Decimal as D

from despacho.catalogo import ErrorCierre, catalogo_vigente
from despacho.cierre import ConfigCliente, cierre_anual, cierre_lote, cierre_mensual
from despacho.cli import main

from tests.fabrica import CLIENTE, PROV_HONORARIOS, comprobante
from tests.test_despacho import Base

RENTA = ["601-45", "Arrendamiento", "601.45", "D"]


class CierresBase(Base):
    def _json(self, nombre, datos):
        ruta = self.dir / nombre
        ruta.write_text(json.dumps(datos), encoding="utf-8")
        return str(ruta)

    def _cfg(self, **extra):
        return ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), **extra)

    def _mes(self, anio, mes, **extra):
        return cierre_mensual(self._cfg(**extra), anio, mes, self.dir / "salida")

    def _saldos(self, periodo):
        ruta = self.dir / "salida" / CLIENTE / periodo / "saldos_finales.json"
        return {k: D(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}

    def _balanza_xml(self, periodo):
        ruta = self.dir / "salida" / CLIENTE / periodo / f"{CLIENTE}{periodo.replace('-', '')}BN.xml"
        return {c.get("NumCta"): c.attrib for c in ET.parse(ruta).getroot()}

    def _factura(self, nombre, **extra):
        _, x = comprobante(semilla=nombre, tipo="I", **extra)
        (self.dir / "xml" / f"{nombre}.xml").write_bytes(x)


class CierreIvaTests(CierresBase):
    def test_iva_a_cargo_pasa_a_iva_por_pagar(self):
        r = self._mes(2026, 11)
        s = self._saldos("2026-11")
        self.assertEqual(s["iva_por_pagar"], r["iva_a_cargo"])
        self.assertEqual((s["iva_trasladado_cobrado"], s["iva_acreditable_pagado"]), (D("0"), D("0")))

    def test_saldo_a_favor_se_arrastra_y_se_aplica_solo(self):
        self._factura("compra", fecha="2026-12-02T10:00:00", emisor=PROV_HONORARIOS, receptor=CLIENTE, subtotal="1000")
        self._factura("venta", fecha="2027-01-05T10:00:00", emisor=CLIENTE, receptor=PROV_HONORARIOS, subtotal="1500")
        self.assertEqual(self._mes(2026, 12)["iva_saldo_a_favor"], D("160.00"))
        self.assertEqual(self._mes(2027, 1)["iva_a_cargo"], D("80.00"))  # 240 - 160
        s = self._saldos("2027-01")
        self.assertEqual((s["iva_a_favor"], s["iva_por_pagar"]), (D("0"), D("80.00")))

    def test_saldo_de_configuracion_solo_abre_el_primer_mes(self):
        self._mes(2026, 11, saldo_iva_a_favor="1000")
        self.assertEqual(self._saldos("2026-11")["iva_a_favor"], D("56.00"))
        r = self._mes(2026, 12, saldo_iva_a_favor="1000")
        self.assertEqual(self._saldos("2026-12")["iva_a_favor"], D("56.00"))
        self.assertTrue(any("saldo_iva_a_favor" in a for a in r["avisos"]))

    def test_pago_manual_salda_el_iva_por_pagar(self):
        manual = self._json("m.json", [{"fecha": "2026-12-17", "tipo": "E", "concepto": "Pago IVA", "movimientos": [
            {"cuenta": "iva_por_pagar", "cargo": "944.00"}, {"cuenta": "bancos", "abono": "944.00"}]}])
        # Sin lista 69-B el resultado de IVA es el mismo: esa factura es PPD y no se ha pagado.
        self._mes(2026, 11, polizas_manuales=manual)
        self._mes(2026, 12, polizas_manuales=manual)
        self.assertEqual(self._saldos("2026-12")["iva_por_pagar"], D("0"))

    def test_poliza_manual_descuadrada_se_rechaza(self):
        manual = self._json("m.json", [{"fecha": "2026-11-17", "concepto": "X", "movimientos": [
            {"cuenta": "bancos", "cargo": "1"}]}])
        with self.assertRaisesRegex(ErrorCierre, "no cuadra"):
            self._mes(2026, 11, polizas_manuales=manual)


class CierreAnualTests(CierresBase):
    def _ajuste(self):
        return self._json("m.json", [{"fecha": "2026-12-31", "ajuste_anual": True, "concepto": "Provisión",
                                      "movimientos": [{"cuenta": "gastos_generales", "cargo": "100"},
                                                      {"cuenta": "acreedores", "abono": "100"}]}])

    def test_cancela_resultados_y_abre_enero(self):
        self._mes(2026, 11)
        self._mes(2026, 12)
        dic = self._saldos("2026-12")
        perdida = (dic["gastos_generales"] + dic["gastos_no_deducibles"] + dic["sueldos"]
                   + dic["devoluciones_ventas"] - dic["ventas"] + 100)
        r = cierre_anual(self._cfg(polizas_manuales=self._ajuste()), 2026, self.dir / "salida")
        self.assertEqual(r["utilidad_contable"], -perdida)
        s = self._saldos("2026-13")
        for clave in ("ventas", "devoluciones_ventas", "gastos_generales", "gastos_no_deducibles", "sueldos",
                      "resultado_ejercicio"):
            self.assertEqual(s[clave], D("0"), clave)
        self.assertEqual(s["perdidas_anteriores"], perdida)
        self.assertEqual(s["bancos"], dic["bancos"])
        # La balanza 13 lleva el ajuste, pero no la cancelación de resultados.
        self.assertEqual(D(self._balanza_xml("2026-13")["601-84"]["SaldoFin"]), dic["gastos_generales"] + 100)
        self._mes(2027, 1)
        enero = self._balanza_xml("2027-01")
        self.assertEqual((D(enero["601-84"]["SaldoIni"]), D(enero["304-02"]["SaldoIni"])), (D("0"), perdida))
        # 304 es acreedora: una pérdida acumulada la deja en negativo.
        self.assertEqual(D(enero["304"]["SaldoFin"]), -perdida)

    def test_utilidad_va_a_utilidades_anteriores(self):
        self._factura("grande", fecha="2026-12-02T10:00:00", emisor=CLIENTE, receptor=PROV_HONORARIOS, subtotal="90000")
        self._mes(2026, 12)
        r = cierre_anual(self._cfg(), 2026, self.dir / "salida")
        self.assertEqual((r["utilidad_contable"], self._saldos("2026-13")["utilidades_anteriores"]),
                         (D("90000.00"), D("90000.00")))

    def test_enero_sin_cierre_anual_usa_uno_provisional_y_avisa(self):
        self._mes(2026, 11)
        self._mes(2026, 12)
        r = self._mes(2027, 1)
        self.assertEqual(self._saldos("2027-01")["ventas"], D("0"))
        self.assertTrue(any("provisional" in a for a in r["avisos"]))

    def test_exige_diciembre(self):
        with self.assertRaisesRegex(ErrorCierre, "diciembre"):
            cierre_anual(self._cfg(), 2026, self.dir / "salida")

    def test_lote_mes_13_y_cli(self):
        cartera = self._json("cartera.json", {"clientes": [{"rfc": CLIENTE, "carpeta_xml": "xml"}]})
        self.assertNotIn("error", cierre_lote(cartera, 2026, 12)[0])
        self.assertEqual(cierre_lote(cartera, 2026, 13)[0]["periodo"], "2026-13")
        self.assertEqual(main(["cierre-anual", "--rfc", CLIENTE, "--anio", "2020",
                               "--salida", str(self.dir / "salida")]), 1)


class CambiosDeCuentasTests(CierresBase):
    def test_cambio_con_vigencia_respeta_meses_anteriores(self):
        cat = self._json("c.json", {"_cambios": [
            {"desde": "2026-12", "clave": "bancos", "cuenta": ["102-05", "BBVA", "102.01", "D"]}]})
        self._mes(2026, 11, catalogo=cat)
        self._mes(2026, 12, catalogo=cat)
        nov, dic = self._balanza_xml("2026-11"), self._balanza_xml("2026-12")
        self.assertNotIn("102-05", nov)
        self.assertEqual(nov["102-01"]["SaldoFin"], dic["102-05"]["SaldoIni"])

    def test_cuenta_reemplazada_traspasa_su_saldo(self):
        cat = self._json("c.json", {"renta": RENTA, "_cambios": [
            {"desde": "2026-12", "clave": "renta", "reemplazada_por": "gastos_generales"}]})
        extra = {"catalogo": cat, "cuentas_por_proveedor": {PROV_HONORARIOS: "renta"}}
        self._factura("dic", fecha="2026-12-03T10:00:00", emisor=PROV_HONORARIOS, receptor=CLIENTE, subtotal="300")
        self._mes(2026, 11, **extra)
        nov = self._saldos("2026-11")
        self.assertEqual(nov["renta"], D("5000.00"))
        self._mes(2026, 12, **extra)
        dic = self._saldos("2026-12")
        self.assertEqual((dic["renta"], dic["gastos_generales"]), (D("0"), nov["gastos_generales"] + 5300))
        self._mes(2027, 1, **extra)
        self.assertNotIn("renta", self._saldos("2027-01"))

    def test_quitar_cuenta_con_saldo_explica_que_hacer(self):
        cat = self._json("c.json", {"renta": RENTA})
        self._mes(2026, 11, catalogo=cat, cuentas_por_proveedor={PROV_HONORARIOS: "renta"})
        with self.assertRaisesRegex(ErrorCierre, "'renta' tiene saldo 5000.00.*reemplazada_por"):
            self._mes(2026, 12)
        self.assertFalse((self.dir / "salida" / CLIENTE / "2026-12").exists())

    def test_proveedor_con_cuenta_inexistente(self):
        with self.assertRaisesRegex(ErrorCierre, f"{PROV_HONORARIOS} usa 'renta'"):
            self._mes(2026, 11, cuentas_por_proveedor={PROV_HONORARIOS: "renta"})

    def test_cambio_de_naturaleza_con_saldo(self):
        self._mes(2026, 11)
        cat = self._json("c.json", {"bancos": ["102-01", "Bancos", "102.01", "A"]})
        with self.assertRaisesRegex(ErrorCierre, "naturaleza"):
            self._mes(2026, 12, catalogo=cat)

    def test_numero_repetido_y_datos_invalidos(self):
        cat = self._json("c.json", {"otra": ["102-01", "Otra", "102.01", "D"], "mala": ["1", "x", "abc", "Z"]})
        with self.assertRaises(ErrorCierre) as e:
            catalogo_vigente(cat)
        for texto in ("102-01 está repetido", "código agrupador 'abc'", "naturaleza"):
            self.assertIn(texto, str(e.exception))

    def test_recalcular_avisa_solo_si_cambian_los_saldos(self):
        self._mes(2026, 11)
        self._mes(2026, 12)
        self.assertFalse(any("vuelve a correr" in a for a in self._mes(2026, 11)["avisos"]))
        self._factura("tardia", fecha="2026-11-25T10:00:00", emisor=PROV_HONORARIOS, receptor=CLIENTE, subtotal="50")
        self.assertTrue(any("2026-12" in a for a in self._mes(2026, 11)["avisos"]))

    def test_saldos_iniciales(self):
        self._mes(2026, 12, saldos_iniciales=self._json("s.json", {"bancos": "500", "proveedores": "500"}))
        self.assertEqual(self._saldos("2026-12")["bancos"], D("500"))
