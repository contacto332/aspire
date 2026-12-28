"""Criterios que definió el despacho: tarifa por ejercicio, proporción de IVA, anticipos de
clientes, y nómina e inversiones en el ISR de personas físicas."""

import json
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path

from despacho import impuestos
from despacho.catalogo import ErrorCierre
from despacho.cfdi import leer_cfdi
from despacho.cierre import ConfigCliente, cierre_mensual, ingresos_facturados
from despacho.clasificador import clasificar
from despacho.diot import generar_diot, renglon_a_campos
from despacho.inversiones import deduccion_inversiones, facturas_sin_registrar
from despacho.polizas import generar_polizas

from tests.fabrica import CLIENTE, CLIENTE_A, PROV_PAPELERIA, comprobante, nomina, pago

PROV = PROV_PAPELERIA


def _clas(*xmls):
    return clasificar([leer_cfdi(x) for _, x in xmls], CLIENTE)[0]


def _venta(semilla, subtotal, **extra):
    return comprobante(**{"semilla": semilla, "tipo": "I", "fecha": "2026-11-05T10:00:00", "emisor": CLIENTE,
                          "receptor": CLIENTE_A, "subtotal": subtotal, **extra})


def _compra(semilla, subtotal, **extra):
    return comprobante(**{"semilla": semilla, "tipo": "I", "fecha": "2026-11-06T10:00:00", "emisor": PROV,
                          "receptor": CLIENTE, "subtotal": subtotal, **extra})


def _movimientos(p):
    return sorted((m.cuenta, m.cargo, m.abono) for m in p.movimientos)


class TarifaTests(unittest.TestCase):
    def test_cada_ejercicio_usa_su_tarifa(self):
        # 2023 a 2025: 371.83 + (10,000 - 6,332.06) x 10.88%; 2026: 420.95 + (10,000 - 7,168.52) x 10.88%
        for anio, esperado in ((2023, "770.90"), (2025, "770.90"), (2026, "729.02")):
            self.assertEqual(impuestos.aplicar_tarifa(D("10000"), anio=anio), D(esperado), anio)

    def test_tarifas_son_continuas(self):
        # La cuota fija de cada renglón es el impuesto acumulado hasta el renglón anterior.
        for anio in (2025, 2026):
            t = impuestos.cargar_tarifa(anio)
            self.assertEqual(len(t), 11)
            for (li, cuota, pct), (li2, cuota2, _) in zip(t, t[1:], strict=False):
                self.assertAlmostEqual(cuota + (li2 - li) * pct, cuota2, delta=D("0.02"))

    def test_ejercicio_sin_tarifa(self):
        self.assertEqual(impuestos.cargar_tarifa(2027), impuestos.cargar_tarifa(2026))
        self.assertIn("2027", impuestos.aviso_tarifa(2027))
        self.assertEqual(impuestos.aviso_tarifa(2026), "")
        with self.assertRaises(ValueError):
            impuestos.cargar_tarifa(2022)


class ProporcionIvaTests(unittest.TestCase):
    def test_sin_ingresos_exentos_no_hay_proporcion(self):
        r = impuestos.calcular_iva(_clas(_venta("a", "1000"), _venta("b", "1000", tasa="0"), _compra("c", "500")),
                                   2026, 11)
        self.assertIsNone(r.proporcion_acreditamiento)
        self.assertEqual((r.iva_acreditable_pagado, r.iva_no_acreditable_proporcion), (D("80.00"), D("0.00")))

    def test_con_exentos_la_tasa_cero_cuenta_como_gravada(self):
        clas = _clas(_venta("a", "5000"), _venta("b", "1000", tasa="0"), _venta("e", "4000", exento=True),
                     _compra("c", "10000"))
        r = impuestos.calcular_iva(clas, 2026, 11)
        self.assertEqual(r.proporcion_acreditamiento, D("0.6000"))
        self.assertEqual((r.iva_acreditable_pagado, r.iva_no_acreditable_proporcion), (D("960.00"), D("640.00")))
        self.assertEqual(r.iva_saldo_a_favor, D("160.00"))
        # Otro mes sin ingresos exentos no se ve afectado.
        self.assertIsNone(impuestos.calcular_iva(clas, 2026, 12).proporcion_acreditamiento)

    def test_exento_cobrado_con_complemento(self):
        f = _venta("ppd", "10000", metodo="PPD", forma="99", exento=True)
        p = pago(semilla="p", fecha="2026-11-20T10:00:00", emisor=CLIENTE, receptor=CLIENTE_A, uuid_factura=f[0],
                 monto="10000.00", base16="0", iva16="0", base_exenta="10000.00")
        g = _venta("g", "10000")
        # La factura PPD sola no cuenta: el ingreso exento es el cobrado.
        self.assertIsNone(impuestos.calcular_iva(_clas(f, g), 2026, 11).proporcion_acreditamiento)
        self.assertEqual(impuestos.calcular_iva(_clas(f, p, g), 2026, 11).proporcion_acreditamiento, D("0.5000"))

    def test_diot_separa_la_proporcion(self):
        [r] = generar_diot(_clas(_compra("c", "10000")), 2026, 11, proporcion=D("0.6"))
        campos, problemas = renglon_a_campos(r)
        # 22/23 IVA acreditable exclusivo/por proporción; 36 no acreditable por proporción.
        self.assertEqual([campos[n - 1] for n in (12, 22, 23, 36, 37)], ["10000", "", "960", "640", ""])
        self.assertEqual(problemas, [])


