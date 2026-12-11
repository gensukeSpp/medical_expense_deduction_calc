# Issue #77: 実装タスク一覧（template_history 補正の CLI 承認 UI）

## 優先順位・依存関係

```mermaid
graph LR
    T0[T0: tasks/issue_77 文書保存 + baseline 実測] --> T1[T1: app/cli_approval.py 中核 + 単体テスト]
    T1 --> T2[T2: questionary 依存 + run_cli_approval_for_image + E2E]
    T2 --> T3[T3: 単一画像処理フック processor.py + テスト]
    T2 --> T4[T4: Watcher フック watcher.py on_processed + テスト]
    T3 --> T5[T5: docs / spec 更新（任意）]
    T4 --> T5
```

**実装順序（推奨）**: T0 → T1 → T2 → T3 → T4 → T5。
コミットは各 Task 末尾に `feat #77: <説明>`（T5 のみ `docs #77: ...`）。**コミット前にユーザーへ
グループを確認すること**（ユーザーは auto-commit を好まない）。

## 実装の進め方（ハンドオーバー向け）

- **TDD サイクル**: 各 Task は Step1（失敗テスト）→ Step2（失敗確認）→ Step3（最小実装）→
  Step4（通過確認）→ Step5（コミット）の順で実施する。実装前に必ず失敗を確認すること。
- **ブランチ**: `feature/cli-approval-ui/77`（既存）。直接 `main` へ push しない。
- **テスト実行**: `.python-version`=3.11 のため plain `python` 不可。必ず `uv run pytest ...`。
- **baseline（本日実測）**: フル suite **532 passed / 0 failed**（`uv run pytest -q`、約 72 秒）。
  期待 pass 数はこの実測値を基準に、最終 = 532 + Σ(追加テスト数) = **550** を確認する。
- **決定済み（2026-12-10 ユーザー確認）**: 相談事項 Q1〜Q3 はすべて案A（推奨）で確定。
  - Q1: `questionary` を追加（案B の `input()` は不採用）。
  - Q2: 「`db.add_correction` 相当の CLI 経路」= 反映セマンティクス要件（`--input-json` にはフックしない）。
  - Q3: watchdog モードでも対話をそのまま許可。実運用は polling / `--run-once` を推奨と文書化。
  実装時に再相談は不要。
- **新規テストファイルの追跡**: `git status --short tests/test_cli_approval.py` が `??` なら
  `git add <file>`、`ignored` と表示されたら `git add -f <file>`（`.gitignore` の `test_*.py` に注意。
  実績上は `??` になり通常 add が通る想定だが、先に確認する）。
- **U+FFFD / 文字化け検証**: 日本語文書（.md）を write_file した後は必ず
  `uv run python -c "print(open('<path>',encoding='utf-8').read().count(chr(0xFFFD)))"` を実行し、
  0 になるまで `patch` で修復する。

---

## T0: tasks/issue_77 文書を保存する

本内容（plan.md / tasks.md）を保存済み。確認のみ行う。

### Step 1–4

- `tasks/issue_77/plan.md`（実装計画）と `tasks/issue_77/tasks.md`（本書）が存在することを確認。
- U+FFFD 検証:
  ```bash
  uv run python -c "print(open('tasks/issue_77/plan.md',encoding='utf-8').read().count(chr(0xFFFD)))"
  uv run python -c "print(open('tasks/issue_77/tasks.md',encoding='utf-8').read().count(chr(0xFFFD)))"
  ```
  期待出力: `0`（両方）。0 でなければ read_file で該当箇所を確認し `patch` で修復。
- 続行前に `uv run pytest -q` でフル suite baseline を実測する（本書の 532 は本日実測値。
  他 PR merge で増えていたら実測値を基準に再集計する）。

### Step 5

コミット（要確認）: `docs #77: tasks/issue_77 実装計画・実装タスク`

---

## T1: `app/cli_approval.py` 中核（run_cli_approval / _resolve_receipt_id）+ 単体テスト

**優先度: 高** — 承認 UI の中核。`run_cli_approval_for_image` は T2 で追加する（T2 の RED を守るため）。

### Step 1: 失敗テスト（新規 `tests/test_cli_approval.py`）

新規ファイルを作成する（T1 ではこの 9 テストのみ。T2 で 4 テスト追記する）:

