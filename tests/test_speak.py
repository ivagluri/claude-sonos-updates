#!/usr/bin/env python3
"""Silent tests: a fake speaker on 127.0.0.1 stands in for the real ones, and nothing is played on this Mac."""
import base64, contextlib, importlib.util, io, json, os, shutil, socket, ssl, struct, subprocess, sys, tempfile, threading, time
import unittest, urllib.request
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'skills', 'speak', 'speak.py')
spec = importlib.util.spec_from_file_location('speak', SCRIPT); speak = importlib.util.module_from_spec(spec); spec.loader.exec_module(speak)
ROOMS = [{'name': n, 'id': n, 'ip': f'10.0.0.{i}', 'clips': n != 'Garage'} for i, n in enumerate(('Kitchen One', 'Living Room', 'Garage', 'Office'))]


class FakeSpeaker:
    """Speaks just enough of the local API. A player id starting with 'bad' refuses clips."""
    def __init__(self, folder):
        cert, key = os.path.join(folder, 'c.pem'), os.path.join(folder, 'k.pem'); self.fetched = []
        subprocess.run(['/usr/bin/openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', key, '-out', cert, '-days', '1',
                        '-subj', '/CN=fake'], check=True, capture_output=True)
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); self.tls.load_cert_chain(cert, key)
        self.server = socket.create_server(('127.0.0.1', 0)); threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while True:
            try: c, _ = self.server.accept()
            except OSError: return
            threading.Thread(target=self.serve, args=(c,), daemon=True).start()

    def serve(self, raw):
        with contextlib.suppress(OSError, EOFError), self.tls.wrap_socket(raw, server_side=True) as c:
            f = c.makefile('rb')
            while f.readline().strip(): pass
            c.sendall(b'HTTP/1.1 101 Switching Protocols\r\n\r\n')
            while True:
                head, body = json.loads(self.frame(f))
                if head['command'] != 'loadAudioClip': continue
                if head['playerId'].startswith('bad'):
                    self.send(c, [{'response': 'loadAudioClip', 'success': False}, {'errorCode': 'ERROR_TEST'}]); continue
                self.send(c, [{'response': 'loadAudioClip', 'success': True}, {'id': 'clip'}])
                with urllib.request.urlopen(body['streamUrl']) as r: self.fetched.append((r.headers['Content-Type'], len(r.read()), body['volume']))
                for wait, status in ((0, 'ACTIVE'), (1, 'DONE')):
                    time.sleep(wait); self.send(c, [{'type': 'audioClipStatus'}, {'audioClips': [{'id': 'clip', 'status': status}]}])

    @staticmethod
    def frame(f):
        h = f.read(2)
        if len(h) < 2: raise EOFError
        n = h[1] & 127
        if n == 126: n = struct.unpack('>H', f.read(2))[0]
        k = f.read(4); return bytes(b ^ k[i % 4] for i, b in enumerate(f.read(n)))

    @staticmethod
    def send(c, value):
        p = json.dumps(value).encode(); c.sendall(b'\x81' + (bytes([len(p)]) if len(p) < 126 else b'\x7e' + struct.pack('>H', len(p))) + p)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, self.dir, True)
        for name, value in (('HOME', self.dir), ('CACHE', self.dir + '/speakers.json'), ('LOCK', self.dir + '/lock'), ('LOG', self.dir + '/log')):
            p = mock.patch.object(speak, name, value); p.start(); self.addCleanup(p.stop)

    def state(self, session='s', **ages):
        now = time.time(); s = {'room': 'Kitchen One', 'volume': 20, 'heard': now, **{k: now - v for k, v in ages.items()}}
        speak.write_json(speak.state_path(session), s); return s

    def hook(self, function, event, *args):
        out = io.StringIO()
        with mock.patch('sys.stdin', io.StringIO(json.dumps(event))), contextlib.redirect_stdout(out): function(*args)
        return out.getvalue()


