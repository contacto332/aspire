"""Importa el catálogo de cuentas del cliente desde Excel y lo liga con las claves de la herramienta.

La herramienta registra con claves fijas (``bancos``, ``iva_acreditable_pagado``,
``gastos_generales``...). El catálogo del cliente trae sus propios números. Este módulo lee el
Excel, decide qué cuenta del cliente corresponde a cada clave y escribe el JSON que usa
``catalogo_vigente``: las claves ligadas a la cuenta del cliente y las demás cuentas de detalle
con su número como clave, para usarlas en ``cuentas_por_proveedor``.

Formato que exportan Contalink y las plantillas del despacho (una fila de encabezados)::

    Num cuenta    | Nombre                 | Cuenta Padre | Agrupador SAT
    1120-000-000  | BANCOS                 | 1000-001-000 | 102
    1120-001-000  | BANCO SANTANDER 1309-8 | 1120-000-000 | 102.01
    2150-005-000  | RETENCIONES IVA PF     | 2150-000-000 | 216.1

Detalles que se corrigen al leer:

- Excel guarda el agrupador como número y pierde el cero final: ``216.1`` es ``216.10``.
- La columna "Cuenta Padre" suele venir mal capturada, así que una cuenta es acumulativa si otra
  cuenta empieza con su número sin los segmentos finales en cero (``1120-000-000`` agrupa a
  ``1120-001-000``; ``1150-001-000`` agrupa a ``1150-001-001``).
- Sin columna de naturaleza, se deduce del agrupador (rubro 1 deudora, 2 y 3 acreedoras...),
  con las cuentas complementarias del Anexo 24 (depreciación acumulada, estimaciones).
"""

from __future__ import annotations

import csv
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .catalogo import Cuenta, ErrorCierre, catalogo_vigente
from .polizas import CATALOGO_BASE


@dataclass
class CuentaCliente:
    numero: str
    nombre: str
    agrupador: str
    naturaleza: str
    naturaleza_deducida: bool
    detalle: bool = True


@dataclass
class Asignacion:
    clave: str
    numero: str | None
    motivo: str
    candidatos: list[str] = field(default_factory=list)
    no_aplica: bool = False


# ``--asignar clave=-``: la clave no aplica al cliente (sin IEPS, sin anticipos...). Se queda con la
# cuenta genérica, que sólo aparece en la balanza si algún CFDI la llega a usar.
NO_APLICA = "-"


# Clave -> (agrupadores del Anexo 24 en orden de preferencia, palabras que la distinguen en el nombre,
# si las palabras son obligatorias). Las obligatorias separan claves que comparten agrupador, como
# el IVA a favor y el IVA retenido por clientes (los dos 113.01), y evitan ligar la cuenta general de
# clientes o proveedores a la subcuenta de un tercero sólo porque es la única con ese agrupador.
_REGLAS: dict[str, tuple[tuple[str, ...], tuple[str, ...], bool]] = {
    "bancos": (("102.01",), (), False),
    "clientes": (("105.01",), ("diversos", "varios", "general", "contado", "nacional", "publico"), True),
    "iva_acreditable_pagado": (("118.01",), (), False),
    "iva_pendiente_pago": (("119.01",), ("iva por acreditar", "pendiente"), False),
    "anticipo_proveedores": (("120.01",), ("diversos", "varios", "general"), True),
    "isr_retenido_clientes": (("113.02",), ("isr",), False),
    "iva_retenido_clientes": (("113.01",), ("retenid",), True),
    "anticipo_clientes": (("206.01",), ("diversos", "varios", "general"), True),
    "proveedores": (("201.01",), ("diversos", "varios", "general", "nacional"), True),
    "acreedores": (("205.01", "205.02"), ("diversos", "varios", "general"), True),
    "iva_trasladado_cobrado": (("208.01",), (), False),
    "iva_trasladado_no_cobrado": (("209.01",), (), False),
    "ieps_trasladado": (("208.02",), (), False),
    "isr_retenido_sueldos": (("216.01",), ("sueldo", "salario", "ispt", "i.s.p.t"), False),
    # 216.04 es ISR retenido por servicios profesionales; 216.03, por arrendamiento.
    "isr_retenido_terceros": (("216.04", "216.03"), ("honorario", "profesional"), False),
    "iva_retenido_terceros": (("216.10",), ("personas fisicas", "honorario"), False),
    "ventas": (("401.01",), ("16", "gravad"), False),
    "devoluciones_ventas": (("402.01",), (), False),
    "gastos_generales": (("601.84", "602.84", "603.84"), ("otros gastos", "generales", "diversos", "varios"), False),
    "gastos_no_deducibles": (("601.83", "602.83", "603.83"), ("no deducible",), False),
    "sueldos": (("601.01", "602.01", "603.01"), ("sueldo",), False),
    "iva_a_favor": (("113.01",), ("favor",), True),
    "iva_por_pagar": (("213.01",), (), False),
    "utilidades_anteriores": (("304.01", "304.03"), ("utilidad", "resultado"), False),
    "perdidas_anteriores": (("304.02",), ("perdida",), False),
    "resultado_ejercicio": (("305.01", "305.03"), ("utilidad", "resultado"), False),
}