```python
"""Issue #77: template_history 補正の CLI 承認 UI のテスト。

asker / display / service / can_prompt を注入し、対話（questionary）・実 DB・OCR を
起動せずに判定・分岐を検証する。E2E（run_cli_approval_for_image）は T2 で追加する。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.db_migrations import run_migrations

from app.cli_approval import _resolve_receipt_id, run_cli_approval

SCHEMA_PATH = "docs/schema.sql"


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """スキーマ適用済みの一時 DB ファイルを返す（tests/test_correction_proposal_service.py に倣う）。"""
    db_file = tmp_path / "test_db.sqlite3"
    run_migrations(db_file, SCHEMA_PATH)
    return db_file


def _box(y0: int, y1: int) -> list:
    """4点 box [[x,y],...]（x は 0-100、y は y0-y1 の範囲）。"""
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


def _entry(text: str, y0: int, y1: int) -> dict:
    return {"text": text, "confidence": 0.9, "box": _box(y0, y1)}


def _history() -> dict:
    return {
        "version": 2,
        "coords_corrections": {"name": _box(100, 110), "amount": _box(200, 210)},
    }


def _proposal() -> dict:
    return {
        "clinic": "X",
        "clinic_id": "c1",
        "history": _history(),
        "corrections": {
            "name": {"before": "", "after": "山田太郎"},
            "amount": {"before": 3800, "after": 1450},
        },
        "approved_coords": _history()["coords_corrections"],
    }


def _make_service(build_result=_proposal(), approve_result: bool = True) -> MagicMock:
    svc = MagicMock()
    svc.build_proposal.return_value = build_result
    svc.approve.return_value = approve_result
    return svc


# ── 中核 run_cli_approval ──────────────────────────────


def test_run_returns_no_proposal_without_db():
    svc = _make_service()
    asker = MagicMock(return_value=True)
    status = run_cli_approval([], {"clinic": "X"}, None, Path("/x/s.json"), "R1",
                              asker=asker, service=svc)
    assert status == "no_proposal"
    svc.build_proposal.assert_not_called()
    asker.assert_not_called()


def test_run_skips_when_build_returns_none():
    svc = _make_service(build_result=None)
    asker = MagicMock(return_value=True)
    status = run_cli_approval([_entry("山田太郎", 100, 110)], {"clinic": "X"}, "db.sqlite3",
                              Path("/x/s.json"), "R1", asker=asker, service=svc)
    assert status == "no_proposal"
    asker.assert_not_called()
    svc.approve.assert_not_called()


def test_run_displays_diff_and_approves(tmp_path):
    svc = _make_service(approve_result=True)
    asker = MagicMock(return_value=True)
    display = MagicMock()
    structured_path = tmp_path / "s.json"
    status = run_cli_approval([_entry("山田太郎", 100, 110)], {"clinic": "X"}, "db.sqlite3",
                              structured_path, "R1", asker=asker, display=display, service=svc)
    assert status == "approved"
    shown = "".join(call.args[0] for call in display.call_args_list)
    assert "name" in shown and "山田太郎" in shown
    assert "amount" in shown and "3800" in shown and "1450" in shown
    prop = svc.approve.call_args.args[0]
    assert prop["receipt_id"] == "R1"
    assert prop["structured_data_path"] == str(structured_path)


def test_run_rejects_without_approving():
    svc = _make_service(approve_result=True)
    asker = MagicMock(return_value=False)
    status = run_cli_approval([], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1",
                              asker=asker, service=svc)
    assert status == "rejected"
    svc.approve.assert_not_called()


def test_run_cancelled_on_abort():
    svc = _make_service()
    asker = MagicMock(return_value=None)  # Ctrl-C / abort
    status = run_cli_approval([], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1",
                              asker=asker, service=svc)
    assert status == "cancelled"
    svc.approve.assert_not_called()


def test_run_skips_when_non_interactive():
    svc = _make_service()
    asker = MagicMock(return_value=True)
    display = MagicMock()
    status = run_cli_approval([], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1",
                              asker=asker, display=display, service=svc,
                              can_prompt=lambda: False)
    assert status == "skipped_non_interactive"
    asker.assert_not_called()
    display.assert_not_called()
    svc.approve.assert_not_called()


def test_run_returns_approve_failed():
    svc = _make_service(approve_result=False)
    asker = MagicMock(return_value=True)
    status = run_cli_approval([], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1",
                              asker=asker, service=svc)
    assert status == "approve_failed"


def test_run_skips_when_receipt_missing():
    svc = _make_service()
    asker = MagicMock(return_value=True)
    status = run_cli_approval([_entry("山田太郎", 100, 110)], {"clinic": "X"}, "db.sqlite3",
                              Path("/x/s.json"), None, asker=asker, service=svc)
    assert status == "no_proposal"
    asker.assert_not_called()


def test_resolve_receipt_id_falls_back_to_preprocessed_source(temp_db):
    from app.db import insert_receipt

    # #72 昇格後: receipt 行の source は preprocessed 名のまま残る（canonical 名は存在しない）
    insert_receipt(temp_db, "R1", "/x/IMG_1_123-raw_data.preprocessed.json", None, {"name": ""})
    assert _resolve_receipt_id(temp_db, Path("/x/IMG_1_123-raw_data.json")) == "R1"
```

