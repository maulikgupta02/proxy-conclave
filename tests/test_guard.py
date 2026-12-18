from conclave.guard import check
from conclave.models import Mandate


def test_plain_message_allowed():
    assert check("Could you walk us through the timeline?", Mandate()).action == "allow"


def test_topic_matches_whole_words_only():
    m = Mandate(needs_approval=["price"])
    assert check("The price is negotiable", m).action == "hold"
    assert check("We appreciate the pricey coffee", m).action == "allow"


def test_special_topics():
    m = Mandate(needs_approval=["$money", "$date"])
    assert check("Budget is ₹5 lakh", m).action == "hold"
    assert check("Can we ship by next friday?", m).action == "hold"
    assert check("We ship in 3 phases", m).action == "allow"


def test_block_beats_hold():
    m = Mandate(never_disclose=["Acme"], needs_approval=["$money"])
    assert check("Acme pays $10k", m).action == "block"
