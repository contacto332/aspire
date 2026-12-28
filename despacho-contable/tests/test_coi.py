import csv
import json
import unittest
from decimal import Decimal as D
from pathlib import Path

from despacho.cierre import ConfigCliente, cierre_mensual
from despacho.cli import main
from despacho.coi import COLUMNAS, escribir_importable, generar_terceros
from despacho.polizas import CATALOGO_BASE

from tests.fabrica import CLIENTE, PROV_69B, PROV_HONORARIOS, PROV_PAPELERIA
from tests.test_despacho import Base

CATALOGO = {**CATALOGO_BASE, "honorarios": ("6100-008-001", "Personas Morales", "601.34", "D")}


def renglones_coi(ruta: Path) -> tuple[list, list[tuple]]:
    """(encabezados, renglones) de la hoja de importación.

    openpyxl es opcional: sin él, ``escribir_importable`` deja un CSV con la misma hoja
    (sin la fila de instrucciones), y CI corre las pruebas también así.
    """
    if not ruta.exists():
        ruta = ruta.with_suffix(".csv")
    if ruta.suffix == ".csv":
        with open(ruta, encoding="utf-8-sig", newline="") as f:
            filas = list(csv.reader(f))
        return filas[0], [tuple(x) for x in filas[1:]]
    from openpyxl import load_workbook
    hoja = load_workbook(ruta)["Hoja1"]
    return [c.value for c in hoja[2]], list(hoja.iter_rows(min_row=3, values_only=True))


class TercerosCOITests(Base):
    def terceros(self, **kw):
        return generar_terceros(self.clas, (2026, 11), (2026, 11), kw.pop("cuentas", {}), CATALOGO, **kw)

    def test_un_renglon_por_proveedor_con_facturas_del_mes(self):
        self.assertEqual([t.rfc for t in self.terceros()], sorted([PROV_PAPELERIA, PROV_69B, PROV_HONORARIOS]))

    def test_renglon_de_la_plantilla(self):
        t = next(t for t in self.terceros(cuentas={PROV_HONORARIOS: "honorarios"}) if t.rfc == PROV_HONORARIOS)
        fila = t.fila_coi()
        self.assertEqual(list(fila), COLUMNAS)
        self.assertEqual({k: v for k, v in fila.items() if v}, {
            "RFC": PROV_HONORARIOS, "TIPO DE TERCERO": "04", "NOMBRE": "CONTADOR EXTERNO",
            # Retiene ISR: servicios profesionales, igual que en la DIOT.
            "TIPO DE OPERACIÓN": "03", "CUENTA DE GASTOS ASOCIADA": "6100-008-001", "¿ES PROVEEDOR?": "S",
            "METODO DE PAGO": "03",
        })
        self.assertFalse(t.sin_asignar)

    def test_sin_cuenta_usa_la_general_y_lo_avisa(self):
        t = next(t for t in self.terceros() if t.rfc == PROV_PAPELERIA)
        self.assertEqual((t.num_cuenta, t.tipo_operacion, t.forma_pago), ("601-84", "85", "01"))
        self.assertTrue(t.sin_asignar)
        self.assertIn("Sin cuenta asignada", t.fila_detalle(1)["Criterio / Observación Contable"])

    def test_importes_y_no_deducibles_en_el_detalle(self):
        t = next(t for t in self.terceros() if t.rfc == PROV_69B)
        d = t.fila_detalle(1)
        self.assertEqual((d["CFDIs"], d["Subtotal / Importe"], d["IVA Trasladado"], d["Total Facturado"]),
                         (1, D("2000.00"), D("320.00"), D("2320.00")))
        self.assertIn("No deducible", d["Criterio / Observación Contable"])

    def test_operacion_de_la_cartera_y_claves_que_coi_no_acepta(self):
        t = {t.rfc: t for t in self.terceros(tipos_operacion={PROV_PAPELERIA: "06", PROV_69B: "87"})}
        self.assertEqual(t[PROV_PAPELERIA].tipo_operacion, "06")
        self.assertEqual(t[PROV_69B].tipo_operacion, "85")
        self.assertIn("85, 03 y 06", "; ".join(t[PROV_69B].observaciones))

    def test_fuera_del_periodo_no_hay_terceros(self):
        self.assertEqual(generar_terceros(self.clas, (2026, 12), (2026, 12), {}, CATALOGO), [])

    def test_libro_con_la_plantilla_y_texto(self):
        destino = escribir_importable(self.terceros(), self.dir / "coi.xlsx")
        encabezados, renglones = renglones_coi(destino)
        self.assertEqual(encabezados, COLUMNAS)
        self.assertEqual([r[1] for r in renglones], ["04", "04", "04"])  # con el cero: COI lo espera como texto
        if destino.suffix != ".xlsx":
            return
        from openpyxl import load_workbook
        wb = load_workbook(destino)
        self.assertEqual(wb.sheetnames, ["Hoja1", "Detalle_Asignacion", "Resumen_Cuentas"])
        self.assertTrue(wb["Hoja1"]["A1"].value.startswith("RFC del tercero"))
        resumen = list(wb["Resumen_Cuentas"].values)
        self.assertEqual(resumen[1][:5], ("601-84", "Otros gastos generales", 3, 3, 10000))


class CierreCOITests(Base):
    def test_cierre_mensual_genera_el_importable(self):
        cfg = ConfigCliente(rfc=CLIENTE, carpeta_xml=str(self.dir / "xml"))
        r = cierre_mensual(cfg, 2026, 11, self.dir / "salida")
        self.assertEqual(r["terceros_coi"], 3)
        _, renglones = renglones_coi(self.dir / "salida" / CLIENTE / "2026-11" / f"COI_terceros_{CLIENTE}_202611.xlsx")
        self.assertEqual(len(renglones), 3)

    def test_comando_del_ejercicio(self):
        cuentas = self.dir / "cuentas.json"
        cuentas.write_text(json.dumps({PROV_HONORARIOS: "gastos_no_deducibles"}), encoding="utf-8")
        codigo = main(["coi-terceros", "--rfc", CLIENTE.lower(), "--xml", str(self.dir / "xml"), "--anio", "2026",
                       "--cuentas", str(cuentas), "--salida", str(self.dir / "salida")])
        self.assertEqual(codigo, 0)
        _, renglones = renglones_coi(self.dir / "salida" / CLIENTE / f"COI_terceros_{CLIENTE}_2026.xlsx")
        filas = {f[0]: f for f in renglones}
        self.assertEqual(filas[PROV_HONORARIOS][7], "601-83")
        self.assertEqual(filas[PROV_PAPELERIA][7], "601-84")


if __name__ == "__main__":
    unittest.main()