### Step 2: 失敗確認

```bash
uv run pytest tests/test_cli_approval.py -q
```

期待出力: `app.cli_approval` が未実装のため **1 error（collection error: ModuleNotFoundError）**。
※ モジュール未存在はファイル全体の collection で 1 error として出る（9 個の error にはならない）。
必ず失敗を確認してから実装へ進む。

### Step 3: 実装（新規 `app/cli_approval.py`）

T1 では **`run_cli_approval` / `_resolve_receipt_id` / 既定実装（can_prompt / display / asker）/ status 定数** までを実装する
（`run_cli_approval_for_image` は T2 で追記）。

```python
"""template_history 補正の CLI 承認 UI（Issue #77）。

Issue #75 の共有サービス（CorrectionProposalService）を CLI の処理経路から利用し、
補正候補（差分のある name / amount）を対話 UI で表示・明示承認する。拒否・キャンセル・
非対話環境では自動承認・DB 更新をせず、通常の処理を継続する（#74 CLI 要件 / #77 スコープ）。

判定・反映は全て CorrectionProposalService に委譲し、CLI 側で DB を直接更新しない。
座標基準は ADR 001 に従い topmost/leftmost を正とし、date 基準や date/topmost 変換は扱わない。
Web 経路（WatchController -> watcher.scan_and_process）は on_processed を渡さないため、
この承認 UI は発火しない。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Optional, Sequence

LOG = logging.getLogger("cli_approval")

# 承認フローの実行結果ステータス
CliApprovalStatus = Literal[
    "no_proposal", "skipped_non_interactive", "rejected", "cancelled", "approved", "approve_failed"
]

Asker = Callable[[str], Optional[bool]]
Display = Callable[[str], None]
CanPrompt = Callable[[], bool]


def _default_can_prompt() -> bool:
    """stdin が TTY の場合のみ対話可能と判定する（非対話では確認を出さない）。"""
    try:
        return bool(sys.stdin.isatty())
    except Exception:
        return False


def _default_asker(question: str) -> Optional[bool]:
    """questionary.confirm で yes/no を聞く。既定は「いいえ」（安全側）。中断は None。"""
    import questionary

    try:
        return questionary.confirm(question, default=False).ask()
    except (KeyboardInterrupt, EOFError):
        return None


def _default_display(message: str) -> None:
    print(message)


def _resolve_receipt_id(db_path: Any, canonical_raw_path: Path) -> Optional[str]:
    """canonical raw パスから receipt を特定する（read-only。INSERT しない）。

    前処理あり経路（#72 昇格）では receipt 行の source_path が -raw_data.preprocessed.json の
    まま残るため、正規名での検索に失敗した場合は preprocessed 名でも再試行する。

    Args:
        db_path: SQLite パス。
        canonical_raw_path: 正規名 {stem}_{mtime}-raw_data.json パス。

    Returns:
        receipt id（str）、見つからなければ None。
    """
    from app.db import get_receipt_by_source_path

    for candidate in (
        str(canonical_raw_path),
        str(canonical_raw_path).replace("-raw_data.json", "-raw_data.preprocessed.json"),
    ):
        row = get_receipt_by_source_path(db_path, candidate)
        if row:
            return str(row["id"])
    return None


def run_cli_approval(
    ocr_entries: Sequence[Mapping[str, Any]],
    structured: Mapping[str, Any],
    db_path: Any,
    structured_data_path: Path,
    receipt_id: Optional[str] = None,
    *,
    asker: Optional[Asker] = None,
    display: Optional[Display] = None,
    can_prompt: Optional[CanPrompt] = None,
    service: Any = None,
) -> CliApprovalStatus:
    """補正案の表示・承認確認・反映を一気通貫で行う（CLI 承認 UI 本体）。

    Args:
        ocr_entries: OCR エントリ一覧（text / confidence / box を含む）。
        structured: 現 structured data（clinic / name / amount）。
        db_path: SQLite パス。None なら何もしない。
        structured_data_path: 承認時に反映する *-structured_data.json のパス。
        receipt_id: 承認対象レシートの id。None なら何もしない。
        asker: 「承認するか」を bool|None で返す callable（None=中断）。既定は questionary。
        display: 差分表示用 callable。既定は print。
        can_prompt: 対話可能かの判定 callable。既定は sys.stdin.isatty()。
        service: CorrectionProposalService 相当（build_proposal / approve）。既定は新規生成。

    Returns:
        ステータス文字列（approved / rejected / cancelled / no_proposal /
        skipped_non_interactive / approve_failed）。
    """
    ask = asker or _default_asker
    show = display or _default_display
    promptable = can_prompt or _default_can_prompt
    svc = service
    if svc is None:
        from app.services.correction_proposal_service import CorrectionProposalService

        svc = CorrectionProposalService()

    if db_path is None or not structured or not receipt_id:
        return "no_proposal"

    proposal = svc.build_proposal(ocr_entries, structured, db_path)
    if proposal is None:
        return "no_proposal"

    proposal["receipt_id"] = str(receipt_id)
    proposal["structured_data_path"] = str(structured_data_path)

    corrections = proposal.get("corrections") or {}
    if not corrections:
        return "no_proposal"

    # 非対話環境（パイプ・cron・テスト等）では表示もプロンプトも行わず継続する。
    if not promptable():
        LOG.info("[cli_approval] non-interactive; skip approval (no DB change)")
        return "skipped_non_interactive"

    lines = [f"=== 補正案（template_history）: {proposal.get('clinic')} ==="]
    for field, diff in corrections.items():
        lines.append(f"  {field}: {diff.get('before')!r} -> {diff.get('after')!r}")
    for line in lines:
        show(line)

    answer = ask("上記の補正を反映しますか？")
    if answer is None:
        LOG.info("[cli_approval] cancelled by user; no DB change")
        return "cancelled"
    if not answer:
        LOG.info("[cli_approval] rejected by user; no DB change")
        return "rejected"

    if svc.approve(proposal, db_path):
        LOG.info("[cli_approval] approved and applied: %s", proposal.get("clinic"))
        return "approved"
    # approve=False は「DB は更新済みだが structured ファイル反映失敗」の可能性を含む。
    LOG.warning("[cli_approval] approve returned False (possible partial: DB updated, file failed)")
    return "approve_failed"
```

