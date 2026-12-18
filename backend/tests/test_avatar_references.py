from app import avatar_knowledge as knowledge
from app.avatar_knowledge import Document, retrieve


def test_new_topic_and_missing_answer_do_not_reuse_the_last_file():
    files = [
        Document(name="parking", text="The parking area is open all night."),
        Document(name="reception", text="The reception closes at nine."),
    ]
    assert [r["name"] for r in retrieve(files, "Where is the reception?", "Where is parking?")] == [
        "reception"
    ]
    assert not retrieve(files, "What is the wifi password?", "Where is parking?")
    assert not retrieve(files, "Gdzie jest basen?", "Parking")
    assert retrieve(files, "And the price?", "Parking")[0]["name"] == "parking"
    assert retrieve(files, "When does it close?", "Reception")[0]["name"] == "reception"


def test_short_followup_ranks_the_right_price_and_matches_accents():
    files = [
        Document(name="basen", text="Cena 50 zł."),
        Document(name="śniadanie", text="Cena 30 zł."),
    ]
    assert retrieve(files, "A cena?", "sniadanie")[0]["name"] == "śniadanie"
    assert retrieve(files, "Czy jest tu może jakiś basen?", "śniadanie")[0]["name"] == "basen"


def test_reference_cache_respects_current_session_and_document_edits(monkeypatch):
    index = knowledge.ReferenceIndex()
    monkeypatch.setattr(knowledge, "_index", index)
    docs = [Document(name="private.txt", text="Hotel opens at eight")]
    for scope in ("alice", "bob"):
        before = index.entry
        assert retrieve(docs, "hotel", scope=scope)
        first = index.entry
        assert first is not before
        assert retrieve(docs, "opens", scope=scope)
        assert index.entry is first
        assert "private.txt" not in repr(first) and "Hotel" not in repr(first)
    docs[0].text = "Pool opens at eight"
    assert not retrieve(docs, "hotel", scope="bob")
    docs[0].name = "hotel.txt"
    assert retrieve(docs, "hotel", scope="bob") == [docs[0].model_dump()]
    assert not retrieve([], "hotel", scope="bob")
