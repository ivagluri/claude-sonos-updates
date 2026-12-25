#!/usr/bin/env python3
"""Speak short updates on a Sonos speaker, over the LAN, or on this Mac, for one Claude session.

  speak.py on ROOM [--volume N] [--quiet]   turn updates on for this session (--quiet: no spoken confirmation)
                                            ROOM is a room, several ("kitchen, living room"), everywhere
                                            (all Sonos speakers), or mac (this computer's own sound)
  speak.py say "TEXT" [--dry-run]           speak in this session's room
  speak.py off | status | rooms             turn off, show state, rescan the network for speakers
  speak.py heard                            UserPromptSubmit hook: notes that the user just wrote
  speak.py waiting [--dry-run]              Notification hook: says that a prompt on screen is waiting

Speaks with the Mac's own voice, and plays through the speaker's audioClip API, which mixes over whatever is on.
On the Mac itself it plays with afplay, and needs no network or Sonos.
Needs macOS and Python 3.9 or later, nothing else (ffmpeg is used if present). Problems print one line and exit 1.
"""
import argparse, base64, concurrent.futures, fcntl, http.client, http.server, json, os, re, secrets, shutil
import socket, ssl, struct, subprocess, sys, tempfile, threading, time, wave

HOME = os.path.join(os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude'), 'sonos-updates')
CACHE, LOCK, LOG = (os.path.join(HOME, n) for n in ('speakers.json', 'speaking.lock', 'last.log'))
KEY = '123e4567-e89b-12d3-a456-426655440000'   # public key that local Sonos integrations use
PORT, IDLE_MINUTES, DEFAULT_VOLUME, MAX_CHARS = 1443, 60, 20, 600
EVERYWHERE = ('everywhere', 'whole house', 'the whole house', 'all', 'all rooms', 'house')
MAC = {'name': 'this Mac', 'id': 'mac', 'ip': None, 'clips': True}   # stands in the speaker list like any other room
MAC_NAMES = r'((this|the|my) )?(mac|macbook|computer|laptop)'
FORGET_DAYS = 7   # a speaker not seen for this long is no longer expected to answer
REPEAT_SECONDS, ASKED_SECONDS = 30, 120   # gaps before another waiting notice, and after Claude spoke a question itself
TLS = ssl.create_default_context(); TLS.check_hostname = False; TLS.verify_mode = ssl.CERT_NONE   # speakers are self-signed


class Problem(Exception):
    pass


def read_json(path, default=None):
    try:
        with open(path) as f: return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, value):
    os.makedirs(HOME, exist_ok=True)
    tmp = f'{path}.{os.getpid()}'
    with open(tmp, 'w') as f: json.dump(value, f, indent=1)
    os.replace(tmp, path)


def state_path(session):
    if not re.fullmatch(r'[\w-]+', session or ''): raise Problem('no Claude session id, so there is nothing to turn on')
    return os.path.join(HOME, f'session-{session}.json')


# --- speakers ---------------------------------------------------------------------------------------------------

def speaker_info(ip, timeout=4):
    """{name, id, ip, clips} of the speaker at ip, or None. Bonded satellites share a room's name but can't play."""
    try:
        c = http.client.HTTPSConnection(ip, PORT, timeout=timeout, context=TLS)
        c.request('GET', '/api/v1/players/local/info', headers={'X-Sonos-Api-Key': KEY})
        j = json.loads(c.getresponse().read()); c.close()
        d = j['device']; caps = d.get('capabilities', [])
        if 'PLAYBACK' not in caps: return None
        return {'name': d['name'], 'id': j['playerId'], 'ip': ip, 'clips': 'AUDIO_CLIP' in caps}
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        return None


def my_ip(towards='8.8.8.8'):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as u:   # connect() on UDP picks a route, sends nothing
        u.connect((towards, PORT)); return u.getsockname()[0]


def known():
    """{name: {ip, clips, seen}} of speakers found lately, whether or not they answer now."""
    return {n: s for n, s in read_json(CACHE, {}).items() if isinstance(s, dict) and time.time() - s['seen'] < FORGET_DAYS * 86400}