### Step 4: 通過確認

```bash
uv run pytest tests/test_cli_approval.py -q
```

期待出力: **9 passed**。

### Step 5

コミット（要確認）: `feat #77: CLI 承認 UI の中核（run_cli_approval + receipt 解決）`

---

## T2: `questionary` 依存 + `run_cli_approval_for_image` + 既定実装テスト + E2E

**優先度: 高** — 処理経路からの入口と、対話の既定実装。

### Step 1: questionary 追加

```bash
uv add questionary
```

期待: `pyproject.toml` の dependencies に `"questionary>=2.0.0"` 相当が追加され、`uv.lock` が更新される。
（オフライン等で失敗した場合は plan.md 相談事項 Q1 の案B = `input()` 実装へ切替え、ユーザーへ報告する）

### Step 2: 失敗テスト（`tests/test_cli_approval.py` へ追記）

まず import 行を更新する（`run_cli_approval_for_image` を追加。`_default_asker` は
`import app.cli_approval as mod` 経由で参照するため直接 import しない）:

```python
from app.cli_approval import _resolve_receipt_id, run_cli_approval, run_cli_approval_for_image
```

続いて `_default_can_prompt` / `_default_asker` / `run_cli_approval_for_image` のテストと E2E を追記する:

```python
# ── 既定実装（questionary / isatty）と E2E ──────────────


def test_default_can_prompt_false_when_stdin_not_tty(monkeypatch):
    class _FakeStdin:
        def isatty(self) -> bool:
            return False

    monkeypatch.setattr("sys.stdin", _FakeStdin())
    svc = _make_service()
    asker = MagicMock(return_value=True)
    # can_prompt 未指定 → 既定の isatty 判定で非対話扱いになる
    status = run_cli_approval([], {"clinic": "X"}, "db.sqlite3", Path("/x/s.json"), "R1",
                              asker=asker, service=svc)
    assert status == "skipped_non_interactive"
    asker.assert_not_called()


def test_default_asker_uses_questionary_confirm_with_default_false(monkeypatch):
    import questionary
    import app.cli_approval as mod

    confirm_mock = MagicMock()
    confirm_mock.ask.return_value = True
    monkeypatch.setattr(questionary, "confirm", MagicMock(return_value=confirm_mock))
    assert mod._default_asker("承認しますか？") is True
    confirm_mock.ask.assert_called_once()
    _, kwargs = questionary.confirm.call_args
    assert kwargs.get("default") is False  # 安全側: 既定は「いいえ」


def test_default_asker_returns_none_on_abort(monkeypatch):
    import questionary
    import app.cli_approval as mod

    confirm_mock = MagicMock()
    confirm_mock.ask.side_effect = KeyboardInterrupt
    monkeypatch.setattr(questionary, "confirm", MagicMock(return_value=confirm_mock))
    assert mod._default_asker("承認しますか？") is None


def test_run_cli_approval_for_image_end_to_end(temp_db, tmp_path):
    from app.db import get_db_connection, insert_receipt, upsert_clinic, upsert_template
    from app.services.correction_proposal_service import CorrectionProposalService

    upsert_clinic(temp_db, "c1", "X")
    upsert_template(
        temp_db, "t1", "c1", version=1, coords_corrections={"name": "OLD"}, coord_basis="topmost"
    )

    image = tmp_path / "IMG_1.jpg"
    image.write_bytes(b"fake")
    os.utime(image, (123, 123))

    raw_path = tmp_path / "IMG_1_123-raw_data.json"
    raw_path.write_text(json.dumps([_entry("山田太郎", 100, 110)], ensure_ascii=False), encoding="utf-8")
    structured_path = tmp_path / "IMG_1_123-structured_data.json"
    structured_path.write_text(
        json.dumps({"clinic": "X", "name": "", "amount": 3800}, ensure_ascii=False), encoding="utf-8"
    )
    insert_receipt(temp_db, "R1", str(raw_path), None, {"name": "", "amount": 3800})

    service = CorrectionProposalService(
        df_check=lambda *a, **k: _history(),
        db_clinic_lookup=lambda db, name: "c1",
        db_load_basis=lambda db, clinic: "topmost",
    )
    asker = MagicMock(return_value=True)
    status = run_cli_approval_for_image(image, tmp_path, temp_db, asker=asker, service=service)

    assert status == "approved"
    # structured ファイルの diff フィールド（name）が補正後値へ更新される
    assert json.loads(structured_path.read_text(encoding="utf-8"))["name"] == "山田太郎"
    # templates が version+1 かつ履歴 coords で更新される（#75 の共有サービス経由）
    with get_db_connection(temp_db) as conn:
        row = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        assert row["version"] == 2
        assert json.loads(row["coords_corrections"])["name"] == _box(100, 110)
```

