"""Tests for app/raw_switch.py — promote_preprocessed_raw()."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.raw_switch import promote_preprocessed_raw


def _write(path: Path, entries: list) -> None:
    path.write_text(json.dumps(entries), encoding="utf-8")


def test_promote_moves_preprocessed_to_plain_and_archives_original(tmp_path: Path):
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    _write(plain, [{"text": "original"}])
    _write(pre, [{"text": "preprocessed"}])

    result = promote_preprocessed_raw(plain, pre)

    assert result == plain
    assert json.loads(plain.read_text()) == [{"text": "preprocessed"}]
    previous = tmp_path / "img_m-raw_data.previous.json"
    assert json.loads(previous.read_text()) == [{"text": "original"}]


def test_noop_when_preprocessed_missing(tmp_path: Path):
    plain = tmp_path / "img_m-raw_data.json"
    _write(plain, [{"text": "original"}])
    missing = tmp_path / "img_m-raw_data.preprocessed.json"

    assert promote_preprocessed_raw(plain, missing) is None
    assert not (tmp_path / "img_m-raw_data.previous.json").exists()
    assert json.loads(plain.read_text()) == [{"text": "original"}]  # 不変


def test_noop_when_already_promoted(tmp_path: Path):
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    prev = tmp_path / "img_m-raw_data.previous.json"
    _write(plain, [{"text": "current"}])
    _write(pre, [{"text": "new"}])
    _write(prev, [{"text": "old"}])

    assert promote_preprocessed_raw(plain, pre) is None
    assert json.loads(plain.read_text()) == [{"text": "current"}]  # 再昇格しない


def test_rolls_back_on_promote_failure(tmp_path: Path, monkeypatch):
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    _write(plain, [{"text": "original"}])
    _write(pre, [{"text": "preprocessed"}])

    real_rename = os.rename
    calls = {"n": 0}

    def failing_rename(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            return real_rename(src, dst)  # 原本->previous は成功
        raise OSError("simulated promote failure")

    monkeypatch.setattr("app.raw_switch.os.rename", failing_rename)

    with pytest.raises(OSError):
        promote_preprocessed_raw(plain, pre)

    assert json.loads(plain.read_text()) == [{"text": "original"}]  # 巻き戻しで復元
    assert not (tmp_path / "img_m-raw_data.previous.json").exists()
