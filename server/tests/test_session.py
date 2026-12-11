import asyncio
import time

import pytest

from conftest import fake_spec
from wristcall.audio import FRAME_BYTES_IN
from wristcall.providers import ProviderError, ProviderSet
from wristcall.session import CallSession
from wristcall.turn import State

SPEECH = b"\x01" * FRAME_BYTES_IN
SIL = b"\x00" * FRAME_BYTES_IN


class ByteVad:
    def is_speech(self, frame: bytes) -> bool:
        return frame[0] != 0

    def reset(self) -> None:
        pass


class FakeTransport:
    def __init__(self) -> None:
        self.events: list = []
        self.at: list[float] = []   # when each event was sent (monotonic clock)

    async def send_json(self, msg: dict) -> None:
        self.events.append(msg)
        self.at.append(time.monotonic())

    async def send_bytes(self, data: bytes) -> None:
        self.events.append(data)
        self.at.append(time.monotonic())

    def types(self) -> list[str]:
        return [e["type"] if isinstance(e, dict) else "audio" for e in self.events]

    def audio(self) -> list[bytes]:
        return [e for e in self.events if isinstance(e, bytes)]

    def errors(self) -> list[dict]:
        return [e for e in self.events if isinstance(e, dict) and e["type"] == "error"]

    def said(self) -> list[str]:
        """The texts of the assistant transcripts."""
        return [e["text"] for e in self.events if isinstance(e, dict) and e["type"] == "transcript" and e["role"] == "assistant"]

    def index(self, kind: str, last: bool = False) -> int:
        """Position of the first (or last) event of a kind ("audio", "turn.agent_end", "assistant" for its transcript)."""
        found = [
            i for i, e in enumerate(self.events)
            if (kind == "audio" and isinstance(e, bytes))
            or (isinstance(e, dict) and (e["type"] == kind or (kind == "assistant" and e.get("role") == "assistant")))
        ]
        return found[-1] if last else found[0]


class Stt:
    def __init__(self, text="hi", exc=None, delay=0.0):
        self.text, self.exc, self.delay = text, exc, delay
        self.calls = 0

    async def transcribe(self, wav, language):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        return self.text


class Llm:
    def __init__(self, pieces=("Hello. ", "How are you?"), fail_after=None, hang=False):
        self.pieces, self.fail_after, self.hang = pieces, fail_after, hang
        self.seen: list = []

    async def respond(self, messages):
        self.seen.append([dict(m) for m in messages])
        if self.hang:
            await asyncio.sleep(3600)
        for i, piece in enumerate(self.pieces):
            if self.fail_after is not None and i == self.fail_after:
                raise ProviderError("dropped")
            yield piece


class Tts:
    sample_rate = 16000

    def __init__(self, fail=False, ms_per_call=100):
        self.fail, self.ms = fail, ms_per_call
        self.texts: list[str] = []

    async def synthesize(self, text):
        self.texts.append(text)
        if self.fail:
            raise ProviderError("tts down")
        n = self.sample_rate * self.ms // 1000 * 2
        yield b"\x05" * (n - 100)
        yield b"\x05" * 100


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def make(stt=None, llm=None, tts=None, sleep=None, turn_end=None, **profile_over):
    # These tests follow the text sentence by sentence: the voice preparation has its own tests below.
    profile_over.setdefault("speech", {"prepare": False})
    profile = fake_spec(**profile_over)
    transport = FakeTransport()
    sleeps = sleep or Sleeps()
    extra = {} if turn_end is None else {"turn_end": turn_end}
    s = CallSession(profile, ProviderSet(stt or Stt(), llm or Llm(), tts or Tts()), ByteVad(), transport, sleep=sleeps, **extra)
    return s, transport, sleeps


async def speak(s: CallSession, speech_frames=25, silence_frames=40):
    for _ in range(speech_frames):
        await s.on_audio(SPEECH)
    for _ in range(silence_frames):
        await s.on_audio(SIL)


