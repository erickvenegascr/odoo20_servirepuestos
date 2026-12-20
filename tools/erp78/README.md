# Ensayo ERP78 de Odoo 20 y SGA ERP 13

Este directorio acompaña exclusivamente a la rama de staging con el módulo opcional
`sga_erp_pruebas`. Se excluye del arranque normal del gateway. No contiene
credenciales, copias, eventos reales, archivos Access ni datos de terceros.

## Operación

1. Abrir en el staging neutralizado **Integración SGA → Ensayo ERP**.
   Seleccionar la aplicación de pruebas. Solicitar **Consultar SGA por ODBC** y
   comprobar el acuse en el historial. El panel se actualiza por eventos.
2. Cada botón de negocio está acotado a un caso sintético irrepetible por operación.
   El documento nativo de Odoo y su mensaje se guardan en una transacción.
   El consumidor valida entorno, versión, compañía, origen, identificador y contenido.
   El canal de ping de la etapa anterior queda disponible al retirar el módulo.
3. El consumidor usa una transacción InnoDB por evento para la modificación y su
   recibo. Comprueba los permisos efectivos del escritor antes de modificar datos.
   Un reintento idéntico recupera el recibo guardado. Nunca borrar el recibo para
   forzar una repetición. Un cambio de contenido exige investigación.
4. La confirmación requiere una observación posterior del proceso Windows x86
   a través de los DSN de Access de la copia comercial y la contable. Se valida
   el HMAC, el sobre cifrado, la estación y la vigencia. Una caída deja el mensaje pendiente.
   El panel indica la hora del último cambio confirmado. El bus de Odoo solo
   avisa de la actualización. El navegador vuelve a leer con los permisos del
   usuario, agrupa avisos y recupera la vista al reconectarse.
5. El alta de la venta crea una prefactura. El pago del proveedor queda
   inicialmente asignado. Los botones de aplicación del ensayo generan un PDF en
   Odoo y emiten eventos independientes. El consumidor de los tres eventos de
   aplicación, incluido el abono, comprueba el recibo anterior, el importe y el saldo.
   Solo opera sobre el caso sintético ya definido. No emite factura electrónica,
   envía transferencias, imprime físicamente ni crea asientos en SGAContaData.
6. La aplicación de pruebas debe tener el canal por eventos activado. Usar
   **Verificar tres canales en paralelo** y **Contrastar consecutivos SGA** para
   repetir las lecturas. Revisar los acuses en el historial y el último cambio
   recibido en **SGA → Odoo**. No repetir los botones comerciales.
   Las prefacturas no abren deuda. Los saldos son los del documento comercial.

## Transporte y orden

- El gateway inicia la conexión a Odoo por WSS. El aviso solo identifica el trabajo.
  Se recupera la cola al conectar, se toma una concesión por HTTPS y se confirma
  por el mismo protocolo. Cada trabajador tiene su propio cliente. El canal
  se renueva cada diez minutos. Los reintentos del mismo mensaje usan su recibo.
  El proceso exige `event_websocket`. No tiene una ruta alternativa de sondeo.
  Los tiempos de espera locales del socket permiten despachar trabajos o
  reconectar sin consultar periódicamente al ERP.
- `canal.py` limita a tres trabajadores y 512 eventos en memoria. Las claves de
  dependencia se asignan en Odoo. El consumidor pospone el trabajo que comparta
  recursos con mensajes anteriores, incluso si están esperando reintento.
  La comprobación adicional en Odoo protege contra otra sesión del consumidor.
  Es un ensayo acotado. Antes de ampliar revisar paginación, presión de cola,
  tiempo de concesión y concurrencia entre transacciones todavía sin confirmar.
- `retorno.py` contrasta los encabezados de ventas de prueba con la observación
  de Windows y lee sus líneas y posibles preimpresos activos. Remite los cambios
  de estado, saldo y numeración a una vista de consulta en el staging. No importa
  claves electrónicas, nombres ni direcciones. Las ventanas de lectura pueden
  combinar cambios intermedios. El panel solo admite los terceros, referencias,
  artículos y vendedores sintéticos del ensayo.
- Los números internos de `pgconsecutivos` se separan de la numeración impresa.
  La consulta de las cinco series revisa las delegaciones de estación,
  el contador, el máximo histórico y la ocupación del actual y del siguiente.
  No reserva ni cambia una serie de impresión. Ante diferencias, investigar.

