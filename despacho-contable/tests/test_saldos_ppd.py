"""El saldo de una PPD descuenta complementos de pago, notas de crédito y anticipos aplicados."""

import unittest
from decimal import Decimal as D

from despacho.cfdi import leer_cfdi
from despacho.clasificador import clasificar, saldos_ppd

from tests.fabrica import CLIENTE, PROV_PAPELERIA, comprobante, pago
from tests.test_anticipos_notas_rep import _anticipo, _final, _nc

PROV = PROV_PAPELERIA


def _saldos(*xmls):
    clas, alertas = clasificar([leer_cfdi(x) for _, x in xmls], CLIENTE)
    return {f["uuid"]: f for f in saldos_ppd(clas)}, alertas


def _factura(semilla, subtotal, **extra):
    return comprobante(**{"semilla": semilla, "tipo": "I", "fecha": "2026-11-02T10:00:00", "emisor": PROV,
                          "receptor": CLIENTE, "subtotal": subtotal, "metodo": "PPD", "forma": "99", **extra})


class SaldosPpdTests(unittest.TestCase):
    def test_descuenta_anticipo_aplicado(self):
        ant = _anticipo()
        final = _final(ant[0])
        # La nota puede relacionarse con la factura final o con la del anticipo.
        for relacionada in (final[0], ant[0]):
            saldos, alertas = _saldos(ant, final, _nc(relacionada))
            fila = saldos[final[0]]
            self.assertEqual((fila["notas_credito"], fila["saldo"]), (D("11600.00"), D("46400.00")))
            self.assertTrue(any("saldo 46400.00" in a.mensaje for a in alertas))

    def test_descuenta_nota_por_definir_y_pago(self):
        f = _factura("f", "1000")
        p = pago(semilla="p", fecha="2026-11-20T10:00:00", emisor=PROV, receptor=CLIENTE, uuid_factura=f[0],
                 monto="580.00", base16="500.00", iva16="80.00")
        fila = _saldos(f, p, _nc(f[0], forma="99", subtotal="100"))[0][f[0]]
        self.assertEqual((fila["pagado"], fila["notas_credito"], fila["saldo"]),
                         (D("580.00"), D("116.00"), D("464.00")))

    def test_factura_cubierta_por_nota_ya_no_aparece(self):
        f = _factura("f", "1000")
        saldos, alertas = _saldos(f, _nc(f[0], forma="99", subtotal="1000"))
        self.assertEqual(saldos, {})
        self.assertFalse(any("sin complemento" in a.mensaje for a in alertas))

    def test_nota_de_varias_facturas_se_reparte_sin_duplicarse(self):
        a, b = _factura("a", "100"), _factura("b", "1000")
        u, x = _nc(a[0], forma="99", subtotal="500")
        x = x.replace(f'<cfdi:CfdiRelacionado UUID="{a[0]}"/>'.encode(),
                      f'<cfdi:CfdiRelacionado UUID="{a[0]}"/><cfdi:CfdiRelacionado UUID="{b[0]}"/>'.encode())
        saldos = _saldos(a, b, (u, x))[0]
        # 580 de nota: cubre 116 de la primera y 464 de la segunda.
        self.assertEqual({k: f["saldo"] for k, f in saldos.items()}, {b[0]: D("696.00")})

    def test_nota_en_otra_moneda_se_convierte(self):
        f = _factura("usd", "1000", moneda="USD", tipo_cambio="20")
        fila = _saldos(f, _nc(f[0], forma="99", subtotal="2000"))[0][f[0]]
        self.assertEqual((fila["moneda"], fila["saldo"]), ("USD", D("1044.00")))

    def test_misma_moneda_extranjera_no_pasa_por_pesos(self):
        f = _factura("usd2", "1000", moneda="USD", tipo_cambio="18.5034")
        n = comprobante(semilla="ncusd", tipo="E", fecha="2026-11-05T10:00:00", emisor=PROV, receptor=CLIENTE,
                        subtotal="100", forma="99", uso="G02", relacionado=f[0], moneda="USD", tipo_cambio="19.1277")
        self.assertEqual(_saldos(f, n)[0][f[0]]["saldo"], D("1044.00"))

    def test_factura_emitida_por_cobrar(self):
        f = _factura("venta", "1000", emisor=CLIENTE, receptor=PROV)
        n = comprobante(semilla="nce", tipo="E", fecha="2026-11-05T10:00:00", emisor=CLIENTE, receptor=PROV,
                        subtotal="250", forma="99", uso="G02", relacionado=f[0])
        fila = _saldos(f, n)[0][f[0]]
        self.assertEqual((fila["tipo"], fila["saldo"]), ("por_cobrar", D("870.00")))


if __name__ == "__main__":
    unittest.main()
