import contextlib
import csv
import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from despacho.catalogo import ErrorCierre, catalogo_vigente
from despacho.cierre import ConfigCliente, cierre_mensual
from despacho.cierres import preparar_saldos
from despacho.cli import main
from despacho.importar_catalogo import (
    asignar_claves, importar, leer_catalogo_excel, naturaleza_por_agrupador, normalizar_agrupador,
)

from tests.fabrica import CLIENTE, PROV_HONORARIOS
from tests.test_despacho import Base

ENCABEZADOS = ["Num cuenta", "Nombre", "Cuenta Padre", "Agrupador SAT"]

# Catálogo sintético con la numeración de Contalink (cuatro, tres y tres dígitos). Cubre lo que
# trae un catálogo real: rubros, varias cuentas de bancos, subcuentas por proveedor, agrupadores
# truncados por Excel (216.1) y una cuenta complementaria (depreciación acumulada).
CATALOGO = [
    ["1000-000-000", "ACTIVO", "", "100"],
    ["1000-001-000", "ACTIVO A CORTO PLAZO", "1000-000-000", "100.01"],
    ["1120-000-000", "BANCOS", "1000-001-000", "102"],
    ["1120-001-000", "BANCO SANTANDER", "1120-000-000", "102.01"],
    ["1120-002-000", "BANCO BBVA", "1120-000-000", "102.01"],
    ["1150-000-000", "CLIENTES", "1000-001-000", "105"],
    ["1150-001-000", "CLIENTES DIVERSOS", "1150-000-000", "105.01"],
    ["1150-002-000", "CLIENTE ACME", "1150-000-000", "105.01"],
    ["1180-001-000", "IVA A FAVOR", "1180-000-000", "113.01"],
    ["1180-002-000", "ISR A FAVOR", "1180-000-000", "113.02"],
    ["1180-003-000", "IVA RETENIDO POR CLIENTES", "1180-000-000", "113.01"],
    ["1200-001-000", "IVA ACREDITABLE PAGADO", "1200-000-000", "118.01"],
    ["1201-001-000", "IVA POR ACREDITAR", "1201-000-000", "119.01"],
    ["1360-001-000", "DEPRECIACION EQUIPO DE TRANSPORTE", "1360-000-000", "171.03"],
    ["2110-000-000", "PROVEEDORES", "2000-001-000", "201"],
    ["2110-001-000", "PAPELERIA DEL NORTE", "2110-000-000", "201.01"],
    ["2110-002-000", "PROVEEDORES DIVERSOS", "2110-000-000", "201.01"],
    ["2120-001-000", "ROSARIO HIDALGO", "2120-000-000", "205.01"],
    ["2120-002-000", "ACREEDORES DIVERSOS", "2120-000-000", "205.01"],
    ["2140-001-000", "IVA POR PAGAR", "2140-000-000", "213.01"],
    ["2150-001-000", "RETENCIONES ISR POR SUELDOS Y SALARIOS", "2150-000-000", "216.01"],
    ["2150-003-000", "RETENCIONES ISR 10% HONORARIOS", "2150-000-000", "216.04"],
    ["2150-004-000", "RETENCIONES ISR 10% ARRENDAMIENTOS", "2150-000-000", "216.03"],
    ["2150-005-000", "RETENCIONES IVA PERSONAS FISICAS", "2150-000-000", "216.1"],
    ["2180-001-000", "IVA COBRADO", "2180-000-000", "208.01"],
    ["2181-001-000", "IVA NO COBRADO", "2181-000-000", "209.01"],
    ["3300-001-000", "UTILIDAD DE EJERCICIOS ANTERIORES", "3300-000-000", "304.01"],
    ["3300-002-000", "PERDIDA DE EJERCICIOS ANTERIORES", "3300-000-000", "304.02"],
    ["3400-001-000", "UTILIDAD DEL EJERCICIO", "3400-000-000", "305.01"],
    ["4100-001-000", "VENTAS AL 16%", "4100-000-000", "401.01"],
    ["4100-002-000", "INGRESOS POR SERVICIOS", "4100-000-000", "401.01"],
    ["4200-001-000", "DESCUENTOS Y DEVOLUCIONES AL 16%", "4200-000-000", "402.01"],
    ["6100-001-000", "SUELDOS Y SALARIOS", "6100-000-000", "601.01"],
    ["6100-029-000", "PAPELERIA Y ARTICULOS DE OFICINA", "6100-000-000", "601.55"],
    ["6100-083-000", "GASTOS NO DEDUCIBLES", "6100-000-000", "601.83"],
    ["6100-084-000", "OTROS GASTOS GENERALES", "6100-000-000", "601.84"],
    ["6100-085-000", "CASETAS", "6100-000-000", "601.84"],
]