## Retorno de SGA por eventos

- `instalar_avisos.py` es un instalador de un solo uso. Exige la copia InnoDB
  identificada, el laboratorio ya preparado, las tablas sin disparadores previos,
  dos identidades nuevas, los respaldos y las comprobaciones de alcance. No se
  ejecuta en el arranque ni en una base que tenga ya instalado el ensayo.
- Los 28 disparadores AFTER de la copia comercial emiten metadatos de cambio en
  `pruebas_e2e_261219.erp78_outbox` dentro de la misma transacción. Solo cubren las
  tablas y filtros de `TABLES`. No existe una réplica de toda la base.
  En este servidor sin binlog, una tabla auxiliar MyISAM cambia un bit al recibir
  el evento. El receptor se suscribe por inotify al archivo de señal, sin abrir
  los archivos de datos para leerlos o escribirlos. Este mecanismo es específico
  del laboratorio. El bit puede cambiar antes del commit o sobrevivir a un
  rollback. Mezclar motores puede producir avisos de rollback incompleto.
- `cola78.waiting` consulta las filas pendientes en InnoDB con lectura compartida
  y READ COMMITTED. No adelanta el cursor al mayor identificador. Se procesa el
  último estado comercial coherente y se acusan únicamente las filas vistas una
  vez aceptada la huella o comprobado que la misma huella ya se confirmó.
  Los cambios intermedios pueden agruparse. Se recuperan los pendientes al
  iniciar el consumidor. Una señal nueva interrumpe la espera tras un fallo.
  La cola debe conservarse si falla Windows. Una señal perdida requiere
  comprobar el receptor y reiniciar el consumidor de pruebas para recuperar.
- Access asigna el número antes de terminar las líneas. Un encabezado nativo
  de importe cero sin venta, cobro, impresión ni líneas se muestra **en edición**.
  Al guardar el detalle se publica la prefactura. El saldo solo aparece para
  operaciones aplicadas. La lectura de deudas y consecutivos procede de la misma
  transacción ODBC. Una modificación aislada en clientes sin evento de documento
  requiere otra notificación para reflejarse.
- `previa_rt` acepta exclusivamente el borrador ERP78RT una vez. Compara la lectura
  de Windows con la fila de `pgconsecutivos` bloqueada y con la cabecera máxima.
  Si hay discrepancia, aborta sin adelantar el contador. El incremento condicional,
  cabecera, línea, forma de pago, reserva de stock y recibo se confirman juntos.
  No se adjudican números digitales ni se contabiliza la prefactura.
  Las prefacturas de origen SGA aparecen en el panel, sin crear facturas contables.
- Para repetir la prueba sin movimientos comerciales, usar **Reservar número de
  laboratorio**. El contador LAB tiene su propia fila bloqueable y dos claves
  únicas, para evento y número. El resultado debe volver al panel. Una prueba de
  contención sobre LAB no certifica la concurrencia fiscal de las cajas.
- Antes de retirar el ensayo, guardar la lista de disparadores, las definiciones
  de esquema, las colas, los recibos y los casos de prueba. Suspender ingresos
  de prueba. Drenar y detener ambas unidades de ensayo y el lector de Windows.
  Retirar primero los disparadores de la copia identificados en el respaldo
  `schema-before.json`, luego los auxiliares y finalmente las cuentas y tablas
  exclusivas. No restaurar contadores por separado ni eliminar recibos para
  permitir un reintento.

## Componentes aislados

- `Lector78.cs` se compila con .NET Framework x86 y las referencias System.Security
  y System.Web.Extensions. Requiere dos DSN de sistema de 32 bits y la identidad
  local prevista. Usa el certificado de usuario fijado para abrir el sobre CMS.
  Un FileSystemWatcher escucha `VER13_PRUEBAS/avisos78`. Solo una petición
  autenticada, vigente y con nombre único puede solicitar la lectura fija.
  Se incluyen el identificador de la petición y ambas bases en la respuesta.
  Antes de compartir la muestra
  crea un sobre CMS para el certificado público local `mirror78.cer` comprobado
  por SHA-256. Valida primero el HMAC del sobre en el receptor y después lo
  abre con OpenSSL usando `mirror78.pem` y `mirror78.key` del directorio de
  configuración exclusivo. La clave privada permanece en el gateway.
  `--check` publica una sola muestra separada para probar una actualización.
  Instalar y verificar ambos certificados antes de activar el lector. Planificar
  la rotación de las dos identidades antes de sus respectivos vencimientos.
