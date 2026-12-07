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


def test_repromotes_on_rerun_and_keeps_first_original_as_previous(tmp_path: Path):
    """previous 既存時も昇格する（previous は初回原本を保持）。"""
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    prev = tmp_path / "img_m-raw_data.previous.json"
    _write(plain, [{"text": "current"}])
    _write(pre, [{"text": "new"}])
    _write(prev, [{"text": "old"}])

    result = promote_preprocessed_raw(plain, pre)

    assert result == plain
    assert json.loads(plain.read_text()) == [{"text": "new"}]  # 再実行でも昇格される
    assert json.loads(prev.read_text()) == [{"text": "old"}]  # previous は初回原本のまま
    assert not pre.exists()  # 昇格で移動される


def test_rerun_scenario_promotes_latest_preprocessed_and_keeps_first_original(tmp_path: Path):
    """CLI 再実行シナリオ: 2 回目の promote でも前処理済み raw が昇格される。

    1 回目: plain=orig1, pre=pre1 -> 昇格 -> plain=pre1, previous=orig1
    2 回目: _run_ocr が plain を orig2 に上書き、_preprocess_and_retry が pre を
            pre2 に更新 -> 昇格 -> plain=pre2, previous=orig1（初回原本のまま）
    """
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    prev = tmp_path / "img_m-raw_data.previous.json"

    # 1 回目の処理
    _write(plain, [{"text": "orig1"}])
    _write(pre, [{"text": "pre1"}])
    assert promote_preprocessed_raw(plain, pre) == plain
    assert json.loads(plain.read_text()) == [{"text": "pre1"}]
    assert json.loads(prev.read_text()) == [{"text": "orig1"}]

    # 2 回目の処理（CLI 再実行）
    _write(plain, [{"text": "orig2"}])  # _run_ocr による前処理なし raw の上書き
    _write(pre, [{"text": "pre2"}])  # _preprocess_and_retry による前処理済み raw の更新
    assert promote_preprocessed_raw(plain, pre) == plain
    assert json.loads(plain.read_text()) == [{"text": "pre2"}]  # 昇格される
    assert json.loads(prev.read_text()) == [{"text": "orig1"}]  # 初回原本のまま


def test_rerun_keeps_plain_on_replace_failure(tmp_path: Path, monkeypatch):
    """再実行経路: os.replace 失敗時も plain は無傷（previous も保持）。"""
    plain = tmp_path / "img_m-raw_data.json"
    pre = tmp_path / "img_m-raw_data.preprocessed.json"
    prev = tmp_path / "img_m-raw_data.previous.json"
    _write(plain, [{"text": "current"}])
    _write(pre, [{"text": "new"}])
    _write(prev, [{"text": "old"}])

    def failing_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr("app.raw_switch.os.replace", failing_replace)

    with pytest.raises(OSError):
        promote_preprocessed_raw(plain, pre)

    assert json.loads(plain.read_text()) == [{"text": "current"}]  # 無傷
    assert json.loads(prev.read_text()) == [{"text": "old"}]  # 保持される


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