# Lo que el contador decide para el catálogo de prueba: el banco principal y lo que no aplica.
LISTO = {"bancos": "1120-001-000", "ieps_trasladado": "-", "anticipo_proveedores": "-", "anticipo_clientes": "-"}


class Catalogo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def csv(self, filas=CATALOGO, nombre="catalogo.csv", encabezados=ENCABEZADOS):
        ruta = self.dir / nombre
        with ruta.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(encabezados)
            w.writerows(filas)
        return ruta

    def asignadas(self, manuales=None, filas=CATALOGO):
        cuentas, _ = leer_catalogo_excel(self.csv(filas))
        return {a.clave: a.numero for a in asignar_claves(cuentas, manuales)}


class LecturaTests(Catalogo):
    def test_agrupador_truncado_por_excel(self):
        self.assertEqual([normalizar_agrupador(v) for v in ("216.1", 216.1, "102.01", 102.0, "100", "")],
                         ["216.10", "216.10", "102.01", "102", "100", ""])

    def test_naturaleza_por_agrupador(self):
        self.assertEqual([naturaleza_por_agrupador(a)
                          for a in ("102.01", "171.03", "201.01", "304.01", "304.02", "402.01", "601.84")],
                         ["D", "A", "A", "A", "D", "D", "D"])

    def test_csv_de_excel_en_windows_1252(self):
        ruta = self.dir / "ansi.csv"
        ruta.write_bytes("Num cuenta,Nombre,Agrupador SAT\n1360-001-000,DEPRECIACIÓN,171.03\n".encode("cp1252"))
        (c,), _ = leer_catalogo_excel(ruta)
        self.assertEqual(c.nombre, "DEPRECIACIÓN")

    def test_numeros_con_punto(self):
        filas = [["1120.000.000", "BANCOS", "", "102"], ["1120.001.000", "SANTANDER", "", "102.01"]]
        cuentas, _ = leer_catalogo_excel(self.csv(filas))
        self.assertEqual([c.detalle for c in cuentas], [False, True])

    def test_archivo_inexistente_o_no_soportado(self):
        for nombre in ("no_existe.xlsx", "catalogo.txt"):
            (self.dir / "catalogo.txt").write_text("x", encoding="utf-8")
            with self.subTest(nombre=nombre), self.assertRaises(ErrorCierre):
                leer_catalogo_excel(self.dir / nombre)

    def test_detalle_y_acumulativas(self):
        cuentas, problemas = leer_catalogo_excel(self.csv())
        detalle = {c.numero: c.detalle for c in cuentas}
        self.assertEqual(problemas, [])
        # 1120-000-000 agrupa a sus bancos; 1000-001-000 es el rubro "activo a corto plazo".
        self.assertEqual((detalle["1120-000-000"], detalle["1000-001-000"], detalle["1120-001-000"]),
                         (False, False, True))

    def test_encabezados_en_otra_fila_y_naturaleza_explicita(self):
        ruta = self.dir / "con_titulo.csv"
        with ruta.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["CATÁLOGO DE CUENTAS 2026"])
            w.writerow(["Número de cuenta", "Descripción", "Código agrupador", "Naturaleza"])
            w.writerow(["1360-001-000", "DEPRECIACION", "171.03", "Deudora"])
        (c,), _ = leer_catalogo_excel(ruta)
        self.assertEqual((c.naturaleza, c.naturaleza_deducida), ("D", False))

    def test_agrupador_invalido_y_repetidos(self):
        filas = CATALOGO[:4] + [["1120-001-000", "OTRA", "", "102.01"], ["9999-001-000", "SIN AGRUPADOR", "", "x"]]
        cuentas, problemas = leer_catalogo_excel(self.csv(filas))
        self.assertEqual(len(cuentas), 4)
        self.assertEqual(len(problemas), 2)

    def test_sin_encabezados(self):
        with self.assertRaises(ErrorCierre):
            leer_catalogo_excel(self.csv(encabezados=["a", "b", "c", "d"]))

    def test_xlsx(self):
        try:
            from openpyxl import Workbook
        except ImportError:
            self.skipTest("sin openpyxl")
        wb = Workbook()
        wb.active.append(ENCABEZADOS)
        for fila in CATALOGO:
            # Como en Excel: el agrupador como número.
            wb.active.append(fila[:3] + [float(fila[3])])
        ruta = self.dir / "catalogo.xlsx"
        wb.save(ruta)
        cuentas, _ = leer_catalogo_excel(ruta)
        self.assertEqual({c.numero: c.agrupador for c in cuentas}["2150-005-000"], "216.10")


