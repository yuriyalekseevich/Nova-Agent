from nova_agent.services.notes.query import parse_notes_request


def test_parse_list_notes_about_topic() -> None:
    request = parse_notes_request("do i have notes about atomic habits book?")

    assert request is not None
    assert request.delete is False
    assert request.query.casefold() == "atomic habits"


def test_parse_delete_notes_about_topic() -> None:
    request = parse_notes_request(
        "if you see any notes about atomic habits - remove them"
    )

    assert request is not None
    assert request.delete is True
    assert "atomic" in request.query.casefold()
    assert "remove" not in request.query.casefold()


def test_parse_ignores_non_notes_messages() -> None:
    assert parse_notes_request("delete Danylo's Birthday from calendar") is None
    assert parse_notes_request("hello there") is None


def test_parse_ignores_create_note_phrasing() -> None:
    assert parse_notes_request("add new note to buy flowers for wife") is None
    assert parse_notes_request("create a note about dry cleaning") is None
