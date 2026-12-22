"""Local per-account incident digest. Preview unless --apply is supplied."""
import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import tempfile
import time

from station.errors import ErrorLog
from station.notices import Notices


def stamp(t):
    return time.strftime('%m-%d %H:%M:%S %Z', time.localtime(t))


def sample(unit):
    fields = 'LoadState,ActiveState,Result,InvocationID,ActiveExitTimestampMonotonic,ActiveEnterTimestampMonotonic'
    raw = subprocess.check_output(['/usr/bin/systemctl', 'show', '-p', fields, unit], timeout=4, text=True)
    data = dict(line.split('=', 1) for line in raw.splitlines() if '=' in line)
    if data['LoadState'] != 'loaded':
        raise RuntimeError('service unavailable')
    return dict(active=data['ActiveState'], result=data['Result'], run=data.get('InvocationID'),
                end=int(data['ActiveExitTimestampMonotonic']), start=int(data['ActiveEnterTimestampMonotonic']),
                boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())


def transition(name, old, current, now):
    if current['active'] != 'active':
        current['since'] = old.get('since', now)
        current['reason'] = current['active'] + '/' + current['result']
        if old.get('reason') != current['reason']:
            return f"{name}: {current['reason']}; first observed {stamp(current['since'])}."
    elif old and ('since' in old or old['boot'] != current['boot'] or old['run'] != current['run']):
        gap = 'duration unknown'
        if current['boot'] == old['boot'] and 0 < current['end'] <= current['start']:
            gap = "unit inactive for %.1fs" % ((current['start'] - current['end']) / 1e6)
        elif 'since' in old:
            gap = 'first observed down ' + stamp(old['since'])
        cause = 'host reboot' if current['boot'] != old['boot'] else 'restart cause unknown'
        previous = old.get('reason', 'restart observed')
        return f'{name}: {previous}; active again; {gap}; {cause}. Process state only.'


def digest(directory, user, previous, now):
    state = dict(previous)
    messages = {}
    cutoff = previous.get('cursor', now - 86400)
    rows = [r for r in ErrorLog(directory).recent(500) if cutoff < r['ts'] <= now]
    if rows:
        groups = Counter()
        for row in rows:
            tag = '/'.join(str(row.get(k, '?')) for k in ('where', 'kind'))
            if not re.fullmatch(r'[a-z_-]{1,24}/[a-z_-]{1,24}', tag):
                tag = 'other'
            if tag == 'memory/tool' and 'OPENAI_API_KEY is missing' in row.get('message', ''):
                tag += ' (missing OpenAI key at the time)'
            groups[tag] += 1
        summary = ', '.join(f'{k} x{v}' for k, v in groups.most_common(5))
        state['cursor'] = max(r['ts'] for r in rows)
        messages['errors'] = (f"{stamp(rows[0]['ts'])} to {stamp(state['cursor'])}: {len(rows)} recorded errors: "
                              f'{summary}. See station errors. Resolution not inferred.')
    elif 'cursor' not in previous:
        state['cursor'] = cutoff
    for name in ('station', 'station-discord'):
        try:
            current = sample(f'{name}@{user}.service')
        except (OSError, subprocess.SubprocessError, RuntimeError, KeyError, ValueError):
            if not state.get(name + '-unknown'):
                messages[name + '-probe'] = f'{name}: cannot determine service status; no outage inferred.'
            state[name + '-unknown'] = True
            continue
        if state.pop(name + '-unknown', False):
            messages[name + '-probe'] = f'{name}: status checks available again.'
        text = transition(name, previous.get(name, {}), current, now)
        state[name] = current
        if text:
            messages[name] = text
    return state, messages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    account = pwd.getpwuid(os.getuid())
    if not account.pw_uid:
        parser.error('run as the instance user')
    directory = Path(account.pw_dir) / '.station/state'
    path = directory / 'incident-cursor.json'
    os.umask(0o077)
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        old = json.loads(path.read_text()) if path.exists() else {}
        state, messages = digest(directory, account.pw_name, old, time.time())
        if not args.apply:
            print(json.dumps(messages))
            return
        if state == old and not messages:
            return
        notices = Notices(directory)
        for key, text in messages.items():
            notices.add(text, source='health', key=key, priority='high')
        with tempfile.NamedTemporaryFile(mode='w', dir=directory, delete=False) as stream:
            json.dump(state, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(stream.name, path)
        os.fsync(fd)
    finally:
        os.close(fd)


if __name__ == '__main__':
    main()
