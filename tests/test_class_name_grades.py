"""Pre-primary class names from the client list must not be rewritten as Grade N."""

from app.services.placement import (
    canonical_class_name,
    next_pre_primary_class,
    parse_grade,
    pre_primary_stage,
    school_grade,
)


def test_numbered_grades_stay_grades():
    assert parse_grade("Grade 1") == 1
    assert parse_grade("10") == 10
    assert canonical_class_name("V") == "Grade 5"


def test_pre_primary_promotes_one_step_to_grade_1():
    assert pre_primary_stage("Playhome") == "Pre-KG"
    assert pre_primary_stage("KG 1") == "LKG"
    assert pre_primary_stage("KG 2") == "UKG"
    assert next_pre_primary_class("Pre-KG") == "LKG"
    assert next_pre_primary_class("LKG") == "UKG"
    assert next_pre_primary_class("UKG") == "Grade 1"
    assert next_pre_primary_class("Grade 5") is None


def test_pre_primary_names_are_not_grades():
    for name in ("Playhome", "PKG", "KG 1", "KG 2", "LKG", "UKG"):
        assert parse_grade(name) is None, name
        assert school_grade(name) == 0, name
        assert canonical_class_name(name) == name
