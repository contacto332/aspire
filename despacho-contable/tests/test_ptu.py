import json
import unittest
from decimal import Decimal as D

from despacho.cfdi import leer_cfdi
from despacho.cierre import ConfigCliente, cierre_mensual
from despacho.clasificador import clasificar
from despacho.impuestos import isr_pf_actividad_empresarial, isr_pm_provisional, nomina_deducible, ptu_pagada

from tests.fabrica import CLIENTE, nomina
from tests.test_despacho import Base


def recibo_ptu(semilla="ptu", fecha_pago="2026-11-28"):
    """Nómina de 13,000: 8,000 de sueldo y 5,000 de PTU, de la que 3,000 es exenta."""
    return nomina(semilla=semilla, fecha=f"{fecha_pago}T09:00:00", emisor=CLIENTE, empleado_rfc="PEMJ800101AB1",
                  percepciones="13000", isr="900", otras_deducciones="0", exento="3000", fecha_pago=fecha_pago,
                  ptu="5000", ptu_exento="3000")


class CalculoPTUTests(unittest.TestCase):
    """Arts. 14 fr. II inciso a) y 106 LISR, texto con última reforma DOF 13-11-2026."""

    def pm(self, mes, ptu="80000", perdidas="0"):
        # Utilidad fiscal estimada: 1,000,000 x 0.20 = 200,000.
        return isr_pm_provisional(D("1000000"), D("0.20"), perdidas_pendientes=D(perdidas), ptu_pagada=D(ptu),
                                  mes=mes)

    def test_pm_por_octavos_de_mayo_a_diciembre(self):
        self.assertEqual([self.pm(m)["ptu_aplicada"] for m in (4, 5, 8, 12)],
                         [D("0.00"), D("10000.00"), D("40000.00"), D("80000.00")])
        self.assertEqual(self.pm(12)["isr_a_pagar"], D("36000.00"))  # (200,000 - 80,000) x 30%

    def test_pm_hasta_la_utilidad_y_antes_de_las_perdidas(self):
        self.assertEqual(self.pm(12, ptu="900000")["ptu_aplicada"], D("200000.00"))
        r = self.pm(12, perdidas="150000")
        self.assertEqual((r["ptu_aplicada"], r["perdidas_aplicadas"], r["base"]),
                         (D("80000.00"), D("120000.00"), D("0")))

    def test_pf_se_resta_completa(self):
        sin = isr_pf_actividad_empresarial(D("600000"), D("200000"), 6, anio=2026)
        con = isr_pf_actividad_empresarial(D("600000"), D("200000"), 6, anio=2026, ptu_pagada=D("50000"))
        self.assertEqual((sin["base"], con["base"]), (D("400000.00"), D("350000.00")))
        self.assertLess(con["isr_a_pagar"], sin["isr_a_pagar"])

    def test_la_ptu_de_la_nomina_no_es_deducible(self):
        _, xml = recibo_ptu()
        clas, _ = clasificar([leer_cfdi(xml)], CLIENTE)
        self.assertEqual(ptu_pagada(clas, 2026, 11), D("5000.00"))
        # Sólo el sueldo: 13,000 - 5,000 de PTU, sin parte exenta fuera de la PTU.
        self.assertEqual(nomina_deducible(clas, 2026, 11), D("8000.00"))
        self.assertEqual(ptu_pagada(clas, 2026, 10), D("0.00"))


class CierrePTUTests(Base):
    def cerrar(self, regimen, mes=11, **kw):
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), regimen=regimen,
                            coeficiente_utilidad="0.20", ingresos_acumulados_previos="1000000",
                            deducciones_acumuladas_previas="0", pagos_provisionales_previos="0",
                            retenciones_isr_previas="0", **kw)
        return cierre_mensual(cfg, 2026, mes, self.dir / "salida")

    def acumulados(self, mes):
        ruta = self.dir / "salida" / CLIENTE / f"2026-{mes:02d}" / "acumulados_isr.json"
        return {k: D(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}

    def agregar_recibo(self):
        _, xml = recibo_ptu()
        (self.dir / "xml" / "emitidos" / "nomina_ptu.xml").write_bytes(xml)

    def test_pf_resta_la_ptu_del_mes_y_la_arrastra(self):
        sin = self.cerrar("pf_empresarial")["isr_a_pagar"]
        self.agregar_recibo()
        con = self.cerrar("pf_empresarial")
        self.assertEqual(self.acumulados(11)["ptu_pagada"], D("5000.00"))
        # El recibo suma 8,000 de nómina deducible y 5,000 de PTU: la base baja 13,000.
        self.assertGreater(sin, con["isr_a_pagar"])

    def test_pm_toma_la_ptu_capturada_de_meses_anteriores(self):
        self.agregar_recibo()
        r = self.cerrar("pm", ptu_pagada_previa="35000")
        self.assertEqual(self.acumulados(11)["ptu_pagada"], D("40000.00"))
        # Noviembre: 7/8 de 40,000 = 35,000. Ingresos 1,000,000 + 900 facturados en el mes:
        # (1,000,900 x 0.20 - 35,000) x 30% = 49,554.
        self.assertEqual(r["isr_a_pagar"], D("49554.00"))
        self.assertFalse([a for a in r["avisos"] if "ptu_pagada" in a])


if __name__ == "__main__":
    unittest.main()