※ このテストのために `import json` と `import os` をテストファイル冒頭へ追加する
（T1 のヘッダには `import json` / `import os` が無いので、Step 2 で足す）。

### Step 3: 失敗確認

```bash
uv run pytest tests/test_cli_approval.py -q
```

期待出力: **12 passed, 1 error**。
※ RED になるのは E2E（`run_cli_approval_for_image` 未定義のため `AttributeError`）の 1 件のみ。
`_default_can_prompt` / `_default_asker` の 3 テストは T1 で実装済みの既定関数を検証する
characterization テストなので初回から green で構わない。

### Step 4: 実装（`app/cli_approval.py` へ追記）

`run_cli_approval_for_image` をモジュール末尾に追加する（`import json` は不要。raw / structured の読込は
`app.input.read_json` を使用）:

```python
def run_cli_approval_for_image(
    image_path: Path,
    output_dir: Path,
    db_path: Any,
    *,
    asker: Optional[Asker] = None,
    display: Optional[Display] = None,
    can_prompt: Optional[CanPrompt] = None,
    service: Any = None,
) -> CliApprovalStatus:
    """画像処理完了後の CLI 承認フロー（処理経路側の入口）。

    処理経路と同じ決定的規則（{stem}_{mtime}）で raw / structured パスを導出し、
    ファイル・receipt を確認して run_cli_approval へ委譲する。条件不一致や読込失敗は
    すべて "no_proposal" として安全側に抜ける。

    Args:
        image_path: 処理済みの入力画像パス。
        output_dir: JSON 出力ディレクトリ。
        db_path: SQLite パス。None なら何もしない。
        asker / display / can_prompt / service: run_cli_approval へそのまま渡す。

    Returns:
        ステータス文字列。
    """
    if db_path is None:
        return "no_proposal"
    try:
        mtime = int(image_path.stat().st_mtime)
    except Exception:
        import time

        mtime = int(time.time())
    raw_path = output_dir / f"{image_path.stem}_{mtime}-raw_data.json"
    structured_path = output_dir / f"{image_path.stem}_{mtime}-structured_data.json"
    if not raw_path.is_file() or not structured_path.is_file():
        return "no_proposal"

    receipt_id = _resolve_receipt_id(db_path, raw_path)
    if receipt_id is None:
        LOG.info("[cli_approval] receipt not found for %s; skip approval", raw_path)
        return "no_proposal"

    try:
        from app.input import read_json
        from app.structural_parser import ExtractionService

        ocr_entries = ExtractionService.get_ocr_entries(read_json(raw_path))
        structured = read_json(structured_path)
    except Exception:
        LOG.exception("[cli_approval] failed to load data for %s", image_path)
        return "no_proposal"

    return run_cli_approval(
        ocr_entries,
        structured,
        db_path,
        structured_path,
        receipt_id,
        asker=asker,
        display=display,
        can_prompt=can_prompt,
        service=service,
    )
```

