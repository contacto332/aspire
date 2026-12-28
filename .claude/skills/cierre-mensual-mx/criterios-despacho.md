# Criterios del despacho

Los llena y aprueba el contador. **POR CONFIRMAR** significa que Claude debe preguntar cada vez. Al responder, sustituye el texto y anota quién y cuándo.

La segunda columna describe lo que hace hoy la herramienta; no es una recomendación fiscal.

| Caso | Hoy la herramienta | Criterio del despacho | Aprobó y fecha |
|---|---|---|---|
| Gasto en efectivo mayor a $2,000 | No deducible, IVA no acreditable | POR CONFIRMAR | |
| Proveedor 69-B Presunto | Lo trata igual que Definitivo: excluido | POR CONFIRMAR | |
| Proveedor 69-B Desvirtuado o Sentencia favorable | Sólo advierte | POR CONFIRMAR | |
| PUE que no se pagó en el mes | La toma como pagada en el mes de emisión | POR CONFIRMAR | |
| PPD pagada sin complemento | No acredita el IVA hasta tener el complemento | POR CONFIRMAR | |
| Nota de crédito con forma 99 | No reduce el IVA del mes; sólo baja el saldo de la factura | Acordado con el despacho: igual que la herramienta | PR 5; falta anotar quién y cuándo |
| Nota de crédito con forma 30 (aplica anticipo) | Reduce el IVA si la factura final es PUE; si es PPD, no | Acordado con el despacho: igual que la herramienta | PR 5; falta anotar quién y cuándo |
| Anticipo a proveedor | Cuenta 120-01 hasta la factura final (opción A) | Acordado con el despacho: igual que la herramienta | PR 5; falta anotar quién y cuándo |
| Anticipo de cliente | Venta normal, sin cuenta de anticipo | POR CONFIRMAR | |
| REP con fechas de pago distintas | Todo en el mes del primer pago | POR CONFIRMAR | |
| CFDI cancelado en un mes posterior | Al quitarlo, cambia el mes original | POR CONFIRMAR | |
| Comisiones bancarias sin CFDI | No las registra | POR CONFIRMAR | |
| Proveedor nuevo sin cuenta | Gastos generales | POR CONFIRMAR | |
| Actos exentos o tasa 0% (proporción de IVA) | No calcula proporción: acredita todo el IVA deducible | POR CONFIRMAR | |
| Nómina e inversiones en el ISR de `pf_empresarial` | No las resta en las deducciones del mes | POR CONFIRMAR | |
| Depreciación | No la calcula: póliza manual | POR CONFIRMAR | |
| Balanza del mes 13 | Con ajustes, sin cancelar ingresos y gastos | POR CONFIRMAR | |
| Resultado del ejercicio | Pasa a ejercicios anteriores el 1 de enero | POR CONFIRMAR | |

## Fuentes por verificar cada enero y con cada cambio de la RMF

| Dato | Dónde está | Fuente oficial | Verificado |
|---|---|---|---|
| Tarifa mensual de ISR | `despacho/datos/tarifa_isr_mensual.json` | Anexo 8 de la RMF | Pendiente: la del código es de 2023 |
| Tasas RESICO personas físicas | `despacho/impuestos.py`, `TABLA_RESICO_PF` | Art. 113-E LISR | Pendiente |
| Tasa de personas morales | `despacho/impuestos.py`, `TASA_ISR_PM` | Art. 9 LISR | Pendiente |
| Límite de efectivo | `despacho/clasificador.py`, `LIMITE_EFECTIVO` | Art. 27 fr. III LISR | Pendiente |
| Formato de la DIOT | `despacho/diot.py` | Instructivo del SAT | Pendiente |
| Catálogo y balanza | `despacho/contabilidad_electronica.py` | Anexo 24 de la RMF | Pendiente |