def scan(wait=2):
    """Speakers that answer now. Unknown addresses get `wait` seconds to connect. Known speakers get longer, as one can be slow
    to answer the first time; if it still doesn't, it stays known."""
    net, old = my_ip().rsplit('.', 1)[0], known(); expected = [s['ip'] for s in old.values()]

    def probe(ip):
        if ip not in expected:
            try: socket.create_connection((ip, PORT), wait).close()
            except OSError: return None
        return speaker_info(ip)
    with concurrent.futures.ThreadPoolExecutor(128) as pool:   # (macOS allows a process 256 open files by default)
        found = [s for s in pool.map(probe, dict.fromkeys(expected + [f'{net}.{i}' for i in range(1, 255)])) if s]
    if found:
        taken = [s['ip'] for s in found]   # an address that now answers to another name was renamed or reassigned
        write_json(CACHE, {**{n: s for n, s in old.items() if s['ip'] not in taken},
                           **{s['name']: {'ip': s['ip'], 'clips': s['clips'], 'seen': time.time()} for s in found}})
    return found


def match(room, names):
    want = re.findall(r'\w+', room.lower())
    exact = [n for n in names if re.findall(r'\w+', n.lower()) == want]
    return exact or [n for n in names if want and all(w in re.findall(r'\w+', n.lower()) for w in want)]


def find(room):
    if re.fullmatch(MAC_NAMES, room.lower().strip()): return MAC
    cache = known(); hits = match(room, cache)
    if len(hits) == 1:
        s = speaker_info(cache[hits[0]]['ip'])
        if s and s['name'] == hits[0]: return usable(s)
    found = scan(); hits = match(room, [s['name'] for s in found])
    names = ', '.join(sorted(s['name'] for s in found)) or 'none'
    if not hits: raise Problem(f'no Sonos room matches {room!r} (found: {names})')
    if len(hits) > 1: raise Problem(f'{room!r} matches several rooms: {", ".join(hits)}')
    return usable(next(s for s in found if s['name'] == hits[0]))


def find_all(rooms, missing=None):
    """Speakers for a room, a comma-separated list, or everywhere (every speaker that can play clips and is on now).
    With a missing list, rooms that can't be reached are put there instead of failing the others."""
    if rooms.lower().strip() in EVERYWHERE:
        found = [s for s in scan(2 if missing is None else 1) if s['clips']]   # always look: portable speakers come and go
        if not found: raise Problem('no speaker that can play spoken clips was found')
        if missing is not None: missing += [n for n, s in known().items() if s['clips'] and n not in [f['name'] for f in found]]
        return found
    found, problems = {}, []
    for room in filter(str.strip, rooms.split(',')):
        try: s = find(room.strip()); found[s['ip']] = s
        except Problem as e:
            if missing is None: raise
            problems.append(e); missing.append(room.strip())
    if not found: raise problems[0] if problems else Problem('no room given')
    return list(found.values())


def usable(s):
    if not s['clips']: raise Problem(f'{s["name"]} is too old to play spoken clips')
    return s


# --- voice ------------------------------------------------------------------------------------------------------

def seconds(path):
    try:
        with wave.open(path) as w: return w.getnframes() / w.getframerate()
    except (OSError, EOFError, wave.Error, ZeroDivisionError):
        return 0.0


def render(text, folder):
    """Returns (path, seconds, voice). An mp3 if ffmpeg is installed, otherwise the bigger WAV; Sonos plays both."""
    txt, wav, mp3 = (os.path.join(folder, n) for n in ('t.txt', 'c.wav', 'c.mp3'))
    with open(txt, 'w') as f: f.write(text)
    # The Mac's default (Siri) voice only works inside the desktop session; from SSH it writes an empty file.
    for voice, cmd in (('default', ['launchctl', 'asuser', str(os.getuid()), '/usr/bin/say']),
                       ('Samantha', ['/usr/bin/say', '-v', 'Samantha'])):
        try: subprocess.run([*cmd, '-o', wav, '--file-format=WAVE', '--data-format=LEI16@44100', '-f', txt], capture_output=True, timeout=30)
        except subprocess.TimeoutExpired: continue
        length = seconds(wav)
        if length > 0.3: break
    else:
        raise Problem('the Mac voice produced no sound')
    ffmpeg = shutil.which('ffmpeg') or '/opt/homebrew/bin/ffmpeg'
    try:
        subprocess.run([ffmpeg, '-loglevel', 'error', '-y', '-i', wav, '-b:a', '128k', mp3], check=True, capture_output=True, timeout=30)
        return mp3, length, voice
    except (OSError, subprocess.SubprocessError):
        return wav, length, voice


