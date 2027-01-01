# Stream

The stream component (decision 106) serves the MP3 stream: it reads one upstream and hands it to every reader.

    python -m needlestack.stream.server [--config needlestack.toml] [--listen 0.0.0.0:8092]

- **Upstream** (`[stream] upstream`): any HTTP MP3 URL. Empty = capture's encoded output (`[urls] capture` +
  `/encoded.mp3`, decision 107: arecord on the shared input, LAME VBR `[capture] quality`, at real-time priority);
  an Icecast mount works too, so an install that keeps darkice + Icecast puts this component in front
  of it. The bytes are passed through unchanged. After a gap it reads the upstream again (waiting 1 s, doubling up to
  30 s), and readers stay connected meanwhile.
- **Readers** (`getLiveStream`, `GET /stream.mp3`): every reader gets the last `burst_s` (2) of audio at once, so a
  player starts without waiting, then live. Each reader has its own queue: one further than `max_lag_s` (10) behind
  is dropped, never waited for, so a slow player can't hold up the others. At most `max_readers` (64), the last
  quarter of them (at most 8) kept for our own readers: this machine, or a `needlestack-*` agent other than public's
  relay (`needlestack-public`, one reader per internet listener), so listeners can't crowd out hls, the relay or the
  identifier.
- **Title** (`setStreamTitle`, admin): a reader that sends `Icy-MetaData: 1` gets the title in the stream every
  `metaint` (16000) bytes, the ICY convention players read. Outputs' `stream_titles` (`target = "stream"`) sets it
  from `track.identified`. `name`, `description` and `genre` go out as `icy-*` headers.
- **Who's reading** (`listStreamReaders`, LAN): user agent, whether from this machine, since when, bytes. Never an
  address. Public counts LAN listeners from it (`[public] stream_readers = "stream"`), leaving out `internal_agents`
  (our own relay, hls, the identifier) and readers on the stream's own machine.

Readers use `[urls] stream`: the identifier (`audio = "stream"`), public (its `/live.mp3` relay), hls and the relay.

**Status:** green while audio arrives; red while the upstream can't be read, with for how long and why. Details: the
upstream, readers (how many on this machine), the measured bitrate, drops, the title, and the first few readers.

**Where it runs:** anywhere (setup roles single, turntable, server; optional, on by default). Next to the encoder
is simplest. Next to public and hls, one copy crosses the network instead of one per reader.

**Icecast instead:** point `[urls] stream` at the Icecast mount, set `[outputs.stream_titles] target = "icecast"`
(admin password in `NEEDLESTACK_ICECAST_ADMIN_PASSWORD`) and `[public] stream_readers = "icecast"`.