# Agrupadores de mayor cuya naturaleza no es la de su rubro (Anexo 24, código agrupador del SAT).
_ACREEDORAS_EN_ACTIVO = {"108", "116", "171", "172", "183"}
# Pérdidas de ejercicios anteriores y del ejercicio: deudoras dentro del capital (rubro 3).
_DEUDORAS_EN_CAPITAL = {"304.02", "305.02"}
_DEUDORAS_EN_INGRESOS = {"402"}
_ACREEDORAS_EN_COSTOS = {"503"}
_ACREEDORAS_EN_RESULTADO_INTEGRAL = {"702", "704"}

# Agrupadores de respaldo que sólo valen si el nombre lo confirma: 216.03 es ISR retenido por
# arrendamiento en el Anexo 24; se usa para honorarios sólo si la cuenta dice "honorarios".
_SOLO_CON_PALABRA = {"isr_retenido_terceros": {"216.03"}}

# Clave del JSON con los datos de la importación (asignaciones a mano); el cargador del cierre la ignora.
_METADATOS = "_importado"

_GENERALES = {"clientes", "proveedores", "acreedores", "anticipo_proveedores", "anticipo_clientes"}
_RUBROS = {"100", "200", "300", "400", "500", "600", "700", "800"}

_ENCABEZADOS = {
    "numero": ("num cuenta", "numero de cuenta", "no. cuenta", "cuenta", "num_cta", "numero"),
    "nombre": ("nombre", "descripcion", "nombre de la cuenta"),
    "agrupador": ("agrupador sat", "codigo agrupador", "agrupador", "cod agrupador"),
    "naturaleza": ("naturaleza", "natur"),
}


def _normal(texto: object) -> str:
    sin_acentos = unicodedata.normalize("NFKD", str(texto or "")).encode("ascii", "ignore").decode()
    return " ".join(sin_acentos.lower().split())


def normalizar_agrupador(valor: object) -> str:
    """``216.1`` → ``216.10``; ``102.0`` (celda numérica) → ``102``; vacío → ``""``."""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    texto = str(valor or "").strip()
    if not texto:
        return ""
    mayor, _, sub = texto.partition(".")
    return f"{mayor}.{sub.ljust(2, '0')}" if sub else mayor


def naturaleza_por_agrupador(agrupador: str) -> str:
    mayor = agrupador.split(".")[0]
    rubro = mayor[:1]
    if rubro == "1":
        return "A" if mayor in _ACREEDORAS_EN_ACTIVO else "D"
    if agrupador in _DEUDORAS_EN_CAPITAL:
        return "D"
    if rubro in ("2", "3"):
        return "A"
    if rubro == "4":
        return "D" if mayor in _DEUDORAS_EN_INGRESOS else "A"
    if rubro == "5":
        return "A" if mayor in _ACREEDORAS_EN_COSTOS else "D"
    if rubro == "7":
        return "A" if mayor in _ACREEDORAS_EN_RESULTADO_INTEGRAL else "D"
    return "D"