class AsignacionTests(Catalogo):
    def test_reglas(self):
        a = self.asignadas()
        self.assertEqual(
            {k: a[k] for k in ("iva_acreditable_pagado", "clientes", "proveedores", "isr_retenido_terceros",
                               "iva_retenido_terceros", "gastos_generales", "sueldos", "ventas")},
            {"iva_acreditable_pagado": "1200-001-000",
             "clientes": "1150-001-000",          # "diversos", no la subcuenta de un cliente
             "proveedores": "2110-002-000",
             "isr_retenido_terceros": "2150-003-000",  # honorarios (216.04), no arrendamiento
             "iva_retenido_terceros": "2150-005-000",
             "gastos_generales": "6100-084-000",  # el nombre desempata contra "casetas"
             "sueldos": "6100-001-000",
             "ventas": "4100-001-000"})          # "16" desempata contra servicios

    def test_lo_dudoso_queda_sin_asignar(self):
        a = self.asignadas()
        # Dos bancos: no se elige. Los nombres separan el IVA a favor del retenido (los dos 113.01) y
        # la cuenta general de acreedores de la de una persona.
        self.assertEqual((a["bancos"], a["acreedores"], a["iva_retenido_clientes"], a["iva_a_favor"]),
                         (None, "2120-002-000", "1180-003-000", "1180-001-000"))

    def test_ninguna_parece_la_general(self):
        filas = [f for f in CATALOGO if f[0] != "2120-002-000"]
        cuentas, _ = leer_catalogo_excel(self.csv(filas))
        (a,) = [a for a in asignar_claves(cuentas) if a.clave == "acreedores"]
        self.assertEqual((a.numero, a.candidatos), (None, ["2120-001-000 ROSARIO HIDALGO"]))
        self.assertIn("ninguna parece", a.motivo)

    def test_manuales_mandan_y_se_reservan(self):
        a = self.asignadas({"bancos": "1120-002-000", "gastos_generales": "6100-085-000"})
        self.assertEqual((a["bancos"], a["gastos_generales"]), ("1120-002-000", "6100-085-000"))
        self.assertNotIn("6100-085-000", [v for k, v in a.items() if k != "gastos_generales"])

    def test_manuales_invalidos(self):
        for manuales in ({"banco": "1120-001-000"}, {"bancos": "1120-000-000"}, {"bancos": "9999"},
                         {"bancos": "1120-001-000", "clientes": "1120-001-000"}):
            with self.subTest(manuales=manuales), self.assertRaises(ErrorCierre):
                self.asignadas(manuales)

    def test_mismo_numero_que_la_generica(self):
        # Catálogo con la numeración del agrupador: 201-01 es la cuenta general de proveedores.
        filas = [["201-01", "Proveedores nacionales", "", "201.01"], ["201-02", "KENWORTH", "", "201.01"],
                 ["216-03", "ISR retenido por arrendamiento", "", "216.03"]]
        a = self.asignadas(filas=filas)
        self.assertEqual((a["proveedores"], a["isr_retenido_terceros"]), ("201-01", None))