- `enlace.py` abre el directorio de pruebas, abandona privilegios y valida la
  observación al recibir el aviso inotify antes de sustituir la copia local. `observar.py` rechaza datos de
  más de 60 segundos y cualquier cambio de entorno.
- `intercambio.py` utiliza el cliente y la validación de `tools/stage1_gateway.py`.
  `documentos.py` restringe los valores, tablas, columnas y consecutivos internos.
  `comercial.py` requiere otra identidad limitada por columnas. Validar los
  respaldos y revisar movimientos de las copias antes de cualquier alta.
  La única configuración de systemd que cambia es la de las unidades de pruebas.
- `lector.py`, `preparar.py` y `habilitar.py` se reservan al aprovisionamiento inicial en un
  laboratorio autorizado. Nunca se ejecutan desde el consumidor.
  El alta requiere cuentas exclusivas sin privilegios previos, copia respaldada
  y comprobada, certificado validado y una carpeta de intercambio ya aislada.
  Verificar los privilegios por columna y los motores antes de arrancar.
- Instalar los módulos de este directorio en
  `/opt/sga-gateway-pruebas/eventos`, con código de solo lectura para sgagwtest.
  La unidad del lector y el complemento `erp78.conf` del servicio
  `sga-gateway-pruebas.service` se administran de forma separada.
  Comprobar ambas unidades, el estado de Windows y la cola tras cada reinicio.
  Para retirar el ensayo, detener el consumidor de pruebas, archivar el estado,
  retirar el complemento y desinstalar el módulo de staging una vez resguardados
  los mensajes. Volver al servicio original solo tras validar el contrato de ping.
  Desactivar el lector y retirar sus cuentas exclusivas al desmantelar la prueba.

## Cajas de prueba 01 y 02

En el panel de staging, «Contrastar consecutivos SGA» comprueba que ambas
estaciones deleguen la numeración en la 04. `cajas.py` solo lee la terminal 1
y serie 0. Revisa los 50 números previos al ensayo y hasta 200 adicionales
de cada tipo. La referencia de la copia es FEL 94254 y TEL 591316.
Si cambian la delegación o los límites, detener la prueba y revisar el origen.
El máximo histórico de otras épocas no determina el siguiente número.

Se cuentan por separado números ausentes, duplicados, documentos con más
de un número, claves ausentes o distintas y altas por estación. Se incluyen
los anulados. El panel no reserva números ni emite comprobantes. Para probar
concurrencia en la aplicación se necesita confirmar también cada documento,
el identificador de la estación y el saldo en ambas interfaces.

El informe coteja tres referencias fijas de pruebas, sin aceptar números
de factura del solicitante. Exige que coincidan la identidad de cada caso
y la lectura por ODBC. Presenta por separado la estación de cabecera y
la del preimpreso. Para ERP78RT se espera la emisión en la 01 y para
SGA78RT en la 02. SGA78RT2 sirve como control. Si falta un vínculo,
hay varios preimpresos activos o difieren la serie, el importe o la
clave, revisar antes de continuar. No se publica la clave electrónica.
Las lecturas de numeración en InnoDB comparten una instantánea y se
contrastan con una observación independiente de Windows. Si las lecturas
difieren, repetir el diagnóstico sin reenviar la venta.

La consulta de cuentas de «Verificar tres canales en paralelo» suma por
cliente las ventas aplicadas, con sus cobros y notas. No incluye prefacturas
ni anulaciones. Muestra por separado el saldo de la primera venta de Odoo.
Exige coherencia entre el conjunto de documentos leído por ODBC, el leído
por SQL y la deuda del cliente en ambos. Se limita a 20 documentos del lote.

## Verificación local sin conexión

Con las dependencias del gateway instaladas, ejecutar desde la raíz del repositorio.

```sh
python scripts/check_repository.py
python -B -m unittest discover -s tools -p test_stage1_gateway.py
python -B -m unittest discover -s tools/erp78
```
