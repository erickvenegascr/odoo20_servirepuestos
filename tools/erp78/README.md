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
   la firma, la estación y la vigencia. Una caída deja el mensaje pendiente.
   El panel muestra la última lectura confirmada y su hora, no una vista en vivo.
5. Confirmación técnica y aplicación financiera son independientes. La venta queda
   en PreFacturas. El pago se asigna como pendiente sin transferencias ni aplicación.
   Un abono de cliente no está habilitado en este contrato. No hay salidas fiscales,
   envío al banco ni impresión física. No usarlo para operaciones generales.

## Componentes aislados

- `Lector78.cs` se compila con .NET Framework x86 y las referencias System.Security
  y System.Web.Extensions. Requiere dos DSN de sistema de 32 bits y la identidad
  local prevista. Usa el certificado de usuario fijado para abrir el sobre CMS.
  Publica solo la muestra firmada en VER13_PRUEBAS cada 20 segundos.
  La firma protege la integridad. El informe no se cifra por separado.
- `enlace.py` abre el directorio de pruebas, abandona privilegios y valida la
  observación antes de sustituir la copia local. `observar.py` rechaza datos de
  más de 60 segundos y cualquier cambio de entorno.
- `intercambio.py` utiliza el cliente y la validación de `tools/stage1_gateway.py`.
  `documentos.py` restringe los valores, tablas, columnas y consecutivos internos.
  La única configuración de systemd que cambia es la de las unidades de pruebas.
- `lector.py` y `preparar.py` se reservan al aprovisionamiento inicial en un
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
