from threading import Event
from unittest import TestCase
from unittest.mock import MagicMock, Mock, call, patch
from uuid import UUID

from bridge.event_dispatch import DeliveryEvent, EventDelivery, EventWorkers


APPLICATION = str(UUID(int=100))
LEASE = str(UUID(int=101))


def event(sequence, *resources, identity=None):
    return {'sequence': sequence, 'message_id': str(UUID(int=identity or sequence)),
            'resources': list(resources)}


class EventWorkersTests(TestCase):
    def setUp(self):
        old_connections = patch('bridge.event_dispatch.close_old_connections')
        worker_connections = patch('bridge.event_dispatch.connections')
        old_connections.start()
        worker_connections.start()
        self.addCleanup(old_connections.stop)
        self.addCleanup(worker_connections.stop)

    def test_shared_resources_keep_event_order_while_independent_work_runs(self):
        entered = [Event() for _ in range(4)]
        finish_first = Event()
        finish_second = Event()

        def handle(delivery):
            entered[delivery.sequence - 1].set()
            if delivery.sequence == 1:
                finish_first.wait()
            if delivery.sequence == 2:
                finish_second.wait()

        with EventWorkers(handle, workers=3) as workers:
            try:
                workers.submit([event(1, 'article:1')])
                self.assertTrue(entered[0].wait(5))
                workers.submit([event(2, 'article:1', 'vendor:1'), event(3, 'vendor:1'), event(4, 'article:2')])
                self.assertTrue(entered[3].wait(5))
                self.assertFalse(entered[1].is_set())
                self.assertFalse(entered[2].is_set())

                finish_first.set()
                self.assertTrue(entered[1].wait(5))
                self.assertFalse(entered[2].is_set())

                finish_second.set()
                self.assertTrue(entered[2].wait(5))
            finally:
                finish_first.set()
                finish_second.set()

    def test_pending_duplicates_run_once_and_retry_keeps_the_same_identity(self):
        attempts = []
        delivery = event(1, 'article:1')
        other = event(2, 'article:1')
        completed = Event()

        def handle(job):
            attempts.append(job)
            if job.sequence == 2:
                completed.set()
            if len(attempts) == 1:
                return 0

        workers = EventWorkers(handle, workers=1)
        workers.submit([delivery, delivery, other, other])
        with workers:
            self.assertTrue(completed.wait(5))
        self.assertEqual(attempts, [DeliveryEvent.parse(delivery)] * 2 + [DeliveryEvent.parse(other)])

    def test_active_event_ignores_equal_and_older_notifications_for_its_identity(self):
        delivered = Event()
        finish = Event()
        checked = Event()
        attempts = []
        original = event(2, 'article:1', identity=1)
        older = event(1, 'article:1', identity=1)
        sentinel = event(3, 'article:1')

        def handle(job):
            attempts.append(job)
            if job.message_id == original['message_id']:
                delivered.set()
                finish.wait()
            else:
                checked.set()

        with EventWorkers(handle, workers=1) as workers:
            try:
                workers.submit([original])
                self.assertTrue(delivered.wait(5))
                workers.submit([original, older, sentinel])
                with workers.condition:
                    self.assertNotIn(original['message_id'], workers.pending)
                finish.set()
                self.assertTrue(checked.wait(5))
            finally:
                finish.set()

        self.assertEqual(attempts, [DeliveryEvent.parse(original), DeliveryEvent.parse(sentinel)])


