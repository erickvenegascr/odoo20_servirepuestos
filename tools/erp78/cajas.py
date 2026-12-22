"""Read-only inspection of both test tills. Preimpreso is not a global key."""
from intercambio import check

BASELINE = {'FEL': 94254, 'TEL': 591316}
PREFIX = {'FEL': '0010000101', 'TEL': '0010000104'}


def summarize(kind, count, high, rows):
    low = BASELINE[kind] + 1
    check(type(count) is int and low-1 <= count <= low+199, 'counter outside run')
    first = low - 50
    grouped = {}
    documents = set()
    duplicates = missing_keys = repeated_docs = other = 0
    stations = {1:0,2:0}
    for row in rows:
        n = row['n']
        check(first <= n <= count, 'out of range')
        grouped[n] = grouped.get(n, 0) + 1
        duplicates += int(grouped[n] > 1)
        missing_keys += int(row['fits'] != 1)
        repeated_docs += int(row['doc'] in documents)
        documents.add(row['doc'])
        if n >= low:
            if row['station'] in stations:
                stations[row['station']] += 1
            else:
                other += 1
    gaps = count - first + 1 - len(grouped)
    return dict(kind=kind, first=first, last=count, historical=high,
                rows=len(rows), missing=gaps, duplicates=duplicates, repeated_docs=repeated_docs,
                invalid_key=missing_keys, one=stations[1], two=stations[2], other=other)


def audit(src, series):
    refs = src.rows("""SELECT Estacion station,Terminal terminal,EstacFactura owner,
                    UltNumFacturaElec fel,UltNumTiqueteElec tel FROM pgestaciones
                    WHERE Estacion IN (1,2,4) ORDER BY Estacion""")
    check([(r['station'],r['terminal'],r['owner'],r['fel'],r['tel']) for r in refs] ==
          [(1,1,4,-1,-1),(2,1,4,-1,-1),(4,1,None,series['FEL'][0],series['TEL'][0])],
          'station ownership')
    reports = []
    for kind, start in BASELINE.items():
        count, high, _, taken = series[kind]
        check(start <= count <= start+200, 'counter outside run')
        rows = src.rows("""SELECT Preimpreso n,Documento doc,Estacion station,
               (CHAR_LENGTH(Clave)=20 AND LEFT(Clave,10)=%s AND RIGHT(Clave,10)=LPAD(Preimpreso,10,'0')) fits
               FROM pgdocumentospreimp FORCE INDEX (Preimpreso)
               WHERE TipoDocumento=%s AND Serie=0 AND Terminal=1
               AND Preimpreso BETWEEN %s AND %s ORDER BY Preimpreso LIMIT 501""",
               (PREFIX[kind],kind,start-49,count))
        check(len(rows)<501,'oversize')
        summary = summarize(kind,count,high,rows)
        summary['next_used']=taken
        reports.append(summary)
    return reports


def display(reports):
    text=['Cajas 01 y 02 → estación 04 · terminal 1 · serie 0 · solo lectura']
    for row in reports:
        text.append(('{kind} {first}–{last} · {rows} registros · {missing} saltos · '
                     '{duplicates} duplicados · {repeated_docs} documentos repetidos · '
                     '{invalid_key} claves ausentes o distintas · siguiente ocupado {next_used} · '
                     'nuevos por estación 01={one}, 02={two}, otras={other}').format(**row))
    return '\n'.join(text)


# Fixed cases in the disposable test copy. Never accept a document ID from the caller.
CASES = {1864116: ('T26OD','ERP78RT',2373), 1864117: ('T261A','SGA78RT',2398),
         1864118: ('T261B','SGA78RT2',7051)}


EXPECTED_STATION = {1864116: 1, 1864117: 2}


def describe_case(doc, prints, series, observed):
    number = doc['number']
    customer, ref, amount = CASES[number]
    check((doc['customer'], doc['ref']) == (customer, ref), 'case mismatch')
    matches = [r for r in observed['sales'] if r['Factura'] == number]
    same = len(matches) == 1 and all(matches[0][key] == doc[field] for key,field in (
        ('Cliente','customer'), ('PedidoCliente','ref'), ('MontoTotal','total'),
        ('MontoCancelado','paid'), ('Impresiones','copies'), ('vendida','sold'), ('anulada','voided')))
    flags = []
    if not same:
        flags.append('lecturas distintas, repetir consulta')
    if doc['total'] != amount:
        flags.append('importe cambiado')
    if doc['outbound']:
        flags.append('PARAR, indicador de envío')
    if doc['voided']:
        state = 'anulada'
    elif doc['sold'] and doc['copies']:
        state = 'aplicada'
    elif not doc['sold'] and not doc['copies']:
        state = 'prefactura'
    else:
        state = 'aplicación incompleta'
    debt = ' · saldo ₡{:,.2f}'.format(doc['due']) if state == 'aplicada' else ''
    active = [p for p in prints if not p['voided']]
    description = 'sin preimpreso activo'
    if len(active) > 1:
        description = 'VARIOS preimpresos activos'
    elif active:
        p = active[0]
        k, n = p['kind'], p['n']
        description = f"{k} {n} · estación {p['station']}"
        expected = EXPECTED_STATION.get(number)
        if expected is not None and expected != p['station']:
            flags.append(f"estación inesperada, se esperaba {expected:02d}")
        if k not in BASELINE:
            flags.append('fuera de FEL/TEL')
        elif not (p['serie'] == 0 and p['terminal'] == 1 and p['station'] in (1,2)
                  and BASELINE[k] < n <= series[k][0] and p['key_ok'] == 1
                  and p['amount_ok'] == 1 and state == 'aplicada' and not flags):
            flags.append('revisar enlace, caja o importe')
        else:
            description += ' · cabecera e importe coinciden'
    elif state == 'aplicada' or doc['has_number']:
        flags.append('sin enlace verificable')
    status = (' · ' + ', '.join(flags)) if flags else ''
    return (f"{ref} {number} · {state} ₡{doc['total']:,.2f}{debt} · {description}"
            f" · estación en cabecera {doc['origin']} · aprobada {doc['approved']} · actividad {doc['activity']} · PorcInteresMor {doc['late']:g}{status}")


