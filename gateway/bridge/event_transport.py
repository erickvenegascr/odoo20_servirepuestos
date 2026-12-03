"""Receive Odoo bus notifications over the gateway's outbound TLS connection."""

import json
import re
import ssl
import uuid
from urllib.parse import urlencode, urlparse, urlunparse

import websocket

from bridge.catalog_client import CatalogRemoteError


DELIVERY_EVENT = 'sga.delivery.ready'
MAX_NOTIFICATION_BYTES = 1048576


class OdooEventTransportError(RuntimeError):
    """The event stream must be re-established before processing new events."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class OdooEventStream:
    def __init__(self, client, *, connect=websocket.create_connection, connect_timeout=10):
        self.client = client
        self._connect = connect
        self._connect_timeout = connect_timeout
        self._socket = None

    def __enter__(self):
        try:
            subscription = self.client.call('subscription')
            target = self._subscription_target(subscription)
            cookie = self.client.websocket_cookie(target)
        except CatalogRemoteError as error:
            raise OdooEventTransportError(error.code) from None
        except (OSError, ValueError):
            raise OdooEventTransportError('ODOO_EVENT_SUBSCRIPTION_UNAVAILABLE') from None

        try:
            self._socket = self._connect(
                target,
                cookie=cookie,
                timeout=self._connect_timeout,
                redirect_limit=0,
                http_no_proxy=['*'],
                sslopt={'cert_reqs': ssl.CERT_REQUIRED, 'check_hostname': True},
            )
            if self._socket.getstatus() != 101:
                raise OdooEventTransportError('ODOO_EVENT_UPGRADE_REJECTED')
            self._socket.send(json.dumps({
                'event_name': 'subscribe',
                'data': {'channels': [], 'last': subscription['last'], 'check_outdated': False},
            }, separators=(',', ':')))
        except (OSError, websocket.WebSocketException):
            self.close()
            raise OdooEventTransportError('ODOO_EVENT_CONNECT_FAILED') from None
        except OdooEventTransportError:
            self.close()
            raise
        return self

    def _subscription_target(self, subscription):
        expected = self.client.config.get('application_id')
        if not isinstance(expected, str) or not isinstance(subscription, dict):
            raise OdooEventTransportError('ODOO_EVENT_SUBSCRIPTION_INVALID')
        try:
            version = subscription['websocket_version']
            last = subscription['last']
            application = subscription['application_id']
            if str(uuid.UUID(expected)) != expected or application != expected:
                raise OdooEventTransportError('ODOO_EVENT_APPLICATION_SCOPE_MISMATCH')
        except (KeyError, ValueError):
            raise OdooEventTransportError('ODOO_EVENT_SUBSCRIPTION_INVALID') from None
        if (not isinstance(version, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', version)
                or type(last) is not int or last < 0):
            raise OdooEventTransportError('ODOO_EVENT_SUBSCRIPTION_INVALID')
        origin = urlparse(self.client.config['url'])
        if origin.scheme != 'https' or not origin.hostname:
            raise OdooEventTransportError('ODOO_EVENT_WEBSOCKET_SCOPE_MISMATCH')
        return urlunparse(('wss', origin.netloc, '/websocket', '', urlencode({'version': version}), ''))

    def read(self, *, timeout=None):
        """Read one Odoo frame. A read deadline may expire while the socket is healthy."""
        if self._socket is None:
            raise OdooEventTransportError('ODOO_EVENT_STREAM_CLOSED')
        try:
            self._socket.settimeout(timeout)
            raw = self._socket.recv()
        except websocket.WebSocketTimeoutException:
            return []
        except (OSError, websocket.WebSocketException):
            raise OdooEventTransportError('ODOO_EVENT_READ_FAILED') from None
        if raw is None or raw == '' or raw == b'':
            raise OdooEventTransportError('ODOO_EVENT_STREAM_CLOSED')
        if not isinstance(raw, (str, bytes)) or len(raw) > MAX_NOTIFICATION_BYTES:
            raise OdooEventTransportError('ODOO_EVENT_FRAME_INVALID')
        try:
            notifications = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise OdooEventTransportError('ODOO_EVENT_FRAME_INVALID') from None
        if not isinstance(notifications, list):
            raise OdooEventTransportError('ODOO_EVENT_FRAME_INVALID')

        deliveries = []
        for notification in notifications:
            if not isinstance(notification, dict):
                continue
            if notification.get('internal'):
                if notification.get('type') in ('bus/subscription_outdated', 'bus/last_id_reset'):
                    raise OdooEventTransportError('ODOO_EVENT_SUBSCRIPTION_RESET')
                continue
            message = notification.get('message')
            if isinstance(message, dict) and message.get('type') == DELIVERY_EVENT:
                payload = message.get('payload')
                if isinstance(payload, dict):
                    deliveries.append(payload)
        return deliveries

    def __iter__(self):
        while self._socket is not None:
            yield from self.read()

    def close(self):
        socket = self._socket
        self._socket = None
        if socket is not None:
            try:
                socket.close(timeout=0)
            except (OSError, websocket.WebSocketException):
                pass

    def __exit__(self, *_exc):
        self.close()
