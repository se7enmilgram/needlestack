"""Strict for what you send, tolerant for what you receive - so minor versions don't break consumers."""
import copy

import pytest

import needlestack.contracts as vc

E = vc.examples("event")


def test_extra_field_strict_rejects_tolerant_accepts():
    ev = copy.deepcopy(E["play.started"])
    ev["data"]["added_in_v1_1"] = True
    assert not vc.is_valid("event", ev)
    assert vc.is_valid("event", ev, "tolerant")


def test_new_open_enum_value_is_tolerated():
    ev = copy.deepcopy(E["track.identified.local"])
    ev["data"]["method"] = "acoustid-lookup"
    assert not vc.is_valid("event", ev)
    assert vc.is_valid("event", ev, "tolerant")


def test_closed_enum_stays_closed_when_tolerant():
    ev = copy.deepcopy(E["play.ended"])
    ev["data"]["quality"] = "great"
    assert not vc.is_valid("event", ev, "tolerant")


def test_required_fields_still_required_when_tolerant():
    ev = copy.deepcopy(E["play.started"])
    del ev["data"]["play_id"]
    assert not vc.is_valid("event", ev, "tolerant")


def test_unknown_event_type_is_skipped_not_fatal():
    ev = dict(E["play.started"], type="turntable.dusted", data={"anything": 1})
    assert vc.receive_event(ev) is None


def test_broken_envelope_is_fatal_even_when_tolerant():
    with pytest.raises(vc.ContractError):
        vc.receive_event({"type": "play.started"})


def test_tolerant_catalog_accepts_new_album_field():
    cat = copy.deepcopy(vc.examples("catalog")["small"])
    cat["albums"][0]["condition"] = "VG+"
    assert not vc.is_valid("catalog", cat) and vc.is_valid("catalog", cat, "tolerant")
