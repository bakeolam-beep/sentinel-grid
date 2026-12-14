from pipeline.classify import classify


def test_classify_fire():
    assert classify("Large fire at Lekki market") == ("fire", 0.5)


def test_classify_accident():
    assert classify("Multiple car crash on the expressway") == ("accident", 0.5)


def test_classify_multiple_matches():
    assert classify("Fire and heavy smoke reported") == ("fire", 0.6)


def test_classify_no_match():
    assert classify("Something happened here") == ("other", 0.0)


def test_classify_empty():
    assert classify("") == ("other", 0.0)


def test_classify_unknown_language_falls_back():
    assert classify("fire", language="xx") == ("fire", 0.5)


def test_classify_word_boundary():
    assert classify("fireman") == ("other", 0.0)
    assert classify("the fire") == ("fire", 0.5)


def test_classify_phrase_match():
    assert classify("There was a power cut on the street") == ("utility", 0.5)

