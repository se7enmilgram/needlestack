"""The identifier's audio loop: ffmpeg's stderr never blocks it, a silent ffmpeg is killed, and killed ones reaped."""
import subprocess
import sys
import threading

from needlestack.identifier.live import CHUNK_BYTES
from needlestack.identifier.server import AudioLoop


class Live:
    def __init__(self):
        self.chunks = 0

    def feed(self, chunk):
        self.chunks += 1


def run(child, **kw):
    live, procs = Live(), []

    def popen(cmd, **k):
        procs.append(subprocess.Popen([sys.executable, "-c", child], **k))
        return procs[-1]
    loop = AudioLoop(live, ["ffmpeg"], log=lambda m: None, popen=popen, **kw)
    loop.sleep = lambda s: setattr(loop, "stopping", True)       # one run
    t = threading.Thread(target=loop.run, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive()
    return loop, live, procs


def test_a_chatty_ffmpeg_never_blocks_on_its_stderr():
    loop, live, procs = run("import sys\nfor i in range(4000): sys.stderr.write('[mp3] warning %05d\\n' % i)\n"
                            f"sys.stderr.flush()\nsys.stdout.buffer.write(b'\\0' * {CHUNK_BYTES * 3})")
    assert live.chunks == 3 and loop.error == "audio source ended: [mp3] warning 03999"
    assert procs[0].returncode is not None                          # reaped: no zombie


def test_an_ffmpeg_that_sends_nothing_is_killed():
    loop, live, procs = run("import sys, time\nsys.stderr.write('stalled\\n'); sys.stderr.flush(); time.sleep(60)",
                            read_timeout_s=0.3)
    assert live.chunks == 0 and loop.error == "no audio for 0.3 s: stalled" and procs[0].returncode is not None