def _naturaleza(valor: object) -> str | None:
    texto = _normal(valor)
    if texto in ("d", "deudora", "deudor"):
        return "D"
    if texto in ("a", "acreedora", "acreedor"):
        return "A"
    return None


def _filas(ruta: Path) -> list[list[object]]:
    if not ruta.is_file():
        raise ErrorCierre(f"No existe el archivo {ruta}")
    sufijo = ruta.suffix.lower()
    if sufijo == ".csv":
        # Excel guarda "CSV (delimitado por comas)" en Windows-1252 y "CSV UTF-8" en UTF-8: se prueban
        # los dos para que los acentos de los nombres (DEPRECIACIÓN) no detengan la lectura.
        for codificacion in ("utf-8-sig", "cp1252"):
            try:
                with ruta.open(encoding=codificacion, newline="") as f:
                    return [list(r) for r in csv.reader(f)]
            except UnicodeDecodeError:
                continue
        raise ErrorCierre(f"{ruta.name}: no pude leer el texto; guárdalo desde Excel como 'CSV UTF-8'")
    if sufijo not in (".xls", ".xlsx", ".xlsm"):
        raise ErrorCierre(f"{ruta.name}: formato no soportado; usa .xlsx, .xls o .csv")
    if sufijo == ".xls":
        try:
            import xlrd  # type: ignore[import-untyped]
        except ImportError as e:
            raise ErrorCierre(f"{ruta.name}: para leer .xls instala xlrd (pip install xlrd) o guárdalo como .xlsx") from e
        hoja = xlrd.open_workbook(str(ruta)).sheet_by_index(0)
        return [hoja.row_values(i) for i in range(hoja.nrows)]
    try:
        from openpyxl import load_workbook
    except ImportError as e:
        raise ErrorCierre(f"{ruta.name}: para leer .xlsx instala openpyxl (pip install openpyxl) o guárdalo como .csv") from e
    libro = load_workbook(ruta, read_only=True, data_only=True)
    try:
        return [list(r) for r in libro.worksheets[0].iter_rows(values_only=True)]
    finally:
        # En modo de sólo lectura el archivo queda abierto (y bloqueado en Windows) hasta cerrarlo.
        libro.close()


def _columnas(filas: list[list[object]]) -> tuple[int, dict[str, int]]:
    """Fila de encabezados y posición de cada columna. Busca en las primeras 20 filas."""
    for i, fila in enumerate(filas[:20]):
        textos = [_normal(c) for c in fila]
        cols: dict[str, int] = {}
        for campo, nombres in _ENCABEZADOS.items():
            for j, t in enumerate(textos):
                if t in nombres and j not in cols.values():
                    cols[campo] = j
                    break
        if {"numero", "nombre", "agrupador"} <= cols.keys():
            return i, cols
    raise ErrorCierre("No encontré los encabezados del catálogo en las primeras 20 filas de la primera hoja: se "
                      "necesitan columnas de número de cuenta, nombre y agrupador SAT (por ejemplo 'Num cuenta', "
                      "'Nombre', 'Agrupador SAT')")


def _prefijo(numero: str) -> tuple[str, ...]:
    """Segmentos del número sin los finales en cero: ``1120-000-000`` → ``("1120",)``.

    Acepta guion, punto o espacio como separador (``1120.001.000``).
    """
    partes = re.split(r"[-.\s]+", numero)
    while len(partes) > 1 and set(partes[-1]) == {"0"}:
        partes.pop()
    return tuple(partes)


def _texto_numero(valor: object) -> str:
    # xlrd entrega toda celda numérica como float: 1120.0 es la cuenta 1120.
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    return str(valor or "").strip()


