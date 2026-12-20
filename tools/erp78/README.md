# Ensayo ERP78 de Odoo 20 y SGA ERP 13

Este directorio acompaña exclusivamente a la rama de staging con el módulo opcional
`sga_erp_pruebas`. Se excluye del arranque normal del gateway. No contiene
credenciales, copias, eventos reales, archivos Access ni datos de terceros.

## Operación

1. Abrir en el staging neutralizado **Integración SGA → Ensayo ERP**.
   Seleccionar la aplicación de pruebas. Solicitar **Consultar SGA por ODBC** y
   actualizar tras el acuse. Verificar la fecha de la lectura y las dos copias.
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
   El panel muestra la última lectura confirmada y su hora, no una vista en vivo.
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
  El sondeo heredado solo se usa si se vuelve al modo anterior.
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

## Componentes aislados

- `Lector78.cs` se compila con .NET Framework x86 y las referencias System.Security
  y System.Web.Extensions. Requiere dos DSN de sistema de 32 bits y la identidad
  local prevista. Usa el certificado de usuario fijado para abrir el sobre CMS.
  Publica cada 20 segundos en VER13_PRUEBAS. Antes de compartir la muestra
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
  laboratorio autorizado. Nunca deben ejecutarse como parte del sondeo.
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

## Verificación local sin conexión

Con las dependencias del gateway instaladas, ejecutar desde la raíz del repositorio.

```sh
python scripts/check_repository.py
python -B -m unittest discover -s tools -p test_stage1_gateway.py
python -B -m unittest discover -s tools/erp78
```
