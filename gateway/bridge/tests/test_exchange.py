from unittest.mock import MagicMock, call
import uuid
from django.test import TestCase
from requests import Timeout
from bridge.event_dispatch import DeliveryEvent, EventDelivery
from bridge.services_exchange import exchange_message, exchange_once
from bridge.models import GatewayInbox


class ExchangeTests(TestCase):
    def envelope(self, kind='ping'):
        return {'application_id': str(uuid.uuid4()), 'messages': [{
            'message_id': str(uuid.uuid4()), 'lease': str(uuid.uuid4()), 'kind': kind, 'payload': {}}]}

    def test_ping_round_trip_and_durable_retry(self):
        envelope = self.envelope()
        client = MagicMock()
        client.call.side_effect = [envelope, {'status': 'acknowledged'}, envelope, {'status': 'acknowledged'}]
        self.assertEqual(exchange_once(client), 1)
        self.assertEqual(exchange_once(client), 1)
        self.assertEqual(GatewayInbox.objects.count(), 1)
        self.assertEqual(GatewayInbox.objects.get().result, {'status': 'pong', 'sga_mode': 'read_only'})
        self.assertTrue(GatewayInbox.objects.get().acknowledged_at)

    def test_inverse_requests_never_write_sga(self):
        client = MagicMock()
        client.call.side_effect = [self.envelope('request'), {}]
        exchange_once(client)
        self.assertEqual(GatewayInbox.objects.get().result['code'], 'SGA_READ_ONLY')

    def test_lost_ack_keeps_result_for_reissued_lease(self):
        envelope = self.envelope()
        client = MagicMock()
        client.call.side_effect = [envelope, TimeoutError('lost ack')]
        with self.assertRaises(TimeoutError):
            exchange_once(client)
        self.assertFalse(GatewayInbox.objects.get().acknowledged_at)
        envelope['messages'][0]['lease'] = str(uuid.uuid4())
        client.call.side_effect = [envelope, {}]
        exchange_once(client)
        self.assertEqual(GatewayInbox.objects.count(), 1)

    def test_changed_content_under_same_identity_rejected(self):
        envelope = self.envelope()
        client = MagicMock()
        client.call.side_effect = [envelope, {}]
        exchange_once(client)
        envelope['messages'][0]['payload'] = {'changed': True}
        client.call.side_effect = [envelope]
        with self.assertRaises(ValueError):
            exchange_once(client)

    def test_dispatch_one_leased_message_without_polling(self):
        envelope = self.envelope()
        message, = envelope['messages']
        client = MagicMock()
        client.config = {'application_id': envelope['application_id']}
        self.assertTrue(exchange_message(client, envelope['application_id'], message))
        self.assertEqual(GatewayInbox.objects.get().message_uuid, uuid.UUID(message['message_id']))
        client.call.assert_called_once_with(
            'ack', message_id=message['message_id'], lease=message['lease'],
            result={'status': 'pong', 'sga_mode': 'read_only'})

        client.call.reset_mock()
        with self.assertRaisesRegex(ValueError, 'application scope mismatch'):
            exchange_message(client, str(uuid.uuid4()), message)
        client.call.assert_not_called()

    def test_event_reclaim_reuses_the_same_price_result_after_lost_ack(self):
        envelope = self.envelope('request')
        first, = envelope['messages']
        application = envelope['application_id']
        message_id = first['message_id']
        first['payload'] = {'action': 'price.publish', 'operation_id': message_id}
        second = {**first, 'lease': str(uuid.uuid4())}
        event = DeliveryEvent.parse({'sequence': 1, 'message_id': message_id, 'resources': ['article:41']})
        result = {'status': 'synchronized', 'price_confirmed': True}
        purchase = MagicMock(application_id=application)
        purchase.apply.return_value = result
        client = MagicMock()
        client.config = {'application_id': application}
        client.call.side_effect = [
            {'application_id': application, 'message': first, 'retry_after': None},
            Timeout('ack reply lost'),
            {'application_id': application, 'message': second, 'retry_after': None},
            {'status': 'acknowledged'},
        ]
        delivery = EventDelivery(client.config, purchase_bridge=purchase, client_factory=lambda _config: client)

        with self.assertRaises(Timeout):
            delivery.handle(event)
        self.assertIsNone(GatewayInbox.objects.get().acknowledged_at)
        self.assertIsNone(delivery.handle(event))

        purchase.apply.assert_called_once_with(first['payload'])
        self.assertEqual(GatewayInbox.objects.count(), 1)
        self.assertEqual(GatewayInbox.objects.get().result, result)
        self.assertTrue(GatewayInbox.objects.get().acknowledged_at)
        self.assertEqual(client.call.call_args_list, [
            call('claim', message_id=message_id),
            call('ack', message_id=message_id, lease=first['lease'], result=result),
            call('claim', message_id=message_id),
            call('ack', message_id=message_id, lease=second['lease'], result=result),
        ])
