"""A call: wires the turn state machine to the providers and the transport (WebSocket)."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Protocol

from wristcall_common import protocol
from wristcall_common.agent_spec import SpeechConfig, Timeouts, VadConfig

from .audio import FRAME_BYTES_IN, SAMPLE_RATE_IN, FrameAssembler, duration_ms, frame_bytes, pcm16_to_wav
from .providers import ProviderError, ProviderSet
from .sentences import SentenceSplitter
from .speech import SpeechPrep
from .turn import State, TurnClosed, TurnMachine
from .vad import Vad

log = logging.getLogger("wristcall.session")


class CallSettings(Protocol):
    """What a call reads from its agent (wristcall_common.agent_spec.AgentSpec)."""

    language: str
    system_prompt: str
    fallback_message: str
    vad: VadConfig
    timeouts: Timeouts
    # agents.AgentSpec also has `speech` (SpeechConfig) and `filler` (FillerConfig | None); read with defaults.


# Records an utterance in the call's history: (role "user" | "agent", text or None, error or None). Never raises.
Recorder = Callable[[str, str | None, str | None], Awaitable[None]]


async def _no_record(role: str, text: str | None, error: str | None) -> None:
    pass


class Transport(Protocol):
    async def send_json(self, msg: dict[str, Any]) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...


async def _with_first_timeout(agen: AsyncIterator[str], first_timeout_s: float) -> AsyncIterator[str]:
    """Passes the stream through, requiring the first chunk to arrive within the deadline."""
    try:
        first = await asyncio.wait_for(anext(agen), first_timeout_s)
    except StopAsyncIteration:
        return
    yield first
    async for item in agen:
        yield item


class CallSession:
    def __init__(
        self,
        profile: CallSettings,
        providers: ProviderSet,
        vad: Vad,
        transport: Transport,
        *,
        playback_margin_ms: int = 200,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        turn_end: protocol.TurnEnd = "auto",
        record: Recorder = _no_record,
    ) -> None:
        self.profile = profile
        self._record = record
        self.providers = providers
        self.transport = transport
        self.machine = TurnMachine(
            vad,
            silence_ms=profile.vad.silence_ms,
            min_speech_ms=profile.vad.min_speech_ms,
            max_turn_ms=profile.vad.max_turn_ms,
            pre_roll_ms=profile.vad.pre_roll_ms,
            turn_end=turn_end,
        )
        self.history: list[dict[str, str]] = []
        self._frames = FrameAssembler(FRAME_BYTES_IN)
        self._margin_s = playback_margin_ms / 1000
        self._sleep = sleep
        self._clock = clock
        self._task: asyncio.Task[None] | None = None

    # ---------- input ----------

    async def on_audio(self, data: bytes) -> None:
        if self.machine.state is not State.LISTENING:
            self._frames.reset()
            return
        for frame in self._frames.push(data):
            closed = self.machine.on_audio(frame)
            if closed:
                await self._start_agent_turn(closed)
                return

    async def on_mute(self, muted: bool) -> None:
        closed = self.machine.on_mute(muted)
        if closed:
            self._frames.reset()
            await self._start_agent_turn(closed)

    async def close(self) -> None:
        self.machine.on_end()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def wait_idle(self) -> None:
        if self._task:
            await asyncio.gather(self._task, return_exceptions=True)

    # ---------- agent turn ----------

    async def _start_agent_turn(self, closed: TurnClosed) -> None:
        await self.transport.send_json(protocol.turn_user_end(closed.reason))
        self._task = asyncio.create_task(self._agent_turn(closed.audio))

    async def _agent_turn(self, audio: bytes) -> None:
        try:
            await self._run_pipeline(audio)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("unexpected failure in the agent turn")
            await self._safe_send(protocol.error(protocol.ErrorCode.INTERNAL, "Internal error.", False))
        finally:
            self.machine.on_agent_done()

    async def _safe_send(self, msg: dict[str, Any]) -> None:
        try:
            await self.transport.send_json(msg)
        except Exception:
            log.debug("transport closed while sending %s", msg.get("type"))

    async def _run_pipeline(self, audio: bytes) -> None:
        timeouts = self.profile.timeouts
        try:
            text = await asyncio.wait_for(
                self.providers.stt.transcribe(pcm16_to_wav(audio, SAMPLE_RATE_IN), self.profile.language),
                timeouts.stt_s,
            )
        except (ProviderError, TimeoutError) as e:
            log.warning("STT failed: %s", e)
            # Error first, then back to listening: frames accepted while sending would be wiped by on_agent_done.
            await self.transport.send_json(protocol.error(protocol.ErrorCode.STT_FAILED, "I could not understand the audio.", False))
            self.machine.on_transcript("")
            await self._record("user", None, "stt_failed")
            return
        self.machine.on_transcript(text)
        if not text.strip():
            return
        await self._record("user", text, None)
        await self.transport.send_json(protocol.transcript("user", text))
        self.history.append({"role": "user", "content": text})
        messages = ([{"role": "system", "content": self.profile.system_prompt}] if self.profile.system_prompt else []) + self.history

        speaker = _Speaker(self)

        async def announce(text: str) -> None:
            await self.transport.send_json(protocol.transcript("assistant", text))

        try:
            full_text = await self._respond(messages, speaker, announce)
            error = "responder_failed" if self._responder_failed else "tts_failed" if speaker.tts_failed else None
            await self._record("agent", full_text or None, error)
            if full_text:
                self.history.append({"role": "assistant", "content": full_text})
        except Exception:
            # Unexpected failure after the audio may have started: close the turn on the watch
            # and wait for playback before propagating (_agent_turn sends error{internal}).
            # CancelledError is not an Exception: close() stays immediate.
            await speaker.abort()
            raise
        await speaker.finish()

    async def _respond(
        self, messages: list[dict[str, str]], speaker: "_Speaker", announce: Callable[[str], Awaitable[None]]
    ) -> str:
        """Generates and speaks the response; returns the text to record (empty if nothing was said).

        The responder is read on this task and the sentences are spoken in order on another one (_Voice), so reading
        does not wait for each sentence's audio. The text is complete when the responder's stream ended without an
        error, the last sentences were queued for the voice and something was written: `announce` gets it then,
        while the audio may still be on its way. When the responder fails midway, the answer is what was actually
        spoken, so it is announced only once the voice is done. An empty answer is never announced.
        """
        self._responder_failed = False
        spoken: list[str] = []
        speech = getattr(self.profile, "speech", None) or SpeechConfig()
        filler = getattr(self.profile, "filler", None)
        prep = SpeechPrep(short_words=speech.short_words) if speech.prepare else None
        splitter = SentenceSplitter()
        push = prep.push if prep else splitter.push
        idle_s = speech.idle_flush_ms / 1000 if prep and speech.idle_flush_ms else None
        responder_error: Exception | None = None
        loop = asyncio.get_running_loop()
        started = loop.time()
        has_text = filler_said = idle_done = False
        pending: asyncio.Future[str] | None = None
        voice = _Voice(speaker)
        try:
            try:
                stream = _with_first_timeout(self.providers.responder.respond(messages), self.profile.timeouts.first_token_s)
                it = aiter(stream)
                while True:
                    if pending is None:
                        pending = asyncio.ensure_future(anext(it))
                    # Waiting for the first text: the filler's deadline. Text paused mid-answer: the idle flush,
                    # counted once the voice has nothing left to say (while it speaks, holding the last sentence
                    # delays nothing, and the next text may still join it).
                    waiting: set[asyncio.Future[Any]] = {pending, voice.task}
                    silent: asyncio.Future[Any] | None = None
                    timeout: float | None = None
                    if not has_text and filler is not None and not filler_said:
                        timeout = max(0.0, started + filler.after_s - loop.time())
                    elif has_text and idle_s is not None and not idle_done:
                        if voice.busy:
                            silent = voice.silent()
                            waiting.add(silent)
                        else:
                            timeout = idle_s
                    try:
                        done, _ = await asyncio.wait(waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        if silent is not None:
                            silent.cancel()
                    if voice.task in done:
                        voice.task.result()   # the voice failed unexpectedly: stop reading, raise it
                        raise RuntimeError("the voice stopped before the answer ended")
                    if pending not in done:
                        if done:
                            continue   # the voice went silent: the idle flush's clock starts now
                        if not has_text and filler is not None and not filler_said:
                            filler_said = True
                            voice.say(filler.text)
                        elif prep is not None:
                            idle_done = True
                            for sentence in prep.idle():
                                voice.say(sentence)
                        continue
                    task, pending = pending, None
                    try:
                        piece = task.result()
                    except StopAsyncIteration:
                        break
                    spoken.append(piece)
                    if piece.strip():
                        has_text, idle_done = True, False
                    for sentence in push(piece):
                        voice.say(sentence)
            except (ProviderError, TimeoutError) as e:
                responder_error = e
                log.warning("responder failed: %s", e)
            finally:
                if pending is not None and not pending.done():
                    pending.cancel()
            if responder_error is None:
                for sentence in (prep.flush() if prep else splitter.flush()):
                    voice.say(sentence)
            full_text = "".join(spoken).strip()
            if responder_error is None and full_text:
                await announce(full_text)   # the text is complete; the voice may still be speaking it
            # An unexpected failure of the voice (not a TTS ProviderError, which only sets tts_failed) raises here.
            # When the text was already complete, its transcript stays sent while the turn ends with
            # error{internal} and is neither recorded nor added to the history (accepted trade-off).
            await voice.drain()
        except BaseException:
            await voice.stop()
            raise
        self._responder_failed = responder_error is not None or not full_text
        if not full_text:
            # Failed before the first text or ended without text (empty stream or only whitespace):
            # the user must not be left in silence.
            await self.transport.send_json(
                protocol.error(protocol.ErrorCode.RESPONDER_FAILED, "I could not generate a response.", False)
            )
            await speaker.say(self.profile.fallback_message)
        elif responder_error is not None:
            full_text = " ".join(speaker.sentences_said).strip()
            await self.transport.send_json(
                protocol.error(protocol.ErrorCode.RESPONDER_FAILED, "The response was interrupted.", False)
            )
            if full_text:
                await announce(full_text)
        await speaker.flush_audio()
        return full_text


class _Voice:
    """Speaks the queued sentences in order, one at a time, on a task of its own.

    Only text waits in the queue (an answer is a few KB); the audio is still produced and sent at the TTS's pace by
    _Speaker.say, as when the responder was read on the same task.
    """

    def __init__(self, speaker: "_Speaker") -> None:
        self._speaker = speaker
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._silent = asyncio.Event()
        self._silent.set()
        self.task = asyncio.create_task(self._run())

    @property
    def busy(self) -> bool:
        """Something queued is still being said."""
        return not self._silent.is_set()

    def say(self, sentence: str) -> None:
        self._silent.clear()
        self._queue.put_nowait(sentence)

    def silent(self) -> "asyncio.Future[Any]":
        """Done when the voice has nothing left to say."""
        return asyncio.ensure_future(self._silent.wait())

    async def _run(self) -> None:
        while (sentence := await self._queue.get()) is not None:
            await self._speaker.say(sentence)
            if self._queue.empty():
                self._silent.set()

    async def drain(self) -> None:
        """Waits until everything queued was said; raises what went wrong while saying it."""
        self._queue.put_nowait(None)
        await self.task

    async def stop(self) -> None:
        """Stops speaking now (cancellation or failure) and waits for the task to let go of the transport."""
        self.task.cancel()
        await asyncio.wait({self.task})
        if not self.task.cancelled():
            self.task.exception()   # already reported by whoever failed first; marks it retrieved


class _Speaker:
    """Sends the TTS audio in 20 ms frames and waits for playback to finish on the watch."""

    def __init__(self, session: CallSession) -> None:
        self._s = session
        rate = session.providers.tts.sample_rate
        self._rate = rate
        self._frames = FrameAssembler(frame_bytes(rate))
        self._started = False
        self.tts_failed = False
        # Moment (on the server clock) when the watch should finish playing what has already been sent.
        self._play_end = 0.0
        self.sentences_said: list[str] = []

    async def _send(self, frame: bytes) -> None:
        first = not self._started
        if first:
            self._started = True
            self._s.machine.on_agent_start()
            await self._s.transport.send_json(protocol.agent_start())
        await self._s.transport.send_bytes(frame)
        # If the frame arrives after the watch has already played everything (gap between sentences), it plays starting now.
        now = self._s._clock()
        self._play_end = max(self._play_end, now) + duration_ms(frame, self._rate) / 1000

    async def say(self, sentence: str) -> None:
        if self.tts_failed:
            return
        try:
            async with asyncio.timeout(self._s.profile.timeouts.tts_s):
                async for chunk in self._s.providers.tts.synthesize(sentence):
                    for frame in self._frames.push(chunk):
                        await self._send(frame)
        except (ProviderError, TimeoutError) as e:
            log.warning("TTS failed: %s", e)
            self.tts_failed = True
            await self._s.transport.send_json(protocol.error(protocol.ErrorCode.TTS_FAILED, "Failed to generate the voice.", False))
            return
        self.sentences_said.append(sentence)

    async def flush_audio(self) -> None:
        """Sends the rest of the audio, padded with silence up to a full frame."""
        tail = self._frames.drain()
        if tail:
            await self._send(tail)

    async def abort(self) -> None:
        """Closes the turn on the watch after an unexpected failure, without masking the original failure."""
        try:
            await self.flush_audio()
            await self.finish()
        except Exception:
            log.debug("could not close the agent turn after failure", exc_info=True)

    async def finish(self) -> None:
        """After the last frame: turn.agent_end, then wait for the watch to finish playing."""
        if not self._started:
            return
        await self._s.transport.send_json(protocol.agent_end())
        remaining_s = max(0.0, self._play_end - self._s._clock()) + self._s._margin_s
        await self._s._sleep(remaining_s)