def leer_catalogo_excel(ruta: str | Path) -> tuple[list[CuentaCliente], list[str]]:
    """Cuentas del archivo (.xlsx, .xls o .csv) y los problemas encontrados al leerlo."""
    ruta = Path(ruta)
    filas = _filas(ruta)
    inicio, cols = _columnas(filas)
    cuentas: list[CuentaCliente] = []
    problemas: list[str] = []
    vistos: set[str] = set()
    for n, fila in enumerate(filas[inicio + 1:], start=inicio + 2):
        def celda(campo: str, fila: list[object] = fila) -> object:
            j = cols.get(campo)
            return fila[j] if j is not None and j < len(fila) else None
        numero = _texto_numero(celda("numero"))
        if not numero:
            continue
        nombre = " ".join(str(celda("nombre") or "").split())
        agrupador = normalizar_agrupador(celda("agrupador"))
        if not re.fullmatch(r"\d{3}(\.\d{2})?", agrupador):
            problemas.append(f"Fila {n} ({numero}): agrupador '{celda('agrupador')}' inválido; la cuenta se omitió")
            continue
        if numero in vistos:
            problemas.append(f"Fila {n}: el número {numero} está repetido; se tomó el primero")
            continue
        vistos.add(numero)
        natur = _naturaleza(celda("naturaleza"))
        cuentas.append(CuentaCliente(numero, nombre or numero, agrupador, natur or naturaleza_por_agrupador(agrupador),
                                     natur is None))
    prefijos = [(_prefijo(c.numero), c) for c in cuentas]
    padres = {p for p, _ in prefijos}
    # Sin separadores en los números (1120001000) no se ve qué cuenta cuelga de cuál: entonces el
    # agrupador de mayor sin subcuenta (102 Bancos) indica la cuenta acumulativa.
    sin_separadores = all(len(re.split(r"[-.\s]+", c.numero)) == 1 for c in cuentas)
    for p, c in prefijos:
        # Acumulativa: otra cuenta cuelga de su prefijo (p. ej. 1120 agrupa a 1120-001), o lleva el
        # agrupador de un rubro completo (100 Activo, 100.01 Activo a corto plazo...).
        c.detalle = (not any(len(q) > len(p) and q[:len(p)] == p for q in padres)
                     and c.agrupador.split(".")[0] not in _RUBROS
                     and not (sin_separadores and "." not in c.agrupador))
    # En cuentas de orden (rubro 8) el agrupador no dice si es la cuenta o su contra cuenta, así que la
    # naturaleza deducida es una suposición: se reporta una sola vez, con las "contra" primero.
    orden = sorted((c for c in cuentas if c.detalle and c.naturaleza_deducida and c.agrupador.startswith("8")),
                   key=lambda c: "contra" not in _normal(c.nombre))
    if orden:
        ejemplos = "; ".join(f"{c.numero} {c.nombre}" for c in orden[:5])
        problemas.append(f"{len(orden)} cuentas de orden sin naturaleza en el Excel se tomaron como deudoras; "
                         f"confirma las contra cuentas, que suelen ser acreedoras (por ejemplo: {ejemplos})")
    return cuentas, problemas


