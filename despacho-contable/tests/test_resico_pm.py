import json
import unittest
from decimal import Decimal as D

from despacho.cierre import ConfigCliente, cierre_mensual
from despacho.impuestos import isr_resico_pm

from tests.fabrica import CLIENTE
from tests.test_despacho import Base


class CalculoResicoPMTests(unittest.TestCase):
    """Arts. 206 y 211 LISR, texto con última reforma DOF 13-11-2026."""

    def test_pago_provisional_sobre_flujo_al_30(self):
        r = isr_resico_pm(D("1000000"), D("600000"), pagos_provisionales_previos=D("30000"),
                          perdidas_pendientes=D("10000"), ptu_pagada=D("50000"))
        # (1,000,000 - 600,000 - 50,000 de PTU - 10,000 de pérdidas) x 30% = 102,000; menos 30,000 pagados.
        self.assertEqual((r["base"], r["isr_causado_acumulado"], r["isr_a_pagar"]),
                         (D("340000.00"), D("102000.00"), D("72000.00")))

    def test_perdidas_hasta_la_utilidad(self):
        r = isr_resico_pm(D("100000"), D("80000"), perdidas_pendientes=D("50000"))
        self.assertEqual((r["perdidas_aplicadas"], r["base"], r["isr_a_pagar"]), (D("20000.00"), D("0"), D("0")))

    def test_tope_de_50_millones(self):
        self.assertFalse(isr_resico_pm(D("50000000"), D("0"))["excede_limite_resico"])
        self.assertTrue(isr_resico_pm(D("50000000.01"), D("0"))["excede_limite_resico"])


class CierreResicoPMTests(Base):
    def cerrar(self, regimen, ingresos="1000000"):
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), regimen=regimen,
                            ingresos_acumulados_previos=ingresos, deducciones_acumuladas_previas="400000",
                            pagos_provisionales_previos="50000", retenciones_isr_previas="0")
        return cierre_mensual(cfg, 2026, 11, self.dir / "salida" / regimen)

    def hoja_isr(self, regimen):
        ruta = self.dir / "salida" / regimen / CLIENTE / "2026-11" / "acumulados_isr.json"
        return {k: D(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}

    def test_mismas_deducciones_que_pf_pero_tasa_fija(self):
        self.cerrar("pf_empresarial")
        r = self.cerrar("resico_pm")
        pf, pm = self.hoja_isr("pf_empresarial"), self.hoja_isr("resico_pm")
        self.assertEqual((pm["ingresos"], pm["deducciones"]), (pf["ingresos"], pf["deducciones"]))
        base = pm["ingresos"] - pm["deducciones"]
        self.assertEqual(r["isr_a_pagar"], (base * D("0.30")).quantize(D("0.01")) - D("50000"))
        self.assertEqual(pm["pagos_provisionales"], D("50000") + r["isr_a_pagar"])
        self.assertFalse([a for a in r["avisos"] if "art. 206" in a])

    def test_avisa_cuando_pasa_el_tope(self):
        r = self.cerrar("resico_pm", ingresos="49999999")
        self.assertTrue([a for a in r["avisos"] if "art. 206 LISR" in a and "2027" in a])


if __name__ == "__main__":
    unittest.main()
