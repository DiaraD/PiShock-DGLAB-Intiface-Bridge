"""Play/hear subsystem: TTS, cue sounds, speaker and (optional) microphone.

The bridge owns everything physical, so it owns the audio too. The relay is
its only API client: ``play.speak``, ``play.sound`` and ``play.mic`` in,
``play.speaking``, ``play.spoken`` and ``hear.<word>`` out.

Audio never blocks safety: it runs on its own thread, every failure degrades
to silence and is logged, and nothing on the device path waits for it.
"""