def asignar_claves(cuentas: list[CuentaCliente], manuales: dict[str, str] | None = None) -> list[Asignacion]:
    """Elige la cuenta del cliente para cada clave de la herramienta. ``manuales`` (clave → número) manda."""
    manuales = manuales or {}
    if desconocidas := sorted(set(manuales) - set(CATALOGO_BASE)):
        raise ErrorCierre(f"--asignar: {', '.join(desconocidas)} no es una clave de la herramienta. "
                          f"Claves: {', '.join(CATALOGO_BASE)}")
    por_numero = {c.numero: c for c in cuentas}
    for clave, numero in manuales.items():
        if numero == NO_APLICA:
            continue
        if numero not in por_numero:
            raise ErrorCierre(f"--asignar {clave}={numero}: esa cuenta no está en el catálogo")
        if not por_numero[numero].detalle:
            raise ErrorCierre(f"--asignar {clave}={numero}: es una cuenta acumulativa; elige una de detalle")
    numeros_manuales = [n for n in manuales.values() if n != NO_APLICA]
    if repetidos := sorted({n for n in numeros_manuales if numeros_manuales.count(n) > 1}):
        raise ErrorCierre(f"--asignar: la cuenta {', '.join(repetidos)} está en más de una clave; cada clave "
                          "necesita su propia cuenta")
    detalle = [c for c in cuentas if c.detalle]
    # Las manuales se reservan antes que las automáticas para que ninguna clave las tome.
    usados = set(numeros_manuales)
    resultado = []
    for clave in CATALOGO_BASE:
        if manuales.get(clave) == NO_APLICA:
            resultado.append(Asignacion(clave, None, "no aplica al cliente", no_aplica=True))
            continue
        if clave in manuales:
            resultado.append(Asignacion(clave, manuales[clave], "asignada a mano"))
            continue
        agrupadores, palabras, obligatorias = _REGLAS[clave]
        numero_base, descripcion_base, *_ = CATALOGO_BASE[clave]
        candidatos = [c for a in agrupadores for c in detalle if c.agrupador == a and c.numero not in usados
                      and (c.agrupador not in _SOLO_CON_PALABRA.get(clave, ())
                           or any(p in _normal(c.nombre) for p in palabras))]
        # En las cuentas generales (clientes, proveedores...), el mismo número que la genérica basta
        # aunque el nombre no traiga la palabra clave. En las de IVA que comparten agrupador, no: el
        # 113-01 de un cliente puede ser su IVA a favor y no el IVA que le retienen.
        # Además debe llevar el agrupador preferido: la genérica de ISR retenido a terceros es 216-03,
        # que en un catálogo con la numeración del SAT es el ISR retenido por arrendamiento (216.03).
        mismo = [c for c in candidatos if c.numero == numero_base and c.agrupador == agrupadores[0]
                 and (not obligatorias or clave in _GENERALES)]
        descartadas = []
        if obligatorias and not mismo:
            descartadas = candidatos
            candidatos = [c for c in candidatos if any(p in _normal(c.nombre) for p in palabras)]
        elegida, motivo = _elegir(mismo or candidatos, agrupadores, palabras, numero_base, descripcion_base)
        if elegida:
            usados.add(elegida.numero)
        else:
            if candidatos:
                motivo = f"hay {len(candidatos)} cuentas posibles: elige una con --asignar {clave}=NUMERO"
            elif descartadas:
                # Hay cuentas con el agrupador, pero ninguna se ve como la general (p. ej. sólo
                # subcuentas de proveedores): se muestran para que el contador decida.
                motivo = (f"hay {len(descartadas)} cuentas con agrupador {' o '.join(agrupadores)}, pero ninguna "
                          f"parece la de '{descripcion_base}': créala o elige una con --asignar {clave}=NUMERO")
                candidatos = descartadas
            else:
                motivo = (f"no hay cuenta de detalle con agrupador {' o '.join(agrupadores)}: créala en el "
                          f"catálogo, elige una con --asignar {clave}=NUMERO o márcala con --asignar {clave}=-"
                          " si no aplica")
        resultado.append(Asignacion(clave, elegida.numero if elegida else None, motivo,
                                    [f"{c.numero} {c.nombre}" for c in candidatos[:8]]))
    return resultado


def _elegir(candidatos: list[CuentaCliente], agrupadores: tuple[str, ...], palabras: tuple[str, ...],
            numero_base: str, descripcion_base: str) -> tuple[CuentaCliente | None, str]:
    """Una cuenta sólo cuando la evidencia apunta a una; si no, ninguna y el contador elige.

    Orden: el mismo número que la cuenta genérica (catálogos con la numeración del agrupador, como
    ``216-10``); después, agrupador por agrupador en orden de preferencia, la única cuenta, la única
    con el nombre de la cuenta genérica o la única con una palabra clave. Si el agrupador preferido
    tiene varias cuentas sin una que destaque, no se sigue al siguiente: sería adivinar.
    """
    for c in candidatos:
        if c.numero == numero_base and c.agrupador == agrupadores[0]:
            return c, "mismo número que la cuenta genérica"
    for a in agrupadores:
        nivel = [c for c in candidatos if c.agrupador == a]
        if not nivel:
            continue
        if len(nivel) == 1:
            return nivel[0], f"única cuenta con agrupador {a}"
        for prueba, motivo in ((lambda n: n == _normal(descripcion_base), "nombre igual a la cuenta genérica"),
                               (lambda n: any(p in n for p in palabras), "agrupador y nombre")):
            coinciden = [c for c in nivel if prueba(_normal(c.nombre))]
            if len(coinciden) == 1:
                return coinciden[0], f"{motivo} ({a})"
        return None, ""
    return None, ""


