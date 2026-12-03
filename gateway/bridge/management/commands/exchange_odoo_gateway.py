import time
from threading import Event, Thread

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, connections
from bridge.catalog_source import configuration
from bridge.catalog_client import CatalogOdoo
from bridge.services_exchange import exchange_once
from bridge.article_exchange import configured_writer, sweep_once
from bridge.purchase_exchange import configured_purchase_bridge
from bridge.supplier_exchange import configured_supplier_writer


class Command(BaseCommand):
    help = 'Comunicación Odoo ↔ gateway; adaptador opcional de fichas, deshabilitado por defecto.'

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--once', action='store_true')
        mode.add_argument('--events', action='store_true', help='Recibir eventos de Odoo por WebSocket.')
        parser.add_argument('--poll-seconds', type=int, default=15)
        parser.add_argument('--event-workers', type=int, choices=range(1, 17), default=4)

    def handle(self, *args, **options):
        config = configuration('ODOO_CATALOG_TARGET')
        client = CatalogOdoo(config)
        try:
            writer = configured_writer(client)
            purchase = configured_purchase_bridge(client)
            supplier = configured_supplier_writer(client)
            if options['events']:
                self._events(config, writer, purchase, supplier, options)
                return
            while True:
                try:
                    count = exchange_once(client, writer, purchase, supplier_writer=supplier)
                    if writer is not None and writer.config.get('read_sweep_enabled',True):
                        sweep_once(client, writer)
                    if count:
                        self.stdout.write(f'Odoo gateway: {count} mensaje(s) confirmado(s); comunicación confirmada.')
                except Exception as exc:
                    if options['once']:
                        raise CommandError(f'Application exchange failed ({type(exc).__name__})') from None
                    self.stderr.write(f'Application exchange deferred ({type(exc).__name__})')
                if options['once']:
                    return
                time.sleep(max(options['poll_seconds'], 5))
        finally:
            client.close()

    def _events(self, config, writer, purchase, supplier, options):
        from bridge.event_dispatch import EventDelivery

        stop = Event()
        sweep = None
        if writer is not None and writer.config.get('read_sweep_enabled', True):
            sweep = Thread(target=self._sweep_catalog,
                           args=(config, writer, max(options['poll_seconds'], 5), stop),
                           name='sga-article-sweep', daemon=True)
            sweep.start()
        try:
            EventDelivery(config, writer, purchase, supplier_writer=supplier).run(
                concurrency=options['event_workers'],
            )
        finally:
            stop.set()
            if sweep is not None:
                sweep.join()

    def _sweep_catalog(self, config, writer, interval, stop):
        client = CatalogOdoo(config)
        try:
            while not stop.is_set():
                try:
                    close_old_connections()
                    sweep_once(client, writer)
                except Exception as exc:
                    self.stderr.write(f'SGA article sweep deferred ({type(exc).__name__})')
                stop.wait(interval)
        finally:
            client.close()
            connections.close_all()
