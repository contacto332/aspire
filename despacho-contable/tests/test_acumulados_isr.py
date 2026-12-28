import json
import unittest
from decimal import Decimal as D

from despacho.cierre import ConfigCliente, cierre_mensual

from tests.fabrica import CLIENTE
from tests.test_despacho import Base


class AcumuladosISRTests(Base):
    """El escenario trae una factura emitida en octubre (10,000) y, en noviembre, una de 1,000 y una
    nota de crédito de 100: ingresos facturados de 10,000 y 900."""

    def cerrar(self, mes, anio=2026, **kw):
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), coeficiente_utilidad="0.1250", **kw)
        return cierre_mensual(cfg, anio, mes, self.dir / "salida")

    def acumulados(self, mes, anio=2026):
        ruta = self.dir / "salida" / CLIENTE / f"{anio}-{mes:02d}" / "acumulados_isr.json"
        return {k: D(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}

    def test_el_mes_siguiente_toma_los_acumulados_del_anterior(self):
        octubre = self.cerrar(10, ingresos_acumulados_previos="500000", pagos_provisionales_previos="10000",
                              retenciones_isr_previas="0")
        # 510,000 x 0.125 x 30% = 19,125 causado - 10,000 pagado antes.
        self.assertEqual(octubre["isr_a_pagar"], D("9125.00"))
        self.assertEqual(self.acumulados(10), {"ingresos": D("510000.00"), "deducciones": D("0"),
                                               "pagos_provisionales": D("19125.00"), "retenciones_isr": D("0.00"),
                                               "ptu_pagada": D("0.00")})
        noviembre = self.cerrar(11)
        # 510,900 x 0.125 x 30% = 19,158.75 - 19,125 arrastrado de octubre.
        self.assertEqual(noviembre["isr_a_pagar"], D("33.75"))
        self.assertEqual(self.acumulados(11)["ingresos"], D("510900.00"))
        self.assertFalse([a for a in noviembre["avisos"] if "acumulad" in a])

    def test_lo_capturado_en_la_cartera_manda_y_se_avisa(self):
        self.cerrar(10, ingresos_acumulados_previos="500000", pagos_provisionales_previos="10000",
                    retenciones_isr_previas="0")
        # Se presentaron 19,000 en lugar de los 19,125 calculados.
        noviembre = self.cerrar(11, pagos_provisionales_previos="19000")
        self.assertEqual(noviembre["isr_a_pagar"], D("158.75"))
        self.assertIn("pagos_provisionales_previos: se usó 19000 de la cartera; el cierre de 2026-10 deja 19125.00",
                      noviembre["avisos"])

    def test_sin_mes_anterior_ni_captura_se_avisa(self):
        noviembre = self.cerrar(11)
        self.assertIn("No hay cierre de 2026-10 ni valor en la cartera para ingresos_acumulados_previos, "
                      "pagos_provisionales_previos, retenciones_isr_previas: el ISR los toma como 0. Cierra los meses "
                      "en orden o captúralos en la cartera", noviembre["avisos"])

    def test_enero_empieza_en_cero(self):
        enero = self.cerrar(1, anio=2027)
        self.assertFalse([a for a in enero["avisos"] if "acumulad" in a or "ISR los toma" in a])
        self.assertEqual(self.acumulados(1, 2027)["pagos_provisionales"], D("0.00"))

    def test_recalcular_un_mes_avisa_los_siguientes(self):
        self.cerrar(10, ingresos_acumulados_previos="500000", pagos_provisionales_previos="10000",
                    retenciones_isr_previas="0")
        self.cerrar(11)
        octubre = self.cerrar(10, ingresos_acumulados_previos="400000", pagos_provisionales_previos="10000",
                              retenciones_isr_previas="0")
        self.assertIn("Cambiaron los acumulados de ISR: vuelve a correr, en orden, 2026-11", octubre["avisos"])

    def test_resico_no_acumula(self):
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), regimen="resico_pf")
        r = cierre_mensual(cfg, 2026, 11, self.dir / "salida")
        self.assertFalse((self.dir / "salida" / CLIENTE / "2026-11" / "acumulados_isr.json").exists())
        self.assertFalse([a for a in r["avisos"] if "ISR los toma" in a])


if __name__ == "__main__":
    unittest.main()
