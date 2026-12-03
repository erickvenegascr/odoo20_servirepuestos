# API de aplicación: receptor Odoo y comunicación inversa

`sga_gateway_connector` 20.0.1.4.0 incorpora un receptor HTTP propio, siguiendo
el patrón de credenciales de Device Hub. No crea usuarios de Odoo ni utiliza
claves API personales o JSON-2 para comunicar las aplicaciones.

Cada conexión vincula un UUID, una compañía y una instancia SGA. El gateway
conserva el token `sgw1_...` en un archivo privado; Odoo guarda únicamente su
SHA-256. Una credencial no puede elegir otra compañía, otro origen ni métodos
ORM arbitrarios. Revocar la conexión o rotar su token invalida el anterior.
Las rutas requieren HTTPS y `Authorization: Bearer <token>`. Las cookies o una
sesión de usuario no sustituyen al token de aplicación.

| POST | Función |
| --- | --- |
| `/sga_gateway/api/v1/info` | Comprueba aplicación, compañía, base, origen y capacidades |
| `/sga_gateway/api/v1/catalog/batch` | Recibe artículos/categorías; simulación por defecto |
| `/sga_gateway/api/v1/exchange/poll` | Entrega por sondeo para aplicaciones con el transporte anterior |
| `/sga_gateway/api/v1/exchange/subscription` | Abre una sesión para recibir eventos de la aplicación por WebSocket |
| `/sga_gateway/api/v1/exchange/recover` | Identifica eventos pendientes al abrir o restablecer la conexión |
| `/sga_gateway/api/v1/exchange/claim` | Reclama el UUID recibido en un evento con un lease de 120 segundos |
| `/sga_gateway/api/v1/exchange/ack` | Confirma el resultado del mensaje y su lease |
| `/sga_gateway/api/v1/media/check` | Con el complemento de fotos: compara identidades y checksums |
| `/sga_gateway/api/v1/media/image` | Con el complemento de fotos: principal o secundaria por artículo |

Las rutas de catálogo e intercambio reciben JSON de hasta 256 KiB. El catálogo admite hasta 200
elementos por transacción. Cualquier conflicto o dato inválido revierte el lote
completo. El cliente verifica base, compañía, aplicación y origen antes de leer
SGA. No sigue redirecciones ni acepta claves API personales como fallback.

El complemento `sga_gateway_product_media` recibe archivos de hasta 6 MiB
(cuerpo JSON de 10 MiB), verifica el tipo de imagen y su SHA-256 y conserva
principal y galería. La consulta de metadatos reconoce imágenes ya importadas
sin transferir de nuevo sus bytes. Una edición local produce conflicto. La
normalización de Odoo usa un checksum separado del original SGA.

Los errores de concurrencia de PostgreSQL se propagan al mecanismo nativo de
reintento de Odoo: se revierte y repite la petición completa. La fecha de última
conexión se actualiza como máximo cada 30 segundos para evitar conflictos entre
los lotes del catálogo y el sondeo de la bandeja de regreso.

Ejemplo del cuerpo de catálogo:

```json
{
  "instance": "servirepuestos-sgadata",
  "categories": [{"key":"root","parent":null,"name":"SGA"}],
  "products": [],
  "dry_run": true
}
```

La autenticación fija la compañía; no se recibe `context`, `company_id`, modelo
ni método del cliente. Se reutiliza el contrato de catálogo existente para
identidades, normalización e idempotencia. Los endpoints administrativos del
addon siguen limitados a administradores.

## Comunicación inversa sin puertos entrantes en SGA

Al confirmar un guardado, Odoo emite un evento de la aplicación. El gateway
recibe el identificador por una conexión WebSocket saliente, reclama ese UUID
por HTTPS y confirma el resultado a Odoo. La conexión WebSocket usa una sesión
separada y los endpoints de escritura siguen autenticados con el token de
aplicación. El evento transporta la identidad y las claves de orden, y el
gateway obtiene los datos de la operación con el reclamo autenticado.

El gateway ejecuta en paralelo los eventos con recursos independientes. Los
que coinciden en un artículo, proveedor o recurso nativo compartido esperan el
resultado de la operación anterior. La recuperación revisa los identificadores
pendientes al conectar o reconectar. Si un lease sigue activo, se espera su
vencimiento y se vuelve a reclamar el mismo UUID. El registro persistente de
Odoo, `GatewayInbox` y los diarios nativos conservan las confirmaciones para
reintentar el acuse sin aplicar una segunda escritura.

La prueba `ping` responde `pong` para comprobar el transporte. Cada operación
comercial pasa por su adaptador y los controles de habilitación correspondientes.

## Configuración

Odoo: Ajustes técnicos → Aplicaciones SGA Gateway. Crear una conexión para la
compañía y origen correctos. El botón de generar/rotar muestra el nuevo token
una sola vez; Odoo guarda su huella. También se puede generar el token en el
gateway y registrar únicamente su SHA-256 mediante la consola administrativa,
para que el secreto no pase por pantalla o portapapeles.

`catalog_target.json`, externo al repositorio:

```json
{
  "url": "https://servirepuestos.odoo.com",
  "database": "BASE_ODOO20_CONFIRMADA",
  "company_id": 1,
  "application_id": "UUID_DE_LA_CONEXION",
  "token_file": "/etc/sga-gateway/odoo_application_token.txt"
}
```

El archivo de token es legible únicamente para root y el grupo del gateway.
Docker puede montar un archivo equivalente como secreto. No reutilizar el token
de la API Django entrante para la API receptora Odoo; son credenciales distintas.

```bash
python gateway/manage.py sync_catalog                 # simulación
python gateway/manage.py sync_catalog --apply         # carga Odoo
python gateway/manage.py exchange_odoo_gateway --events # transporte por eventos
python gateway/manage.py exchange_odoo_gateway --once   # intercambio anterior de una ronda
```

Para activar eventos en una aplicación, actualice Odoo y el gateway, detenga
su instancia del servicio anterior y active **Entregar solicitudes por eventos** en la
aplicación SGA. Inicie el servicio local con `--events` y compruebe un `ping`
confirmado. El gateway puede ajustar el paralelismo con `--event-workers`
(cuatro por defecto). La sincronización del catálogo se ejecuta por separado.
