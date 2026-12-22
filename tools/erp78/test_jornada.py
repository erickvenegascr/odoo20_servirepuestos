import unittest
from jornada import snapshot, roster


class TestReads(unittest.TestCase):
    def test_past_only(self):
        for invalid in ('2026-12-19','2026-12-20','2025-12-01','2026-12-02 x'):
            with self.assertRaises(ValueError):
                snapshot(None, invalid)

    def test_restricted_queries(self):
        for key, cursor in [('otros',0),('clientes',1),('clientes','x'*6),('articulos',True),('articulos',-1)]:
            with self.assertRaises(ValueError):
                roster(None,key,cursor)

    def test_codes_intact(self):
        class Fake:
            def rows(self, sql, params):
                assert sql.startswith('SELECT ') and 'LIMIT 650' in sql and params==('00001',)
                return [{'k':'00002'}]
        self.assertEqual(roster(Fake(),'clientes','00001')['rows'][0]['k'],'00002')