class EventDeliveryTests(TestCase):
    def setUp(self):
        self.client = Mock()
        self.client_factory = Mock(return_value=self.client)
        self.delivery = EventDelivery({'application_id': APPLICATION}, client_factory=self.client_factory)
        self.request = DeliveryEvent.parse(event(1, 'article:1'))

    def test_claim_dispatches_only_the_exact_identity_with_its_lease(self):
        message = {'message_id': self.request.message_id, 'lease': LEASE, 'kind': 'ping', 'payload': {}}
        self.client.call.return_value = {'application_id': APPLICATION, 'message': message, 'retry_after': None}

        with patch('bridge.event_dispatch.exchange_message', return_value=True) as exchange:
            self.assertIsNone(self.delivery.handle(self.request))

        self.client.call.assert_called_once_with('claim', message_id=self.request.message_id)
        exchange.assert_called_once_with(self.client, APPLICATION, message, None, None, supplier_writer=None)
        self.client.close.assert_called_once_with()

    def test_wrong_claim_application_or_identity_never_reaches_dispatch(self):
        other_id = str(UUID(int=2))
        for application, message_id in ((other_id, self.request.message_id), (APPLICATION, other_id)):
            with self.subTest(application=application, message_id=message_id):
                self.client.call.return_value = {'application_id': application, 'message': {'message_id': message_id}}
                self.client.reset_mock()
                with patch('bridge.event_dispatch.exchange_message') as exchange:
                    with self.assertRaises(ValueError):
                        self.delivery.handle(self.request)
                exchange.assert_not_called()
                self.client.close.assert_called_once_with()

    def test_leased_claim_uses_returned_delay_without_dispatch(self):
        self.client.call.return_value = {'application_id': APPLICATION, 'message': None, 'retry_after': 87}
        with patch('bridge.event_dispatch.exchange_message') as exchange:
            self.assertEqual(self.delivery.handle(self.request), 87)
            self.client.call.return_value['retry_after'] = True
            with self.assertRaises(ValueError):
                self.delivery.handle(self.request)
        exchange.assert_not_called()

    def test_unconfirmed_dispatch_retries_but_an_acknowledged_identity_is_terminal(self):
        message = {'message_id': self.request.message_id, 'lease': LEASE, 'kind': 'ping', 'payload': {}}
        self.client.call.side_effect = [
            {'application_id': APPLICATION, 'message': message, 'retry_after': None},
            {'application_id': APPLICATION, 'message': None, 'retry_after': None},
        ]
        with patch('bridge.event_dispatch.exchange_message', return_value=False) as exchange:
            self.assertEqual(self.delivery.handle(self.request), 120)
            self.assertIsNone(self.delivery.handle(self.request))
        exchange.assert_called_once_with(self.client, APPLICATION, message, None, None, supplier_writer=None)
        self.assertEqual(self.client.call.call_args_list, [call('claim', message_id=self.request.message_id)] * 2)

    def test_recovery_follows_increasing_cursor_and_submits_each_page(self):
        first = [event(1, 'article:1'), event(2, 'article:2')]
        second = [event(6, 'vendor:1')]
        self.client.call.side_effect = [
            {'application_id': APPLICATION, 'events': first, 'next_after': 2},
            {'application_id': APPLICATION, 'events': second, 'next_after': None},
        ]
        workers = Mock()

        self.delivery.recover(self.client, workers)

        self.assertEqual(self.client.call.call_args_list, [call('recover', after=0), call('recover', after=2)])
        self.assertEqual(workers.submit.call_args_list, [call(first), call(second)])

    def test_recovery_rejects_a_cursor_that_does_not_advance(self):
        self.client.call.return_value = {'application_id': APPLICATION, 'events': [], 'next_after': 0}
        with self.assertRaises(ValueError):
            self.delivery.recover(self.client, Mock())
        self.client.call.assert_called_once_with('recover', after=0)

    def test_idle_stream_does_not_poll_or_claim(self):
        self.client.call.return_value = {'application_id': APPLICATION, 'events': [], 'next_after': None}
        self.delivery.stream_factory = MagicMock()
        stream = self.delivery.stream_factory.return_value.__enter__.return_value
        stream.read.side_effect = [[], [], StopIteration]

        with patch('bridge.event_dispatch.connections'), self.assertRaises(StopIteration):
            self.delivery.run(concurrency=1)

        self.client.call.assert_called_once_with('recover', after=0)
        self.assertEqual(stream.read.call_count, 3)
        self.client.close.assert_called_once_with()
