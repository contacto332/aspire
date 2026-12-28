# Criterios del despacho

Los llena y aprueba el contador. **POR CONFIRMAR** significa que Claude debe preguntar cada vez. Al responder, sustituye el texto y anota quién y cuándo.

La segunda columna describe lo que hace hoy la herramienta; no es una recomendación fiscal.

| Caso | Hoy la herramienta | Criterio del despacho | Aprobó y fecha |
|---|---|---|---|
| Gasto en efectivo mayor a $2,000 | No deducible, IVA no acreditable | POR CONFIRMAR | |
| Proveedor 69-B Presunto | Lo trata igual que Definitivo: excluido | POR CONFIRMAR | |
| Proveedor 69-B Desvirtuado o Sentencia favorable | Sólo advierte | POR CONFIRMAR | |
| PUE que no se pagó en el mes | La toma como pagada en el mes de emisión | Igual que la herramienta; las diferencias se revisan en la conciliación bancaria | Respuesta del despacho, 2026-12-28; falta el nombre |
| PPD pagada sin complemento | No acredita el IVA hasta tener el complemento | POR CONFIRMAR | |
| Nota de crédito con forma 99 | No reduce el IVA del mes; sólo baja el saldo de la factura | Acordado con el despacho: igual que la herramienta | PR 5; falta anotar quién y cuándo |
| Nota de crédito con forma 30 (aplica anticipo) | Reduce el IVA si la factura final es PUE; si es PPD, no | Acordado con el despacho: igual que la herramienta | PR 5; falta anotar quién y cuándo |
| Anticipo a proveedor | Cuenta 120-01 hasta la factura final (opción A) | Acordado con el despacho: igual que la herramienta | PR 5; falta anotar quién y cuándo |
| Anticipo de cliente | Cuenta 206-01 hasta la factura final, igual que con proveedores | Registrarlo como anticipo según corresponda | Respuesta del despacho, 2026-12-28; falta el nombre |
| REP con fechas de pago distintas | Todo en el mes del primer pago, con alerta de REP mal emitido | Un REP lleva una sola fecha de pago y se registra en el mes de esa fecha, con los impuestos que trae. Si trae fechas distintas está mal emitido: se pide la corrección al emisor | Respuesta del despacho, 2026-12-24; falta el nombre |
| CFDI cancelado en un mes posterior | Al quitarlo, cambia el mes original | POR CONFIRMAR | |
| Comisiones bancarias sin CFDI | No las registra | POR CONFIRMAR | |
| Proveedor nuevo sin cuenta | Gastos generales | POR CONFIRMAR | |
| Proporción de IVA | La calcula sólo si hay ingresos exentos cobrados en el mes; la tasa 0% cuenta como gravada | Sólo si tiene ingresos exentos | Respuesta del despacho, 2026-12-28; falta el nombre |
| Gastos exclusivos de actos gravados o exentos | Les aplica la proporción igual que a los demás | POR CONFIRMAR | |
| Nómina e inversiones en el ISR de `pf_empresarial` | Las resta: nómina pagada (exentos al 47%, configurable a 53%) y activos por porcentaje anual | Restarlas si la persona física tiene empleados o activos | Respuesta del despacho, 2026-12-28; falta el nombre |
| Depreciación contable | No la calcula: póliza manual | POR CONFIRMAR | |
| Balanza del mes 13 | Con ajustes, sin cancelar ingresos y gastos | POR CONFIRMAR | |
| Resultado del ejercicio | Pasa a ejercicios anteriores el 1 de enero | POR CONFIRMAR | |

## Fuentes por verificar cada enero y con cada cambio de la RMF

| Dato | Dónde está | Fuente oficial | Verificado |
|---|---|---|---|
| Tarifa mensual de ISR | `despacho/datos/tarifa_isr_mensual.json` | Anexo 8 de la RMF | Pendiente de cotejar con el DOF: 2023 a 2025 y 2026 |
| Tasas RESICO personas físicas | `despacho/impuestos.py`, `TABLA_RESICO_PF` | Art. 113-E LISR | Pendiente |
| Tasa de personas morales | `despacho/impuestos.py`, `TASA_ISR_PM` | Art. 9 LISR | Pendiente |
| Límite de efectivo | `despacho/clasificador.py`, `LIMITE_EFECTIVO` | Art. 27 fr. III LISR | Pendiente |
| Formato de la DIOT | `despacho/diot.py` | Instructivo del SAT | Pendiente |
| Catálogo y balanza | `despacho/contabilidad_electronica.py` | Anexo 24 de la RMF | Pendiente |
