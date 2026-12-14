from pipeline.classify import classify


def _basis_asserts(basis, category, confidence):
    assert isinstance(basis, dict)
    assert basis["winner"] == category
    assert basis["confidence"] == confidence
    assert basis["rules_version"] == "v1"


def test_classify_fire():
    category, confidence, basis = classify("Large fire at Lekki market")
    assert (category, confidence) == ("fire", 0.5)
    _basis_asserts(basis, category, confidence)


def test_classify_accident():
    category, confidence, basis = classify("Multiple car crash on the expressway")
    assert (category, confidence) == ("accident", 0.5)
    _basis_asserts(basis, category, confidence)


def test_classify_multiple_matches():
    category, confidence, basis = classify("Fire and heavy smoke reported")
    assert (category, confidence) == ("fire", 0.6)
    _basis_asserts(basis, category, confidence)
    assert basis["counts"]["fire"] == 2


def test_classify_no_match():
    category, confidence, basis = classify("Something happened here")
    assert (category, confidence) == ("other", 0.0)
    _basis_asserts(basis, category, confidence)
    assert basis["ambiguous"] is False
    assert basis["runner_up"] is None


def test_classify_empty():
    category, confidence, basis = classify("")
    assert (category, confidence) == ("other", 0.0)
    _basis_asserts(basis, category, confidence)
    assert basis["ambiguous"] is False
    assert basis["runner_up"] is None


def test_classify_unknown_language_falls_back():
    category, confidence, basis = classify("fire", language="xx")
    assert (category, confidence) == ("fire", 0.5)
    _basis_asserts(basis, category, confidence)


def test_classify_word_boundary():
    category, confidence, basis = classify("fireman")
    assert (category, confidence) == ("other", 0.0)
    _basis_asserts(basis, category, confidence)
    assert basis["ambiguous"] is False
    assert basis["runner_up"] is None
    category, confidence, basis = classify("the fire")
    assert (category, confidence) == ("fire", 0.5)
    _basis_asserts(basis, category, confidence)


def test_classify_phrase_match():
    category, confidence, basis = classify("There was a power cut on the street")
    assert (category, confidence) == ("utility", 0.5)
    _basis_asserts(basis, category, confidence)


def test_classify_basis_records_runner_up():
    category, confidence, basis = classify("fire near a car crash")
    assert category == "fire"
    assert basis["counts"]["fire"] == 1
    assert basis["counts"]["accident"] == 1
    assert basis["runner_up"] == "accident"
    assert basis["ambiguous"] is True


def test_classify_unknown_language_basis_uses_en():
    category, confidence, basis = classify("fire", language="xx")
    assert basis["language_used"] == "en"


def test_classify_spanish_fire():
    category, confidence, basis = classify("Gran incendio en el mercado", "es")
    assert (category, confidence) == ("fire", 0.5)
    _basis_asserts(basis, category, confidence)


def test_classify_spanish_uses_es_rules():
    assert classify("fuego", "es")[:2] == ("fire", 0.5)
    assert classify("fuego", "en")[:2] == ("other", 0.0)


def test_classify_spanish_unknown_language_fallback_changes_behavior():
    assert classify("fuego", "xx")[:2] == ("other", 0.0)
    assert classify("fuego", "es")[:2] == ("fire", 0.5)
