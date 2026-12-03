import json
import ssl
from unittest import TestCase
from unittest.mock import Mock

import websocket

from bridge.catalog_client import CatalogOdoo, CatalogRemoteError
from bridge.event_transport import OdooEventStream, OdooEventTransportError


APPLICATION = '00000000-0000-0000-0000-000000000001'
MESSAGE = '00000000-0000-0000-0000-000000000002'
SUBSCRIPTION = {'application_id': APPLICATION, 'websocket_version': 'saas-20.1-1', 'last': 9}
HTTPS_ORIGIN = 'https://odoo.example.test'
WEBSOCKET_URL = 'wss://odoo.example.test/websocket?version=saas-20.1-1'


class CatalogEventsTests(TestCase):
    def setUp(self):
        self.client = CatalogOdoo({'url': HTTPS_ORIGIN, 'database': 'erp', 'token': 'sgw1_' + 'x' * 64,
                                   'application_id': APPLICATION})
        self.addCleanup(self.client.close)

    def test_new_routes_remain_bearer_authenticated_https(self):
        post = Mock(return_value=Mock(status_code=200))
        self.client.session.post = post
        for method, body in (('subscription', {}), ('recover', {'after': 19}), ('claim', {'message_id': MESSAGE})):
            with self.subTest(method=method):
                self.client.call(method, **body)
                post.assert_called_with(
                    f'{HTTPS_ORIGIN}/sga_gateway/api/v1/exchange/{method}',
                    headers={'Authorization': 'Bearer ' + self.client.token, 'X-Odoo-Database': 'erp'},
                    json=body, timeout=self.client.timeout, allow_redirects=False)

    def test_scoped_session_cookie_is_the_only_cookie_sent_to_websocket(self):
        jar = self.client.session.cookies
        jar.set('session_id', 'for_websocket', domain='odoo.example.test', path='/websocket', secure=True)
        jar.set('session_id', 'other_path', domain='odoo.example.test', path='/private', secure=True)
        jar.set('session_id', 'other_host', domain='unrelated.example.test', path='/', secure=True)
        jar.set('frontend_lang', 'es_CR', domain='odoo.example.test', path='/', secure=True)
        self.assertEqual('session_id=for_websocket', self.client.websocket_cookie(WEBSOCKET_URL))

        for url in ('ws://odoo.example.test/websocket', 'wss://odoo.example.test:444/websocket',
                    'wss://unrelated.example.test/websocket', 'wss://odoo.example.test/private'):
            with self.subTest(url=url), self.assertRaisesRegex(CatalogRemoteError, 'SCOPE_MISMATCH'):
                self.client.websocket_cookie(url)

    def test_subscription_discards_session_left_by_prior_connection(self):
        jar = self.client.session.cookies
        jar.set('session_id', 'expired', domain='odoo.example.test', path='/', secure=True)
        self.client.session.post = Mock(return_value=Mock(status_code=200))
        self.client.call('subscription')
        with self.assertRaisesRegex(CatalogRemoteError, 'SESSION_REQUIRED'):
            self.client.websocket_cookie(WEBSOCKET_URL)


class OdooEventStreamTests(TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.config = {'url': HTTPS_ORIGIN, 'application_id': APPLICATION}
        self.client.call.return_value = dict(SUBSCRIPTION)
        self.client.websocket_cookie.return_value = 'session_id=for_websocket'
        self.socket = Mock()
        self.socket.getstatus.return_value = 101
        self.connect = Mock(return_value=self.socket)

    def stream(self):
        return OdooEventStream(self.client, connect=self.connect)

    def test_subscribe_and_read_one_frame_without_http_polling(self):
        event = {'message_id': MESSAGE, 'sequence': 7, 'resources': ['price:41:1']}
        self.socket.recv.side_effect = [
            websocket.WebSocketTimeoutException('idle'),
            json.dumps([{'id': 10, 'message': {'type': 'other.event', 'payload': {}}},
                        {'id': 11, 'message': {'type': 'sga.delivery.ready', 'payload': event}}]),
        ]
        with self.stream() as listener:
            self.assertEqual([], listener.read(timeout=1))
            self.assertEqual([event], listener.read(timeout=1))

        self.client.call.assert_called_once_with('subscription')
        self.client.websocket_cookie.assert_called_once_with(WEBSOCKET_URL)
        self.connect.assert_called_once_with(
            WEBSOCKET_URL, cookie='session_id=for_websocket', timeout=10, redirect_limit=0,
            http_no_proxy=['*'], sslopt={'cert_reqs': ssl.CERT_REQUIRED, 'check_hostname': True})
        self.assertEqual({'event_name': 'subscribe', 'data': {'channels': [], 'last': 9, 'check_outdated': False}},
                         json.loads(self.socket.send.call_args.args[0]))
        self.socket.close.assert_called_once_with(timeout=0)

    def test_invalid_subscription_is_rejected_before_connecting(self):
        for updates in ({'application_id': MESSAGE}, {'last': True}, {'websocket_version': 'latest&foo=secret'}):
            with self.subTest(updates=updates), self.assertRaises(OdooEventTransportError):
                self.client.call.return_value = {**SUBSCRIPTION, **updates}
                with self.stream():
                    self.fail('invalid subscription opened a socket')
        self.connect.assert_not_called()
        self.client.websocket_cookie.assert_not_called()

    def test_redirect_and_connection_error_are_safe_to_retry(self):
        self.socket.getstatus.return_value = 302
        with self.assertRaisesRegex(OdooEventTransportError, '^ODOO_EVENT_UPGRADE_REJECTED$'):
            with self.stream():
                self.fail('unexpected upgrade')
        self.socket.close.assert_called_once()
        self.socket.send.assert_not_called()

        self.connect.side_effect = websocket.WebSocketException('details including cookies')
        with self.assertRaisesRegex(OdooEventTransportError, '^ODOO_EVENT_CONNECT_FAILED$') as error:
            with self.stream():
                self.fail('unexpected establishment')
        self.assertTrue(error.exception.__suppress_context__)

    def test_outdated_cursor_and_closed_stream_request_recovery(self):
        for frame, code in ((json.dumps([{'internal': True, 'type': 'bus/last_id_reset'}]), 'SUBSCRIPTION_RESET'),
                            ('', 'STREAM_CLOSED')):
            with self.subTest(code=code), self.stream() as listener:
                self.socket.recv.return_value = frame
                with self.assertRaisesRegex(OdooEventTransportError, 'ODOO_EVENT_' + code):
                    listener.read()
