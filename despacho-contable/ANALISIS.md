# Análisis de software contable en México y propuesta de automatización para despachos

## 1. Panorama de herramientas

| Herramienta | Tipo | Fortalezas | Limitaciones para un despacho con muchos clientes |
|---|---|---|---|
| **Aspel COI** | Contabilidad (escritorio, también en la nube) | Muy usado por contadores. Contabiliza a partir de XML, genera contabilidad electrónica, DIOT, papeles de trabajo y tiene pólizas modelo. | Se trabaja una empresa a la vez. Las pólizas modelo se configuran por cliente. Revisar los "cruces" sigue requiriendo Excel. Se paga licencia por usuario o empresa. |
| **Aspel NOI** | Nómina | Timbrado de nómina, cálculo de IMSS/INFONAVIT, ISN y pólizas hacia COI. | La nómina vive aparte de la contabilidad, así que hay que conciliar el ISR retenido contra las declaraciones. |
| **Aspel SAE** | Administración comercial | Facturación, inventarios, cuentas por cobrar y pagar. | Lo usa el cliente, no el despacho. El despacho recibe los XML y, en muchos casos, también reportes en Excel. |
| **Aspel CAJA** | Punto de venta | Ventas de mostrador y factura global. | Sirve al negocio. En contabilidad solo produce la factura global y los cortes. |
| **Aspel BANCO** | Tesorería | Control de cuentas, flujo de efectivo y conciliación con COI. | La conciliación es por cliente y depende de importar los estados de cuenta. |
| **CONTPAQi** (Contabilidad, Nóminas, Bancos, Comercial, XML en Línea+) | Suite de escritorio con servicios en la nube | Muy integrada entre sus módulos. Descarga masiva de CFDI, contabilización automática, DIOT y contabilidad electrónica. Es el estándar en muchos despachos. | Instalación y licencias por equipo o RFC. Las actualizaciones fiscales llegan con nuevas versiones. Procesa por empresa, sin un tablero de toda la cartera. |
| **Contalink** | Contabilidad 100% en la nube | Descarga automática de CFDI del SAT, contabilización automática, conciliación bancaria, cálculo de impuestos y DIOT. Pensado para despachos. | Suscripción mensual por RFC. Las reglas de contabilización personalizadas tienen límites. Los datos quedan en la nube del proveedor. |
| **Siigo Nube** | ERP y contabilidad en la nube (Siigo compró Aspel en 2021) | Facturación, contabilidad e inventarios en la nube, con enfoque PyME. | Está pensado para la empresa usuaria más que para la operación multicliente del despacho. |
| **Siigo Fiscal** | Línea fiscal de Siigo | Cumplimiento y CFDI dentro del ecosistema Siigo/Aspel. | Depende de ese ecosistema. *Conviene validar con el proveedor qué módulos cubre hoy.* |
| **OneFacture** | Facturación y gestión de CFDI en la nube | Emisión de CFDI 4.0, complementos y administración de comprobantes. | Se centra en emitir y almacenar CFDI. La contabilidad y los impuestos quedan fuera o son básicos. |
| **CFDI 360 / Contabilidad 360** (CP Mario Beltrán) | Herramientas de descarga, revisión de CFDI y contabilidad | Por lo que indica su nombre: control de CFDI emitidos y recibidos, cruces fiscales y papeles de trabajo. | **No encontré documentación pública que permita verificar sus funciones exactas.** Recomiendo una demo para compararla con lo que se lista abajo. |

> Nota: las funciones comerciales cambian con frecuencia. La tabla describe capacidades generales y públicamente conocidas. Antes de decidir una compra, conviene confirmar versiones y precios con cada proveedor.

## 2. El trabajo repetitivo de un despacho (por cliente y por mes)

