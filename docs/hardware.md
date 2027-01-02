# Hardware

What you need to run Needlestack next to a turntable, and how to wire it so the capture level stays put when you
change the listening volume.

## The signal chain

```
turntable ─► phono preamp ─► USB audio device (passes the sound through) ─► passive volume control ─► amp / powered speakers
                                      │
                                      └─ USB ─► Linux host (capture, identifier, prints, …)
```

Needlestack only listens. The music keeps playing through your speakers whether the computer is on or not. The audio
device sends one copy to your speakers and one over USB to the host.

## What you need

### 1. An audio device that passes the sound through

A small USB mixer or audio interface with line inputs, analog outputs to your speakers, and a USB audio feed to the
computer at the same time. Linux must see it as a standard USB audio (class compliant) device, so no driver is
needed. Setup lists the sound cards it finds and shares the one you pick as `turntable` (decision 108,
[setup.md](setup.md)).

- **Recommended:** a DJ-style mixer with a multichannel USB interface, for example the
  [teenage engineering EP-136 K.O.–SIDEKICK](https://teenage.engineering/products/ep-136). It has 2 stereo channels, an
  aux input, main and cue outputs, and USB audio at 8 in / 4 out, 48 kHz / 24-bit. It runs on USB-C or batteries.
  Because its USB audio works both ways, sound from the host comes back into the
  mixer over the same cable, with no second sound card.
- **Basic:** a powered mini mixer with a USB audio output, for example the
  [American Recorder Mini Mix 2](https://www.bhphotovideo.com/c/product/1631004-REG/american_recorder_mini_mix_2_3_in_2_out_mini_mixer_digital_usb.html)
  (3 in, 2 out, digital USB). It captures well. To send the host's sound back into it you need another way in, and
  a cheap USB sound adapter plugged from the host into its aux input picked up an unacceptable amount of noise in
  testing (most likely a ground loop through the two USB connections). If you don't need sound back from the host, it's enough.

What to check before you buy:

- **Line inputs, or a phono stage.** A turntable's output is phono level and needs RIAA equalisation. Use a turntable
  with a built-in preamp, a separate phono preamp, or a device with a phono input. A phono signal plugged straight
  into a line input is quiet and thin, and identification suffers.
- **Sound back from the host.** If you want to hear the host, pick a device whose USB audio also
  plays, so the sound returns on the same cable. A second USB sound adapter into an aux input invites ground-loop noise.
- **Where the USB feed is taken.** On many small mixers the USB feed comes *after* the main volume knob. Turning the
  music down then turns down what Needlestack hears, and turning it off silences it. Keep that knob at a fixed setting
  and control the volume downstream (see 3). A device with a USB feed taken before the main volume doesn't need that.
- **Input gain.** Cheap USB inputs often default to a gain that clips. Set it during setup's level test so the
  loudest passages stay below full scale. Clipping hurts identification more than a low level does.
- **Sample rate.** 44.1 or 48 kHz, 16-bit or better, stereo. Setup asks the card what it takes
  (`arecord --dump-hw-params`) and shares it at its own format and rate (a 48 kHz, 24-bit-only device such as the
  K.O.-SIDEKICK is fine), preferring 48 kHz, and sets `[capture] sample_rate` to match ([config.md](config.md)).
  Run setup while nothing uses the card, or it can't be asked. The recorder archives at that rate, and the identifier
  resamples for fingerprinting, so prints made at 44.1 kHz still match after a move to a 48 kHz device. A listening
  session on another machine needs the same `[capture] sample_rate` there.

### 2. A Linux host that keeps up in real time

The host must encode and fingerprint the input live, without falling behind. It runs capture (and its MP3 encoder,
when the stream is on), the identifier (Olaf fingerprinting), the recorder and the prints store. Other components can
run on the same machine or elsewhere ([setup.md](setup.md), roles).

- **Reference:** a Raspberry Pi 5 (8 GB) running Raspberry Pi OS. It runs the full turntable role, with capture
  encoding, the identifier, prints, the recorder, the stream and the panel, all at once. Other boards and older Pis
  aren't tested; anything slower should at least keep up with the [minimal install](minimal.md), which doesn't encode.
- **Cooling:** fit an active cooler on a Pi 5. Without one it runs hot at idle and throttles under load, and a
  throttled host falls behind the music.
- **Storage:** a good SD card or, better, an SSD. Prints grow with your library (a few hundred plays is several
  million fingerprints). The lossless archive needs real space (FLAC at 16-bit / 44.1 kHz is roughly 5–7 MB a minute), so it usually lives on
  another machine or a NAS ([archive.md](archive.md)).
- **Network:** wired if you can, for the stream and the archive. The [minimal install](minimal.md) needs none at all.
- Any x86-64 or ARM64 Linux machine with a USB port does the same job.

### 3. A passive volume control after the audio device

Put a passive volume control between the audio device's outputs and your amp or powered speakers. It's essential when
the device's USB feed follows its main volume (see 1), and worth having anyway: nothing you do to the room volume can
reach what Needlestack hears, and nothing on the device can blast the speakers past where the control is set. Leave the device's main volume where you set it during setup's level test, and use the passive
control to turn the room up and down. What Needlestack hears stays constant.

- Example: the [Schiit SYS](https://www.schiit.com/products/sys), a passive 2-input stereo RCA volume control and input
  selector. It needs no power and adds nothing to the sound. Its second input is handy for another source.
- Passive means no gain: it can only turn the signal down, and it can't drive long cables well (Schiit says about
  15 feet at most). Keep it close to the amp or speakers.
- Don't use the device's main volume for the room once the level test is done. If you do, set it back and run the
  level test again (`needlestack setup`, [setup.md](setup.md)).

## Optional

- **Touch panel:** the ESP32 screen in [panel.md](panel.md) shows what's playing by the turntable.
- **Camera or phone:** for photos of sleeves and labels in Intake ([intake.md](intake.md)).
