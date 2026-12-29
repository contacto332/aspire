---
name: cierre-mensual-mx
description: Usar cuando se pida el cierre contable o fiscal mensual o anual de un cliente en México, o revisar sus resultados. Incluye CFDI/XML del mes, IVA, ISR provisional, DIOT, balanza o contabilidad electrónica (Anexo 24), conciliación bancaria, alertas 69-B, PPD sin complemento, anticipos, notas de crédito, REP, pólizas manuales y cambios al catálogo de cuentas con la herramienta despacho-contable.
---

# Cierre mensual (México)

`despacho-contable` calcula; tú preparas los datos, revisas las alertas y entregas un papel de trabajo; el contador decide y presenta. Todos los importes salen de la herramienta.

Lee también [criterios-despacho.md](criterios-despacho.md). Si un caso cae en un criterio marcado **POR CONFIRMAR**, pregunta al contador y aplica su respuesta, aunque la práctica general diga otra cosa.

## 1. Preparar

Pide lo que falte: RFC, régimen, mes, carpeta de XML (emitidos y recibidos), estado de cuenta en CSV y lista 69-B del SAT.

**Conserva en la carpeta los XML de meses anteriores.** La herramienta los necesita para ligar complementos, anticipos y notas de crédito con su factura.

**Datos fuera del repositorio.** XML, bancos, carteras y `salida` de clientes reales van en una carpeta fuera de git. Los commits llevan sólo código y documentación.

**Un archivo de cartera por mes** (`cartera-2026-11.json`, `cartera-2026-12.json`), todos con la misma `salida`. Varios datos sólo valen para un mes; con un único archivo, recalcular un mes anterior daría otro ISR. Parte del ejemplo en `despacho-contable/ejemplos/cartera.json` y actualiza por cliente:

| Dato | De dónde sale |
|---|---|
| `estado_cuenta` | CSV del banco de ese mes |
| `ingresos_acumulados_previos`, `deducciones_acumuladas_previas`, `retenciones_isr_previas` | Sólo en el primer mes que se procesa (acumulado **hasta el mes anterior**); después se arrastran del cierre anterior |
| `ingresos_gravados_previos`, `remanente_ficto_previo` (no_lucrativa) | Sólo en el primer mes que se procesa: ingresos gravados de IVA y gastos no deducibles del ejercicio hasta el mes anterior; después se arrastran |
| `donataria_autorizada` (no_lucrativa) | `true` si tiene autorización para recibir donativos deducibles: el tope de actividades distintas sube de 5% a 10% |
| `ptu_pagada_previa` | Sólo en el primer mes que se procesa, si ya se pagó PTU en el ejercicio sin recibos de nómina en la carpeta; después sale de las nóminas con percepción 003 |
| `pagos_provisionales_previos` | En el primer mes, lo presentado en el ejercicio. Después, sólo si lo presentado difiere de lo calculado: captura el total realmente pagado |
| `inversiones` (pf_empresarial, resico_pm) | Activos con fecha de inicio, monto deducible y tasa anual; los da el contador. Consérvalos en la cartera de cada mes |
| `coeficiente_utilidad` (pm) | Última declaración anual que corresponda; lo da el contador |
| `perdidas_pendientes` | Pérdidas por amortizar; las da el contador |
| `saldos_iniciales`, `saldo_iva_a_favor` | Sólo en el primer mes que se procesa |
| `polizas_manuales` | Pagos al SAT, comisiones, depreciación, ajustes: lo que no tiene CFDI |
| `catalogo` | JSON que genera `despacho importar-catalogo <Excel del cliente> --salida <json>`. Ver abajo |

**Catálogo del cliente.** Si el cliente tiene catálogo en Excel, conviértelo una vez con `importar-catalogo` y pon el JSON en `catalogo`. Revisa el reporte antes del primer cierre:
- cada clave de `sin_asignar` se liga con `--asignar clave=NUMERO`, eligiendo de sus `candidatos` con el contador (por ejemplo, la cuenta de banco principal), o se marca con `--asignar clave=-` si no aplica al cliente;
- `listo_para_cierre` debe quedar en `true`; si no, `problemas` dice qué cuenta agregar al catálogo del cliente;
- en `cuentas_por_proveedor` usa el número del cliente (`6100-029-000`).

La herramienta arrastra el IVA a favor, los saldos contables y los acumulados de ISR (`acumulados_isr.json` de cada mes); en enero vuelven a 0. Cierra los meses en orden: si falta el mes anterior, el ISR toma 0 y el cierre lo avisa. Un valor capturado en la cartera manda sobre el arrastrado y el cierre avisa la diferencia: confirma con el contador cuál es el bueno. Con `pf_empresarial` y `resico_pm`, si capturas `deducciones_acumuladas_previas`, incluye nómina e inversiones de los meses anteriores.

## 2. Ejecutar

Desde `despacho-contable/`:

```bash
python3 -m despacho lote /ruta/clientes/cartera-2026-11.json
```