async def test_full_turn_happy_path():
    s, t, sleeps = make()
    await speak(s)
    await s.wait_idle()
    assert t.types()[0] == "turn.user_end" and t.events[0]["reason"] == "vad"
    assert t.events[1] == {"type": "transcript", "role": "user", "text": "hi"}
    assert t.events[2] == {"type": "turn.agent_start"}
    audio = t.audio()
    assert audio and all(len(f) == 640 for f in audio)
    assert len(audio) == 10
    assert t.said() == ["Hello. How are you?"]
    assert t.types()[-1] == "turn.agent_end"
    assert t.index("assistant") < t.index("turn.agent_end")
    assert s.history == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Hello. How are you?"},
    ]
    assert s.machine.state is State.LISTENING
    assert len(sleeps.calls) == 1 and 0.2 <= sleeps.calls[0] <= 0.4


async def test_waits_for_playback_while_still_speaking():
    seen = []
    holder = {}

    async def sleep(seconds):
        seen.append((holder["s"].machine.state, seconds))

    s, _, _ = make(tts=Tts(ms_per_call=1000), sleep=sleep)
    holder["s"] = s
    await speak(s)
    await s.wait_idle()
    assert seen[0][0] is State.SPEAKING
    assert 2.0 <= seen[0][1] <= 2.2
    assert s.machine.state is State.LISTENING


async def test_messages_include_system_prompt_and_history():
    llm = Llm()
    s, _, _ = make(llm=llm)
    await speak(s)
    await s.wait_idle()
    await speak(s)
    await s.wait_idle()
    assert llm.seen[1] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "Hello. How are you?"},
        {"role": "user", "content": "hi"},
    ]


async def test_audio_during_agent_turn_is_discarded():
    stt = Stt(delay=0.05)
    s, _, _ = make(stt=stt)
    await speak(s)
    await speak(s)
    await s.wait_idle()
    assert stt.calls == 1


async def test_arbitrary_chunk_sizes_are_reframed():
    s, t, _ = make()
    blob = SPEECH * 25 + SIL * 40
    for i in range(0, len(blob), 1000):
        await s.on_audio(blob[i : i + 1000])
    await s.wait_idle()
    assert "turn.user_end" in t.types()


async def test_mute_closes_turn():
    s, t, _ = make()
    for _ in range(25):
        await s.on_audio(SPEECH)
    await s.on_mute(True)
    await s.wait_idle()
    assert t.events[0] == {"type": "turn.user_end", "reason": "mute"}
    assert "turn.agent_end" in t.types()


async def test_empty_transcript_returns_to_listening_silently():
    s, t, _ = make(stt=Stt(text="  "))
    await speak(s)
    await s.wait_idle()
    assert t.types() == ["turn.user_end"]
    assert s.machine.state is State.LISTENING


async def test_stt_failure_is_not_fatal():
    s, t, _ = make(stt=Stt(exc=ProviderError("500")))
    await speak(s)
    await s.wait_idle()
    assert t.errors() == [{"type": "error", "code": "stt_failed", "message": "I could not understand the audio.", "fatal": False}]
    assert s.machine.state is State.LISTENING


async def test_stt_timeout_uses_profile_value():
    s, t, _ = make(stt=Stt(delay=0.5), timeouts={"stt_s": 0.05})
    await speak(s)
    await s.wait_idle()
    assert [e["code"] for e in t.errors()] == ["stt_failed"]


async def test_responder_without_text_speaks_fallback():
    tts = Tts()
    s, t, _ = make(llm=Llm(fail_after=0), tts=tts)
    await speak(s)
    await s.wait_idle()
    assert [e["code"] for e in t.errors()] == ["responder_failed"]
    assert tts.texts == ["Sorry, I couldn't answer right now."]
    assert s.history == [{"role": "user", "content": "hi"}]
    assert s.machine.state is State.LISTENING


@pytest.mark.parametrize("pieces", [(), ("  ",)], ids=["empty", "only-spaces"])
async def test_responder_empty_answer_speaks_fallback(pieces):
    tts = Tts()
    s, t, _ = make(llm=Llm(pieces=pieces), tts=tts)
    await speak(s)
    await s.wait_idle()
    assert t.errors() == [
        {"type": "error", "code": "responder_failed", "message": "I could not generate a response.", "fatal": False}
    ]
    assert tts.texts == ["Sorry, I couldn't answer right now."]
    assert s.history == [{"role": "user", "content": "hi"}]
    assert {"type": "transcript", "role": "assistant", "text": ""} not in t.events
    assert "turn.agent_end" in t.types()
    assert s.machine.state is State.LISTENING


