from rolit.memory import ContextBuilder, Event, Fact, Summary, group_turns


def ev(seq, type, text):
    return Event(seq, type, {"text": text}, f"op{seq}", 0.0)


def conversation(n):
    out = []
    for i in range(n):
        out += [
            ev(2 * i + 1, "user_message", f"question {i} " + "x" * 40),
            ev(2 * i + 2, "assistant_message", f"answer {i} " + "y" * 40),
        ]
    return out


def test_incomplete_trailing_turn_is_excluded():
    events = conversation(1) + [ev(3, "user_message", "pending")]
    ctx = ContextBuilder(10_000).build(events, {})
    assert len(ctx.turns) == 1


def test_budget_drops_oldest_but_keeps_verified_facts_and_originals():
    events = conversation(6)
    facts = {"serial": Fact("ABC", ("a1",), True), "guess": Fact("?", (), False)}
    ctx = ContextBuilder(token_budget=60).build(events, facts)
    assert ctx.dropped_turns > 0 and len(events) == 12  # originals untouched
    text = " ".join(m["content"] for m in ctx.messages)
    assert "serial: ABC" in text and "guess" not in text  # unverified facts are not injected
    assert "question 5" in text and "question 0" not in text
    assert ctx.tokens <= 60


def test_summarizer_produces_separate_new_summary():
    seen = {}

    def summarize(older, prior):
        seen["n"] = len(older)
        return "summary text"

    ctx = ContextBuilder(60, summarizer=summarize).build(conversation(6), {})
    assert ctx.new_summary == Summary(1, "summary text", ctx.new_summary.covers_through_seq)
    assert seen["n"] == ctx.dropped_turns


def test_summarized_events_are_not_replayed():
    prior = Summary(1, "old", covers_through_seq=8)
    ctx = ContextBuilder(10_000).build(conversation(6), {}, prior)
    assert [t.events[0].seq for t in ctx.turns] == [9, 11]


def test_large_payload_becomes_reference():
    big = Event(1, "user_message", {"text": "z" * 100_000}, "o", 0.0)
    ctx = ContextBuilder(10**6, max_payload_tokens=100).build(
        [big, ev(2, "assistant_message", "ok")], {}
    )
    assert "omitted" in ctx.messages[0]["content"] and len(ctx.messages[0]["content"]) < 200


def test_group_turns():
    assert len(group_turns(conversation(3))) == 3
