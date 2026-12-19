import copy
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest
from uuid import uuid4

spec = importlib.util.spec_from_file_location('stage1', Path(__file__).with_name('stage1_gateway.py'))
stage1 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage1)


class Stage1Test(unittest.TestCase):
    def setUp(self):
        self.app = str(uuid4())
        self.config = {'environment': 'pruebas', 'source_instance': stage1.SOURCE,
                       'accounting_database': stage1.ACCOUNTING,
                       'source': {'host': '127.0.0.1', 'database': stage1.COMMERCIAL,
                                  'user': 'sgagw_stage1_ro'},
                       'odoo': {'url': 'https://example-sga-pruebas-etapa1.dev.odoo.com',
                                'database': 'example-sga-pruebas-etapa1-123',
                                'company_id': 1, 'application_id': self.app,
                                'token_file': '/etc/sga-gateway-pruebas/odoo-token.txt'}}

    def test_production_and_mixed_destinations_blocked(self):
        stage1.validate_config(self.config)
        for section, key, value in [
            ('source', 'database', 'sgadata'), ('source', 'user', 'sgamigrate_ro'),
            ('source', 'host', '192.168.2.78'),
            ('odoo', 'url', 'https://servirepuestos.odoo.com'),
            ('odoo', 'url', 'https://bad.dev.odoo.com.evil.example'),
            ('odoo', 'url', 'https://test.dev.odoo.com:444'),
            ('odoo', 'database', 'production-41582504'),
            ('odoo', 'token_file', '/etc/sga-gateway/odoo_application_token.txt'),
        ]:
            with self.subTest(section=section, key=key, value=value):
                config = copy.deepcopy(self.config)
                config[section][key] = value
                with self.assertRaises(stage1.IsolationError):
                    stage1.validate_config(config)

    def test_grants_cannot_include_production_or_writes(self):
        def grant(privilege, scope):
            return {'grant': f"GRANT {privilege} ON {scope} TO 'sgagw_stage1_ro'@'127.0.0.1'"}
        good = [grant('USAGE', '*.*'), grant('SELECT', '`pruebas_sgadata`.*'),
                grant('SELECT', '`pruebas_sgacontadata`.*')]
        stage1.assert_copy_grants(good)
        for bad in [grant('SELECT', '`sgadata`.*'), grant('SELECT', '*.*'),
                    grant('ALL PRIVILEGES', '`pruebas_sgadata`.*'),
                    grant('INSERT', '`pruebas_sgadata`.*')]:
            with self.assertRaises(stage1.IsolationError):
                stage1.assert_copy_grants(good + [bad])
        with self.assertRaises(stage1.IsolationError):
            stage1.assert_copy_grants(good[:-1])

    def test_copied_state_cannot_change_application(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'state.sqlite3'
            stage1.initialize_state(path, self.app).close()
            with self.assertRaises(stage1.IsolationError):
                stage1.initialize_state(path, str(uuid4()))

    def test_ack_loss_retries_same_receipt_and_blocks_business_messages(self):
        mid, lease = str(uuid4()), str(uuid4())
        page = {'application_id': self.app,
                'messages': [{'message_id': mid, 'lease': lease, 'kind': 'ping', 'payload': {}}]}

        class Client:
            def __init__(self):
                self.acks = []
                self.fail = True

            def call(client, method, **values):
                if method == 'poll':
                    return page
                client.acks.append(values['result'])
                if client.fail:
                    raise OSError('simulated lost acknowledgement')
                return {'status': 'acknowledged', 'message_id': values['message_id']}

        client = Client()
        with tempfile.TemporaryDirectory() as directory:
            db = stage1.initialize_state(Path(directory) / 'state.sqlite3', self.app)
            with self.assertRaises(OSError):
                stage1.exchange_ping(client, db, self.app, {'article_id': 1})
            client.fail = False
            stage1.exchange_ping(client, db, self.app, {'article_id': 2})
            self.assertEqual(client.acks[0], client.acks[1])
            self.assertEqual(db.execute('SELECT COUNT(*),SUM(acknowledged) FROM receipts').fetchone(), (1, 1))
            page['messages'].append({'message_id': str(uuid4()), 'lease': str(uuid4()),
                                     'kind': 'request', 'payload': {'action': 'article.create'}})
            before = len(client.acks)
            with self.assertRaises(stage1.IsolationError):
                stage1.exchange_ping(client, db, self.app, {})
            self.assertEqual(before, len(client.acks))
            db.close()


if __name__ == '__main__':
    unittest.main()
