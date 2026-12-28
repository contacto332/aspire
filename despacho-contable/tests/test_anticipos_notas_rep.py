"""Anticipos a proveedores (opción A), regla de notas de crédito y revisión de REP.

Montos del ejemplo acordado con el despacho:
  anticipo pagado en octubre: 10,000 + IVA 1,600 = 11,600
  factura final en noviembre: 50,000 + IVA 8,000 = 58,000, relacionada 07 al anticipo
  nota de crédito del proveedor: forma 30 por 11,600, relacionada 07 a la factura final
  saldo real con el proveedor: 58,000 - 11,600 = 46,400 (de los que 6,400 son IVA)
"""

import unittest
from decimal import Decimal as D

from despacho.cfdi import leer_cfdi
from despacho.clasificador import clasificar
from despacho.diot import generar_diot
from despacho.impuestos import calcular_iva, deducciones_pagadas
from despacho.polizas import generar_polizas

from tests.fabrica import CLIENTE, PROV_PAPELERIA, comprobante, pago

PROV = PROV_PAPELERIA


def _anticipo():
    return comprobante(semilla="ant", tipo="I", fecha="2026-10-05T10:00:00", emisor=PROV, receptor=CLIENTE,
                       subtotal="10000", descripcion="Anticipo del bien o servicio", folio="10")


def _final(u_anticipo, metodo="PPD", forma="99"):
    return comprobante(semilla=f"fin-{metodo}", tipo="I", fecha="2026-11-10T10:00:00", emisor=PROV,
                       receptor=CLIENTE, subtotal="50000", metodo=metodo, forma=forma, descripcion="Maquinaria",
                       relacionado=u_anticipo, tipo_relacion="07", folio="11")


def _nc(u_relacionado, forma="30", semilla="nc-ant", subtotal="10000"):
    return comprobante(semilla=semilla, tipo="E", fecha="2026-11-10T10:05:00", emisor=PROV, receptor=CLIENTE,
                       subtotal=subtotal, forma=forma, uso="G02", descripcion="Aplicación de anticipo",
                       relacionado=u_relacionado, tipo_relacion="07", folio="12")


def _clasificar(*xmls):
    return clasificar([leer_cfdi(x) for _, x in xmls], CLIENTE)


def _movimientos(poliza):
    return sorted((m.cuenta, m.cargo, m.abono) for m in poliza.movimientos)


class AnticipoProveedorTests(unittest.TestCase):
    def setUp(self):
        self.anticipo = _anticipo()
        self.u_ant = self.anticipo[0]

    def test_detecta_factura_de_anticipo(self):
        self.assertTrue(leer_cfdi(self.anticipo[1]).es_anticipo)
        self.assertFalse(leer_cfdi(_final(self.u_ant)[1]).es_anticipo)

    def test_anticipo_va_a_anticipo_a_proveedores(self):
        clas, _ = _clasificar(self.anticipo)
        [p] = generar_polizas(clas)
        self.assertEqual(_movimientos(p), sorted([
            ("anticipo_proveedores", D("10000.00"), D("0")),
            ("iva_acreditable_pagado", D("1600.00"), D("0")),
            ("proveedores", D("0"), D("11600.00")),
            ("proveedores", D("11600.00"), D("0")),
            ("bancos", D("0"), D("11600.00")),
        ]))

    def test_factura_final_ppd_aplica_anticipo_y_nota_sin_poliza(self):
        final = _final(self.u_ant)
        clas, alertas = _clasificar(self.anticipo, final, _nc(final[0]))
        polizas = generar_polizas(clas)
        # Anticipo y factura final; la nota de crédito no lleva póliza propia.
        self.assertEqual(len(polizas), 2)
        p = next(x for x in polizas if x.uuid == final[0])
        self.assertEqual(p.diferencia, D("0"))
        self.assertEqual(_movimientos(p), sorted([
            ("gastos_generales", D("50000.00"), D("0")),
            ("iva_pendiente_pago", D("6400.00"), D("0")),
            ("anticipo_proveedores", D("0"), D("10000.00")),
            ("proveedores", D("0"), D("46400.00")),
        ]))
        self.assertEqual([a for a in alertas if a.nivel != "info"], [])

    def test_iva_con_final_ppd_sale_del_rep(self):
        final = _final(self.u_ant)
        _, rep = pago(semilla="rep-fin", fecha="2026-11-25T10:00:00", emisor=PROV, receptor=CLIENTE,
                      uuid_factura=final[0], monto="46400.00", base16="40000.00", iva16="6400.00")
        clas, _ = _clasificar(self.anticipo, final, _nc(final[0]), ("rep", rep))
        # La nota forma 30 sobre una PPD no resta: el REP ya trae sólo el IVA neto.
        self.assertEqual(calcular_iva(clas, 2026, 11).iva_acreditable_pagado, D("6400.00"))
        self.assertEqual(calcular_iva(clas, 2026, 10).iva_acreditable_pagado, D("1600.00"))

    def test_factura_final_pue_acredita_neto_y_paga_al_banco(self):
        final = _final(self.u_ant, metodo="PUE", forma="03")
        clas, _ = _clasificar(self.anticipo, final, _nc(final[0]))
        p = next(x for x in generar_polizas(clas) if x.uuid == final[0])
        self.assertEqual(_movimientos(p), sorted([
            ("gastos_generales", D("50000.00"), D("0")),
            ("iva_acreditable_pagado", D("6400.00"), D("0")),
            ("anticipo_proveedores", D("0"), D("10000.00")),
            ("proveedores", D("0"), D("46400.00")),
            ("proveedores", D("46400.00"), D("0")),
            ("bancos", D("0"), D("46400.00")),
        ]))
        # IVA del mes: 8,000 de la factura PUE menos 1,600 de la nota forma 30 = 6,400.
        self.assertEqual(calcular_iva(clas, 2026, 11).iva_acreditable_pagado, D("6400.00"))
        [r] = generar_diot(clas, 2026, 11)
        self.assertEqual((r.base_16, r.devoluciones_16), (D("50000.00"), D("10000.00")))

    def test_factura_con_anticipo_sin_nota_se_registra_completa_y_avisa(self):
        final = _final(self.u_ant)
        clas, alertas = _clasificar(self.anticipo, final)
        p = next(x for x in generar_polizas(clas) if x.uuid == final[0])
        self.assertIn(("proveedores", D("0"), D("58000.00")), _movimientos(p))
        self.assertTrue(any(a.uuid == final[0] and "sin la nota de crédito" in a.mensaje for a in alertas))


