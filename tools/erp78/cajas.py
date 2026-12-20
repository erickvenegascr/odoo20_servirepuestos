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
