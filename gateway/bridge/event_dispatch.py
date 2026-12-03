"""Dispatch committed Odoo events and recover only outstanding identities on reconnect."""

import logging
import uuid
from dataclasses import dataclass
from random import uniform
from threading import Condition, Thread
from time import monotonic, sleep

from django.db import DatabaseError, close_old_connections, connections
from pymysql.err import MySQLError
from requests import RequestException

from .catalog_client import CatalogOdoo, CatalogRemoteError
from .event_transport import OdooEventStream, OdooEventTransportError
from .purchase_effects_contract import NativeResultUnknown, NativeResultUnverified
from .services_exchange import exchange_message


_logger = logging.getLogger(__name__)
_RETRY = (CatalogRemoteError, RequestException, OSError, DatabaseError, MySQLError,
          NativeResultUnknown, NativeResultUnverified)


@dataclass(frozen=True)
class DeliveryEvent:
    sequence: int
    message_id: str
    resources: frozenset[str]

    @classmethod
    def parse(cls, value):
        if not isinstance(value, dict) or set(value) != {'sequence', 'message_id', 'resources'}:
            raise ValueError('Invalid SGA delivery event')
        sequence = value['sequence']
        message_id = value['message_id']
        resources = value['resources']
        if (type(sequence) is not int or sequence < 1 or not isinstance(message_id, str)
                or str(uuid.UUID(message_id)) != message_id
                or not isinstance(resources, list) or not 1 <= len(resources) <= 256
                or any(not isinstance(key, str) or not 1 <= len(key) <= 128 for key in resources)):
            raise ValueError('Invalid SGA delivery event identity or resources')
        return cls(sequence, message_id, frozenset(resources))


class EventWorkers:
    """Only run jobs whose native resources are free and have no earlier event waiting."""

    def __init__(self, handle, *, workers=4):
        self.handle = handle
        self.condition = Condition()
        self.pending = {}
        self.active = {}
        self.stopping = False
        self.threads = [Thread(target=self._work, name=f'sga-event-{index}', daemon=True)
                        for index in range(workers)]

    def __enter__(self):
        for thread in self.threads:
            thread.start()
        return self

    def __exit__(self, *_exc):
        with self.condition:
            self.stopping = True
            self.condition.notify_all()
        for thread in self.threads:
            thread.join()

    def submit(self, values):
        events = [DeliveryEvent.parse(value) for value in values]
        with self.condition:
            for event in events:
                running = self.active.get(event.message_id)
                if running is not None and running.sequence >= event.sequence:
                    continue
                waiting = self.pending.get(event.message_id)
                if waiting is None or waiting[0].sequence < event.sequence:
                    self.pending[event.message_id] = (event, monotonic())
            self.condition.notify_all()

    def _next(self):
        with self.condition:
            while not self.stopping:
                used = set().union(*(event.resources for event in self.active.values()))
                deadline = None
                now = monotonic()
                for event, ready in sorted(self.pending.values(), key=lambda entry: entry[0].sequence):
                    if event.message_id in self.active or not used.isdisjoint(event.resources):
                        used.update(event.resources)
                        continue
                    if ready <= now:
                        del self.pending[event.message_id]
                        self.active[event.message_id] = event
                        return event
                    used.update(event.resources)
                    deadline = ready if deadline is None else min(deadline, ready)
                self.condition.wait(timeout=None if deadline is None else max(0, deadline - now))
        return None

    def _work(self):
        try:
            while (event := self._next()) is not None:
                delay = None
                try:
                    close_old_connections()
                    delay = self.handle(event)
                except CatalogRemoteError as exc:
                    if exc.code in ('ODOO_CATALOG_HTTP_401', 'ODOO_CATALOG_HTTP_403'):
                        _logger.warning('SGA event %s no longer has delivery access', event.message_id)
                    else:
                        _logger.warning('SGA event %s deferred (%s)', event.message_id, exc.code)
                        delay = 5
                except _RETRY as exc:
                    _logger.warning('SGA event %s deferred (%s)', event.message_id, type(exc).__name__)
                    delay = 5
                except Exception as exc:
                    _logger.error('SGA event %s requires reconciliation (%s)', event.message_id, type(exc).__name__)
                finally:
                    with self.condition:
                        del self.active[event.message_id]
                        if delay is not None and not self.stopping:
                            waiting = self.pending.get(event.message_id)
                            if waiting is None or waiting[0].sequence <= event.sequence:
                                self.pending[event.message_id] = (event, monotonic() + delay)
                        self.condition.notify_all()
        finally:
            connections.close_all()


class EventDelivery:
    def __init__(self, config, article_writer=None, purchase_bridge=None, *, supplier_writer=None,
                 client_factory=CatalogOdoo, stream_factory=OdooEventStream):
        self.config = config
        self.application_id = str(uuid.UUID(config['application_id']))
        self.article_writer = article_writer
        self.purchase_bridge = purchase_bridge
        self.supplier_writer = supplier_writer
        self.client_factory = client_factory
        self.stream_factory = stream_factory

    def _verify_scope(self, response):
        if not isinstance(response, dict) or response.get('application_id') != self.application_id:
            raise ValueError('SGA event response belongs to another application')

    def handle(self, event):
        client = self.client_factory(self.config)
        try:
            response = client.call('claim', message_id=event.message_id)
            self._verify_scope(response)
            message = response['message']
            if message is None:
                delay = response['retry_after']
                if delay is not None and (type(delay) is not int or delay < 1):
                    raise ValueError('Invalid SGA event lease deadline')
                return delay
            if message['message_id'] != event.message_id:
                raise ValueError('Odoo returned a different SGA event')
            confirmed = exchange_message(client, self.application_id, message, self.article_writer,
                                         self.purchase_bridge, supplier_writer=self.supplier_writer)
            return None if confirmed else 120
        finally:
            client.close()

    def recover(self, client, workers):
        after = 0
        while True:
            response = client.call('recover', after=after)
            self._verify_scope(response)
            events = response['events']
            if not isinstance(events, list):
                raise ValueError('Invalid SGA recovery batch')
            workers.submit(events)
            next_after = response['next_after']
            if next_after is None:
                return
            if type(next_after) is not int or next_after <= after:
                raise ValueError('Invalid SGA recovery cursor')
            after = next_after

    def run(self, *, concurrency=4):
        backoff = 1
        with EventWorkers(self.handle, workers=concurrency) as workers:
            while True:
                opened = monotonic()
                client = self.client_factory(self.config)
                try:
                    with self.stream_factory(client) as stream:
                        self.recover(client, workers)
                        # Renew the scoped subscription before the server session expires.
                        deadline = monotonic() + 600
                        while (remaining := deadline - monotonic()) > 0:
                            events = stream.read(timeout=min(30, remaining))
                            if events:
                                workers.submit(events)
                    backoff = 1
                    continue
                except (*_RETRY, OdooEventTransportError, ValueError) as exc:
                    _logger.warning('SGA event connection interrupted (%s)', type(exc).__name__)
                finally:
                    client.close()
                if monotonic() - opened >= 30:
                    backoff = 1
                sleep(backoff + uniform(0, 0.5))
                backoff = min(30, backoff * 2)