async def test_responder_first_token_timeout():
    s, t, _ = make(llm=Llm(hang=True), timeouts={"first_token_s": 0.05})
    await speak(s)
    await s.wait_idle()
    assert [e["code"] for e in t.errors()] == ["responder_failed"]


async def test_responder_failure_mid_stream_keeps_spoken_part():
    tts = Tts()
    s, t, _ = make(llm=Llm(pieces=("Hello. ", "rest"), fail_after=1), tts=tts)
    await speak(s)
    await s.wait_idle()
    assert tts.texts == ["Hello."]
    assert [e["code"] for e in t.errors()] == ["responder_failed"]
    assert s.history[-1] == {"role": "assistant", "content": "Hello."}


async def test_tts_failure_still_sends_transcript():
    s, t, _ = make(tts=Tts(fail=True))
    await speak(s)
    await s.wait_idle()
    assert [e["code"] for e in t.errors()] == ["tts_failed"]
    assert {"type": "transcript", "role": "assistant", "text": "Hello. How are you?"} in t.events
    assert t.audio() == []
    assert s.machine.state is State.LISTENING


async def test_close_cancels_running_turn():
    s, _, _ = make(llm=Llm(hang=True))
    await speak(s)
    await asyncio.sleep(0.01)
    await s.close()
    assert s.machine.state is State.ENDED
    await speak(s)
    await s.wait_idle()


class OddTts(Tts):
    """Generates audio that is not a multiple of 20 ms (1000 bytes = 1 frame and 360 bytes of remainder)."""

    async def synthesize(self, text):
        self.texts.append(text)
        yield b"\x05" * 1000


async def test_padded_last_frame_is_the_last_audio():
    s, t, _ = make(tts=OddTts())
    await speak(s)
    await s.wait_idle()
    audio = t.audio()
    assert all(len(f) == 640 for f in audio)
    assert len(audio) == 4
    assert audio[-1] == b"\x05" * 80 + b"\x00" * 560
    assert t.events[-2:] == [audio[-1], {"type": "turn.agent_end"}]
    assert t.said() == ["Hello. How are you?"]


class BrokenTts(Tts):
    async def synthesize(self, text):
        self.texts.append(text)
        yield b"\x05" * 1000
        raise RuntimeError("bug")


async def test_unexpected_error_while_speaking_ends_turn_and_waits_playback():
    s, t, sleeps = make(tts=BrokenTts())
    await speak(s)
    await s.wait_idle()
    types = t.types()
    assert "turn.agent_end" in types
    assert types.index("turn.agent_end") > max(i for i, k in enumerate(types) if k == "audio")
    assert [e["code"] for e in t.errors()] == ["internal"]
    assert t.errors()[0]["fatal"] is False
    assert len(sleeps.calls) == 1
    assert s.machine.state is State.LISTENING


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class GapTts(Tts):
    """1 s of audio per sentence; before the second sentence the clock advances 1.5 s (the watch has already played the first)."""

    def __init__(self, clock: FakeClock) -> None:
        super().__init__(ms_per_call=1000)
        self.clock = clock

    async def synthesize(self, text):
        if self.texts:
            self.clock.now += 1.5
        async for chunk in super().synthesize(text):
            yield chunk


async def test_playback_wait_accounts_for_gaps_between_sentences():
    clock = FakeClock()
    sleeps = Sleeps()
    transport = FakeTransport()
    profile = fake_spec(speech={"prepare": False})
    s = CallSession(
        profile, ProviderSet(Stt(), Llm(), GapTts(clock)), ByteVad(), transport, sleep=sleeps, clock=clock
    )
    await speak(s)
    await s.wait_idle()
    # Sentence 1 plays from 0 to 1 s; sentence 2 arrives at 1.5 s and plays until 2.5 s. At the end, the clock is at 1.5 s.
    assert len(transport.audio()) == 100
    assert clock.now == 1.5
    assert sleeps.calls == [pytest.approx(1.0 + 0.2, abs=1e-6)]
    assert s.machine.state is State.LISTENING


async def test_session_defaults_to_auto_turn_end():
    s, _, _ = make()
    assert s.machine.turn_end == "auto"