# --- playing (runs in a detached process, so the caller can carry on while the clip plays) ------------------------

class Socket:
    """Just enough websocket for the speaker's local API."""
    def __init__(self, ip):
        self.s = TLS.wrap_socket(socket.create_connection((ip, PORT), 5)); self.s.settimeout(1); self.buf = b''
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f'GET /websocket/api HTTP/1.1\r\nHost: {ip}:{PORT}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                        f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n'
                        f'Sec-WebSocket-Protocol: v1.api.smartspeaker.audio\r\nX-Sonos-Api-Key: {KEY}\r\n\r\n').encode())
        while b'\r\n\r\n' not in self.buf: self._more()
        head, self.buf = self.buf.split(b'\r\n\r\n', 1)
        if b' 101 ' not in head.split(b'\r\n')[0]: raise Problem('the speaker refused the connection')

    def _more(self):
        x = self.s.recv(4096)
        if not x: raise EOFError('the speaker closed the connection')
        self.buf += x

    def send(self, value):
        p, k = json.dumps(value).encode(), os.urandom(4)
        size = bytes([0x80 | len(p)]) if len(p) < 126 else bytes([0xFE]) + struct.pack('>H', len(p))
        self.s.sendall(b'\x81' + size + k + bytes(b ^ k[i % 4] for i, b in enumerate(p)))

    def recv(self):
        """Next text message, or None if a second passes without a complete one."""
        while True:
            b = self.buf
            if len(b) >= 2:
                n, at = b[1] & 127, 2
                if n == 126 and len(b) >= 4: n, at = struct.unpack('>H', b[2:4])[0], 4
                elif n == 127 and len(b) >= 10: n, at = struct.unpack('>Q', b[2:10])[0], 10
                elif n > 125: n = 1 << 40
                if len(b) >= at + n:
                    op, body, self.buf = b[0] & 15, b[at:at + n], b[at + n:]
                    if op == 8: raise EOFError('the speaker closed the connection')
                    if op == 1: return json.loads(body)
                    continue
            try: self._more()
            except socket.timeout: return None   # (not the same as TimeoutError before Python 3.10)