class Rooms(Base):
    def setUp(self):
        super().setUp(); p = mock.patch.object(speak, 'scan', lambda *a: ROOMS); p.start(); self.addCleanup(p.stop)

    def names(self, *a): return [s['name'] for s in speak.find_all(*a)]

    def test_names(self):
        self.assertEqual(self.names('kitchen'), ['Kitchen One'])
        self.assertEqual(self.names('KITCHEN, living room, kitchen one'), ['Kitchen One', 'Living Room'])
        self.assertEqual(self.names('everywhere'), ['Kitchen One', 'Living Room', 'Office'])

    def test_problems(self):
        for room in ('attic', 'garage', 'kitchen, attic', '', ','):
            with self.assertRaises(speak.Problem, msg=room): speak.find_all(room)

    def test_this_mac(self):
        with mock.patch.object(speak, 'scan', side_effect=AssertionError('the Mac needs no scan')):
            for room in ('mac', 'this Mac', 'My laptop', 'the computer'): self.assertEqual(speak.find_all(room), [speak.MAC], room)
        self.assertEqual(self.names('mac, kitchen'), ['this Mac', 'Kitchen One']); self.assertNotIn('this Mac', self.names('everywhere'))

    def test_turning_on(self):
        shutil.rmtree(self.dir)   # as on a first run
        for args, room, volume in ((['mac'], 'this Mac', 100), (['mac', '--volume', '40'], 'this Mac', 40), (['this', 'Mac'], 'this Mac', 40),
                                   (['kitchen'], 'Kitchen One', 20), (['kitchen,', 'mac'], 'Kitchen One, this Mac', 20)):
            with mock.patch('sys.argv', ['speak.py', '--session', 's', 'on', '--quiet', *args]), contextlib.redirect_stdout(io.StringIO()): speak.main()
            state = speak.read_json(speak.state_path('s')); self.assertEqual((state['room'], state['volume']), (room, volume), args)

    def test_one_of_several_is_off(self):
        missing = []; self.assertEqual(self.names('kitchen, roam', missing), ['Kitchen One']); self.assertEqual(missing, ['roam'])


class Scanning(Base):
    """A pretend network: {name: (ip, seconds it takes to answer)}."""
    def setUp(self):
        super().setUp(); self.net = {}
        def connect(address, timeout):
            if not any(ip == address[0] and delay < timeout for ip, delay in self.net.values()): raise OSError
            return mock.Mock()
        def info(ip, timeout=4):
            return next(({'name': n, 'id': n, 'ip': ip, 'clips': n != 'Garage'} for n, (i, delay) in self.net.items() if i == ip and delay < timeout), None)
        for target, name, value in ((speak.socket, 'create_connection', connect), (speak, 'speaker_info', info), (speak, 'my_ip', lambda: '10.0.0.200')):
            p = mock.patch.object(target, name, value); p.start(); self.addCleanup(p.stop)

    def everywhere(self):
        missing = []; return sorted(s['name'] for s in speak.find_all('everywhere', missing)), missing

    def test_slow_speaker(self):
        self.net = {'Bedroom': ('10.0.0.5', 0), 'Kitchen': ('10.0.0.9', 1.5), 'Garage': ('10.0.0.7', 0)}
        self.assertEqual(self.everywhere(), (['Bedroom'], []))           # a quick look at an unknown address can miss it
        self.assertEqual(len(speak.find_all('everywhere')), 2)           # turning updates on looks longer
        self.net['Kitchen'] = ('10.0.0.9', 3); self.assertEqual(self.everywhere(), (['Bedroom', 'Kitchen'], []))   # and then it is known

    def test_speaker_goes_and_comes_back(self):
        self.net = {'Bedroom': ('10.0.0.5', 0), 'Roam': ('10.0.0.9', 0), 'Garage': ('10.0.0.7', 0)}; speak.scan()
        roam = self.net.pop('Roam'); del self.net['Garage']
        for _ in range(2): self.assertEqual(self.everywhere(), (['Bedroom'], ['Roam']))   # the Garage can't play clips, so isn't missed
        self.net['Roam'] = roam; self.assertEqual(self.everywhere(), (['Bedroom', 'Roam'], []))
        del self.net['Roam']; cache = speak.read_json(speak.CACHE); cache['Roam']['seen'] -= 8 * 86400; speak.write_json(speak.CACHE, cache)
        self.assertEqual(self.everywhere(), (['Bedroom'], []))

    def test_renamed_or_moved(self):
        self.net = {'Bedroom': ('10.0.0.5', 0), 'Office': ('10.0.0.6', 0)}; speak.scan()
        self.net = {'Guest Room': ('10.0.0.5', 0), 'Office': ('10.0.0.8', 0)}
        self.assertEqual(self.everywhere(), (['Guest Room', 'Office'], [])); self.assertEqual(speak.find('office')['ip'], '10.0.0.8')

    def test_speaker_list_of_an_older_version(self):
        speak.write_json(speak.CACHE, {'Bedroom': '10.0.0.5'}); self.net = {'Bedroom': ('10.0.0.5', 0)}
        self.assertEqual(speak.find('bedroom')['ip'], '10.0.0.5'); self.assertEqual(self.everywhere(), (['Bedroom'], []))