class AnticipoClienteTests(unittest.TestCase):
    def setUp(self):
        self.ant = _venta("ant", "10000", fecha="2026-10-05T10:00:00", descripcion="Anticipo del bien o servicio")

    def _final_y_nota(self, **extra):
        f = _venta("fin", "50000", relacionado=self.ant[0], tipo_relacion="07", **extra)
        return f, _venta("nc", "10000", tipo="E", forma="30", uso="G02", relacionado=f[0], tipo_relacion="07")

    def test_anticipo_es_pasivo(self):
        [p] = generar_polizas(_clas(self.ant))
        self.assertEqual(p.diferencia, 0)
        self.assertIn(("anticipo_clientes", D("0"), D("10000.00")), _movimientos(p))
        self.assertNotIn("ventas", {m.cuenta for m in p.movimientos})

    def test_factura_final_ppd_aplica_el_anticipo(self):
        f, n = self._final_y_nota(metodo="PPD", forma="99")
        polizas = generar_polizas(_clas(self.ant, f, n))
        self.assertEqual(len(polizas), 2)
        self.assertEqual(_movimientos(next(p for p in polizas if p.uuid == f[0])), sorted([
            ("clientes", D("46400.00"), D("0")), ("anticipo_clientes", D("10000.00"), D("0")),
            ("ventas", D("0"), D("50000.00")), ("iva_trasladado_no_cobrado", D("0"), D("6400.00"))]))

    def test_factura_final_pue_cuadra_con_el_iva_y_no_duplica_ingresos(self):
        clas = _clas(self.ant, *self._final_y_nota())
        saldo = {}
        for p in generar_polizas(clas):
            self.assertEqual(p.diferencia, 0)
            for m in p.movimientos:
                saldo[m.cuenta] = saldo.get(m.cuenta, 0) + m.abono - m.cargo
        self.assertEqual((saldo["anticipo_clientes"], saldo["clientes"], saldo["ventas"]), (0, 0, D("50000.00")))
        iva = sum(impuestos.calcular_iva(clas, 2026, m).iva_trasladado_cobrado for m in (10, 11))
        self.assertEqual((saldo["iva_trasladado_cobrado"], iva), (D("8000.00"), D("8000.00")))
        self.assertEqual(sum(ingresos_facturados(clas, 2026, m) for m in (10, 11)), D("50000.00"))

    def test_final_sin_nota_avisa(self):
        f, _ = self._final_y_nota()
        alertas = clasificar([leer_cfdi(x) for _, x in (self.ant, f)], CLIENTE)[1]
        self.assertTrue(any("sin la nota de crédito" in a.mensaje for a in alertas))


