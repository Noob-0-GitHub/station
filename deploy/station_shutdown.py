"""One private Discord embed per observed Station outage. Never forward raw logs."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import socket
import subprocess
import tempfile
import time


def save(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode='w') as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def backoff(directory, unit, state, errors):
    # A healthy launcher does not imply a healthy worker. Require crash evidence,
    # never a stale heartbeat alone (long inference, tools and sleep are normal).
    if unit['active'] not in ('active','activating') or 'now' not in unit:
        return unit
    path = directory/'shutdown-watch.json'
    previous = json.loads(path.read_text()) if path.exists() else {}
    now = unit['now']
    confirmed = unit.get('confirmed',0)
    old = previous if previous.get('boot') == unit['boot'] else {}
    system = unit.get('sub','').startswith('auto-restart')
    if old.get('source') == 'systemd' and unit['active']=='active':
        system = now-unit['start'] < 60 and confirmed < unit['start']
    if system:
        source = 'systemd'
        first = old['first'] if old.get('source')==source else now
    else:
        cutoff = max(confirmed,unit.get('start',0))
        crashes = [r['ts'] for r in errors if r.get('where')=='launcher' and
                   r.get('kind')=='crash' and cutoff < r['ts'] <= now]
        running = (state.get('running') or {}).get('since',0)
        if not crashes or (running > crashes[-1] and (len(crashes)<2 or now-running>60)):
            if previous:
                save(path,{})
            return unit
        first = crashes[0]
        source = 'launcher'
        if old.get('source') == source and old['first']>cutoff:
            first = old['first']
    watch = dict(source=source, first=first, boot=unit['boot'])
    if previous != watch:
        save(path,watch)
    return dict(unit, active='backoff', age=now-first, end=first, stamp=f'{source}:{first}', source=source)


# Fixed labels only: a raw error may quote private text, so it is never forwarded.
CAUSES = (
    ('agy turn timed out', 'Native turn timed out.'),
    ('agy did not report a completed turn', 'Native turn ended without completing.'),
    ('agy returned invalid', 'Invalid closing response.'),
    ('agy returned an invalid', 'Invalid closing response.'),
    ('could not start or read the agy subprocess', 'Could not start or read AGY.'),
)
KINDS = {'rate_limit':'Rate limit reached.', 'quota':'Quota reached.', 'auth':'Authentication failed.',
         'request':'Model request failed.', 'config':'Invalid model configuration.',
         'transient':'Transient model error.'}


def native_signal(directory, ts):
    """Advisory labels only. Never use log correlation to unlock a turn."""
    logs = directory.parent.parent/'.gemini/antigravity-cli/log'
    try:
        matches = [p for p in logs.glob('cli-????????_??????.log')
                   if not p.is_symlink() and p.is_file() and abs(p.stat().st_mtime-ts) <= 3]
        if len(matches) != 1:
            return None
        with matches[0].open('rb') as f:
            f.seek(max(0, os.fstat(f.fileno()).st_size-524288))
            lines = [line for line in f if line.startswith(b'E')]
        if any(b'] Print mode: run ended with error and no response: NOT_FOUND (code 404)' in line for line in lines):
            return 'Google 404: native turn interrupted.'
        if any(b'] Print mode: invalid model selection' in line for line in lines):
            if any(b'] failed to get model config: UNAVAILABLE (code 503)' in line for line in lines):
                return 'Google 503: model list unavailable; selection failed.'
            return 'AGY could not resolve the requested model.'
    except (OSError, ValueError, TypeError):
        pass
    return None


def cause(errors, end, directory=None):
    """Label for the last fatal model error near the stop."""
    near = [r for r in errors if r.get('fatal') and r.get('where')=='model' and abs(r.get('ts',0)-end)<120]
    if not near:
        return 'Cause not recorded.'
    message = str(near[-1].get('message') or '')
    if directory is not None and message.startswith('agy did not report a completed turn'):
        signal = native_signal(directory, near[-1]['ts'])
        if signal:
            return signal
    return next((label for start, label in CAUSES if message.startswith(start)),
                KINDS.get(near[-1].get('kind'), 'Model call failed.'))


def check(directory, unit, state, errors, send):
    unit = backoff(directory, unit, state, errors)
    path = directory / 'shutdown-alert.json'
    prior = json.loads(path.read_text()) if path.exists() else {}
    if unit['active'] == 'active':
        if prior:
            save(path, {})
        return
    if unit['active'] not in ('failed','inactive','backoff'):
        return
    event = f"{unit.get('boot','')}:{unit.get('stamp',unit['end'])}"
    if prior.get('event') != event:
        prior = {}
    if prior.get('status') == 'sent':
        return
    uncertain = prior.get('status') == 'uncertain'
    now = time.monotonic()
    if uncertain and (prior['count'] >= 2 or now-prior['first'] >= 90):
        return
    end = unit['end']
    last = state.get('last_exit') or {}
    reason = last.get('reason', '') if abs(last.get('ts', 0)-end)<120 else ''
    if reason in ('stopped','reload','exited','max_calls') and unit['result']=='success' and not state.get('agy_in_flight'):
        return
    lines = []
    if unit['active']=='backoff':
        if unit['age'] < 180:
            return
        lines.append('FATAL  '+unit['source'].ljust(12)+'  Repeated restart failures.')
    elif state.get('agy_in_flight'):
        lines.append('ERROR  station.agy   '+cause(errors, end, directory))
        lines.append('HOLD   station.loop  Review side effects before resuming.')
    elif unit['age'] < 180:
        return
    elif reason.startswith('stopped after a failed model call ('):
        kind = reason.split('(')[-1].rstrip(')')
        label = KINDS.get(kind, 'Model call failed.')
        lines.append('FATAL  station.loop  '+label)
    elif reason.startswith('crashed ('):
        lines.append('FATAL  station.loop  Unhandled exception.')
    elif unit['active']=='failed' or unit['result']!='success':
        label = {'oom-kill':'Out of memory.', 'signal':'Terminated by signal.',
                 'timeout':'Service timed out.', 'exit-code':'Non-zero exit status.',
                 'start-limit-hit':'Restart limit reached.'}.get(unit['result'], 'Service failed.')
        lines.append('FATAL  systemd       '+label)
    else:
        return
    nonce = prior.get('nonce') or hashlib.sha256(f'{os.getuid()}:{event}'.encode()).hexdigest()[:24]
    embed = dict(title='Station · Unexpected Shutdown', color=0xED4245,
                 timestamp=datetime.fromtimestamp(end, timezone.utc).isoformat(),
                 description='```log\n'+'\n'.join(lines)+'\n```')
    body = dict(embeds=[embed], allowed_mentions={'parse':[]}, nonce=nonce, enforce_nonce=True)
    attempt = dict(event=event, status='uncertain', nonce=nonce,
                   first=prior.get('first', now), count=prior.get('count', 0)+1)
    save(path, attempt)
    try:
        posted = send(body)
    except (socket.gaierror, ConnectionRefusedError):
        posted = False
    if posted is False:
        save(path, prior if uncertain else dict(event=event, status='pending', nonce=nonce))
        return
    save(path, dict(event=event, status='sent', nonce=nonce))


def sample(user):
    fields='LoadState,ActiveState,SubState,Result,InactiveEnterTimestampMonotonic,ActiveEnterTimestampMonotonic'
    raw=subprocess.check_output(['/usr/bin/systemctl','show','-p',fields,'station@'+user+'.service'],
                                text=True, timeout=4)
    data=dict(line.split('=',1) for line in raw.splitlines() if '=' in line)
    if data['LoadState']!='loaded':
        raise RuntimeError('Station status unavailable')
    stamp=int(data['InactiveEnterTimestampMonotonic'])
    age=max(0,time.monotonic()-stamp/1e6)
    start=int(data['ActiveEnterTimestampMonotonic'])/1e6
    return dict(now=time.time(),start=round(time.time()-time.monotonic()+start, 2), sub=data['SubState'],
                active=data['ActiveState'], result=data['Result'], age=age,
                end=round(time.time()-age), stamp=stamp, boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip())


def main():
    import discord_cli as api
    user=pwd.getpwuid(os.getuid()).pw_name
    home=Path.home()
    directory=home/'.station/state'
    unit=sample(user)
    state={}
    errors=[]
    if unit['active'] in ('inactive','failed','active','activating'):
        if unit['active'] in ('inactive','failed') and not unit['stamp']:
            return
        try:
            state=json.loads((directory/'state.json').read_text())
        except (OSError,ValueError):
            pass
        try:
            unit['confirmed']=json.loads((directory/'confirmed.json').read_text()).get('ts',0)
        except (OSError,ValueError):
            pass
        if state.get('agy_in_flight') or unit['active']=='active':
            try:
                with (directory/'errors.jsonl').open('rb') as stream:
                    stream.seek(max(0,os.fstat(stream.fileno()).st_size-65536))
                    for line in stream:
                        try:
                            errors.append(json.loads(line))
                        except ValueError:
                            continue
            except OSError:
                pass

    def send(body):
        try:
            cfg=api.policy(home)
            channel=os.environ['ALERT_HOME']
            if cfg['channels'].get(channel)!='write' or api.private(cfg,channel):
                raise RuntimeError('Home not writable')
            api.scope(home,cfg,channel)
            current=sample(user)
            if current['active']=='active':
                try:
                    confirmed=json.loads((directory/'confirmed.json').read_text()).get('ts',0)
                except (OSError,ValueError):
                    confirmed=0
                if confirmed>unit.get('confirmed',0):
                    return False
            if any(current[k]!=unit[k] for k in ('active','stamp','result','sub')):
                return False
        except Exception:
            print('Shutdown alert deferred: preflight failed.',flush=True)
            return False
        try:
            message=api.request(home,'/channels/'+channel+'/messages',json.dumps(body).encode(),'application/json')
        except (socket.gaierror, ConnectionRefusedError):
            return False
        except api.Refused as exc:
            if str(exc).startswith(('rate limited','Discord HTTP 4')):
                print('Shutdown alert rejected; retry on next check.',flush=True)
                return False
            raise RuntimeError('Discord delivery uncertain') from None
        except Exception:
            raise RuntimeError('Discord delivery uncertain') from None
        if message.get('channel_id')!=channel or message['author']['id']!=cfg['bot'] or not message.get('id'):
            raise RuntimeError('Discord receipt mismatch')
        print('Shutdown alert accepted:',api.snow(message['id']),flush=True)
        return True

    check(directory,unit,state,errors,send)


if __name__=='__main__':
    main()