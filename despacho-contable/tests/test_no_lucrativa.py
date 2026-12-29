import json
import unittest
from decimal import Decimal as D

from despacho.cfdi import leer_cfdi
from despacho.cierre import ConfigCliente, cierre_mensual
from despacho.clasificador import clasificar
from despacho.impuestos import calcular_iva, isr_no_lucrativa, proporcion_acreditamiento

from tests.fabrica import CLIENTE, comprobante
from tests.test_despacho import Base

PUBLICO = "XAXX010101000"


def donativo(semilla="donativo", fecha="2026-11-20T10:00:00", importe="50000"):
    return comprobante(semilla=semilla, tipo="I", fecha=fecha, emisor=CLIENTE, receptor=PUBLICO,
                       subtotal=importe, no_objeto=True, descripcion="Donativo")


class CalculoNoLucrativaTests(unittest.TestCase):
    """Arts. 79 y 80 LISR (última reforma DOF 13-11-2026) y 4o.-A y 5o. fr. V LIVA."""

    def test_remanente_ficto_a_la_tasa_maxima_sin_pago_provisional(self):
        r = isr_no_lucrativa(D("1000000"), D("40000"), D("10000"), anio=2026)
        self.assertEqual((r["tasa_remanente_ficto"], r["isr_remanente_ficto_estimado"], r["isr_a_pagar"]),
                         (D("0.35"), D("3500.00"), D("0")))
        self.assertEqual((r["porcentaje_gravados"], r["excede_limite"]), (D("0.0400"), False))

    def test_tope_de_actividades_distintas_5_y_10_por_ciento(self):
        self.assertTrue(isr_no_lucrativa(D("1000000"), D("60000"), D("0"), anio=2026)["excede_limite"])
        self.assertFalse(isr_no_lucrativa(D("1000000"), D("60000"), D("0"), anio=2026, donataria=True)["excede_limite"])
        self.assertTrue(isr_no_lucrativa(D("1000000"), D("100001"), D("0"), anio=2026, donataria=True)["excede_limite"])

    def test_la_proporcion_cuenta_los_ingresos_no_objeto(self):
        _, don = donativo()
        _, venta = comprobante(semilla="venta", tipo="I", fecha="2026-11-21T10:00:00", emisor=CLIENTE,
                               receptor=PUBLICO, subtotal="1000")
        clas, _ = clasificar([leer_cfdi(don), leer_cfdi(venta)], CLIENTE)
        # Sin ingresos exentos, el criterio del despacho no calcula proporción en otros regímenes.
        self.assertIsNone(proporcion_acreditamiento(clas, 2026, 11))
        self.assertEqual(proporcion_acreditamiento(clas, 2026, 11, incluir_no_objeto=True), D("0.0196"))

    def test_solo_donativos_todo_el_iva_al_gasto(self):
        _, don = donativo()
        _, compra = comprobante(semilla="compra", tipo="I", fecha="2026-11-22T10:00:00", emisor="AAA010101AAA",
                                receptor=CLIENTE, subtotal="10000")
        clas, _ = clasificar([leer_cfdi(don), leer_cfdi(compra)], CLIENTE)
        iva = calcular_iva(clas, 2026, 11, incluir_no_objeto=True)
        self.assertEqual((iva.proporcion_acreditamiento, iva.iva_acreditable_pagado,
                          iva.iva_no_acreditable_proporcion, iva.iva_saldo_a_favor),
                         (D("0.0000"), D("0.00"), D("1600.00"), D("0.00")))


class CierreNoLucrativaTests(Base):
    def cerrar(self, mes=11, **kw):
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), regimen="no_lucrativa", **kw)
        return cierre_mensual(cfg, 2026, mes, self.dir / "salida")

    def acumulados(self, mes):
        ruta = self.dir / "salida" / CLIENTE / f"2026-{mes:02d}" / "acumulados_isr.json"
        return {k: D(v) for k, v in json.loads(ruta.read_text(encoding="utf-8")).items()}

    def setUp(self):
        super().setUp()
        _, xml = donativo()
        (self.dir / "xml" / "emitidos" / "donativo.xml").write_bytes(xml)

    def test_sin_pago_provisional_y_arrastra_los_acumulados(self):
        r = self.cerrar(ingresos_acumulados_previos="0", ingresos_gravados_previos="0", remanente_ficto_previo="0")
        self.assertEqual(r["isr_a_pagar"], D("0"))
        # Noviembre: 10,900 facturados con IVA más el donativo de 50,000; 3,000 de gasto en
        # efectivo no deducible más su IVA.
        self.assertEqual(self.acumulados(11), {"ingresos": D("60900.00"), "ingresos_gravados_iva": D("10900.00"),
                                                "remanente_ficto": D("3480.00")})
        self.assertTrue([a for a in r["avisos"] if "remanente distribuible ficto" in a])
        self.assertTrue([a for a in r["avisos"] if "art. 80 LISR" in a])

        _, xml = donativo(semilla="donativo-dic", fecha="2026-12-05T10:00:00", importe="20000")
        (self.dir / "xml" / "emitidos" / "donativo_dic.xml").write_bytes(xml)
        r = self.cerrar(mes=12)
        self.assertEqual(self.acumulados(12), {"ingresos": D("80900.00"), "ingresos_gravados_iva": D("10900.00"),
                                                "remanente_ficto": D("3480.00")})
        self.assertFalse([a for a in r["avisos"] if "No hay cierre" in a])

    def test_donataria_tope_de_10_por_ciento(self):
        r = self.cerrar(ingresos_acumulados_previos="1000000", ingresos_gravados_previos="0",
                        remanente_ficto_previo="0", donataria_autorizada=True)
        # 10,900 / 1,060,900 = 1.03%: dentro del 10%.
        self.assertFalse([a for a in r["avisos"] if "art. 80 LISR" in a])


if __name__ == "__main__":
    unittest.main()