class DeduccionesPersonaFisicaTests(unittest.TestCase):
    def test_nomina_por_fecha_de_pago_y_parte_exenta(self):
        n = nomina(semilla="n", fecha="2026-12-02T08:00:00", fecha_pago="2026-11-30", emisor=CLIENTE,
                   empleado_rfc="PEMJ800101AB1", percepciones="10000", isr="1000", otras_deducciones="200",
                   exento="1000")
        clas = _clas(n)
        # 9,000 gravados + 1,000 exentos x 47%
        self.assertEqual(impuestos.nomina_deducible(clas, 2026, 11), D("9470.00"))
        self.assertEqual(impuestos.nomina_deducible(clas, 2026, 11, D("0.53")), D("9530.00"))
        self.assertEqual(impuestos.nomina_deducible(clas, 2026, 12), D("0.00"))

    def test_compra_de_activo_no_se_deduce_de_golpe(self):
        activo = _compra("act", "24000", uso="I04")
        ppd = _compra("ppd", "10000", uso="I03", metodo="PPD", forma="99")
        p = pago(semilla="pa", fecha="2026-11-20T10:00:00", emisor=PROV, receptor=CLIENTE, uuid_factura=ppd[0],
                 monto="11600.00", base16="10000.00", iva16="1600.00")
        clas = _clas(activo, ppd, p, _compra("g", "500"))
        self.assertEqual(impuestos.deducciones_pagadas(clas, 2026, 11), D("500.00"))
        # El IVA de la inversión sí se acredita al pagarla.
        self.assertEqual(impuestos.calcular_iva(clas, 2026, 11).iva_acreditable_pagado, D("5520.00"))
        self.assertEqual(len(facturas_sin_registrar(clas, 2026, 11, [])), 2)
        registrada = [{"uuid": activo[0].lower()}, {"uuid": ppd[0]}]
        self.assertEqual(facturas_sin_registrar(clas, 2026, 11, registrada), [])

    def test_depreciacion_mensual(self):
        inv = [{"descripcion": "Laptop", "fecha_inicio": "2026-01-15", "monto": "24000", "tasa": "0.30"}]
        # Meses completos de uso: empieza en febrero. 24,000 x 30% / 12 = 600.
        self.assertEqual([deduccion_inversiones(inv, 2026, m) for m in (1, 2, 11)], [D("0.00"), D("600.00"), D("600.00")])
        # 40 meses agotan el monto: el último es mayo de 2029.
        self.assertEqual([deduccion_inversiones(inv, 2029, m) for m in (5, 6)], [D("600.00"), D("0.00")])
        self.assertEqual(deduccion_inversiones([inv[0] | {"fecha_inicio": "2026-01-01"}], 2026, 1), D("600.00"))
        self.assertEqual(deduccion_inversiones([inv[0] | {"fecha_baja": "2026-10-20"}], 2026, 11), D("0.00"))
        self.assertEqual(deduccion_inversiones([inv[0] | {"factor_actualizacion": "1.05"}], 2026, 11), D("630.00"))

    def test_inversion_mal_capturada(self):
        base = {"descripcion": "Laptop", "fecha_inicio": "2026-01-15", "monto": "24000", "tasa": "0.30"}
        for malo in ({"tasa": "30"}, {"monto": "abc"}, {"monto": "-1"}, {"fecha_inicio": "15/01/2026"}, {"taza": "0.3"}):
            with self.assertRaises(ErrorCierre, msg=str(malo)):
                deduccion_inversiones([base | malo], 2026, 11)


class CierreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "xml").mkdir()

    def _cerrar(self, *xmls, **extra):
        for i, (_, x) in enumerate(xmls):
            (self.dir / "xml" / f"{i}.xml").write_bytes(x)
        return cierre_mensual(ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), **extra),
                              2026, 11, self.dir / "salida")

    def test_persona_fisica_con_empleados_y_activos(self):
        r = self._cerrar(
            _venta("v", "100000"), _compra("g", "5000"), _compra("a", "24000", uso="I04"),
            nomina(semilla="n", fecha="2026-11-15T08:00:00", emisor=CLIENTE, empleado_rfc="PEMJ800101AB1",
                   percepciones="10000", isr="1000", otras_deducciones="200"),
            regimen="pf_empresarial",
            inversiones=[{"descripcion": "Laptop", "fecha_inicio": "2026-10-20", "monto": "24000", "tasa": "0.30"}])
        # Base 100,000 - 5,000 - 10,000 - 600 = 84,400; tarifa 2026 elevada a 11 meses.
        self.assertEqual(r["isr_a_pagar"], impuestos.aplicar_tarifa(D("84400"), 11, anio=2026))
        self.assertTrue(any("sin registrar" in a for a in r["avisos"]))

    def test_cierre_con_proporcion_cuadra(self):
        r = self._cerrar(_venta("a", "6000"), _venta("e", "4000", exento=True), _compra("c", "3333.33"))
        self.assertEqual(r["iva_a_cargo"], D("640.00"))  # 960 - 533.33 x 60%
        ruta = self.dir / "salida" / CLIENTE / "2026-11" / "saldos_finales.json"
        s = {k: D(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}
        self.assertEqual((s["iva_acreditable_pagado"], s["iva_trasladado_cobrado"]), (0, 0))
        self.assertEqual(s["gastos_generales"], D("3546.66"))  # 3,333.33 + 213.33 no acreditable
        self.assertTrue(any("proporción" in a for a in r["avisos"]))


if __name__ == "__main__":
    unittest.main()
