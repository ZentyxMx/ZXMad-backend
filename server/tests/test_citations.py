from mad_api.prompts import cited_ids, normalize_citations


def test_lenticular_and_dagger_citations_become_plain_ids():
    text = "Licencias【S1†L2-L5】 y escalamiento【S3†L15-L18】; también [S4†L20]."
    assert normalize_citations(text) == "Licencias[S1] y escalamiento[S3]; también [S4]."


def test_ranges_are_expanded_and_counted():
    assert normalize_citations("secciones [S1]‑[S5]") == "secciones [S1, S2, S3, S4, S5]"
    assert normalize_citations("ver [S2-S3]") == "ver [S2, S3]"
    assert cited_ids(normalize_citations("[S1]–[S3] y 【S7†L1】")) == ["S1", "S2", "S3", "S7"]


def test_what_is_not_a_citation_is_left_alone():
    for text in ("[S5]-[S1]", "[S1]-[S90]", "【nota】", "[link](https://x.dev)", "a - b", "[S2]"):
        assert normalize_citations(text) == text


def test_the_chat_drops_citations_of_no_evidence():
    from mad_api.prompts import drop_unknown_citations

    assert drop_unknown_citations("Reejecuté el run #981. [S3]", set()) == "Reejecuté el run #981."
    assert drop_unknown_citations("Según la guía [S1, S4] y [S2].", {"S1", "S2"}) == "Según la guía [S1] y [S2]."
    # Not citations: left alone.
    assert (
        drop_unknown_citations("Marca [x] y mira [la doc](https://x.y).", set())
        == "Marca [x] y mira [la doc](https://x.y)."
    )
