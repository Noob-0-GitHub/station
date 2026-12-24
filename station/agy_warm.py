"""Opt-in AGY print session. Exactly one outstanding request; never replay a write."""
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import tempfile
import time

from .agy_pace import invocations, shown, timeout_credit

MAX_OUTPUT = 32 * 1024 * 1024


class PrintSession:
    def __init__(self):
        self.proc = self.temp = self.key = self.cid = None
        self.buf = bytearray()  # the current exchange, kept for a failure report
        self.launched = self.used = 0.0  # wall clock, monotonic

    def close(self, abort=False):
        proc, temp = self.proc, self.temp
        self.proc = self.temp = self.key = self.cid = None
        try:
            if proc is not None:
                proc.stdin.close()
                try:
                    proc.wait(timeout=0 if abort else 1)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait(timeout=2)
                finally:
                    proc.stdout.close()
        finally:
            if temp is not None:
                temp.cleanup()

    @staticmethod
    def _binary(path):
        """An updated CLI on disk gets a new process."""
        try:
            st = os.stat(path)
            return st.st_ino, st.st_size, st.st_mtime_ns
        except OSError:
            return None

    def exchange(self, args, home, env, data, timeout, gap, telegram, trace, conversation, ready=None):
        key = (home, tuple(a for a in args if not a.startswith('--conversation=')), env, gap, telegram, self._binary(args[0]))
        if not conversation or self.cid != conversation or self.key != key:
            self.close()
        if self.proc is not None:
            # Drop an exited or noisy idle worker BEFORE submitting the next input.
            with selectors.DefaultSelector() as sel:
                sel.register(self.proc.stdout, selectors.EVENT_READ)
                if self.proc.poll() is not None or sel.select(0):
                    self.close()
        trace['worker_reused'] = self.proc is not None
        self.buf = bytearray()
        started = time.monotonic()
        if self.proc is not None:
            trace['idle_seconds'] = round(started - self.used)
        if ready is not None:
            ready()
        try:
            if self.proc is None:
                self.temp = tempfile.TemporaryDirectory(prefix='.station-pace-', dir=home)
                child_env = dict(env, STATION_PACE_DIR=self.temp.name) if gap is not None else env
                self.proc = subprocess.Popen(args, cwd=home, env=child_env, start_new_session=True,
                                             umask=0o077, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0)
                self.key, self.launched = key, time.time()
            d = Path(self.temp.name)
            if gap is not None:
                for pattern in ('initial', 'trace', 'wait-*', 'done-*', 'seen-*', 'error-*', 'config'):
                    for marker in d.glob(pattern):
                        marker.unlink()
                with (d/'config').open('x') as f:
                    json.dump([gap, telegram], f)
            try:
                out, result = self._request(data.encode(), started, timeout, d)
                if result.get('status') != 'SUCCESS':
                    try:  # a rejected launch reports its error just before exiting; keep the exit code
                        self.proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                trace.update(seconds=round(time.monotonic()-started, 2), code=self.proc.poll(),
                             hook=(d/'initial').exists(), waits=len(list(d.glob('done-*'))),
                             invocations=invocations(d))
            self.cid, self.used = result.get('conversation_id'), time.monotonic()
            stats = dict(code=trace['code'] or 0, initial=trace['hook'], waits=trace['waits'],
                         previews=len(list(d.glob('seen-*'))), shown=shown(d), errors=len(list(d.glob('error-*'))))
            if not self.cid or result.get('status') != 'SUCCESS' or result.get('finished_reason'):
                self.close(abort=True)
            return out, stats
        except BaseException as e:
            e.partial = bytes(self.buf)
            self.close(abort=True)
            raise

    def _request(self, data, started, timeout, directory):
        proc = self.proc
        sent = pos = 0
        buf = self.buf
        deadline = started + timeout
        with selectors.DefaultSelector() as sel:
            for stream, event in ((proc.stdin, selectors.EVENT_WRITE), (proc.stdout, selectors.EVENT_READ)):
                os.set_blocking(stream.fileno(), False)
                sel.register(stream, event)
            while True:
                now = time.monotonic()
                if now >= deadline:
                    deadline = started + timeout + timeout_credit(directory)
                    if now >= deadline:
                        raise subprocess.TimeoutExpired('agy', timeout)
                for key, event in sel.select(deadline-now):
                    try:
                        if event == selectors.EVENT_WRITE:
                            sent += os.write(key.fd, data[sent:])
                            if sent == len(data):
                                sel.unregister(proc.stdin)
                            continue
                        chunk = os.read(key.fd, 65536)
                    except BlockingIOError:
                        continue
                    if not chunk or len(buf) + len(chunk) > MAX_OUTPUT:
                        raise OSError('incomplete or oversized AGY stream')
                    buf.extend(chunk)
                    while (end := buf.find(b'\n', pos)) >= 0:
                        line = buf[pos:end]
                        pos = end + 1
                        if not line.strip():
                            continue
                        try:
                            frame = json.loads(line)
                        except (ValueError, RecursionError):
                            raise OSError('invalid AGY frame') from None
                        if not isinstance(frame, dict):
                            raise OSError('invalid AGY event')
                        if frame.get('event') == 'result':
                            result = frame.get('result')
                            if sent != len(data) or buf[pos:].strip() or not isinstance(result, dict):
                                raise OSError('ambiguous AGY result')
                            return buf.decode('utf-8', errors='replace'), result