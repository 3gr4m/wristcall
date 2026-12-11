from wristcall.speech import SpeechPrep, clean


def run(text: str, step: int = 7, **kw) -> list[str]:
    """Feeds `text` in arbitrary pieces, like a streaming responder, and returns what goes to the TTS."""
    p = SpeechPrep(**kw)
    out: list[str] = []
    for i in range(0, len(text), step):
        out += p.push(text[i : i + step])
    return out + p.flush()


def test_first_sentence_goes_out_alone_and_short_ones_join_a_neighbour():
    text = '"Car" migrated, active, due on December 31st. Next: "Move Little Tomato", due on December 31st. Migrate, finished or drop? '
    assert run(text) == [
        "Car migrated, active, due on December 31st.",
        "Next, Move Little Tomato, due on December 31st, Migrate, finished or drop?",
    ]


def test_short_first_sentence_waits_for_the_next():
    assert run("Migrating. I'll create it on the new board with both items. ") == ["Migrating, I'll create it on the new board with both items."]


def test_a_single_short_answer_is_still_said():
    assert run("Done, good night!") == ["Done, good night!"]


def test_fragments_without_letters_are_dropped():
    assert run('Done… "." ') == ["Done."]
    assert run('All good here, go ahead. "') == ["All good here, go ahead."]
    assert run("...") == []


def test_glued_sentences_split_without_a_space():
    assert run("Let me check that for you now.All the daemons are up today.") == [
        "Let me check that for you now.",
        "All the daemons are up today.",
    ]


def test_numbers_and_times_stay_whole():
    assert run("The total came to 3.5 thousand at 10:30 in the morning, as agreed.") == [
        "The total came to 3.5 thousand at 10:30 in the morning, as agreed."
    ]


def test_idle_releases_the_held_and_the_complete_sentence():
    p = SpeechPrep()
    assert p.push("I'll ask someone to look into this now. Be") == ["I'll ask someone to look into this now."]
    assert p.push(" back.") == []        # "Be back." complete but short: held for a neighbour
    assert p.idle() == ["Be back."]      # the responder paused (a tool call): it goes now
    assert p.push(" Done, I created the new task on your board. ") == []
    assert p.flush() == ["Done, I created the new task on your board."]


def test_idle_keeps_an_incomplete_sentence():
    p = SpeechPrep()
    p.push("This one has not yet finished")
    assert p.idle() == []
    assert p.push(" reaching the end of the sentence. ") == ["This one has not yet finished reaching the end of the sentence."]
    assert p.flush() == []


def test_joining_can_be_turned_off():
    assert run("Done. Finished. ", short_words=0) == ["Done.", "Finished."]


def test_clean_is_idempotent():
    text = 'Next: "Car"... ok.End'
    assert clean(clean(text)) == clean(text) == "Next, Car. ok. End"