### Step 5: 通過確認

```bash
uv run pytest tests/test_cli_approval.py -q
```

期待出力: **13 passed**。

### Step 6

コミット（要確認）: `feat #77: questionary 依存と run_cli_approval_for_image（処理経路入口）+ E2E`

---

## T3: 単一画像処理フック（`app/processor.py`）+ テスト

**優先度: 中** — CLI 単一画像経路（`--image-name`）で承認 UI を発火させる。

### Step 1: 失敗テスト（新規 `tests/test_processor.py`）

```python
"""Issue #77: CLI 単一画像処理（app/processor.py）の承認フックのテスト。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from app.processor import process_single_image


def _write_image(tmp_path: Path) -> Path:
    p = tmp_path / "IMG_1.jpg"
    p.write_bytes(b"fake-image")
    return p


def test_single_image_runs_cli_approval_when_db_set(tmp_path):
    image = _write_image(tmp_path)
    output_dir = tmp_path / "out"
    db_path = tmp_path / "db.sqlite3"
    with (
        patch("app.processor.ImageProcessingService") as svc_cls,
        patch("app.cli_approval.run_cli_approval_for_image") as approval,
    ):
        svc_cls.return_value.process = MagicMock()
        process_single_image(
            "IMG_1.jpg", tmp_path, output_dir, tmp_path / "processed", "mock", db_path, MagicMock()
        )
        approval.assert_called_once()
        args = approval.call_args.args
        assert args[0] == image
        assert args[1] == output_dir
        assert args[2] == db_path


def test_single_image_skips_approval_without_db(tmp_path):
    _write_image(tmp_path)
    with (
        patch("app.processor.ImageProcessingService") as svc_cls,
        patch("app.cli_approval.run_cli_approval_for_image") as approval,
    ):
        svc_cls.return_value.process = MagicMock()
        process_single_image(
            "IMG_1.jpg", tmp_path, tmp_path / "out", tmp_path / "processed", "mock", None, MagicMock()
        )
        approval.assert_not_called()
```

### Step 2: 失敗確認

```bash
uv run pytest tests/test_processor.py -q
```

期待出力: **1 passed, 1 failed**。
※ RED になるのは承認フック未追加のため `assert_called_once` に失敗する db 設定側のみ。
db_path=None 側（`assert_not_called`）はフックが無くても緑のため初回から green で構わない。
注意: 両テストで `svc_cls.return_value.process = MagicMock()` により実処理は走らない。

### Step 3: 実装（`app/processor.py`）

`process_single_image` の try/except の**後**（失敗時は既に sys.exit(1) されているため、成功時のみ到達）に
承認フローを追加する:

```python
    except Exception:
        logging.exception("Processing failed for %s", image_path)
        sys.exit(1)

    # Issue #77: template_history 補正の CLI 承認（補正案があれば対話で確認する。
    # 拒否・キャンセル・非対話環境では DB を変更せず、通常の処理を継続する）。
    if db_path:
        from app.cli_approval import run_cli_approval_for_image

        run_cli_approval_for_image(image_path, output_dir, db_path)
```

### Step 4: 通過確認

```bash
uv run pytest tests/test_processor.py -q
uv run pytest tests/test_image_processing_service.py -q
```

期待出力: 上 **2 passed** / 下 **既存どおり全 passed**（processor.py 以外に影響しないことの確認）。

### Step 5

コミット（要確認）: `feat #77: 単一画像処理の CLI 承認フック`