class ReglaNotasCreditoTests(unittest.TestCase):
    def _ppd(self):
        return comprobante(semilla="ppd-nc", tipo="I", fecha="2026-11-03T10:00:00", emisor=PROV, receptor=CLIENTE,
                           subtotal="1000", metodo="PPD", forma="99", descripcion="Papel")

    def test_forma_99_solo_baja_saldo(self):
        factura = self._ppd()
        nc = _nc(factura[0], forma="99", semilla="nc-99", subtotal="100")
        clas, _ = _clasificar(factura, nc)
        self.assertEqual(calcular_iva(clas, 2026, 11).iva_acreditable_pagado, D("0.00"))
        self.assertEqual(deducciones_pagadas(clas, 2026, 11), D("0.00"))
        p = next(x for x in generar_polizas(clas) if x.uuid == nc[0])
        self.assertIn(("iva_pendiente_pago", D("0"), D("16.00")), _movimientos(p))

    def test_forma_30_sobre_ppd_no_resta_iva(self):
        factura = self._ppd()
        clas, _ = _clasificar(factura, _nc(factura[0], forma="30", semilla="nc-30", subtotal="100"))
        self.assertEqual(calcular_iva(clas, 2026, 11).iva_acreditable_pagado, D("0.00"))

    def test_otra_forma_de_pago_si_resta(self):
        factura = comprobante(semilla="pue-nc", tipo="I", fecha="2026-11-03T10:00:00", emisor=PROV,
                              receptor=CLIENTE, subtotal="1000", descripcion="Papel")
        clas, _ = _clasificar(factura, _nc(factura[0], forma="03", semilla="nc-03", subtotal="100"))
        self.assertEqual(calcular_iva(clas, 2026, 11).iva_acreditable_pagado, D("144.00"))

    def test_forma_30_sin_factura_en_el_lote_no_resta_y_avisa(self):
        nc = _nc("00000000-0000-0000-0000-000000000000", forma="30", semilla="nc-huerfana", subtotal="100")
        clas, alertas = _clasificar(nc)
        self.assertEqual(calcular_iva(clas, 2026, 11).iva_acreditable_pagado, D("0.00"))
        self.assertTrue(any(a.uuid == nc[0] and "no está en el lote" in a.mensaje for a in alertas))


class RevisionRepTests(unittest.TestCase):
    def setUp(self):
        self.factura = comprobante(semilla="ppd-rep", tipo="I", fecha="2026-11-03T10:00:00", emisor=PROV,
                                   receptor=CLIENTE, subtotal="10000", metodo="PPD", forma="99",
                                   descripcion="Papel")

    def _alertas_rep(self, **kw):
        u, rep = pago(semilla=kw.pop("semilla"), fecha="2026-11-20T10:00:00", emisor=PROV, receptor=CLIENTE,
                      uuid_factura=self.factura[0], **kw)
        _, alertas = _clasificar(self.factura, (u, rep))
        return [a for a in alertas if a.uuid == u]

    def test_rep_correcto_no_genera_alertas(self):
        self.assertEqual(self._alertas_rep(semilla="rep-ok", monto="11600.00", base16="10000.00",
                                           iva16="1600.00"), [])

    def test_rep_con_fechas_de_pago_distintas(self):
        [a] = self._alertas_rep(semilla="rep-fechas", monto="11600.00", base16="10000.00", iva16="1600.00",
                                fecha_segundo_pago="2026-12-02T10:00:00")
        self.assertEqual(a.nivel, "error")
        self.assertIn("fechas de pago distintas (2026-11-20, 2026-12-02)", a.mensaje)

    def test_rep_con_iva_que_no_corresponde(self):
        alertas = self._alertas_rep(semilla="rep-iva", monto="11600.00", base16="10000.00", iva16="1000.00")
        self.assertEqual(sorted(a.nivel for a in alertas), ["advertencia", "error"])
        self.assertTrue(any("debería ser 1600.00" in a.mensaje for a in alertas))


if __name__ == "__main__":
    unittest.main()
