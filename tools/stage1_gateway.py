#!/usr/bin/env python3
"""Isolated stage 1: SELECT from SGA copies and acknowledge Odoo pings only.

No Django worker, commercial adapter, catalog import or production state is loaded.
Use the existing gateway venv as a read-only dependency runtime.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.parse import urlparse
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'gateway'))
from bridge.catalog_client import CatalogOdoo
from bridge.catalog_source import CatalogSource

SOURCE = 'servirepuestos-pruebas-sgadata'
COMMERCIAL = 'pruebas_sgadata'
ACCOUNTING = 'pruebas_sgacontadata'
CONFIG_ROOT = Path('/etc/sga-gateway-pruebas')
STATE = Path('/var/lib/sga-gateway-pruebas/stage1.sqlite3')


class IsolationError(ValueError):
    pass


def validate_config(config):
    target, source = config['odoo'], config['source']
    url = urlparse(target['url'])
    if (config.get('environment') != 'pruebas' or config.get('source_instance') != SOURCE
            or source.get('database') != COMMERCIAL
            or config.get('accounting_database') != ACCOUNTING
            or source.get('host') not in {'127.0.0.1', 'localhost'}
            or int(source.get('port', 3306)) != 3306
            or source.get('user') != 'sgagw_stage1_ro'
            or url.scheme != 'https' or not (url.hostname or '').endswith('.dev.odoo.com')
            or url.username or url.password or url.query or url.fragment
            or url.port not in (None, 443) or url.path not in ('', '/')
            or not target.get('database') or 'sga-pruebas' not in target['database']
            or str(UUID(target['application_id'])) != target['application_id']
            or Path(target['token_file']).resolve() != (CONFIG_ROOT / 'odoo-token.txt').resolve()):
        raise IsolationError('STAGE1_CONFIGURATION_SCOPE_MISMATCH')
    return config


def assert_copy_grants(rows):
    allowed = {COMMERCIAL, ACCOUNTING}
    selected = set()
    for row in rows:
        grant = str(next(iter(row.values())))
        match = re.match(r'^GRANT (.*?) ON (.*?) TO ', grant, re.I)
        if not match or 'WITH GRANT OPTION' in grant.upper():
            raise IsolationError('STAGE1_GRANT_SCOPE_MISMATCH')
        privileges, scope = match.groups()
        if privileges == 'USAGE' and scope == '*.*':
            continue
        if privileges != 'SELECT' or scope not in {f'`{db}`.*' for db in allowed}:
            raise IsolationError('STAGE1_GRANT_SCOPE_MISMATCH')
        selected.add(scope.split('`')[1])
    if selected != allowed:
        raise IsolationError('STAGE1_BOTH_COPIES_REQUIRED')


def read_copy(config):
    # CatalogSource independently rejects any non-SELECT privilege and rolls back.
    with CatalogSource(config['source']) as source:
        with source.connection.cursor() as cursor:
            cursor.execute('SHOW GRANTS FOR CURRENT_USER()')
            assert_copy_grants(cursor.fetchall())
        if source.rows('SELECT DATABASE() AS db')[0]['db'] != COMMERCIAL:
            raise IsolationError('STAGE1_ACTUAL_DATABASE_MISMATCH')
        article = source.rows('SELECT Articulo AS article_id, ArticuloNomb AS name '
                              'FROM artsservs WHERE Articulo > 0 ORDER BY Articulo LIMIT 1')
        if not article:
            raise IsolationError('STAGE1_COPY_HAS_NO_ARTICLE')
        tables = source.rows('SELECT COUNT(*) AS n FROM information_schema.TABLES '
                             'WHERE TABLE_SCHEMA=%s AND TABLE_TYPE=%s', (ACCOUNTING, 'BASE TABLE'))
        if tables[0]['n'] != 28:
            raise IsolationError('STAGE1_ACCOUNTING_COPY_NOT_VERIFIED')
        # Evidence identifies the existing row without exposing business text.
        return {'database': COMMERCIAL, 'accounting_database': ACCOUNTING,
                'article_id': int(article[0]['article_id']),
                'article_name_sha256': hashlib.sha256(str(article[0]['name']).encode()).hexdigest(),
                'accounting_tables': tables[0]['n']}


def verify_odoo(client, config):
    info = client.call('catalog_info')
    target = config['odoo']
    if (info.get('application_id') != target['application_id']
            or info.get('database') != target['database']
            or info.get('company_id') != target['company_id']
            or info.get('source_instance') != SOURCE
            or info.get('neutralized') is not True
            or info.get('stage1_ping_only') is not True
            or info.get('reverse_transport') != 'durable_poll'
            or info.get('sga_writes_enabled') is not False):
        raise IsolationError('STAGE1_ODOO_IDENTITY_MISMATCH')


def initialize_state(path, application_id):
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE IF NOT EXISTS identity (id INTEGER PRIMARY KEY CHECK(id=1), application TEXT NOT NULL)')
    db.execute('INSERT OR IGNORE INTO identity VALUES (1, ?)', (application_id,))
    if db.execute('SELECT application FROM identity WHERE id=1').fetchone()[0] != application_id:
        db.close()
        raise IsolationError('STAGE1_STATE_IDENTITY_MISMATCH')
    db.execute('CREATE TABLE IF NOT EXISTS receipts (message TEXT PRIMARY KEY, checksum TEXT NOT NULL, result TEXT NOT NULL, acknowledged INTEGER NOT NULL DEFAULT 0)')
    db.commit()
    return db


def exchange_ping(client, db, application_id, article):
    envelope = client.call('poll')
    if envelope.get('application_id') != application_id:
        raise IsolationError('STAGE1_POLL_IDENTITY_MISMATCH')
    messages = envelope['messages']
    # Validate the whole page before acknowledging anything.
    for message in messages:
        UUID(message['message_id'])
        UUID(message['lease'])
        if message['kind'] != 'ping' or message['payload'] != {}:
            raise IsolationError('STAGE1_NON_PING_REQUEST_BLOCKED')
    for message in messages:
        mid = message['message_id']
        checksum = hashlib.sha256(b'{"kind":"ping","payload":{}}').hexdigest()
        existing = db.execute('SELECT checksum,result FROM receipts WHERE message=?', (mid,)).fetchone()
        if existing and existing[0] != checksum:
            raise IsolationError('STAGE1_MESSAGE_CONTENT_CONFLICT')
        result = json.loads(existing[1]) if existing else {
            'status': 'pong', 'sga_mode': 'read_only', 'environment': 'pruebas',
            'source_instance': SOURCE, 'copy_read': article,
        }
        with db:
            db.execute('INSERT OR IGNORE INTO receipts(message,checksum,result) VALUES (?,?,?)',
                       (mid, checksum, json.dumps(result, sort_keys=True)))
        reply = client.call('ack', message_id=mid, lease=message['lease'], result=result)
        if reply.get('status') != 'acknowledged' or reply.get('message_id') != mid:
            raise IsolationError('STAGE1_ACK_NOT_CONFIRMED')
        with db:
            db.execute('UPDATE receipts SET acknowledged=1 WHERE message=?', (mid,))
    return len(messages)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Verify scope and read one existing article; do not poll.')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    if any(os.environ.get(key) for key in (
            'SGA_ARTICLE_WRITER_FILE', 'SGA_PURCHASE_BRIDGE_FILE', 'SGA_SUPPLIER_WRITER_FILE',
            'SGA_GATEWAY_URL_FILE', 'ODOO_CATALOG_TARGET_FILE', 'SGA_CATALOG_SOURCE_FILE')):
        raise IsolationError('STAGE1_PRODUCTION_ENVIRONMENT_INHERITED')
    config = validate_config(json.loads((CONFIG_ROOT / 'stage1.json').read_text()))
    client = CatalogOdoo(config['odoo'], timeout=(10, 30))
    state = None
    try:
        while True:
            verify_odoo(client, config)
            article = read_copy(config)
            if args.check:
                print(json.dumps({'status': 'verified', 'environment': 'pruebas', 'copy_read': article}))
                return
            if state is None:
                state = initialize_state(STATE, config['odoo']['application_id'])
            count = exchange_ping(client, state, config['odoo']['application_id'], article)
            print(json.dumps({'status': 'verified', 'pings_confirmed': count,
                              'environment': 'pruebas', 'article_id': article['article_id']}), flush=True)
            if args.once:
                return
            time.sleep(15)
    finally:
        client.close()
        if state is not None:
            state.close()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Do not emit connection strings, tokens, payloads or database exceptions.
        print('STAGE1_STOPPED:' + (str(exc) if isinstance(exc, IsolationError) else type(exc).__name__), file=sys.stderr)
        sys.exit(1)