def catalogo_json(cuentas: list[CuentaCliente], asignaciones: list[Asignacion]) -> dict[str, list[str]]:
    """JSON para ``catalogo_vigente``: claves ligadas y el resto de las cuentas de detalle por su número.

    Una clave sin cuenta del cliente no se escribe: sigue con la cuenta genérica de la herramienta y
    el reporte lo avisa, porque saldría en la balanza con un número que el cliente no tiene.
    """
    por_numero = {c.numero: c for c in cuentas}

    def fila(c: CuentaCliente) -> list[str]:
        cuenta: Cuenta = (c.numero, c.nombre, c.agrupador, c.naturaleza)
        return list(cuenta)

    datos: dict[str, list[str]] = {}
    ligadas = set()
    for a in asignaciones:
        if a.numero:
            datos[a.clave] = fila(por_numero[a.numero])
            ligadas.add(a.numero)
    for c in cuentas:
        if c.detalle and c.numero not in ligadas:
            datos[c.numero] = fila(c)
    return datos


def _anterior(destino: Path, nuevo: dict[str, list[str]], forzar: bool) -> dict[str, str]:
    """Asignaciones del JSON que ya existe en ``destino``; se detiene si sobrescribirlo perdería trabajo.

    El JSON del catálogo también guarda ``_cambios`` (cambios de cuentas por mes) y cuentas capturadas
    a mano: reimportar el Excel los borraría sin aviso y un mes anterior se recalcularía con las
    cuentas de hoy. Con ``forzar`` se sobrescribe de todos modos.
    """
    if not destino.exists():
        return {}
    try:
        datos = json.loads(destino.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        if forzar:
            return {}
        raise ErrorCierre(f"{destino}: ya existe y no se puede leer ({e}); usa otro --salida o --forzar") from e
    if not isinstance(datos, dict):
        datos = {}
    # Una cuenta se pierde si su número ya no está en el JSON nuevo, con cualquier clave: la que antes
    # iba por su número y ahora quedó ligada a ``bancos`` sigue ahí.
    numeros_nuevos = {v[0] for v in nuevo.values()}
    se_pierde = (["_cambios"] if datos.get("_cambios") else []) + sorted(
        k for k, v in datos.items() if not k.startswith("_")
        and not (isinstance(v, list) and v and v[0] in numeros_nuevos))
    if se_pierde and not forzar:
        raise ErrorCierre(f"{destino}: ya existe y al sobrescribirlo se perdería {', '.join(se_pierde[:10])}"
                          f"{' y más' if len(se_pierde) > 10 else ''}. Escribe en otro --salida y combina a mano, "
                          "o usa --forzar si ya no se necesitan")
    previas = datos.get(_METADATOS, {}).get("asignaciones", {}) if isinstance(datos.get(_METADATOS), dict) else {}
    return {k: v for k, v in previas.items() if isinstance(k, str) and isinstance(v, str)}


def importar(ruta_excel: str | Path, destino: str | Path, manuales: dict[str, str] | None = None,
             forzar: bool = False) -> dict:
    """Lee el Excel, escribe el JSON del catálogo y devuelve el reporte de lo que falta revisar.

    Las asignaciones a mano de una importación anterior al mismo ``destino`` se reutilizan, para que
    reimportar el Excel (por ejemplo, cuando el cliente abre otro banco) no regrese ``bancos`` a la
    cuenta genérica y su saldo quede separado de la cuenta real.
    """
    cuentas, problemas = leer_catalogo_excel(ruta_excel)
    if not cuentas:
        raise ErrorCierre(f"{Path(ruta_excel).name}: no se leyó ninguna cuenta")
    destino = Path(destino)
    if not destino.parent.is_dir():
        raise ErrorCierre(f"No existe la carpeta de --salida: {destino.parent}")
    por_numero = {c.numero: c for c in cuentas}
    vistas = _anterior(destino, {}, forzar=True) if destino.exists() else {}
    reutilizadas = {}
    for clave, numero in vistas.items():
        # Lo que el usuario asigna ahora manda: si da a otra clave el número de una asignación
        # anterior, la anterior se descarta en vez de chocar con ella.
        if clave in (manuales or {}) or clave not in CATALOGO_BASE or numero in (manuales or {}).values():
            continue
        if numero == NO_APLICA or (numero in por_numero and por_numero[numero].detalle):
            reutilizadas[clave] = numero
        else:
            problemas.append(f"'{clave}' estaba asignada a {numero}, que ya no está en el Excel como cuenta de "
                             f"detalle: vuelve a asignarla con --asignar {clave}=NUMERO")
    manuales = {**reutilizadas, **(manuales or {})}
    asignaciones = asignar_claves(cuentas, manuales)
    for a in asignaciones:
        numero_base = CATALOGO_BASE[a.clave][0]
        if not a.numero and numero_base in por_numero:
            # La cuenta genérica se queda en el catálogo con su número y chocaría con la del cliente.
            problemas.append(f"'{a.clave}' no tiene cuenta y su número genérico {numero_base} ya es "
                             f"'{por_numero[numero_base].nombre}' en el catálogo del cliente: agrega una cuenta "
                             f"para '{a.clave}' y asígnala con --asignar {a.clave}=NUMERO")
        if a.numero and a.clave in manuales and por_numero[a.numero].agrupador not in _REGLAS[a.clave][0]:
            # No se bloquea (el contador puede tener razones), pero un banco en una cuenta de gasto es un error.
            problemas.append(f"'{a.clave}' quedó en {a.numero} con agrupador {por_numero[a.numero].agrupador}; "
                             f"se esperaba {' o '.join(_REGLAS[a.clave][0])}. Confírmalo")
    cuentas_json = catalogo_json(cuentas, asignaciones)
    _anterior(destino, cuentas_json, forzar)
    datos: dict[str, object] = dict(cuentas_json)
    datos[_METADATOS] = {"origen": Path(ruta_excel).name, "asignaciones": dict(sorted(manuales.items()))}
    # Se escribe aparte y se valida con el mismo cargador del cierre antes de reemplazar: un JSON que
    # no carga no debe tomar el lugar de un catálogo que funciona, porque detendría el cierre del cliente.
    nuevo = destino.with_name(destino.stem + ".nuevo" + destino.suffix)
    nuevo.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        catalogo_vigente(nuevo)
        valido = True
    except ErrorCierre as e:
        problemas.append(f"El JSON todavía no sirve para el cierre: {e}")
        valido = False
    if valido or forzar or not destino.exists():
        nuevo.replace(destino)
    else:
        problemas.append(f"{destino} no se reemplazó y sigue como estaba; el resultado quedó en {nuevo}")
        destino = nuevo
    sin_asignar = {a.clave: {"motivo": a.motivo, "candidatos": a.candidatos}
                   for a in asignaciones if not a.numero and not a.no_aplica}
    return {
        "archivo": str(destino),
        # Listo sólo si el JSON carga y cada clave tiene cuenta del cliente o se marcó como no aplica:
        # una clave sin asignar publicaría en la balanza un número que el cliente no tiene.
        "listo_para_cierre": valido and not sin_asignar,
        "json_valido": valido,
        "cuentas_leidas": len(cuentas),
        "cuentas_de_detalle": sum(c.detalle for c in cuentas),
        "naturaleza_deducida": sum(c.naturaleza_deducida for c in cuentas),
        "asignadas": {a.clave: a.numero for a in asignaciones if a.numero},
        "no_aplica": [a.clave for a in asignaciones if a.no_aplica],
        "sin_asignar": sin_asignar,
        "problemas": problemas,
    }
