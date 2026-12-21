import unittest
from decimal import Decimal as D

from despacho.cierre import ConfigCliente, cierre_mensual
from despacho.diot import (
    RFC_GENERICO_EXTRANJERO, RFC_GENERICO_NACIONAL, RenglonDIOT, generar_diot, generar_txt_diot, renglon_a_campos,
)

from tests.fabrica import CLIENTE, PROV_HONORARIOS, PROV_PAPELERIA
from tests.test_despacho import Base


def linea(*valores: tuple[int, str], tipo="04", operacion="85", rfc=PROV_HONORARIOS, manifiesto="01") -> str:
    """Construye la línea esperada a partir de (número de campo, valor); el resto va vacío."""
    campos = [""] * 54
    campos[0], campos[1], campos[2], campos[53] = tipo, operacion, rfc, manifiesto
    for numero, valor in valores:
        campos[numero - 1] = valor
    return "|".join(campos)


class DiotTxtTests(Base):
    def setUp(self):
        super().setUp()
        self.diot = generar_diot(self.clas, 2026, 11)
        self.txt, self.problemas = generar_txt_diot(self.diot)

    def test_formato_del_instructivo(self):
        lineas = self.txt.split("\r\n")
        self.assertEqual(lineas[-1], "")  # cada línea termina en CRLF, incluida la última
        for x in lineas[:-1]:
            self.assertEqual(x.count("|"), 53)  # 54 campos, sin "|" al final
        self.assertEqual(self.problemas, [])

    def test_honorarios_con_retenciones(self):
        # Base 5,000 al 16%, IVA 800, IVA retenido 533.33 -> 533 (sin decimales).
        esperado = linea((12, "5000"), (22, "800"), (48, "533"), operacion="03", rfc=PROV_HONORARIOS)
        self.assertIn(esperado, self.txt.split("\r\n"))

    def test_iva_no_acreditable_por_no_cumplir_requisitos(self):
        # Gasto en efectivo > $2,000: el IVA va al campo 37 (no cumple requisitos, 16%), no al 22.
        esperado = linea((12, "3000"), (37, "480"), rfc=PROV_PAPELERIA)
        self.assertIn(esperado, self.txt.split("\r\n"))

    def test_redondeo_y_frontera_sur(self):
        r = RenglonDIOT(PROV_HONORARIOS, "X", "04", base_8=D("1000.50"), iva_8=D("80.04"),
                        devoluciones_8=D("100.49"), iva_devoluciones_8=D("8.04"))
        campos, problemas = renglon_a_campos(r, "sur")
        self.assertEqual(problemas, [])
        self.assertEqual((campos[9], campos[10], campos[19]), ("1001", "100", "72"))
        self.assertEqual(campos[7], "")

    def test_devoluciones_mayores_al_valor(self):
        r = RenglonDIOT(PROV_HONORARIOS, "X", "04", base_16=D("100"), iva_16=D("16"), devoluciones_16=D("200"))
        _campos, problemas = renglon_a_campos(r)
        self.assertTrue(any("campo 13" in p for p in problemas))

    def test_proveedor_global_usa_operacion_87(self):
        r = RenglonDIOT(RFC_GENERICO_NACIONAL, "PUBLICO", "15", base_16=D("100"), iva_16=D("16"))
        txt, problemas = generar_txt_diot([r])
        self.assertEqual(problemas, [])
        self.assertEqual(txt, linea((12, "100"), (22, "16"), tipo="15", operacion="87",
                                    rfc=RFC_GENERICO_NACIONAL) + "\r\n")

    def test_extranjero(self):
        r = RenglonDIOT(RFC_GENERICO_EXTRANJERO, "Proveedor Inc", "05", tipo_operacion="03", base_16=D("1000"))
        _campos, problemas = renglon_a_campos(r)
        self.assertEqual(len(problemas), 2)  # faltan NIF y país
        r.nif, r.pais = "123456789", "US"
        campos, problemas = renglon_a_campos(r)
        self.assertEqual(problemas, [])
        self.assertEqual(campos[1:7], ["03", "", "123456789", "Proveedor Inc", "US", ""])

    def test_operacion_invalida_para_tipo_de_tercero(self):
        r = RenglonDIOT(PROV_HONORARIOS, "X", "04", tipo_operacion="07", base_16=D("1"))
        _campos, problemas = renglon_a_campos(r)
        self.assertTrue(any("tipo de operación 07" in p for p in problemas))

    def test_manifiesto_no(self):
        txt, _ = generar_txt_diot(self.diot, efectos_fiscales=False)
        self.assertTrue(all(x.endswith("|02") for x in txt.split("\r\n")[:-1]))

    def test_cierre_escribe_txt_utf8(self):
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"))
        cierre_mensual(cfg, 2026, 11, self.dir / "salida", self.lista)
        ruta = self.dir / "salida" / CLIENTE / "2026-11" / f"DIOT_{CLIENTE}_202611.txt"
        datos = ruta.read_bytes()
        self.assertFalse(datos.startswith(b"\xef\xbb\xbf"))  # sin BOM
        self.assertEqual(datos.decode("utf-8"), self.txt)


if __name__ == "__main__":
    unittest.main()
