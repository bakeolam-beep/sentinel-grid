from pipeline.language import detect


def test_detect_english():
    assert detect("Large fire on Main Street") == "en"


def test_detect_spanish():
    assert detect("Gran incendio en la calle principal") == "es"


def test_detect_french():
    assert detect("Grand incendie dans la rue principale") == "fr"


def test_detect_portuguese():
    assert detect("Grande incêndio na rua principal") == "pt"


def test_detect_arabic():
    assert detect("حريق كبير في الشارع الرئيسي") == "ar"


def test_detect_empty():
    assert detect("") == "und"


def test_detect_ambiguous():
    assert detect("one two three") == "und"


def test_detect_mixed_scripts():
    assert detect("Large fire on Main Street مع حريق") == "ar"
