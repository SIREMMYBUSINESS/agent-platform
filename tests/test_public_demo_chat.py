from app.services.public_demo_chat import ScriptedReplyProvider


def test_scripted_demo_reply_is_explicit_and_does_not_claim_live_actions():
    result = ScriptedReplyProvider().reply([], "Can you book an appointment and tell me the price?")
    assert result.reply_source == "scripted"
    assert "does not" in result.body
    assert "bookings" in result.body
    assert "prices" in result.body


def test_scripted_demo_reply_explains_illustrative_workflow_only():
    result = ScriptedReplyProvider().reply([], "How does lead follow-up work?")
    assert result.reply_source == "scripted"
    assert "No real lead" in result.body
