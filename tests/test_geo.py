import pytest

from pipeline.geo import snap_to_h3, point_in_geometry, extract_place_candidates


def test_snap_to_h3_returns_r8_and_r7():
    r8, r7 = snap_to_h3(6.5244, 3.3792)
    assert isinstance(r8, str) and r8
    assert isinstance(r7, str) and r7
    assert r8 != r7


def test_snap_to_h3_rejects_out_of_range():
    for lat, lon in [(91.0, 0.0), (0.0, 181.0), (None, 0.0), (0.0, None)]:
        with pytest.raises(ValueError):
            snap_to_h3(lat, lon)


def test_point_in_geometry_square():
    geom = {"type": "Polygon",
            "coordinates": [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]]}
    assert point_in_geometry(5, 5, geom) is True
    assert point_in_geometry(15, 5, geom) is False
    assert point_in_geometry(-1, 5, geom) is False


def test_point_in_geometry_respects_hole():
    geom = {"type": "Polygon",
            "coordinates": [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]],
                            [[4, 4], [6, 4], [6, 6], [4, 6], [4, 4]]]}
    assert point_in_geometry(5, 5, geom) is False
    assert point_in_geometry(1, 1, geom) is True


def test_point_in_geometry_multipolygon():
    geom = {"type": "MultiPolygon",
            "coordinates": [
                [[[0, 0], [5, 0], [5, 5], [0, 5], [0, 0]]],
                [[[10, 0], [15, 0], [15, 5], [10, 5], [10, 0]]],
            ]}
    assert point_in_geometry(2, 2, geom) is True
    assert point_in_geometry(12, 2, geom) is True
    assert point_in_geometry(7, 2, geom) is False


def test_point_in_geometry_unsupported_type():
    geom = {"type": "Point", "coordinates": [0, 0]}
    assert point_in_geometry(0, 0, geom) is False


def test_extract_place_candidates_basic():
    result = extract_place_candidates("Fire on Main Street near Lekki.")
    assert result == ["Fire", "Main Street", "Lekki"]


def test_extract_place_candidates_respects_stopwords():
    result = extract_place_candidates("The Fire is on Monday near Lagos")
    assert result == ["Fire", "Lagos"]


def test_extract_place_candidates_empty():
    assert extract_place_candidates("") == []
    assert extract_place_candidates(None) == []