class ImportarTests(Catalogo):
    def importar(self, manuales=None):
        destino = self.dir / "catalogo.json"
        return importar(self.csv(), destino, manuales), destino

    def test_json_listo_para_el_cierre(self):
        reporte, destino = self.importar(LISTO)
        self.assertTrue(reporte["listo_para_cierre"])
        cat = catalogo_vigente(destino)
        self.assertEqual(cat.cuentas["bancos"][:3], ("1120-001-000", "BANCO SANTANDER", "102.01"))
        # Las demás cuentas de detalle quedan con su número como clave; las acumulativas no.
        self.assertIn("6100-029-000", cat.cuentas)
        self.assertNotIn("1120-000-000", cat.cuentas)
        self.assertEqual(cat.resolver("1120-001-000"), "bancos")

    def test_sin_asignar_no_esta_listo(self):
        reporte, _ = self.importar({"bancos": "1120-001-000"})
        self.assertEqual((reporte["json_valido"], reporte["listo_para_cierre"]), (True, False))
        self.assertEqual(sorted(reporte["sin_asignar"]), ["anticipo_clientes", "anticipo_proveedores", "ieps_trasladado"])

    def test_reimportar_conserva_asignaciones(self):
        self.importar(LISTO)
        reporte, destino = self.importar()
        self.assertTrue(reporte["listo_para_cierre"])
        self.assertEqual(reporte["asignadas"]["bancos"], "1120-001-000")
        self.assertEqual(catalogo_vigente(destino).cuentas["bancos"][0], "1120-001-000")

    def test_reimportar_moviendo_una_cuenta_de_clave(self):
        self.importar({**LISTO, "iva_retenido_clientes": "1180-003-000"})
        reporte, _ = self.importar({"iva_a_favor": "1180-003-000"})
        self.assertEqual(reporte["asignadas"]["iva_a_favor"], "1180-003-000")
        self.assertNotEqual(reporte["asignadas"].get("iva_retenido_clientes"), "1180-003-000")

    def test_reimportar_invalido_no_reemplaza_el_que_funciona(self):
        reporte, destino = self.importar(LISTO)
        self.assertTrue(reporte["listo_para_cierre"])
        antes = destino.read_text(encoding="utf-8")
        # El cliente agrega una cuenta con el número genérico de IEPS (208-02), que marcó como no aplica:
        # el JSON nuevo ya no carga, y el que funcionaba se conserva.
        filas = CATALOGO + [["208-02", "PAPELERIA SUCURSAL", "", "601.55"]]
        reporte = importar(self.csv(filas), destino)
        self.assertFalse(reporte["json_valido"])
        self.assertEqual(destino.read_text(encoding="utf-8"), antes)
        self.assertEqual(Path(reporte["archivo"]).name, "catalogo.nuevo.json")

    def test_reimportar_no_borra_cambios(self):
        _, destino = self.importar(LISTO)
        datos = json.loads(destino.read_text(encoding="utf-8"))
        datos["_cambios"] = [{"desde": "2026-12", "clave": "bancos", "cuenta": ["1120-002-000", "BBVA", "102.01", "D"]}]
        destino.write_text(json.dumps(datos), encoding="utf-8")
        with self.assertRaises(ErrorCierre):
            self.importar()
        importar(self.csv(), destino, forzar=True)
        self.assertNotIn("_cambios", json.loads(destino.read_text(encoding="utf-8")))

    def test_cli(self):
        csv_ = self.csv()
        salida = self.dir / "c.json"
        with contextlib.redirect_stdout(io.StringIO()):
            pendiente = main(["importar-catalogo", str(csv_), "--salida", str(salida)])
            listo = main(["importar-catalogo", str(csv_), "--salida", str(salida),
                          *[f"--asignar={k}={v}" for k, v in LISTO.items()]])
        self.assertEqual((pendiente, listo), (3, 0))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["importar-catalogo", str(csv_), "--salida", str(salida), "--asignar", "bancos"]), 1)

    def test_choque_con_la_cuenta_generica(self):
        filas = [["113-01", "IVA a favor", "", "113.01"]]
        reporte = importar(self.csv(filas), self.dir / "c.json")
        self.assertFalse(reporte["listo_para_cierre"])
        self.assertTrue([p for p in reporte["problemas"] if "iva_retenido_clientes" in p and "113-01" in p])