def case_report(src, series, observed):
    docs = src.rows("""SELECT Factura number, Cliente customer, PedidoCliente ref, Estacion origin,
          MontoTotal total, MontoCancelado paid, MontoTotal-MontoCancelado+MontoNotas due,
          Impresiones copies, FechaVenta IS NOT NULL sold, Anulada+0 voided, Aprobada+0 approved,
          COALESCE(CodActividad,'')<>'' activity, PorcInteresMor late, Preimpresos IS NOT NULL has_number,
          (DigitalEnviaCliente OR DigitalAceptado OR DigitalRecibido) outbound
          FROM facturas WHERE Factura IN %s AND Cliente IN ('T26OD','T261A','T261B')
          ORDER BY Factura""", (tuple(CASES),))
    if [(d['number'],d['customer'],d['ref']) for d in docs] != [(n,c,r) for n,(c,r,_) in CASES.items()]:
        return 'Casos de caja incompletos o con identidad distinta. Revisar antes de continuar.'
    prints = src.rows("""SELECT p.Documento number, p.TipoDocumento kind, p.Preimpreso n,
          p.Serie serie, p.Terminal terminal, p.Estacion station, p.Anulado+0 voided,
          (p.MontoPreimpreso=f.MontoTotal) amount_ok,
          (p.Clave=f.Preimpresos AND CHAR_LENGTH(p.Clave)=20 AND
           LEFT(p.Clave,10)=IF(p.TipoDocumento='FEL',%s,%s) AND
           RIGHT(p.Clave,10)=LPAD(p.Preimpreso,10,'0')) key_ok
          FROM pgdocumentospreimp p FORCE INDEX(PRIMARY) JOIN facturas f ON f.Factura=p.Documento
          WHERE p.TipoDocumento IN ('FEL','TEL','FAC') AND p.Documento IN %s LIMIT 21""",
          (PREFIX['FEL'], PREFIX['TEL'], tuple(CASES)))
    if len(prints) >= 21:
        return 'Exceso de preimpresos para los casos de caja. Revisar manualmente.'
    return '\n'.join(describe_case(d,[p for p in prints if p['number']==d['number']],series,observed)
                     for d in docs)


def account_report(src, observed):
    """Compare the three test accounts, including concurrent sales but no drafts."""
    from decimal import Decimal
    rows = src.rows("""SELECT f.Cliente, f.Factura, f.PedidoCliente, f.MontoTotal,
            f.MontoCancelado, f.Impresiones, f.FechaVenta IS NOT NULL vendida,
            f.Anulada+0 anulada, f.MontoNotas notes, c.MontoDeuda debt
        FROM facturas f JOIN clientes c USING(Cliente)
        WHERE f.Cliente IN ('T26OD','T261A','T261B') ORDER BY f.Factura LIMIT 21""")
    check(0 < len(rows) == len(observed['sales']) <= 20, 'account scope')
    codes = ('T26OD','T261A','T261B')
    debts = {x['Cliente']: x['MontoDeuda'] for x in observed['customers']}
    check(len(observed['customers']) == 3 and set(debts) == set(codes), 'customers')
    fields = ('Cliente','Factura','PedidoCliente','MontoTotal','MontoCancelado',
              'Impresiones','vendida','anulada')
    totals = {code: Decimal(0) for code in codes}
    applied = {code: 0 for code in codes}
    seen = set()
    original = None
    for row, obs in zip(rows, observed['sales']):
        code, number = row['Cliente'], row['Factura']
        check(code in totals and number not in seen and row['debt'] == debts[code]
              and all(row[k] == obs[k] for k in fields), 'account observation changed')
        seen.add(number)
        if row['anulada']:
            continue
        check(bool(row['vendida']) == bool(row['Impresiones']), 'partial posting')
        if not row['vendida']:
            continue
        amount = (Decimal(str(row['MontoTotal'])) - Decimal(str(row['MontoCancelado']))
                  + Decimal(str(row['notes'])))
        if (code, number, row['PedidoCliente']) == ('T26OD', 1864115, 'ERP78V'):
            original = amount
        totals[code] += amount
        applied[code] += 1
    check(original is not None and all(totals[c] == Decimal(str(debts[c])) for c in codes),
          'account reconciliation')
    return ' · '.join([f'1864115 saldo ₡{original:,.2f}'] + [
        f'{c} · aplicadas {applied[c]} · deuda ₡{totals[c]:,.2f}' for c in codes])