async def test_manual_call_ends_turn_only_on_mute():
    stt = Stt()
    s, t, _ = make(stt=stt, turn_end="manual")
    await speak(s, speech_frames=25, silence_frames=500)
    await s.wait_idle()
    assert t.events == [] and stt.calls == 0
    await s.on_mute(True)
    await s.wait_idle()
    assert t.events[0] == {"type": "turn.user_end", "reason": "mute"}
    assert "turn.agent_end" in t.types() and stt.calls == 1


class Recorded:
    def __init__(self) -> None:
        self.rows: list[tuple] = []

    async def __call__(self, role, text, error) -> None:
        self.rows.append((role, text, error))


def recorded(**kw):
    rec = Recorded()
    s, t, _ = make(**kw)
    s._record = rec
    return s, t, rec


async def test_each_turn_is_recorded_user_then_agent():
    s, _, rec = recorded()
    await speak(s)
    await s.wait_idle()
    await speak(s)
    await s.wait_idle()
    assert rec.rows == [("user", "hi", None), ("agent", "Hello. How are you?", None)] * 2


async def test_stt_failure_is_recorded_without_text():
    s, _, rec = recorded(stt=Stt(exc=ProviderError("down")))
    await speak(s)
    await s.wait_idle()
    assert rec.rows == [("user", None, "stt_failed")]


async def test_blank_transcript_records_nothing():
    s, _, rec = recorded(stt=Stt(text="  "))
    await speak(s)
    await s.wait_idle()
    assert rec.rows == []


async def test_responder_failure_is_recorded_with_what_was_said():
    s, _, rec = recorded(llm=Llm(fail_after=1))
    await speak(s)
    await s.wait_idle()
    assert rec.rows == [("user", "hi", None), ("agent", "Hello.", "responder_failed")]


async def test_empty_response_is_recorded_as_a_failure():
    s, _, rec = recorded(llm=Llm(pieces=()))
    await speak(s)
    await s.wait_idle()
    assert rec.rows == [("user", "hi", None), ("agent", None, "responder_failed")]


async def test_tts_failure_keeps_the_answer_text():
    s, _, rec = recorded(tts=Tts(fail=True))
    await speak(s)
    await s.wait_idle()
    assert rec.rows == [("user", "hi", None), ("agent", "Hello. How are you?", "tts_failed")]


class SlowLlm:
    """Waits `first_delay` before the first piece and `pause` before each piece listed in `pause_before`."""

    def __init__(self, pieces, first_delay=0.0, pause=0.0, pause_before=()):
        self.pieces, self.first_delay, self.pause, self.pause_before = pieces, first_delay, pause, set(pause_before)

    async def respond(self, messages):
        await asyncio.sleep(self.first_delay)
        for i, piece in enumerate(self.pieces):
            if i in self.pause_before:
                await asyncio.sleep(self.pause)
            yield piece


async def test_voice_preparation_is_on_by_default_and_joins_short_sentences():
    tts = Tts()
    s, t, _ = make(tts=tts, speech={})
    await speak(s)
    await s.wait_idle()
    assert tts.texts == ["Hello, How are you?"]
    # The history keeps what the responder wrote.
    assert t.said() == ["Hello. How are you?"]


async def test_filler_when_the_first_text_is_late():
    tts = Tts()
    llm = SlowLlm(["All good here, the servers are up. "], first_delay=0.2)
    s, t, _ = make(llm=llm, tts=tts, speech={}, filler={"after_s": 0.05, "text": "Just a moment, I'll get right back to you."})
    await speak(s)
    await s.wait_idle()
    assert tts.texts == ["Just a moment, I'll get right back to you.", "All good here, the servers are up."]
    assert t.said() == ["All good here, the servers are up."]   # the filler is not history


async def test_no_filler_when_the_text_is_on_time_or_unset():
    tts = Tts()
    s, _, _ = make(tts=tts, speech={}, filler={"after_s": 5, "text": "Just a moment."})
    await speak(s)
    await s.wait_idle()
    assert tts.texts == ["Hello, How are you?"]
    tts2 = Tts()
    s2, _, _ = make(llm=SlowLlm(["All good here, go ahead. "], first_delay=0.1), tts=tts2, speech={})
    await speak(s2)
    await s2.wait_idle()
    assert tts2.texts == ["All good here, go ahead."]