class Hooks(Base):
    def test_only_the_user_resets_the_clock(self):
        self.state(heard=3700)
        self.assertIn('Kitchen One', self.hook(speak.heard, {'session_id': 's', 'prompt': '<task-notification>x'}))
        self.assertGreater(speak.idle_minutes(speak.read_json(speak.state_path('s'))), 60)
        self.hook(speak.heard, {'session_id': 's', 'prompt': 'hi'})
        self.assertLess(speak.idle_minutes(speak.read_json(speak.state_path('s'))), 1)

    def test_silent_when_off(self):
        self.assertEqual(self.hook(speak.heard, {'session_id': 'other', 'prompt': 'hi'}), '')
        self.assertEqual(self.hook(speak.waiting, {'session_id': 'other'}, True), '')

    def test_waiting(self):
        for tool, ages, expect in (('Bash', {}, 'I need your permission to run a command.'), ('AskUserQuestion', {}, 'I have a question for you.'),
                                   ('AskUserQuestion', {'spoke': 20}, 'already said it'), ('Bash', {'spoke': 5}, 'run a command'),
                                   ('Bash', {'waiting': 5}, 'just said so'), ('Bash', {'heard': 3700}, 'muted'), ('mcp__x', {}, 'to continue')):
            self.state(**ages); transcript = self.dir + '/t.jsonl'
            with open(transcript, 'w') as f:
                for part in ({'type': 'tool_use', 'id': 'a', 'name': 'Read'}, {'type': 'tool_result', 'tool_use_id': 'a'}, {'type': 'tool_use', 'id': 'b', 'name': tool}):
                    print(json.dumps({'message': {'content': [part]}}), file=f)
            with mock.patch.object(speak, 'speak', lambda *a: 'said'):
                self.assertIn(expect, self.hook(speak.waiting, {'session_id': 's', 'transcript_path': transcript}, True), (tool, ages))


class Playing(Base):
    def setUp(self):
        super().setUp(); self.fake = FakeSpeaker(self.dir); self.addCleanup(self.fake.server.close)
        p = mock.patch.object(speak, 'PORT', self.fake.server.getsockname()[1]); p.start(); self.addCleanup(p.stop)

    def play(self, *ids, ffmpeg):
        real = subprocess.run
        def run(cmd, *a, **k):
            if not ffmpeg and 'ffmpeg' in cmd[0]: raise FileNotFoundError
            return real(cmd, *a, **k)
        with mock.patch.object(speak.subprocess, 'run', run): clip, length, _ = speak.render('The build is done.', self.dir)
        told = {}
        speak.play([{'name': i, 'id': i, 'ip': '127.0.0.1'} for i in ids], clip, length, 25, told.__setitem__); return told

    def test_wav_without_ffmpeg(self):
        self.assertEqual(self.play('one', ffmpeg=False), {'one': 'ok'})
        kind, size, volume = self.fake.fetched[0]; self.assertEqual((kind, volume), ('audio/wav', 25)); self.assertGreater(size, 40000)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'ffmpeg not installed')
    def test_mp3_with_ffmpeg(self):
        self.play('one', ffmpeg=True); self.assertEqual(self.fake.fetched[0][0], 'audio/mpeg')

    def play_with_mac(self, *others, muted=False, command='/usr/bin/true'):
        real, self.ran, told = subprocess.Popen, [], {}
        def popen(cmd, *a, **k):
            if cmd[0] != '/usr/bin/afplay': return real(cmd, *a, **k)
            self.ran.append(cmd); return real([command], *a, **k)
        clip, length, _ = speak.render('The build is done.', self.dir)
        with mock.patch.object(speak.subprocess, 'Popen', popen), mock.patch.object(speak, 'mac_muted', lambda: muted):
            speak.play([speak.MAC, *({'name': i, 'id': i, 'ip': '127.0.0.1'} for i in others)], clip, length, 25, told.__setitem__)
        return told

    def test_mac_alone_uses_no_network(self):
        with mock.patch.object(speak, 'my_ip', side_effect=OSError('no network')): self.assertEqual(self.play_with_mac(), {'this Mac': 'ok'})
        self.assertEqual(self.ran[0][:3], ['/usr/bin/afplay', '-v', '0.25'])

    def test_mac_with_sonos(self):
        self.assertEqual(self.play_with_mac('one'), {'this Mac': 'ok', 'one': 'ok'})
        self.assertEqual((self.ran[0][2], self.fake.fetched[0][2]), ('1.0', 25))

    def test_mac_problems(self):
        self.assertIn('muted', self.play_with_mac(muted=True)['this Mac']); self.assertEqual(self.ran, [])
        self.assertIn("couldn't play", self.play_with_mac(command='/usr/bin/false')['this Mac'])

    def test_one_speaker_refuses(self):
        told = self.play('one', 'bad', 'two', ffmpeg=False)
        self.assertEqual((told['one'], told['two']), ('ok', 'ok')); self.assertIn('ERROR_TEST', told['bad']); self.assertEqual(len(self.fake.fetched), 2)


if __name__ == '__main__':
    unittest.main()
