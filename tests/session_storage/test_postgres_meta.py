"""Tests for PostgresBackend meta key/value store."""

import pytest


def test_get_meta_nonexistent(db):
    assert db.get_meta("no_such_key") is None


def test_set_and_get_meta(db):
    db.set_meta("color", "blue")
    assert db.get_meta("color") == "blue"


def test_set_meta_overwrite(db):
    db.set_meta("color", "blue")
    db.set_meta("color", "red")
    assert db.get_meta("color") == "red"


def test_set_meta_empty_value(db):
    db.set_meta("key", "")
    assert db.get_meta("key") == ""


def test_set_meta_unicode(db):
    db.set_meta("greeting", "你好世界")
    assert db.get_meta("greeting") == "你好世界"
