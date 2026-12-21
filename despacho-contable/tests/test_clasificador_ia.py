import json
import unittest
from types import SimpleNamespace

from despacho.cfdi import leer_cfdi
from despacho.clasificador import clasificar
from despacho.clasificador_ia import (
    ErrorClasificacionIA, aplicar_sugerencias, proveedores_sin_cuenta, sugerir_cuentas,
)
from despacho.polizas import CATALOGO_BASE

from tests.fabrica import CLIENTE, PROV_HONORARIOS, PROV_PAPELERIA, comprobante


class ClienteFalso:
    """Imita ``anthropic.Anthropic().beta.messages.create``: guarda las solicitudes y
    devuelve las respuestas programadas en orden."""

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.solicitudes: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **params):
        self.solicitudes.append(params)
        return self.respuestas.pop(0)


def respuesta(stop_reason="end_turn", sugerencias=None):
    texto = json.dumps({"sugerencias": sugerencias or []})
    return SimpleNamespace(stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=texto)],
                           stop_details=None)


def sugerencia(id_, cuenta="gastos_generales", confianza="alta", no_deducible=False):
    return {"id": id_, "cuenta": cuenta, "confianza": confianza, "posible_no_deducible": no_deducible,
            "justificacion": "Clave 84111506, servicios contables."}


class SugerirCuentasTests(unittest.TestCase):
    def setUp(self):
        cfdis = []
        for semilla, emisor, nombre in (("a", PROV_HONORARIOS, "CONTADOR EXTERNO"),
                                        ("b", PROV_PAPELERIA, "PAPELERIA")):
            _nombre, xml = comprobante(semilla=semilla, tipo="I", fecha="2026-11-10T10:00:00", emisor=emisor,
                                       receptor=CLIENTE, subtotal="1000", nombre_emisor=nombre)
            cfdis.append(leer_cfdi(xml))
        self.clasificados, _ = clasificar(cfdis, CLIENTE)

    def test_no_envia_rfc_y_restringe_cuentas_al_catalogo(self):
        cliente = ClienteFalso(respuesta(sugerencias=[sugerencia(0), sugerencia(1)]))
        sugerir_cuentas(self.clasificados, CATALOGO_BASE, {}, cliente=cliente)
        params = cliente.solicitudes[0]
        cuerpo = json.dumps(params, ensure_ascii=False)
        self.assertNotIn(PROV_HONORARIOS, cuerpo)
        self.assertNotIn(PROV_PAPELERIA, cuerpo)
        enum = (params["output_config"]["format"]["schema"]["properties"]["sugerencias"]["items"]
                ["properties"]["cuenta"]["enum"])
        self.assertTrue(set(enum) <= set(CATALOGO_BASE))
        self.assertIn("gastos_generales", enum)
        self.assertNotIn("bancos", enum)
        self.assertEqual(params["fallbacks"], "default")

    def test_sin_nombres(self):
        cliente = ClienteFalso(respuesta(sugerencias=[sugerencia(0), sugerencia(1)]))
        sugerir_cuentas(self.clasificados, CATALOGO_BASE, {}, cliente=cliente, enviar_nombres=False)
        self.assertNotIn("PAPELERIA", cliente.solicitudes[0]["messages"][0]["content"])

    def test_omite_proveedores_ya_asignados(self):
        conocidos = {PROV_HONORARIOS: "gastos_generales"}
        self.assertEqual(list(proveedores_sin_cuenta(self.clasificados, conocidos)), [PROV_PAPELERIA])
        conocidos[PROV_PAPELERIA] = "gastos_generales"
        cliente = ClienteFalso()
        self.assertEqual(sugerir_cuentas(self.clasificados, CATALOGO_BASE, conocidos, cliente=cliente), [])
        self.assertEqual(cliente.solicitudes, [])

    def test_mapea_id_a_rfc_y_descarta_respuestas_invalidas(self):
        cliente = ClienteFalso(respuesta(sugerencias=[sugerencia(0), sugerencia(1, cuenta="inventada")]))
        resultado = sugerir_cuentas(self.clasificados, CATALOGO_BASE, {}, cliente=cliente)
        self.assertEqual([s.rfc for s in resultado], [sorted([PROV_HONORARIOS, PROV_PAPELERIA])[0]])

    def test_reintenta_una_vez_si_falla_el_esquema(self):
        cliente = ClienteFalso(respuesta("schema_enforcement_failed"),
                               respuesta(sugerencias=[sugerencia(0), sugerencia(1)]))
        self.assertEqual(len(sugerir_cuentas(self.clasificados, CATALOGO_BASE, {}, cliente=cliente)), 2)
        self.assertEqual(len(cliente.solicitudes), 2)

    def test_rechazo_y_corte_levantan_error(self):
        for motivo in ("refusal", "max_tokens"):
            with self.subTest(motivo=motivo), self.assertRaises(ErrorClasificacionIA):
                sugerir_cuentas(self.clasificados, CATALOGO_BASE, {}, cliente=ClienteFalso(respuesta(motivo)))

    def test_aplicar_solo_confianza_alta_sin_sobrescribir(self):
        cliente = ClienteFalso(respuesta(sugerencias=[sugerencia(0, confianza="alta"),
                                                      sugerencia(1, confianza="media")]))
        sugerencias = sugerir_cuentas(self.clasificados, CATALOGO_BASE, {}, cliente=cliente)
        primero, segundo = sorted([PROV_HONORARIOS, PROV_PAPELERIA])
        self.assertEqual(aplicar_sugerencias({}, sugerencias), {primero: "gastos_generales"})
        self.assertEqual(aplicar_sugerencias({primero: "sueldos"}, sugerencias), {primero: "sueldos"})
        sugerencias[0].posible_no_deducible = True
        self.assertEqual(aplicar_sugerencias({}, sugerencias), {})
        self.assertEqual(aplicar_sugerencias({}, sugerencias, "media"), {segundo: "gastos_generales"})


if __name__ == "__main__":
    unittest.main()
