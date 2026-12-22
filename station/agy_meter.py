"""Account quota snapshots, isolated from dollar credits and instance token usage."""
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

GROUPS = {'Gemini Models': 'gemini', 'Claude and GPT models': 'partners'}
WINDOWS = {'Weekly Limit Remaining': 'weekly', 'Five Hour Limit Remaining': 'five_hour'}
DB = 'agy-quota.db'


def parse(text):
    pools = {}
    for line in (text or '').splitlines():
        fields = line.split('\t')
        if len(fields) < 3 or fields[0] not in GROUPS or fields[1] not in WINDOWS:
            continue
        value = fields[2]
        if value == 'disabled':
            left = None
        elif value.endswith('%') and value[:-1].isascii() and value[:-1].isdigit() and len(value) <= 4 and int(value[:-1]) <= 100:
            left = int(value[:-1])
        else:
            continue
        reset = None
        if len(fields) > 3 and fields[3]:
            try:
                stamp = datetime.fromisoformat(fields[3])
                if stamp.tzinfo is not None:
                    reset = int(stamp.timestamp())
            except (ValueError, OverflowError, OSError):
                pass
        level = ('disabled' if left is None else 'exhausted' if left == 0 else
                 'critical' if left <= 10 else 'warning' if left <= 20 else 'ok')
        pools.setdefault(GROUPS[fields[0]], {})[WINDOWS[fields[1]]] = dict(remaining=left, reset=reset, level=level)
    return {key: windows for key, windows in pools.items() if len(windows) == 2}