class CierreConCatalogoTests(Base):
    def test_polizas_con_las_cuentas_del_cliente(self):
        ruta = self.dir / "catalogo.csv"
        with ruta.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(ENCABEZADOS)
            w.writerows(CATALOGO)
        destino = self.dir / "catalogo.json"
        reporte = importar(ruta, destino, LISTO)
        self.assertTrue(reporte["listo_para_cierre"], reporte["problemas"])
        # cuentas_por_proveedor acepta el número del cliente directamente.
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"), catalogo=str(destino),
                            cuentas_por_proveedor={PROV_HONORARIOS: "6100-029-000"})
        r = cierre_mensual(cfg, 2026, 11, self.dir / "salida")
        self.assertEqual((r["polizas_descuadradas"], str(r["iva_a_cargo"])), (0, "944.00"))
        cuentas = {(f["concepto"].startswith("Factura recibida " + PROV_HONORARIOS), f["cuenta"])
                   for f in _hoja(r["archivos"], "Polizas")}
        # El gasto del proveedor cae en la cuenta del cliente que se le asignó al proveedor, y el resto
        # de las pólizas usa los números del catálogo importado, no los genéricos.
        self.assertIn((True, "6100-029-000"), cuentas)
        self.assertTrue({"1120-001-000", "1200-001-000", "2110-002-000"} <= {c for _, c in cuentas})
        self.assertFalse({c for _, c in cuentas} & {"102-01", "118-01", "201-01"})


class SaldosPorNumeroTests(Catalogo):
    def test_saldo_capturado_con_el_numero_pasa_a_la_clave(self):
        destino = self.dir / "catalogo.json"
        importar(self.csv(), destino, LISTO)
        cat = catalogo_vigente(destino)
        saldos = preparar_saldos({"1120-001-000": Decimal("5000"), "bancos": Decimal("100"),
                                  "6100-029-000": Decimal("7")}, cat, {})
        self.assertEqual(saldos["bancos"], Decimal("5100"))
        self.assertEqual(saldos["6100-029-000"], Decimal("7"))
        self.assertNotIn("1120-001-000", saldos)


def _hoja(archivos, nombre):
    """Filas de una hoja del Excel del cierre, o de su CSV cuando no está openpyxl."""
    for ruta in map(Path, archivos):
        if ruta.suffix == ".xlsx":
            from openpyxl import load_workbook
            filas = list(load_workbook(ruta, read_only=True)[nombre].iter_rows(values_only=True))
            return [dict(zip(filas[0], f, strict=False)) for f in filas[1:]]
        if ruta.name.endswith(f"_{nombre}.csv"):
            with ruta.open(encoding="utf-8-sig", newline="") as f:
                return list(csv.DictReader(f))
    raise AssertionError(f"sin hoja {nombre} en {archivos}")


if __name__ == "__main__":
    unittest.main()