| # | Tarea | Tiempo manual típico* | ¿Se automatiza aquí? |
|---|---|---|---|
| 1 | Descargar los XML emitidos y recibidos del SAT | 10–30 min | Parcial: lee la carpeta descargada. La descarga por web service queda en el roadmap. |
| 2 | Quitar duplicados, separar emitidas y recibidas, identificar el tipo (I/E/P/N) | 15–30 min | ✅ |
| 3 | Revisar cruces: PPD con forma de pago distinta de 99, PUE con forma 99, uso CFDI S01, efectivo mayor a $2,000, proveedores en la lista 69-B, CFDI cancelados | 30–60 min | ✅ (cancelados con la consulta pública del SAT) |
| 4 | Controlar facturas PPD contra sus complementos de pago (cuentas por cobrar y por pagar) | 20–40 min | ✅ |
| 5 | Calcular el IVA en flujo de efectivo (trasladado, acreditable, retenciones, saldo a favor) | 20–40 min | ✅ |
| 6 | Calcular el pago provisional de ISR (PM, PF con actividad empresarial, RESICO PF) | 15–30 min | ✅ |
| 7 | Preparar la DIOT por proveedor | 20–60 min | ✅ Papel de trabajo. El TXT de 54 campos queda en el roadmap. |
| 8 | Capturar las pólizas de ingresos, egresos, pagos y nómina | 1–3 h | ✅ Póliza automática por cada CFDI, cuadrada |
| 9 | Hacer la balanza de comprobación | 15 min | ✅ Arrastra los saldos del mes anterior |
| 10 | Generar el XML del catálogo y de la balanza (Anexo 24) | 15 min | ✅ |
| 11 | Conciliar bancos contra los CFDI | 30–90 min | ✅ Por importe, fecha y RFC o folio en la descripción |
| 12 | Consolidar los papeles de trabajo y el estatus de toda la cartera | 1–2 h por cartera | ✅ Comando `lote` y `resumen_cartera.xlsx` |

\* Son estimaciones de referencia para un cliente PyME de 50 a 300 CFDI al mes. Mídanlas en su despacho.

## 3. Brechas que deja el software comercial y que este código ataca

1. **Procesamiento por cartera y no por empresa.** Los sistemas comerciales abren una empresa a la vez. Aquí, un solo comando cierra todos los clientes y deja un resumen con lo que requiere atención: errores, IVA, ISR y movimientos sin CFDI.
2. **Los cruces fiscales quedan como reglas en código.** Hoy esas revisiones se hacen en Excel. Aquí cada regla es una línea de código que se puede revisar, probar y ampliar.
3. **El aprendizaje por cliente se conserva.** El mapeo RFC del proveedor → cuenta contable y RFC → tipo de operación DIOT vive en el archivo `cartera.json`. Cada mes se contabiliza igual sin recapturar.
4. **Sin licencias por RFC ni dependencia de un proveedor.** Es Python estándar, y openpyxl es opcional. Funciona junto con COI o CONTPAQi: genera pólizas y balanza que pueden importarse, y no los reemplaza.
5. **Auditable.** Usa `Decimal` en todos los importes, verifica que cada póliza cuadre y trae pruebas automáticas con un escenario completo.

## 4. ¿Por qué Python?

- **Ecosistema para datos y XML:** `xml.etree`, `csv` y `decimal` vienen en la biblioteca estándar, y `openpyxl` sirve para Excel. Si después se quiere, `pandas` sirve para análisis.
- **Curva de aprendizaje baja:** un contador con nociones básicas puede leer y ajustar reglas, como un nuevo cruce o una nueva cuenta.
- **Librerías mexicanas existentes:** hay proyectos abiertos que implementan la descarga masiva del SAT con e.firma (por ejemplo `satcfdi`) y que se pueden integrar sin reescribir nada.
- **Escala:** sirve como script de escritorio, tarea programada o API web (FastAPI) para un portal de clientes, con el mismo código.

C# o Java también serían opciones sólidas para un producto comercial de escritorio. Para automatizar la operación de un despacho, Python da el mejor equilibrio entre velocidad de desarrollo y mantenimiento.

## 5. Roadmap sugerido (siguientes iteraciones)

1. **Descarga masiva por web service del SAT** con e.firma, programada por cliente.
2. **TXT de la DIOT con el layout de 54 campos** (vigente desde 2025), mapeado contra las "Especificaciones de los campos para crear el archivo .txt" oficiales del SAT.
3. **Layouts de importación de pólizas** propios de COI y CONTPAQi, para importar directo a esos sistemas.
4. **Clasificación de gastos con IA** según la descripción de los conceptos y la clave de producto o servicio, para sugerir la cuenta cuando el proveedor es nuevo.
5. **Opinión de cumplimiento y Buzón Tributario:** un recordatorio y un tablero de vencimientos por cliente.
6. **Portal web** (FastAPI) donde el cliente sube su estado de cuenta y ve su resumen mensual.
7. **Nómina:** conciliar el ISR retenido por nómina contra la declaración y calcular el ISN estatal.