Usa `lote` siempre, también con un solo cliente: es el que recibe cuentas por proveedor y acumulados de ISR. Deja `cierre` para validar contra el SAT con una salida aparte, porque escribe en la misma carpeta y reemplazaría un cierre bueno.

`lote` termina con código 0 aunque un cliente falle: revisa la clave `"error"` de cada resultado.

**CFDI cancelados.** Se detectan con `cierre --validar-sat` en otra salida; busca "CFDI cancelado" en la hoja Alertas:

```bash
python3 -m despacho cierre --rfc RFC --xml CARPETA --anio 2026 --mes 11 --validar-sat --salida /tmp/validacion-sat
```

Reporta como pendiente de verificar cada CFDI que diga "No se pudo validar". Mueve los XML cancelados a otra carpeta, donde se conservan, y vuelve a correr `lote`.

## 3. Revisar

Lee el detalle de cada hoja, además del resumen:

```bash
python3 - "/ruta/clientes/salida/RFC/2026-11/papeles_RFC_202611.xlsx" <<'PY'
import sys, openpyxl
wb = openpyxl.load_workbook(sys.argv[1], read_only=True)
for hoja in ("Resumen", "Alertas", "PPD_pendientes", "IVA", "ISR", "Conciliacion"):
    if hoja in wb.sheetnames:
        print("##", hoja)
        for fila in wb[hoja].iter_rows(values_only=True):
            if fila[0] != "conciliado":
                print(*fila, sep=" | ")
f = list(wb["Balanza"].iter_rows(min_row=2, values_only=True))
if len(f[0]) == 9:  # clave, cuenta, nombre, agrupador, naturaleza, inicial, debe, haber, final
    print("Balanza, deudoras menos acreedoras:", round(sum(x[8] if x[4] == "D" else -x[8] for x in f), 2))
PY
```

Si falta `openpyxl`, la herramienta genera un CSV por hoja. La diferencia de la balanza debe ser 0; si es otra, revisa pólizas descuadradas o saldos iniciales incompletos.

**Las alertas y los PPD pendientes abarcan todos los XML de la carpeta, de cualquier mes.** Busca el UUID en la hoja CFDI, que sólo trae los del mes, y reporta aparte lo que viene de meses anteriores.

| Alerta o aviso | Qué hacer |
|---|---|
| Proveedor en lista 69-B | Detente y pregunta. La herramienta excluye el gasto si es Definitivo o Presunto |
| El RFC no es emisor ni receptor | XML de otro cliente: sácalo de la carpeta y vuelve a correr |
| PPD con forma de pago distinta de 99 | Factura mal emitida: el contador decide si se pide sustitución |
| PUE con forma de pago 99 | Factura: la herramienta la toma como pagada en el mes (criterio del despacho); reporta las que salgan en Conciliacion como "CFDI sin movimiento". Nota de crédito: con forma 99 no reduce el IVA del mes |
| No deducible (efectivo, uso del CFDI) | Ya está excluido; repórtalo con proveedor e importe |
| PPD sin complemento | Compara con el banco. Si ya se pagó, hay que pedir o emitir el complemento. El saldo ya descuenta notas de crédito y anticipos aplicados (columna `notas_credito` de PPD_pendientes). Si una nota devolvió dinero de una factura pagada en parte, el saldo real es mayor: revísala con el banco |
| REP mal emitido: fechas de pago distintas | Todo se registra en el mes del primer pago. Pide un REP por fecha y pregunta si se cierra sin él |
| REP con IVA … debería ser … | La herramienta usa el IVA que trae el REP, aunque esté mal. Pide la corrección y reporta la diferencia |
| REP: base + impuestos no cuadra | Busca documentos no objeto de impuesto, retenciones o moneda extranjera; si no lo explican, pide la corrección |
| Aplicación de anticipo: la factura relacionada no está en el lote | Agrega el XML de la factura, aunque sea de otro mes, y vuelve a correr. Mientras falte, el IVA queda completo pero la póliza ya reduce gasto y proveedores: entrégalo cuando tengas la factura |
| Factura con anticipo (relación 07) sin la nota de crédito | Busca o pide la nota con forma 30. Hasta tenerla, el anticipo sigue abierto y el gasto queda completo |
| Póliza descuadrada | Suele traer impuestos locales: revisión manual |
| DIOT TXT: … | Corrige antes de cargar; el SAT rechaza el archivo completo |
| Hubo ingresos exentos (o no objeto): … proporción | Reporta la proporción y pregunta si algún gasto es exclusivo de actos gravados o exentos, o si se vendió un activo fijo. La herramienta la aplica a todos los gastos |
| Gastos no deducibles por …: … remanente distribuible ficto (no_lucrativa) | Reporta proveedor e importe; el contador decide si se corrige el comprobante o se provisiona el ISR del 35% que se entera en febrero |
| Los ingresos gravados de IVA son …% … art. 80 LISR (no_lucrativa) | Pregunta qué ingresos son por actividades distintas a sus fines: la herramienta sólo aproxima con los gravados de IVA |
| Los ingresos cobrados del año … pasan de 50,000,000 (art. 206 LISR) (resico_pm) | Avisa al contador: el cliente deja el RESICO el año siguiente y presenta el aviso de actualización a más tardar el 31 de enero |
| Compra de activo … sin registrar en 'inversiones' | Pide fecha de inicio de uso, monto deducible y tasa. Se deduce en ISR a partir de que la registres |
| El ISR usa la tarifa de … | La tarifa de ese ejercicio está sin revisar: pide el Anexo 8 vigente y entrega como "Detenido" |
| Movimiento sin CFDI | Pregunta qué es; se registra como póliza manual |
| No hay saldos del mes anterior | ¿Es el primer mes? Pide `saldos_iniciales`. Si no, falta cerrar el mes previo |
| Después del cierre de IVA queda saldo | Meses sin cierre de IVA o póliza manual equivocada: aclara antes de entregar |
| Cambiaron los saldos: vuelve a correr… | Recalcula esos meses en orden, cada uno con su cartera. Pregunta antes si alguno ya se declaró |
| No hay cierre de … ni valor en la cartera para … | El ISR salió con acumulados en 0. Cierra antes el mes anterior o, si es el primer mes, captura los acumulados en la cartera |
| …: se usó … de la cartera; el cierre de … deja … | Lo capturado difiere de lo arrastrado. Confirma con el contador cuál es el bueno (por ejemplo, el pago realmente presentado) |
| Cambiaron los acumulados de ISR: vuelve a correr… | Igual que con los saldos: recalcula esos meses en orden y pregunta antes si alguno ya se declaró |