async def test_a_pause_mid_answer_releases_the_held_sentence():
    tts = Tts()
    llm = SlowLlm(["I'll ask someone to look into this now. Be", " back.", " Done, I created the new task on the board."],
                  pause=0.5, pause_before=[2])
    s, _, _ = make(llm=llm, tts=tts, speech={"idle_flush_ms": 100})
    await speak(s)
    await s.wait_idle()
    # "Be back." goes during the pause instead of waiting for (and joining) the next sentence.
    assert tts.texts == ["I'll ask someone to look into this now.", "Be back.", "Done, I created the new task on the board."]


# ---------- the assistant transcript does not wait for the voice ----------


class SlowTts(Tts):
    """Takes `delay` seconds before the audio of each sentence (`delays` sets one per sentence, in order)."""

    def __init__(self, delay=0.2, delays=None, **kw):
        super().__init__(**kw)
        self.delays = list(delays) if delays is not None else None
        self.delay = delay
        self.log: list[str] = []

    async def synthesize(self, text):
        self.log.append(f"start {text}")
        await asyncio.sleep(self.delays.pop(0) if self.delays else self.delay)
        async for chunk in super().synthesize(text):
            yield chunk
        self.log.append(f"end {text}")


class SlowBrokenTts(Tts):
    """Some audio after a delay, then a bug."""

    async def synthesize(self, text):
        self.texts.append(text)
        await asyncio.sleep(0.1)
        yield b"\x05" * 1000
        raise RuntimeError("bug")


def user_said_at(t: FakeTransport) -> float:
    return t.at[t.events.index({"type": "transcript", "role": "user", "text": "hi"})]


async def test_assistant_transcript_does_not_wait_for_the_voice():
    tts = SlowTts(delay=0.2)
    s, t, rec = recorded(tts=tts)
    await speak(s)
    await s.wait_idle()
    assert t.said() == ["Hello. How are you?"]
    assert t.index("assistant") < t.index("audio", last=True) < t.index("turn.agent_end")
    t0 = user_said_at(t)
    assert t.at[t.index("assistant")] - t0 < 0.1          # the responder is instant
    assert t.at[t.index("turn.agent_end")] - t0 >= 0.4    # two sentences of 0.2 s of synthesis
    assert tts.texts == ["Hello.", "How are you?"]
    assert t.types()[-1] == "turn.agent_end"
    assert rec.rows == [("user", "hi", None), ("agent", "Hello. How are you?", None)]
    assert s.history[-1] == {"role": "assistant", "content": "Hello. How are you?"}
    assert s.machine.state is State.LISTENING


async def test_assistant_transcript_arrives_when_the_responder_ends():
    llm = SlowLlm(["Hello. ", "How are you?"], pause=0.15, pause_before=[1])
    s, t, _ = make(llm=llm, tts=SlowTts(delay=0.4))
    await speak(s)
    await s.wait_idle()
    t0 = user_said_at(t)
    announced = t.at[t.index("assistant")] - t0
    assert 0.1 <= announced < 0.35   # right after the responder's 0.15 s, not after the voice's 0.8 s
    assert t.at[t.index("turn.agent_end")] - t0 >= 0.8
    assert t.index("assistant") < t.index("audio", last=True)


async def test_sentences_are_spoken_one_at_a_time_in_order():
    llm = Llm(pieces=("One is here. ", "Two is here. ", "Three is here."))
    tts = SlowTts(delays=[0.15, 0.0, 0.05])
    s, t, _ = make(llm=llm, tts=tts)
    await speak(s)
    await s.wait_idle()
    assert tts.log == [
        "start One is here.", "end One is here.",
        "start Two is here.", "end Two is here.",
        "start Three is here.", "end Three is here.",
    ]
    assert t.said() == ["One is here. Two is here. Three is here."]


async def test_mid_answer_error_announces_what_was_said_once_speaking_stops():
    tts = SlowTts(delay=0.1)
    s, t, rec = recorded(llm=Llm(pieces=("Hello. ", "rest"), fail_after=1), tts=tts)
    await speak(s)
    await s.wait_idle()
    assert tts.texts == ["Hello."]
    assert t.said() == ["Hello."]
    assert t.index("audio", last=True) < t.index("error") < t.index("assistant") < t.index("turn.agent_end")
    assert [e["code"] for e in t.errors()] == ["responder_failed"]
    assert rec.rows == [("user", "hi", None), ("agent", "Hello.", "responder_failed")]


