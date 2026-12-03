"""One Odoo transaction per catalog batch; retries use stable native identities."""
import re
from urllib.parse import urlparse
from pathlib import Path
import requests
from requests.cookies import get_cookie_header


class CatalogRemoteError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


class CatalogOdoo:
    def __init__(self, config, *, timeout=(10, 120)):
        self.config = config
        self.timeout = timeout
        parsed = urlparse(config['url'])
        if (parsed.scheme != 'https' or not parsed.netloc or parsed.username
                or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
            raise ValueError('Catalog destination requires an HTTPS origin URL')
        self.session = requests.Session()
        self.session.trust_env = False
        self.token = (Path(config['token_file']).read_text().strip() if config.get('token_file')
                      else config.get('token', ''))
        if not self.token.startswith('sgw1_') or not 40 <= len(self.token) <= 128:
            raise ValueError('An application token is required; personal API keys are not accepted')

    def call(self, method, **kwargs):
        routes = {'catalog_info': 'info', 'apply_catalog_batch': 'catalog/batch',
                  'poll': 'exchange/poll', 'ack': 'exchange/ack',
                  'subscription': 'exchange/subscription', 'recover': 'exchange/recover',
                  'claim': 'exchange/claim',
                  'article_cards': 'articles/cards',
                  'check_images': 'media/check', 'apply_image': 'media/image',
                  'suppliers_info': 'catalog/suppliers/info', 'apply_suppliers_batch': 'catalog/suppliers/batch',
                  'apply_suppliers_missing': 'catalog/suppliers/missing',
                  'payables_keys': 'payables/keys', 'payables_supplier_options': 'payables/supplier-options', 'apply_payables_snapshot': 'payables/snapshot',
                  'payables_poll': 'payables/poll', 'payables_ack': 'payables/ack',
                  'details_info': 'catalog/details/info', 'apply_details_batch': 'catalog/details/batch'}
        if method not in routes:
            raise ValueError('Unsupported application contract method')
        if method == 'subscription':
            # Force a fresh, scoped Odoo session even when reconnecting.
            for cookie in list(self.session.cookies):
                if cookie.name == 'session_id':
                    self.session.cookies.clear(cookie.domain, cookie.path, cookie.name)
        response = self.session.post(
            self.config['url'].rstrip('/') + '/sga_gateway/api/v1/' + routes[method],
            headers={'Authorization': 'Bearer ' + self.token,
                     'X-Odoo-Database': self.config['database']},
            json=kwargs,
            timeout=self.timeout, allow_redirects=False,
        )
        if response.status_code != 200:
            # Never include the response body: it may contain business data or secrets.
            raise CatalogRemoteError(f'ODOO_CATALOG_HTTP_{response.status_code}')
        return response.json()

    def websocket_cookie(self, url):
        origin = urlparse(self.config['url'])
        target = urlparse(url)
        if (target.scheme != 'wss' or target.netloc != origin.netloc or target.path != '/websocket'
                or target.params or target.fragment):
            raise CatalogRemoteError('ODOO_EVENT_WEBSOCKET_SCOPE_MISMATCH')
        request = requests.Request('GET', target._replace(scheme='https').geturl()).prepare()
        header = get_cookie_header(self.session.cookies, request) or ''
        sessions = [cookie.strip() for cookie in header.split(';')
                    if cookie.strip().startswith('session_id=')]
        if len(sessions) != 1 or not re.fullmatch(r'session_id=[A-Za-z0-9_-]{1,512}', sessions[0]):
            raise CatalogRemoteError('ODOO_EVENT_SESSION_REQUIRED')
        return sessions[0]

    def close(self):
        self.session.close()