def record(directory, now, text):
    data = parse(text)
    now = int(now)
    day = datetime.fromtimestamp(now).date()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / DB, timeout=4)) as db, db:
        # Main file <=15 MiB, leaving room for a rollback journal and headers.
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('PRAGMA temp_store=MEMORY')
        size = db.execute('PRAGMA page_size').fetchone()[0]
        db.execute(f'PRAGMA max_page_count={15*1024*1024//size}')
        db.execute('CREATE TABLE IF NOT EXISTS sample(ts INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
        db.execute('''CREATE TABLE IF NOT EXISTS daily(day TEXT,pool TEXT,window TEXT,first_ts INTEGER,
            last_ts INTEGER,start_left INTEGER,end_left INTEGER,change_pp INTEGER,resets INTEGER,
            gaps INTEGER,seconds INTEGER,PRIMARY KEY(day,pool,window)) WITHOUT ROWID''')
        db.execute('BEGIN IMMEDIATE')
        db.execute('DELETE FROM sample WHERE ts<=?', (now-90*86400,))
        db.execute('DELETE FROM daily WHERE day<?', ((day-timedelta(days=364)).isoformat(),))
        prev = db.execute('SELECT ts,payload FROM sample ORDER BY ts DESC LIMIT 1').fetchone()
        if prev and prev[0] >= now:
            return
        db.execute('INSERT INTO sample VALUES (?,?)', (now,json.dumps(data,separators=(',',':'))))
        old = json.loads(prev[1]) if prev else {}
        for pool, windows in data.items():
            for name, reading in windows.items():
                last = old.get(pool,{}).get(name)
                left = reading['remaining']
                before = last['remaining'] if last else None
                delta = None
                reset = gap = seconds = 0
                if last and before is not None and left is not None:
                    if last['reset'] and reading['reset'] and last['reset'] != reading['reset']:
                        reset = 1
                    elif (now-prev[0] > 1800 or not reading['reset'] or last['reset'] != reading['reset']
                          or reading['reset'] <= now):
                        gap = 1
                    else:
                        delta = before-left  # net percentage points; corrections may be negative
                        seconds = now-prev[0]
                elif prev and left is not None:
                    gap = 1
                db.execute('''INSERT INTO daily VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(day,pool,window)
                    DO UPDATE SET last_ts=excluded.last_ts,end_left=excluded.end_left,
                    change_pp=CASE WHEN excluded.change_pp IS NULL THEN change_pp
                                   ELSE coalesce(change_pp,0)+excluded.change_pp END,
                    resets=resets+excluded.resets,gaps=gaps+excluded.gaps,seconds=seconds+excluded.seconds''',
                    (day.isoformat(),pool,name,now,now,left,left,delta,reset,gap,seconds))


def cycles(db, since):
    """Group observed intervals by provider reset, not by local calendar week."""
    buckets = {}
    previous = {}
    for ts, payload in db.execute('SELECT ts,payload FROM sample WHERE ts>=? ORDER BY ts', (since,)):
        current = {}
        for pool, windows in json.loads(payload).items():
            entry = windows['weekly']
            left, reset = entry['remaining'], entry['reset']
            if left is None or not reset or reset <= ts:
                continue
            key = (pool, reset)
            row = buckets.setdefault(key, dict(pool=pool, reset=reset, first_ts=ts, start_left=left,
                                              samples=0, seconds=0, change_pp=None, peak_pp=None))
            row.update(samples=row['samples']+1, last_ts=ts, end_left=left)
            if key in previous:
                last, before = previous[key]
                if ts-last <= 1800:
                    drop = before-left
                    row['change_pp'] = (row['change_pp'] or 0)+drop
                    row['seconds'] += ts-last
                    if drop > (row['peak_pp'] or 0):
                        row.update(peak_pp=drop, peak_from=last, peak_to=ts)
            current[key] = ts,left
        previous = current
    return list(buckets.values())


def report(directory, now, days=0, hourly=False):
    result: dict = dict(stale=True, pools={}, days=[], failures=0, samples_retained=0, sampled_at=None)
    path = directory / DB
    if not path.is_file():
        return result
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            latest = db.execute("SELECT ts,payload FROM sample WHERE payload!='{}' ORDER BY ts DESC LIMIT 1").fetchone()
            count, failures, attempt = db.execute("SELECT count(*),coalesce(sum(payload='{}'),0),max(ts) FROM sample").fetchone()
            result.update(samples_retained=count, failures=failures, last_attempt=attempt)
            if latest:
                ts = latest['ts']
                pools = json.loads(latest['payload'])
                result.update(sampled_at=ts, pools=pools, stale=attempt!=ts or not 0 <= now-ts <= 1800)
                for windows in pools.values():
                    for reading in windows.values():
                        if reading['reset'] and reading['reset'] <= now:
                            reading['level'] = 'expired'
            if days:
                start = datetime.fromtimestamp(now).date()-timedelta(days=days-1)
                result['cycles'] = cycles(db,datetime.combine(start,datetime.min.time()).timestamp())
                result['days'] = [dict(r) for r in db.execute('SELECT * FROM daily WHERE day>=? ORDER BY day,pool,window',(start.isoformat(),))]
                if hourly:
                    result['hourly'] = [dict(ts=r[0],pools=json.loads(r[1])) for r in db.execute(
                        'SELECT max(ts),payload FROM sample WHERE ts>=? GROUP BY ts/3600 ORDER BY ts',
                        (datetime.combine(start,datetime.min.time()).timestamp(),))]
                for group, windows in result['pools'].items():
                    for window, val in windows.items():
                        row = db.execute('SELECT change_pp,seconds,resets,gaps FROM daily WHERE day=? AND pool=? AND window=?',
                            (datetime.fromtimestamp(now).date().isoformat(),group,window)).fetchone()
                        if (row and row[0] and row[0]>0 and row[1]>=7200 and not row[2] and not row[3]
                                and val['remaining'] and val['reset'] and not result['stale']):
                            val['net_pp_per_hour'] = round(row[0]*3600/row[1],3)
                            eta = int(ts+val['remaining']*row[1]/row[0])
                            if now < eta < val['reset']:
                                val['estimated_exhaustion'] = eta
        return result
    except (sqlite3.Error, ValueError, TypeError, KeyError, AttributeError, OSError):
        return dict(stale=True,pools={},days=[],error='history unavailable')


def lines(view, warnings_only=False):
    if view['stale']:
        return [] if warnings_only else ['AGY: no current sample; check live quota before use.']
    out=[]
    for pool in ('gemini','partners'):
        for window, item in view['pools'].get(pool,{}).items():
            if warnings_only and item['level'] not in ('warning','critical','exhausted'):
                continue
            label = 'Gemini' if pool=='gemini' else 'Claude/GPT'
            when = time.strftime('%Y-%m-%d %H:%M %Z',time.localtime(item['reset'])) if item['reset'] else None
            left = item['remaining']
            pct = f'{left}% left' if left is not None and item['level']!='expired' else ''
            out.append(f"AGY shared {label} {window}: {item['level']} {pct}" + (f', resets {when}' if when else ''))
    return out


def warning(directory,now):
    return '\n'.join(lines(report(directory,now),True))

def local_usage(ledger, now, days, hourly):
    """Use only metered deltas. Old cumulative usage is intentionally not comparable."""
    start = datetime.fromtimestamp(now).date()-timedelta(days=days-1)
    since = datetime.combine(start,datetime.min.time()).timestamp()
    fmt = '%Y-%m-%d %H:00 %z' if hourly else '%Y-%m-%d'
    buckets = {}
    excluded = 0
    with closing(sqlite3.connect(ledger.path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        for ts,model,thread,raw in db.execute("SELECT ts,model,thread,units FROM spend WHERE provider='agy' AND service='model' AND ts>=? AND ts<=? ORDER BY ts",(since,now)):
            units = json.loads(raw)
            if units.get('agy_meter') != 'delta':
                excluded += 1
                continue
            period = time.strftime(fmt,time.localtime(ts))
            key = (period,model,thread)
            entry = buckets.setdefault(key,dict(period=period,model=model,thread=thread,calls=0,
                        fresh=0,cached=0,output=0,thinking=0,tokens=0))
            entry['calls'] += 1
            for label,field in [('fresh','input_tokens'),('cached','cache_read_input_tokens'),
                                ('output','output_tokens'),('thinking','thinking_tokens')]:
                entry[label] += units.get(field,0)
            entry['tokens'] = entry['fresh']+entry['cached']+entry['output']
    return dict(local=list(buckets.values()),excluded=excluded)


def history_lines(view):
    for r in view.get('cycles',[]):
        when = time.strftime('%Y-%m-%d %H:%M %Z',time.localtime(r['reset']))
        net = 'unknown' if r['change_pp'] is None else str(r['change_pp'])+' pp'
        yield f"{r['pool']} week ending {when}: observed net {net}, {r['samples']} samples"
    for r in view['days']:
        amount = 'unknown' if r['change_pp'] is None else f"{r['change_pp']:+d} pp"
        yield (f"{r['day']} {r['pool']} {r['window']}: net used {amount}; "
               f"{r['seconds']/3600:.2f}h covered, {r['resets']} resets, {r['gaps']} gaps")
    for r in view.get('local',[]):
        yield (f"{r['period']} {r['thread']} {r['model']} {r['calls']} calls: {r['tokens']} tokens "
               f"({r['fresh']} fresh, {r['cached']} cached, {r['output']} output incl. {r['thinking']} thinking)")
    if view.get('excluded'):
        yield f"Excluded {view['excluded']} legacy/baseline rows; not attributable to this period."