**Notas de crédito y anticipos.** Las reglas y un asiento de ejemplo están en `despacho-contable/README.md`, sección "Notas de crédito, anticipos y REP". Hay dos casos que necesitan tu intervención:

- **La nota que aplica el anticipo es de un mes posterior a la factura final PUE.** Corre de nuevo, en orden, desde el mes de la factura. Ese mes mostrará un saldo en IVA acreditable que se cancela en el mes de la nota. El IVA calculado de la factura no cambia, pero sí su balanza; si ya se envió, pregunta por la complementaria. La DIOT del mes de la nota puede marcar errores por devoluciones mayores que las compras: cárgala cuando el contador decida.
- **Un anticipo de cliente facturado con otra clave o descripción.** Sólo se reconoce con clave 84111506 y la palabra "anticipo"; si no, queda como venta normal. Si una factura emitida parece anticipo y no está en `anticipo_clientes`, pregunta.

**La herramienta calcula con lo que dicen los CFDI:** una factura PUE sin pagar o un gasto ajeno al negocio pasan sin alerta, así que señala tú los importes inusuales.

**Tarifa de ISR.** Con `pf_empresarial`, la herramienta elige la tarifa del ejercicio (2023 a 2025, o desde 2026). Mientras `criterios-despacho.md` la marque como pendiente de cotejar con el DOF, dilo junto al importe.

## 4. Corregir

Corrige siempre en los datos de entrada y vuelve a correr; los archivos de `salida` se regeneran solos. El código cambia sólo por errores que afectan a todos los clientes.

- **Cuentas:** usa `_cambios` con `desde` y `reemplazada_por`, y conserva las claves con saldo. Formato en `despacho-contable/README.md`, sección Personalización.
- **Pólizas manuales:** muestra al contador cuenta, cargo, abono y motivo **antes** de agregarlas.
- **Proveedor sin cuenta:** cae en `gastos_generales`. Propón la cuenta y agrégala a `cuentas_por_proveedor` cuando se apruebe. `sugerir-cuentas` envía datos de facturas a Claude: pide permiso para usarlo.

## 5. Entregar

El reporte lleva, en este orden:

1. **Estado:** "Listo para revisión del contador" o "Detenido: falta …".
2. **Importes:** IVA a cargo o a favor, IVA retenido, ISR provisional y proveedores en DIOT.
3. **Por decidir:** cada caso con RFC, UUID, importe, efecto en impuestos y la pregunta concreta.
4. **Supuestos:** acumulados usados y su origen, año de la tarifa, si se validó contra el SAT y qué falta.
5. **Archivos:** rutas del Excel, balanza, catálogo, DIOT e importable de terceros de COI. Señala los proveedores que el importable marca con "Sin cuenta asignada".

Es "Listo" cuando todos los errores están explicados, la balanza cuadra y las preguntas pendientes dejan igual los impuestos. Entrega los archivos al contador: él presenta las declaraciones ante el SAT.

## Cierre anual

Con los doce meses cerrados y los ajustes en `polizas_manuales` (`"ajuste_anual": true`):

```bash
python3 -m despacho lote /ruta/clientes/cartera-2026-12.json --mes 13
```

Después vuelve a correr enero si ya estaba cerrado. El ISR anual y la PTU los da el contador.