---

## T4: Watcher フック（`app/watcher.py` `on_processed`）+ テスト

**優先度: 中** — 直近で重要。「Web（WatchController）へプロンプトが漏れない」ことを保証する設計。

### Step 1: 失敗テスト（`tests/test_watcher_integration.py` へ追記）

import 行を更新する:

```python
from unittest.mock import MagicMock, patch
```

追記分（ファイル末尾）:

```python
# ── Issue #77: CLI 承認フック（on_processed） ───────────


def test_process_one_invokes_on_processed_on_success(tmp_path):
    image = tmp_path / "a.jpg"
    image.write_bytes(b"x")
    on_processed = MagicMock()
    with patch("app.watcher.ReceiptProcessor._sync_process", lambda self, p: True):
        ok = process_one(image, MagicMock(), tmp_path / "output", tmp_path / "processed",
                         tmp_path / "failed", db_path=None, on_processed=on_processed)
    assert ok is True
    on_processed.assert_called_once_with(image)


def test_scan_and_process_passes_on_processed_to_process_one(tmp_path):
    (tmp_path / "a.jpg").write_bytes(b"x")
    on_processed = MagicMock()
    with patch("app.watcher.process_one", return_value=True) as proc:
        n = scan_and_process(tmp_path, MagicMock(), tmp_path / "output",
                             tmp_path / "processed", tmp_path / "failed",
                             on_processed=on_processed)
    assert n == 1
    proc.assert_called_once()
    assert proc.call_args.kwargs.get("on_processed") is on_processed


def test_run_loop_wires_default_approval_callback(tmp_path):
    args = [tmp_path / name for name in ("input", "output", "processed", "failed")]
    with (
        patch("app.watcher.PaddleOCR"),
        patch("app.watcher.scan_and_process", return_value=0) as scan,
    ):
        run_loop(*args, run_once=True, poll_interval=0, db_path=tmp_path / "db.sqlite3")
    # CLI watcher（run_loop）は既定で承認コールバックを scan へ渡す（Web は渡さない）
    assert callable(scan.call_args.kwargs.get("on_processed"))
```

文頭の import を更新する:

```python
from app.watcher import process_one, run_loop, run_watchdog, scan_and_process
```

### Step 2: 失敗確認

```bash
uv run pytest tests/test_watcher_integration.py -q
```

期待出力: 既存 **7 passed** は通ったまま、新規 3 件が失敗 = 「**7 passed, 2 errors, 1 failed**」。
※ `process_one` / `scan_and_process` が `on_processed` キーワードを受け取れない TypeError が 2 error、
`run_loop` 側は `assert callable(None)` の失敗が 1 failed になる。既存 7 件が壊れていないことも確認する。

### Step 3: 実装（`app/watcher.py`）

1. import 更新:

```python
from typing import Callable, Iterable
```

2. `process_one` のシグネチャ末尾に `on_processed` を追加し、末尾の return を置換:

```python
    preprocess_mode: str = "none",
    target_short_side: int = 960,
    preprocess_force: bool = False,
    on_processed: "Callable[[Path], None] | None" = None,
) -> bool:
```

```python
    result = processor._sync_process(image_path)
    if result and on_processed is not None:
        on_processed(image_path)
    return result
```

※ 既存の `return processor._sync_process(image_path)` を上記へ置換する。

3. `scan_and_process` に `on_processed` を追加し、ループ内の `process_one` 呼出へ渡す:

```python
    preprocess_mode: str = "none",
    target_short_side: int = 960,
    preprocess_force: bool = False,
    on_processed: "Callable[[Path], None] | None" = None,
) -> int:
```

`process_one` 呼出の kwargs 末尾に `on_processed=on_processed` を追加する。

4. `run_loop` に `on_processed` を追加し、未指定なら既定コールバックを組み込んで
   `scan_and_process` へ渡す:

```python
    preprocess_mode: str = "none",
    target_short_side: int = 960,
    preprocess_force: bool = False,
    on_processed: "Callable[[Path], None] | None" = None,
):
    LOG.info("Starting watcher: input=%s output=%s processed=%s", input_dir, output_dir, processed_dir)

    # Issue #77: CLI watcher は既定で補正承認コールバックを組み込む（Web は渡さないため発火しない）
    if on_processed is None:
        from app.cli_approval import run_cli_approval_for_image

        on_processed = lambda p: run_cli_approval_for_image(p, output_dir, db_path)

    ocr = PaddleOCR(use_angle_cls=True, lang="japan", enable_mkldnn=False)
```