async def test_empty_answer_with_a_slow_voice_speaks_the_fallback_only():
    tts = SlowTts(delay=0.1)
    s, t, rec = recorded(llm=Llm(pieces=()), tts=tts)
    await speak(s)
    await s.wait_idle()
    assert tts.texts == ["Sorry, I couldn't answer right now."]
    assert t.said() == []
    assert t.index("error") < t.index("audio") and t.types()[-1] == "turn.agent_end"
    assert rec.rows == [("user", "hi", None), ("agent", None, "responder_failed")]


async def test_tts_failure_with_a_slow_responder_still_sends_the_transcript():
    llm = SlowLlm(["Hello. ", "How are you?"], pause=0.1, pause_before=[1])
    s, t, rec = recorded(llm=llm, tts=Tts(fail=True))
    await speak(s)
    await s.wait_idle()
    assert [e["code"] for e in t.errors()] == ["tts_failed"]
    assert t.said() == ["Hello. How are you?"]
    assert t.audio() == []
    assert rec.rows == [("user", "hi", None), ("agent", "Hello. How are you?", "tts_failed")]


async def test_voice_crash_mid_answer_stops_reading_without_a_transcript():
    llm = SlowLlm(["Hello. ", "How are you?"], pause=0.3, pause_before=[1])
    s, t, rec = recorded(llm=llm, tts=SlowBrokenTts())
    await speak(s)
    await s.wait_idle()
    assert [e["code"] for e in t.errors()] == ["internal"]
    assert t.said() == []
    assert t.index("audio", last=True) < t.index("turn.agent_end")
    assert rec.rows == [("user", "hi", None)]
    assert s.history == [{"role": "user", "content": "hi"}]
    assert s.machine.state is State.LISTENING


async def test_voice_crash_after_the_text_was_complete_keeps_the_sent_transcript():
    # Accepted: the transcript already went out; the turn still ends with error{internal} and is not recorded.
    s, t, rec = recorded(tts=SlowBrokenTts())
    await speak(s)
    await s.wait_idle()
    assert t.said() == ["Hello. How are you?"]
    assert [e["code"] for e in t.errors()] == ["internal"]
    assert t.index("assistant") < t.index("error")
    assert "turn.agent_end" in t.types()
    assert rec.rows == [("user", "hi", None)]
    assert s.history == [{"role": "user", "content": "hi"}]
    assert s.machine.state is State.LISTENING


def leftover_tasks() -> list[asyncio.Task]:
    return [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]


async def test_close_while_the_voice_speaks_stops_it():
    tts = SlowTts(delay=5)
    s, t, rec = recorded(tts=tts)
    await speak(s)
    await asyncio.sleep(0.05)
    await s.close()
    assert s.machine.state is State.ENDED
    assert leftover_tasks() == []
    assert tts.texts == [] and t.audio() == []
    assert t.said() == ["Hello. How are you?"]   # the text was complete before the voice
    assert rec.rows == [("user", "hi", None)]


async def test_close_while_reading_the_responder_stops_both():
    s, t, _ = make(llm=Llm(hang=True))
    await speak(s)
    await asyncio.sleep(0.01)
    await s.close()
    assert leftover_tasks() == []
    assert t.said() == []


async def test_short_sentence_still_joins_while_the_voice_speaks():
    # The responder pauses (0.2 s, over the 0.1 s idle flush) while the first sentence is still being spoken
    # (0.4 s): the idle flush counts only once the voice is silent, so the held "Be back." is not released early
    # and joins the next sentence.
    tts = SlowTts(delay=0.4)
    llm = SlowLlm(["I'll ask someone to look into this now. Be", " back.", " Done, I created the new task on the board."],
                  pause=0.2, pause_before=[2])
    s, _, _ = make(llm=llm, tts=tts, speech={"idle_flush_ms": 100})
    await speak(s)
    await s.wait_idle()
    assert tts.texts == ["I'll ask someone to look into this now.", "Be back, Done, I created the new task on the board."]
