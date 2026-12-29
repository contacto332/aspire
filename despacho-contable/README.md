# despacho-contable

Automatiza el cierre mensual de un despacho contable en México a partir de los XML de CFDI.

Con un comando por cliente, o uno solo para toda la cartera, obtienes:

- Lectura de CFDI 3.3 y 4.0: ingresos, egresos, pagos (complemento 2.0), nómina 1.2 y moneda extranjera.
- Clasificación entre emitidos y recibidos, más **alertas de cruces fiscales**: PPD/PUE contra la forma de pago, uso S01, efectivo mayor a $2,000, proveedores en la lista 69-B, PPD sin complemento, duplicados, REP mal emitidos y, de forma opcional, CFDI cancelados ante el SAT.
- **IVA mensual en flujo de efectivo**, con retenciones y aplicación de saldo a favor.
- **ISR provisional** para PM del régimen general (coeficiente de utilidad), PF con actividad empresarial (tarifa del art. 106) y RESICO PF (art. 113-E).
- **DIOT**: papel de trabajo por proveedor (16%, 8%, 0%, exento, no objeto, IVA retenido, devoluciones e IVA no acreditable) y **TXT de carga masiva con el formato 2025 de 54 campos**, listo para la plataforma del SAT.
- **Pólizas automáticas** cuadradas, con catálogo configurable y código agrupador del SAT, y **balanza** que arrastra los saldos del mes anterior.
- **XML de contabilidad electrónica** (catálogo y balanza, Anexo 24 v1.3).
- **Conciliación bancaria** del CSV del banco contra los CFDI.
- Un libro de **Excel con todos los papeles de trabajo** por cliente y un **resumen de la cartera**.

El análisis de mercado (Aspel, CONTPAQi, Contalink, Siigo, OneFacture, etc.) está en [ANALISIS.md](ANALISIS.md).

## Instalación

```bash
cd despacho-contable
python3 -m pip install -e ".[completo]"   # openpyxl (Excel) + defusedxml (lectura segura de XML)
```

Ambas dependencias son opcionales: sin `openpyxl` se generan CSV, y sin `defusedxml` se usa el lector XML de la biblioteca estándar. Se recomienda instalar `defusedxml` porque los XML vienen de terceros.

Requiere Python 3.10 o superior.

## Prueba rápida con datos de ejemplo

```bash
python3 ejemplos/generar_ejemplos.py          # crea XML sintéticos, estado de cuenta y lista 69-B
python3 -m despacho lote ejemplos/cartera.json
```

El resultado queda en `ejemplos/salida/<RFC>/<AAAA-MM>/`:

- `papeles_<RFC>_<AAAAMM>.xlsx`, con las hojas Resumen, Alertas, CFDI, IVA, ISR, DIOT, PPD_pendientes, Pólizas, Balanza y Conciliación
- `<RFC><AAAA><MM>CT.xml` (catálogo) y `<RFC><AAAA><MM>BN.xml` (balanza)
- `DIOT_<RFC>_<AAAAMM>.txt`, el archivo de carga masiva de la DIOT (54 campos, UTF-8)
- `COI_terceros_<RFC>_<AAAAMM>.xlsx`, el importable del catálogo de terceros de Aspel COI (ver [Importable de terceros para COI](#importable-de-terceros-para-coi))
- `saldos_finales.json`, que el siguiente mes toma como saldos iniciales, y `catalogo.json`, con las cuentas de esos saldos

## Uso diario

### Toda la cartera (recomendado)

1. Organiza los XML descargados del SAT en una carpeta por cliente. Pueden ir mezclados emitidos y recibidos, y en subcarpetas.
2. Exporta el estado de cuenta del banco a CSV con las columnas `Fecha,Descripcion,Cargo,Abono`. Los nombres de columna se pueden configurar con `columnas_banco`.
3. Describe a tus clientes en un JSON, siguiendo el ejemplo [ejemplos/cartera.json](ejemplos/cartera.json):

```json
{
  "anio": 2026, "mes": 11, "salida": "salida",
  "lista_69b": "Listado_Completo_69-B.csv",
  "clientes": [{
    "rfc": "EKU9003173C9", "regimen": "pm",
    "carpeta_xml": "xml/EKU9003173C9",
    "estado_cuenta": "bancos/EKU9003173C9_2026-11.csv",
    "coeficiente_utilidad": "0.1250",
    "ingresos_acumulados_previos": "850000.00",
    "pagos_provisionales_previos": "31500.00",
    "retenciones_isr_previas": "0.00",
    "cuentas_por_proveedor": {"XOJI740919U48": "gastos_generales"},
    "tipos_operacion_diot": {"XOJI740919U48": "03"}
  }]
}
```

4. Ejecuta `python3 -m despacho lote cartera.json`.

Valores de `regimen`: `pm`, `pf_empresarial`, `resico_pf`, `resico_pm` o `no_lucrativa`.

**Acumulados de ISR.** El ejemplo arranca en noviembre, por eso trae los acumulados hasta octubre. Si cierras los meses en orden, captúralos sólo en el primer mes que procesas: cada cierre deja `acumulados_isr.json` (ingresos, deducciones, pagos provisionales y retenciones del ejercicio) y el mes siguiente parte de ahí. En enero empiezan en 0.

- **Pagos provisionales:** se arrastra lo que la herramienta calculó pagar. Si se presentó otro importe, captura en la cartera del mes siguiente el total realmente pagado en el ejercicio; el valor capturado manda y el cierre avisa la diferencia.
- **Mes faltante:** si no hay cierre del mes anterior ni valor en la cartera, el ISR toma 0 y el cierre lo avisa.
- **Recálculo:** si vuelves a correr un mes y cambian sus acumulados, el aviso dice qué meses siguientes correr de nuevo.
- El RESICO de personas físicas paga sobre los ingresos del mes y no acumula.

Opciones de la DIOT por cliente:

- `tipos_operacion_diot`: RFC → clave de operación (`02` enajenación de bienes, `03` servicios profesionales, `06` uso o goce temporal de bienes, `08` importación por transferencia virtual, `85` otros). Si no se indica, se usa `03` cuando el proveedor retiene ISR y `85` en los demás casos.
- `regiones_frontera_diot`: RFC → `"norte"` o `"sur"` para los actos al 8%. El CFDI no dice la región, así que por defecto se declaran en la frontera norte.
- `diot_efectos_fiscales`: campo 54 del TXT; `true` (por defecto) manifiesta que sí se dio efectos fiscales a los comprobantes.

### Un solo cliente

```bash
python3 -m despacho cierre --rfc EKU9003173C9 --xml ./xml/EKU --anio 2026 --mes 11 \
    --banco ./banco_nov.csv --coeficiente 0.125 --lista-69b Listado_Completo_69-B.csv \
    --validar-sat   # opcional: consulta en el SAT si cada CFDI está vigente o cancelado
```

### Cierre mensual de IVA

Cada cierre mensual registra una póliza que cancela el IVA trasladado cobrado, el acreditable pagado y el retenido por clientes, con los mismos importes del papel de trabajo:

- Si resulta a cargo, el importe queda en `iva_por_pagar` (213-01).
- Si resulta a favor, queda en `iva_a_favor` (113-10) y **se aplica solo en los meses siguientes**. `saldo_iva_a_favor` de la configuración únicamente abre el primer mes.

El pago al SAT, una devolución o una compensación no nacen de un CFDI: regístralos como póliza manual.

**Ingresos exentos.** Sólo si el mes tiene ingresos exentos cobrados se calcula la proporción de acreditamiento: actos gravados (incluida la tasa 0%) entre gravados más exentos. El IVA que no se acredita se registra como gasto y la DIOT usa los campos "por proporción". Se aplica a todos los gastos, porque el CFDI no dice cuáles son exclusivos de una actividad, y no excluye los valores del art. 5-C LIVA: el aviso del cierre pide revisarlo.

### ISR de personas físicas con empleados o activos

Con `pf_empresarial`, las deducciones del mes suman gastos pagados, nómina e inversiones; la hoja ISR las muestra por separado.

- **Nómina:** por la fecha de pago del CFDI. De la parte exenta para el trabajador se deduce el 47%; usa `"factor_nomina_exenta": "0.53"` si las prestaciones no disminuyeron. No incluye "otros pagos".
- **Inversiones:** una factura con uso I01 a I08 ya no se deduce de golpe. Captura el activo y se deduce por mes completo de uso:

  ```json
  "inversiones": [{"descripcion": "Laptop", "uuid": "UUID de la factura", "fecha_inicio": "2026-01-15",
                   "monto": "24000.00", "tasa": "0.30"}]
  ```

  `monto` es el importe deducible sin IVA y `tasa` el porcentaje anual; los define el contador. Opcionales: `fecha_baja` y `factor_actualizacion` (INPC). Si falta registrar un activo pagado en el mes, el cierre avisa. Esto sólo afecta el ISR: la depreciación contable y el traspaso a la cuenta de activo siguen siendo pólizas manuales.

Las deducciones que se arrastran ya incluyen nómina e inversiones. Si capturas `deducciones_acumuladas_previas` a mano, inclúyelas también.

### PTU pagada

La PTU pagada en el ejercicio se resta en el pago provisional. Se toma de los CFDI de nómina con percepción `003` por su `FechaPago`, y se arrastra entre meses como los demás acumulados (`ptu_pagada` en `acumulados_isr.json`).

- **Personas físicas (art. 106 LISR):** se resta completa de la base, desde el mes en que se paga.
- **Personas morales (art. 14 fr. II inciso a LISR):** se disminuye de la utilidad fiscal en partes iguales de mayo a diciembre, de forma acumulativa (1/8 en mayo, 8/8 en diciembre), hasta el monto de la utilidad y antes de las pérdidas. No se recalcula el coeficiente de utilidad.
- **No es deducible** (art. 28 fr. XXVI LISR): la PTU de los recibos ya no entra en la nómina deducible.
- **Primer mes que se procesa:** si la PTU se pagó antes, captura `ptu_pagada_previa` (total pagado en el ejercicio hasta el mes anterior). Sin cierre anterior ni captura se toma 0, sin aviso, porque casi ningún mes la trae.

Texto de la LISR consultado con última reforma DOF 13-11-2026 ([Cámara de Diputados](https://www.diputados.gob.mx/LeyesBiblio/pdf/LISR.pdf)).

### Personas morales en RESICO

Con `"regimen": "resico_pm"` el pago provisional se calcula sobre flujo de efectivo (art. 211 LISR): ingresos cobrados del año menos deducciones pagadas, PTU pagada y pérdidas pendientes, por el 30%, menos los pagos anteriores. No usa coeficiente de utilidad.

- **Deducciones:** las mismas que con `pf_empresarial`: gastos pagados, nómina (47% de la parte exenta, o `"factor_nomina_exenta": "0.53"`) e `inversiones`. Para las inversiones usa las tasas del art. 209 LISR si las del año no pasan de 3 millones; si pasan, las del Título II. La tasa la da el contador en cada activo.
- **Sin CFDI:** las cuotas al IMSS y otras deducciones sin CFDI no entran solas. Súmalas en `deducciones_acumuladas_previas` de la cartera del mes siguiente.
- **Tope de ingresos:** desde la reforma del DOF del 13-11-2026 es de 50 millones (art. 206). Si los ingresos cobrados del año lo pasan, el cierre avisa: el cliente tributa en el Título II desde el ejercicio siguiente y presenta el aviso a más tardar el 31 de enero.
- **Acumulados:** se arrastran igual que con `pf_empresarial`.

Aunque algunas personas morales en RESICO no presenten pagos, el papel de trabajo mensual sale igual, para tener la cifra lista.

### Personas morales con fines no lucrativos (Título III)

Con `"regimen": "no_lucrativa"` el cierre no calcula pago provisional de ISR (`isr_a_pagar` es 0). La hoja ISR es el papel de trabajo del ejercicio:

- **Remanente distribuible ficto (art. 79, penúltimo párrafo LISR):** los gastos pagados que no son deducibles, con su IVA, se acumulan en el año. Causan ISR a la tasa máxima de la tarifa del art. 152 (35% en 2026) como impuesto definitivo, que se entera a más tardar en febrero del año siguiente. La hoja muestra el estimado; el cierre avisa cada mes que aparece uno. Los préstamos a socios y las omisiones de ingresos también son remanente ficto, pero no se ven en los CFDI: agrégalos como póliza manual y revísalos al cierre del año.
- **Ingresos por actividades distintas a sus fines (art. 80 LISR):** si pasan del 5% de los ingresos del ejercicio (10% con `"donataria_autorizada": true`), esa utilidad paga ISR conforme al Título II. El CFDI no dice qué ingreso es ajeno a los fines; la herramienta usa los ingresos gravados de IVA como aproximación y avisa cuando pasan el tope. Confírmalo con el contador.
- **IVA:** los donativos y cuotas no objeto del impuesto (conceptos con `ObjetoImp` 01) entran en la proporción de acreditamiento, como ordena el art. 5o. fr. V inciso c) LIVA por remisión al art. 4o.-A. Una entidad sólo con donativos queda con proporción 0: todo el IVA de sus gastos se va al gasto y no hay saldo a favor.
- **Acumulados:** se arrastran entre meses los ingresos, los ingresos gravados de IVA y el remanente ficto. En el primer mes que se procesa captura `ingresos_acumulados_previos`, `ingresos_gravados_previos` y `remanente_ficto_previo`.

Las retenciones (sueldos, honorarios, arrendamiento), la DIOT, las pólizas, la balanza y el importable a COI salen igual que en los demás regímenes. Texto consultado: LISR con última reforma DOF 13-11-2026 y LIVA con última reforma DOF 12-11-2021 ([Cámara de Diputados](https://www.diputados.gob.mx/LeyesBiblio/pdf/LIVA.pdf)).

### Pólizas manuales y saldos iniciales

`polizas_manuales` apunta a un JSON con las pólizas de todos los meses; cada cierre toma las de su periodo y rechaza las que no cuadran:

```json
[
  {"fecha": "2026-12-17", "tipo": "E", "concepto": "Pago de IVA de noviembre",
   "movimientos": [{"cuenta": "iva_por_pagar", "cargo": "944.00"}, {"cuenta": "bancos", "abono": "944.00"}]},
  {"fecha": "2026-12-31", "ajuste_anual": true, "concepto": "Ajuste del ejercicio",
   "movimientos": [{"cuenta": "gastos_generales", "cargo": "100.00"}, {"cuenta": "acreedores", "abono": "100.00"}]}
]
```

`saldos_iniciales` apunta a un JSON `{"bancos": "1500.00", ...}` con los saldos del cliente al empezar a usar la herramienta.

### Cierre anual

```bash
python3 -m despacho cierre-anual --rfc EKU9003173C9 --anio 2026 --polizas-manuales manuales.json
python3 -m despacho lote cartera.json --anio 2026 --mes 13   # toda la cartera
```

Parte de los saldos de diciembre, registra las pólizas con `ajuste_anual`, cancela las cuentas de resultados y traspasa la utilidad o pérdida a ejercicios anteriores (304). Enero abre con esos saldos. Si corres enero antes del cierre anual, usa un cierre provisional y lo avisa: vuelve a correr enero al terminar.

La balanza XML del mes 13 incluye los ajustes, pero no la cancelación de resultados. **Confirma este criterio con tu contador.** El ISR anual y la PTU no se calculan: captúralos como ajuste.

### Calculadoras rápidas

```bash
python3 -m despacho isr-resico 40000 --retenido 100
python3 -m despacho isr-pm 850900 0.125 --pagos-previos 31500
python3 -m despacho isr-pf 120000 45000 3 --anio 2026 --pagos-previos 2500
```

## Uso con Claude Code

La skill [`cierre-mensual-mx`](../.claude/skills/cierre-mensual-mx/SKILL.md) guía a Claude en el cierre: qué pedir, cómo ejecutar, cómo leer las alertas y cuándo preguntar al contador. Los criterios del despacho se llenan en [`criterios-despacho.md`](../.claude/skills/cierre-mensual-mx/criterios-despacho.md).

## Personalización

- **Catálogo de cuentas:** pasa un JSON en `catalogo` con `clave: [num_cta, descripcion, codigo_agrupador, naturaleza]` para sobrescribir o agregar cuentas a `CATALOGO_BASE` (`despacho/polizas.py`). Se valida antes de escribir cualquier archivo.
- **Cambios de cuentas:** decláralos en `_cambios`, dentro del mismo JSON, con el mes desde el que aplican. Al recalcular un mes anterior se usan las cuentas de ese mes. Con `reemplazada_por`, el saldo se traspasa con una póliza:

  ```json
  {
    "renta": ["601-45", "Arrendamiento", "601.45", "D"],
    "_cambios": [
      {"desde": "2026-12", "clave": "bancos", "cuenta": ["102-05", "Bancos BBVA", "102.01", "D"]},
      {"desde": "2027-01", "clave": "renta", "reemplazada_por": "gastos_generales"}
    ]
  }
  ```

  No borres una cuenta que tenga saldo ni le cambies la naturaleza: el cierre se detiene y explica cómo resolverlo. Si recalculas un mes y cambian sus saldos, el resumen indica qué meses posteriores hay que volver a correr.
- **Cuenta por proveedor:** `cuentas_por_proveedor` en la configuración del cliente. Acepta la clave de la cuenta o su número, por ejemplo `"AAA010101AAA": "6100-029-000"`.
- **Tarifa ISR:** `despacho/datos/tarifa_isr_mensual.json` tiene una tarifa por periodo y el cierre elige la del ejercicio: una para 2023 a 2025 y otra desde 2026. **Falta cotejarlas contra el Anexo 8 publicado en el DOF.** Cada enero, agrega la nueva si cambió y actualiza `verificado_hasta`; mientras tanto el cierre usa la última y avisa.
- **Nuevos cruces fiscales:** agrega reglas en `despacho/clasificador.py`, función `clasificar`.

## Catálogo de cuentas del cliente desde Excel

Convierte el catálogo que exportan Contalink, COI o la plantilla del despacho al JSON de `catalogo`, para que las pólizas, la balanza y la contabilidad electrónica salgan con los números del cliente:

```bash
despacho importar-catalogo "catalogo cliente.xlsx" --salida clientes/EKU9003173C9/catalogo.json
```

- **Formato:** `.xlsx`, `.xls` (con el extra `[xls]`) o `.csv`. Busca en las primeras filas los encabezados de número de cuenta, nombre y agrupador SAT (`Num cuenta`, `Nombre`, `Agrupador SAT`); la naturaleza es opcional.
- **Correcciones al leer:**
  - el agrupador que Excel guarda como número (`216.1` pasa a `216.10`);
  - las cuentas acumulativas se reconocen por el número (`1120-000-000` agrupa a `1120-001-000`) y no por la columna "Cuenta Padre", que suele venir mal;
  - sin columna de naturaleza, se toma del agrupador, con las complementarias del Anexo 24 (depreciación acumulada, estimaciones).
- **Ligado de cuentas:** cada cuenta que usa la herramienta (bancos, IVA acreditable, proveedores, gastos generales...) se liga a una cuenta de detalle del cliente por su agrupador y su nombre. Cuando hay varias posibles (varios bancos, una subcuenta por proveedor) o ninguna, no adivina: el reporte la deja en `sin_asignar` con las candidatas y el comando termina con código 3. Elige con `--asignar`, que se puede repetir; con `-` la clave no aplica al cliente (sin IEPS, sin anticipos):

  ```bash
  despacho importar-catalogo catalogo.xlsx --salida catalogo.json \
      --asignar bancos=1120-001-000 --asignar proveedores=2110-002-000 --asignar ieps_trasladado=-
  ```

  Las asignaciones quedan guardadas en el JSON (`_importado`): al reimportar el Excel, por ejemplo cuando el cliente abre otra cuenta, se reutilizan. Si una ya no existe en el Excel, el reporte lo dice.
- **Reimportar:** si el JSON de `--salida` tiene `_cambios` o cuentas que el Excel no trae (capturadas a mano), el comando se detiene para no borrarlas. Escribe en otro archivo y combínalos, o usa `--forzar`. Si el JSON nuevo no carga, el anterior se conserva y el nuevo queda en `<nombre>.nuevo.json` para revisarlo.
- **Saldos por número:** en `saldos_iniciales` puedes usar los números de cuenta del cliente; si un número quedó ligado a una clave (por ejemplo `bancos`), su saldo pasa a esa clave.

- **Resto del catálogo:** las demás cuentas de detalle quedan en el JSON con su número como clave, para usarlas en `cuentas_por_proveedor`.
- **Revisión:** el JSON se valida con el mismo cargador del cierre (`json_valido`). `listo_para_cierre` es `true` sólo si además cada clave tiene cuenta del cliente o se marcó como no aplica; si no, `sin_asignar` y `problemas` dicen qué falta. Lee también el aviso de cuentas de orden, cuya naturaleza se deduce. Por ejemplo, el cliente no tiene cuenta para el IVA que le retienen sus clientes y su número genérico ya lo ocupa otra cuenta: agrégala al catálogo y asígnala.
- **Contabilidad electrónica:** el XML de catálogo arma el nivel 1 con el primer segmento del número. En catálogos con mayor de cuatro dígitos (`1120-...`), revisa los niveles antes de enviarlo al SAT.

## Notas de crédito, anticipos y REP

**Notas de crédito.** Que una nota de crédito disminuya el IVA del mes (y las deducciones o ingresos en flujo de efectivo) depende de su forma de pago:

| Forma de pago de la nota | ¿Disminuye el IVA del mes? |
|---|---|
| 99, por definir | No: sólo baja el saldo insoluto de la factura relacionada |
| 30, aplicación de anticipos, sobre una factura **PPD** | No: el REP ya ampara sólo el saldo neto |
| 30, aplicación de anticipos, sobre una factura **PUE** | Sí: la factura ya se tomó completa y el IVA del anticipo se tomó al pagarlo |
| Cualquier otra | Sí |

Si una nota con forma 30 no tiene su factura relacionada en el lote, no se resta y aparece una alerta.

**Anticipos a proveedores.** La factura de anticipo (clave 84111506, descripción "Anticipo del bien o servicio") se registra en *Anticipo a proveedores* (120.01), no en la cuenta del gasto. La factura final, relacionada con tipo 07, abona el anticipo por su valor antes de impuestos y sólo lleva el IVA que falta. Ejemplo con anticipo de 10,000 + 1,600 y factura final PPD de 50,000 + 8,000:

| Cuenta | Cargo | Abono |
|---|---|---|
| Gasto o activo | 50,000 | |
| IVA pendiente de pago | 6,400 | |
| Anticipo a proveedores | | 10,000 |
| Proveedores | | 46,400 |

Si la factura final es PUE, el IVA va a *IVA acreditable pagado* y el saldo se paga contra bancos. La nota de crédito con forma 30 que aplica el anticipo no genera póliza propia, porque su efecto ya está en ese asiento. Si la factura final llega sin esa nota en el lote, se registra completa y aparece una alerta.

**Anticipos de clientes.** Funcionan igual, del otro lado: la factura de anticipo que emites se registra en *Anticipo de clientes* (206.01), no en ventas, y la factura final lo cancela. El IVA se causa al cobrar el anticipo y el ISR lo considera ingreso desde entonces, sin duplicarlo en la factura final. Si se factura con otra clave o descripción, se registra como venta normal.

**REP.** El REP se registra en el mes de su `FechaPago` y sólo se toman los impuestos que trae. Aparece una alerta si un REP trae fechas de pago distintas entre sus nodos, si el IVA no corresponde a la tasa sobre la base, o si base + IVA − retenciones no cuadra con el monto pagado.

## Importable de terceros para COI

Cada cierre mensual deja `COI_terceros_<RFC>_<AAAAMM>.xlsx` con los proveedores que facturaron en el mes, en la plantilla de terceros que usa el despacho para Aspel COI:

- **Hoja1:** fila 1 con la instrucción de cada columna, fila 2 con los encabezados (RFC, TIPO DE TERCERO, NOMBRE… JURISDICCIÓN) y un proveedor por renglón desde la fila 3. Todo va como texto para conservar los ceros de `04` o `01`.
- **Detalle_Asignacion:** por proveedor, la cuenta asignada, número de CFDI, subtotal, IVA, total, conceptos principales y observaciones (sin cuenta asignada, no deducible, extranjero sin ID fiscal).
- **Resumen_Cuentas:** gasto del periodo por cuenta y su porcentaje.

Cómo se llena cada columna:

| Columna | Origen |
|---|---|
| TIPO DE TERCERO | `04` nacional; `05` si el RFC es `XEXX010101000`; `15` si es `XAXX010101000` |
| TIPO DE OPERACIÓN | `tipos_operacion_diot` de la cartera; si no está, `03` cuando hay retención de ISR y `85` en los demás. COI sólo acepta `85`, `03` y `06` |
| CUENTA DE GASTOS ASOCIADA | `cuentas_por_proveedor`; sin asignación, la cuenta general, igual que en las pólizas |
| ¿ES PROVEEDOR? | `S` |
| METODO DE PAGO | La forma de pago más usada en sus facturas del periodo |

Para que la columna de cuenta salga con el formato de COI (por ejemplo `6100-011-000`), el catálogo del cliente debe llevar esos números. Revisa la hoja Detalle_Asignacion antes de importar: los proveedores con "Sin cuenta asignada" conviene asignarlos primero (a mano o con `sugerir-cuentas`).

Para el ejercicio completo, o de enero a un mes:

```bash
despacho coi-terceros --rfc EKU9003173C9 --xml clientes/EKU/xml --anio 2026 --hasta-mes 11 \
    --cuentas clientes/EKU/cuentas_proveedores.json --operaciones clientes/EKU/operaciones.json \
    --catalogo clientes/EKU/catalogo.json
# -> salida/EKU9003173C9/COI_terceros_EKU9003173C9_202601-11.xlsx
```

## Sugerencia de cuentas con Claude (opcional)

Cada proveedor nuevo cae en "gastos generales" hasta que alguien le asigna su cuenta. El comando `sugerir-cuentas` manda a Claude los conceptos de las facturas de esos proveedores (descripción, clave de producto o servicio del SAT, uso CFDI e importe) junto con el catálogo del cliente, y devuelve por proveedor la cuenta sugerida, su nivel de confianza y una justificación.

```bash
python3 -m pip install -e ".[ia]"
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart

despacho sugerir-cuentas --rfc EKU9003173C9 --xml clientes/EKU/xml \
    --cuentas clientes/EKU/cuentas_proveedores.json --giro "Comercializadora de papelería"
# Revisa salida/EKU9003173C9/sugerencias_cuentas.xlsx y, si estás de acuerdo:
despacho sugerir-cuentas ... --aplicar
```

- **No modifica la contabilidad por sí mismo.** `--aplicar` sólo agrega al JSON de `--cuentas` las sugerencias de confianza **alta**, nunca sobrescribe una asignación existente y no aplica las marcadas como posible no deducible. El JSON resultante se usa como `cuentas_por_proveedor` en la configuración del cliente.
- **Sólo cuentas del catálogo.** La respuesta se restringe con un esquema JSON a las claves de cuentas de gasto (código agrupador 5xx o 6xx) del catálogo del cliente: Claude no puede inventar cuentas.
- **Privacidad.** El RFC del proveedor nunca se envía. Sí se envían el nombre del proveedor y los conceptos de sus facturas; con `--sin-nombres` sólo viajan los conceptos. El modelo por defecto, `claude-opus-5-6`, requiere que la organización de Anthropic tenga retención de datos de 30 días; con retención cero usa `--modelo claude-opus-5-5`.
- Se activa el *fallback* del lado del servidor de Anthropic: si el modelo principal declina una solicitud, la API la reintenta con otro modelo en la misma llamada.
- Se envían hasta 40 proveedores por solicitud y sólo los que no tienen cuenta asignada, así que el costo baja conforme se completa el mapeo.

## Pruebas y calidad

```bash
python3 -m pip install -e ".[dev]"
python3 -m unittest discover -s tests -t .
ruff check .
mypy despacho
```

El workflow `.github/workflows/despacho-contable.yml` corre lo mismo en GitHub Actions (Python 3.10 y 3.13, con y sin dependencias opcionales) cuando cambia esta carpeta.

## Estructura

```
despacho/
  cfdi.py                     lectura de XML (CFDI 3.3/4.0, Pagos 2.0, Nómina 1.2)
  clasificador.py             emitidos/recibidos, deducibilidad, alertas, saldos PPD
  impuestos.py                IVA flujo de efectivo; ISR PM, PF, RESICO
  inversiones.py              deducción mensual de activos (personas físicas)
  diot.py                     papel de trabajo y TXT de la DIOT (formato 2025)
  coi.py                      importable del catálogo de terceros de Aspel COI
  importar_catalogo.py        catálogo de cuentas del cliente desde Excel o CSV
  polizas.py                  pólizas automáticas, catálogo, balanza
  contabilidad_electronica.py XML Anexo 24 (catálogo y balanza 1.3)
  conciliacion.py             estado de cuenta vs CFDI
  sat.py                      estado del CFDI en el SAT y lista 69-B
  clasificador_ia.py          sugerencia de cuenta por proveedor con Claude (opcional)
  cierre.py                   orquestador por cliente y por cartera
  cli.py                      línea de comandos
```

## Advertencias

- Los resultados son **papeles de trabajo para revisión del contador**. No sustituyen el criterio profesional: valores que excluye el art. 5-C LIVA, deducciones sin CFDI, ajuste anual por inflación, cálculo de la PTU por repartir, estímulos fiscales, etc.
- El TXT de la DIOT sigue el [instructivo de carga masiva del SAT de enero de 2025](https://wu1pteprostadeclara.blob.core.windows.net/plantillas-imagenes/AyudaCargaMasiva77.pdf), sección 3. Los importes de IVA acreditable y no acreditable se reportan como monto del IVA, redondeado al peso. Quedan vacíos los campos que el sistema no calcula: importaciones con pedimento, los de actividades exentas o no objeto del contribuyente. Los proveedores extranjeros no emiten CFDI, así que no aparecen solos; si los agregas a mano necesitan NIF y país. Revisa la hoja Alertas antes de subir el archivo: el SAT rechaza todo el TXT si un renglón no cumple.
- Los XML de ejemplo son sintéticos. No están sellados ni timbrados.