`scan_and_process` 呼出の kwargs 末尾に `on_processed=on_processed` を追加する。

5. `run_watchdog` に `on_processed` を追加する。フォールバック（run_loop へ）と `_delayed` スレッド
   （`process_one` へ）の両方へ渡す:

```python
    preprocess_mode: str = "none",
    target_short_side: int = 960,
    preprocess_force: bool = False,
    on_processed: "Callable[[Path], None] | None" = None,
):
```

- フォールバックの `run_loop(...)` 呼出に `on_processed=on_processed` を追加。
- Handler 定義の直前に run_loop と同じ既定コールバック組込みを入れ、`_delayed` 内の
  `process_one(...)` 呼出に `on_processed=on_processed` を追加。

### Step 4: 通過確認

```bash
uv run pytest tests/test_watcher_integration.py -q
uv run pytest tests/test_receipt_processor.py -q
```

期待出力: 上 **10 passed**（7 + 3 追加）/ 下 **既存どおり全 passed**（ReceiptProcessor 本体は不変の確認）。

### Step 5

コミット（要確認）: `feat #77: Watcher の CLI 承認フック（on_processed 注入。Web は非発火）`

---

## T5: docs / spec 更新（任意）

### Step 1: `.hermes/rules/cli.md` に承認 UI の節を追記

「Web UI 運用 (Issue #56)」節の前に追加:

```markdown
## template_history 補正の CLI 承認 (Issue #77)

`--db-path` 指定で単一画像処理 / フォルダ監視（polling / watchdog / `--run-once`）の処理が
成功したとき、Issue #64 の参照判定に適合し補正差分がある場合のみ、`name` / `amount` の補正案
（補正前 -> 補正後）を表示して承認確認を行います（質問の既定は「いいえ」= 安全側）。
「はい」を選んだ場合のみ、Issue #75 の共有サービス経由で `templates.coords_corrections` と
受信レシートの structured data を更新します（CLI 側で DB を直接更新しません）。

- 拒否 / キャンセル / 非対話環境（stdin が TTY でない）では DB を変更せず処理を継続します。
- 対象外: `--input-json` 経路（表示のみ #64 のまま）、Web UI（`--serve`）経由の Watcher
  （Web 承認カードは親 Issue #74 の別 sub-issue）。
- 依存: `questionary`（承認プロンプト）。
- 実運用の推奨: 対話を伴うため、フォルダ監視は polling / `--run-once` での利用を推奨します
  （watchdog はバックグラウンドスレッドで動作し、稀にプロンプトが重なる可能性があります）。
```

### Step 2: `AGENTS.md` を 2 箇所更新

1. ディレクトリ構成の `app/` 一覧（`├── calc.py` の直後）に 1 行追加:

```markdown
│   ├── cli_approval.py           # CLI 承認 UI (template_history 補正の対話承認) [Issue #77]
```

2. 関連ファイルの rules 一覧（`template-history-correction-approval-spec.md` の行の後）に追加:

```markdown
  - template_history 補正の CLI 承認: `specs/template-history-cli-approval-spec.md`
```

### Step 3: `specs/template-history-cli-approval-spec.md` を新規作成

実装後の挙動・決定事項を feature 名でまとめる（背景 / フロー / ステータス一覧 / hook 点 /
DI インターフェース / 非対話・キャンセル・承認のフロー表 / 受け入れ条件との対応 / 検証結果）。
`plan.md` の「決めたポイント」「矛盾チェック」「相談事項」の確定版を転記する形で構わない。

### Step 4: 検証

```bash
uv run python -c "print(open('.hermes/rules/cli.md',encoding='utf-8').read().count(chr(0xFFFD)))"
uv run python -c "print(open('specs/template-history-cli-approval-spec.md',encoding='utf-8').read().count(chr(0xFFFD)))"
```

期待出力: `0`（両方）。

### Step 5

コミット（要確認）: `docs #77: CLI 承認 UI の rules / spec 更新`

---

## 最終検証（全 Task 完了後）

```bash
uv run pytest -q
```

期待出力: **550 passed**（= baseline 532 + test_cli_approval 13 + test_processor 2 +
test_watcher_integration 追加 3）。5 件未満の不足があれば追加分の落ち込みを特定して修正する。

また、以下を確認する:

- `git status --short` に `tasks/issue_77/` の 2 ファイルと変更ファイルが載っていること。
- コミット分割（T1〜T5）をユーザーへ提示し、**承認後にまとめてコミットすること**（auto-commit しない）。