def play(speakers, clip_file, length, volume, tell):
    """Plays the clip on every speaker and waits for its end. tell(name, line) is called once each, at the start or on failure."""
    with open(clip_file, 'rb') as f: clip = f.read()
    kind = os.path.splitext(clip_file)[1]; path = f'/{secrets.token_hex(8)}{kind}'   # hard to guess, and only there while it plays

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != path: return self.send_error(404)
            self.send_response(200); self.send_header('Content-Type', 'audio/wav' if kind == '.wav' else 'audio/mpeg')
            self.send_header('Content-Length', str(len(clip))); self.end_headers()
            if self.command == 'GET': self.wfile.write(clip)
        do_HEAD = do_GET
        def log_message(self, *a): pass

    sonos = [s for s in speakers if s['ip']]
    if sonos:
        me = my_ip(sonos[0]['ip']); server = http.server.ThreadingHTTPServer((me, 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        clip_request = {'name': 'Claude update', 'appId': 'local.claude.updates', 'volume': volume,
                        'streamUrl': f'http://{me}:{server.server_port}{path}'}
    ready = threading.Barrier(len(speakers))   # connect to all first, so they start together

    def one(s):
        if not s['ip']:
            try: ready.wait(12)
            except threading.BrokenBarrierError: pass
            try: return play_here(clip_file, length, 100 if sonos else volume, lambda line: tell(s['name'], line))
            except OSError as e: return tell(s['name'], str(e))
        try: ws = Socket(s['ip'])
        except (Problem, OSError, EOFError) as e: ws = None; tell(s['name'], str(e))
        try: ready.wait(12)
        except threading.BrokenBarrierError: pass
        try:
            if ws: play_on(ws, s['id'], clip_request, length, lambda line: tell(s['name'], line))
        except (Problem, OSError, EOFError, ValueError) as e: tell(s['name'], str(e))
        finally:
            if ws: ws.s.close()
    with concurrent.futures.ThreadPoolExecutor(len(speakers)) as pool: list(pool.map(one, speakers))


def play_here(clip_file, length, volume, tell):
    """Plays on the Mac's current sound output. The volume is a share of the Mac's own volume, which stays as it is."""
    if mac_muted(): return tell("the Mac's sound is muted")
    p = subprocess.Popen(['/usr/bin/afplay', '-v', str(volume / 100), clip_file], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try: failed = p.wait(0.5)
    except subprocess.TimeoutExpired: failed = 0   # still playing, so it works
    tell("the Mac couldn't play the clip" if failed else 'ok')
    try: p.wait(length + 10)
    except subprocess.TimeoutExpired: p.kill(); p.wait()


def mac_muted():
    """True only when sure: some outputs (HDMI, some audio interfaces) don't report a volume."""
    try: out = subprocess.run(['/usr/bin/osascript', '-e', 'set v to (get volume settings)', '-e', '{output muted of v, output volume of v}'],
                              capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError): return False
    muted, _, level = out.strip().partition(', ')
    return muted == 'true' or level == '0'


def play_on(ws, player, clip_request, length, tell):
    ns = {'namespace': 'audioClip:1', 'playerId': player}
    ws.send([{**ns, 'command': 'subscribe'}, {}])
    ws.send([{**ns, 'command': 'loadAudioClip'}, clip_request])
    sent, started, clip_id, seen = time.time(), None, None, {}
    while time.time() < (started or sent) + (length + 5 if started else 10):
        msg = ws.recv()
        if msg:
            head, body = msg
            if head.get('response') == 'loadAudioClip':
                if not head.get('success', True): return tell(f'the speaker refused the clip: {body.get("errorCode", body)}')
                clip_id = body.get('id')
            for c in body.get('audioClips', []): seen[c.get('id')] = c.get('status')
        status = seen.get(clip_id) if clip_id else None
        if status in ('ERROR', 'DISMISSED', 'INTERRUPTED'): return tell(f'the clip did not finish: {status}')
        if status in ('ACTIVE', 'DONE') and not started: started = time.time(); tell('ok')
        if status == 'DONE' and time.time() > started + length - 1: return
    if not started: tell('the speaker never started the clip')


def play_process(a):
    speakers = json.loads(a.speakers); told, guard = {}, threading.Lock()

    def tell(name, line):
        """Collects one answer per speaker; the caller gets them all in one line and moves on."""
        with guard:
            print(time.strftime('%H:%M:%S'), f'{name}: {line}', file=sys.stderr, flush=True)
            if name in told or len(told) == len(speakers): return
            told[name] = line
            if len(told) == len(speakers):
                try: print(json.dumps(told), flush=True)
                except OSError: pass

    def tell_all(line):
        for s in speakers: tell(s['name'], line)
    try:
        with open(LOCK, 'w') as lock:   # held until the clip ends: a new clip would cut off the one playing
            limit = time.time() + 60
            while True:
                try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB); break
                except BlockingIOError:
                    if time.time() > limit: return tell_all('another update kept the speaker busy')
                    time.sleep(0.2)
            play(speakers, a.clip, a.length, a.volume, tell)
    except (Problem, OSError, EOFError, ValueError) as e:
        tell_all(f'could not play: {e}')
    finally:
        shutil.rmtree(os.path.dirname(a.clip), ignore_errors=True)


def speak(room, volume, text, dry_run=False):
    text = ' '.join(text.split())
    if not text: raise Problem('nothing to say')
    if len(text) > MAX_CHARS: raise Problem(f'too long to listen to ({len(text)} characters, limit {MAX_CHARS}): shorten it')
    missing = []; speakers = find_all(room, missing); folder = tempfile.mkdtemp(prefix='sonos-update-'); handed_over = False
    try:
        clip, length, voice = render(text, folder); what = f' at {volume}%, {length:.0f}s, {voice} voice' + (f' (not reachable: {", ".join(missing)})' if missing else '')
        if dry_run: return f'dry run, nothing played: {", ".join(s["name"] for s in speakers)}{what}'
        with open(LOG, 'a' if os.path.exists(LOG) and os.path.getsize(LOG) < 100_000 else 'w') as log:
            p = subprocess.Popen([sys.executable, os.path.abspath(__file__), '_play', json.dumps(speakers), clip, str(length), str(volume)],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log, text=True, start_new_session=True)
        handed_over = True
        try: told = json.loads(p.stdout.readline())
        except ValueError: raise Problem('the player stopped unexpectedly')
        failed = '; '.join(f'{n}: {line}' for n, line in told.items() if line != 'ok')
        if 'ok' not in told.values(): raise Problem(failed)
        return f'speaking: {", ".join(n for n in told if told[n] == "ok")}{what}' + (f' (not spoken in {failed})' if failed else '')
    finally:
        if not handed_over: shutil.rmtree(folder, ignore_errors=True)


# --- commands ---------------------------------------------------------------------------------------------------

def idle_minutes(state):
    return (time.time() - state['heard']) / 60


def heard():
    """Hook: only the user's own messages count, and only sessions with updates on get the reminder line."""
    try: event = json.load(sys.stdin)
    except ValueError: return
    try: path = state_path(event.get('session_id'))
    except Problem: return
    state = read_json(path)
    if not state: return
    if not str(event.get('prompt', '')).lstrip().startswith(('<task-notification', '<system-reminder', '<agent-message')):
        state['heard'] = time.time(); write_json(path, state)
    print(f'Spoken updates are on for this session: {state["room"]}, {state["volume"]}%. '
          'Follow the sonos-updates:speak skill for when and how to speak.')


def note(session, key):
    """Stamp the time in the session's state, unless updates were turned off meanwhile."""
    path = state_path(session); state = read_json(path)
    if state: state[key] = time.time(); write_json(path, state)


def pending_tool(transcript):
    """Name of the last tool call that has no result yet, or ''."""
    try:
        with open(transcript, 'rb') as f:
            f.seek(0, 2); f.seek(max(0, f.tell() - 1_000_000)); lines = f.read().splitlines()
    except (OSError, TypeError): return ''
    done = set()
    for line in reversed(lines):
        try: parts = json.loads(line)['message']['content']
        except (ValueError, KeyError, TypeError): continue
        for p in reversed(parts if isinstance(parts, list) else []):
            if not isinstance(p, dict): continue
            if p.get('type') == 'tool_result': done.add(p.get('tool_use_id'))
            elif p.get('type') == 'tool_use' and p.get('id') not in done: return p.get('name', '')
    return ''


def waiting(dry_run):
    """Hook: Claude Code sends this once a prompt has sat for a few seconds without the user typing."""
    try: event = json.load(sys.stdin); session = event.get('session_id'); state = read_json(state_path(session))
    except (ValueError, Problem): return
    if not state: return
    tool_name = pending_tool(event.get('transcript_path')); now = time.time()
    asks = {'AskUserQuestion': 'I have a question for you.', 'ExitPlanMode': 'The plan is ready for you to look at.'}
    if idle_minutes(state) >= IDLE_MINUTES: result = 'muted'
    elif now - state.get('waiting', 0) < REPEAT_SECONDS: result = 'skipped: just said so'
    elif tool_name in asks and now - state.get('spoke', 0) < ASKED_SECONDS: result = 'skipped: Claude already said it'
    else:
        what = {'Bash': 'to run a command', 'Edit': 'to change a file', 'Write': 'to write a file', 'WebFetch': 'to open a web page',
                'WebSearch': 'to search the web'}.get(tool_name, 'to continue')
        text = asks.get(tool_name) or f'I need your permission {what}.'
        others = [read_json(os.path.join(HOME, f), {}) for f in os.listdir(HOME) if f.startswith('session-') and session not in f]
        if any(o.get('heard') and idle_minutes(o) < IDLE_MINUTES for o in others):
            text = f'{os.path.basename(event.get("cwd") or "") or "One session"}: {text}'
        try:
            result = speak(state['room'], state['volume'], text + " It's on your screen.", dry_run) + f' "{text}"'
            if not dry_run: note(session, 'waiting')
        except (Problem, OSError, subprocess.SubprocessError) as e: result = f'not spoken: {e}'
    line = f'{time.strftime("%H:%M:%S")} waiting ({event.get("notification_type")}, {tool_name or "unknown tool"}): {result}'
    if dry_run: print(line)
    with open(LOG, 'a') as log: print(line, file=log)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--session', default=os.environ.get('CLAUDE_CODE_SESSION_ID'), help=argparse.SUPPRESS)
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('on'); c.add_argument('room', nargs='+'); c.add_argument('--volume', type=int); c.add_argument('--quiet', action='store_true')
    c = sub.add_parser('say'); c.add_argument('text'); c.add_argument('--dry-run', action='store_true')
    c = sub.add_parser('waiting'); c.add_argument('--dry-run', action='store_true')
    for name in ('off', 'status', 'rooms', 'heard'): sub.add_parser(name)
    c = sub.add_parser('_play'); c.add_argument('speakers'); c.add_argument('clip')
    c.add_argument('length', type=float); c.add_argument('volume', type=int)
    a = ap.parse_args()
    if sys.platform != 'darwin': raise Problem('this only works on a Mac (it uses the Mac\'s voice)')

    if a.cmd == '_play': return play_process(a)
    if a.cmd == 'heard': return heard()
    if a.cmd == 'waiting': return waiting(a.dry_run)
    if a.cmd == 'rooms':
        print(f'{MAC["name"]}  ok', flush=True)
        found = scan()
        if not found: raise Problem('no Sonos speakers found on this network')
        for s in sorted(found, key=lambda s: s['name']):
            print(f'{s["name"]}  {s["ip"]}  {"ok" if s["clips"] else "cannot play spoken clips"}')
        return
    path = state_path(a.session); state = read_json(path)
    if a.cmd == 'on':
        room = ' '.join(a.room); everywhere = room.lower().strip() in EVERYWHERE
        names = ', '.join(s['name'] for s in find_all(room)); room = 'everywhere' if everywhere else names
        usual = 100 if room == MAC['name'] else DEFAULT_VOLUME   # on the Mac alone, 100 is the volume the user already set
        volume = a.volume if a.volume is not None else (state or {}).get('volume', usual) if (state or {}).get('room') == room else usual
        volume = max(1, min(100, volume)); os.makedirs(HOME, exist_ok=True)
        for f in os.listdir(HOME):
            old = os.path.join(HOME, f)
            if f.startswith('session-') and time.time() - os.path.getmtime(old) > 7 * 86400: os.remove(old)
        write_json(path, {'room': room, 'volume': volume, 'heard': time.time()})
        print(f'on: {room} at {volume}%' + (f' ({names})' if everywhere else ''))
        if not a.quiet: print(speak(room, volume, 'Hi. Spoken updates are on.'))
    elif a.cmd == 'off':
        if state: os.remove(path)
        print('off')
    elif not state:
        print('off for this session'); return 1 if a.cmd == 'say' else 0
    elif a.cmd == 'status':
        idle = idle_minutes(state)
        print(f'on: {state["room"]} at {state["volume"]}%, last message {idle:.0f} min ago' + (' (muted)' if idle >= IDLE_MINUTES else ''))
    elif idle_minutes(state) >= IDLE_MINUTES:
        print(f'muted: no message from the user for {idle_minutes(state):.0f} min, nothing played')
    else:
        print(speak(state['room'], state['volume'], a.text, a.dry_run))
        if not a.dry_run: note(a.session, 'spoke')


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (Problem, OSError, subprocess.SubprocessError) as e:
        print(f'not spoken: {e}'); sys.exit(1)
