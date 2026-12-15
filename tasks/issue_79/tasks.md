# Issue #79: 実装タスク一覧（template_history 補正案の Web 承認 UI / API）

plan.md と companion。実装計画の背景・設計判断は `tasks/issue_79/plan.md` を参照。

## 優先順位・依存関係

```mermaid
graph LR
    T0[T0: tasks/issue_79 文書保存 + baseline 実測] --> T1[T1: CorrectionApprovalService 読取系/reject + テスト]
    T1 --> T2[T2: CorrectionApprovalService approve + テスト]
    T2 --> T3[T3: Web routes + templates + ハッピーパス Web テスト]
    T3 --> T4[T4: 失敗経路 404/409/503 + file_stem ガード + 確認テスト]
    T3 --> T5[T5: docs / spec 更新（任意）]
    T4 --> T5
```

**実装順序（推奨）**: T0 → T1 → T2 → T3 → T4 → T5。
コミットは各 Task 末尾の `feat #79: <説明>`（T0/T5 のみ `docs #79: ...`）。
**コミットはユーザー確認後**（auto-commit 禁止・グループ確認済みであること）。

## 実装の進め方（ハンドオーバー向け）

- **TDD サイクル**: 各 Task は Step1（失敗テスト作成）→ Step2（RED 確認）→ Step3（最小実装）→
  Step4（GREEN 確認）→ Step5（コミット提案・要確認）の順。実装前に必ず RED を確認する。
- **ブランチ**: `feature/web-approval-api/79`（既存・current）。直接 `main` へ push しない。
- **テスト実行**: `.python-version`=3.11 のため plain `python` 不可。必ず `uv run pytest ...`。
- **baseline（2026-12-11 実測）**: フル suite **576 passed / 0 failed**（`uv run pytest -q`、約 78 秒）。
  `tests/test_web.py` = **67 passed**。最終 expect = 576 + 15（新規 service テスト）+ 10（test_web 追記）
  = **601 passed**。実測と乖離していれば再集計（baseline は漂う — 実測値を正とする）。
- **相談事項の既定（2026-12-11 記録・Q1 はユーザー修正済み）**: plan.md 相談事項表参照。
  Q1b/Q1c は clarify タイムアウトのため推奨で進行（後から覆せる）。
  - Q1（修正）: 表示位置 = **トップページ（`/`）の「表示名」一覧の上部**、トリガー = **「読み込む」連動・
    一件ずつ**（非同期: 処理完了＋reload 後に現れる）。`/list` は使わない。
  - Q1b: トリガーのタイミング = A: 処理完了＋reload 後（非同期 watch 構造上・押下直後同期は不可）。
  - Q1c: 探索スコープ = A: 描画時の全保留案（状態なし・restart 安全）。month スコープは廃止。（ユーザー確定 2026-12-11）
  - Q2: 「ロック中」= `controller.is_processing or pending_process` → 409。
  - Q3: 拒否は in-memory 記録（`_REJECTED`）でカード非表示 — CLI #77 `_DECIDED` の直接対応
    （プロセス内・キー=file_stem（mtime 込み）・「同じ画像に同じ判断を二度要求しない」）。
  - Q4: 実質解消（表示名一覧は name/amount を出さないため可視 stale 無し・カード消滅は断片 swap）。
  - Q5: 承認済みは候補なし → 404。
  変更希望があれば T1 着手前に要相談。
- **新規テストファイルの追跡**: `git status --short tests/test_correction_approval_service.py` が
  `??` なら `git add <file>`、`ignored` と表示されたら `git add -f <file>`（`.gitignore` の `test_*.py` に注意）。
- **U+FFFD / 文字化け検証**: 日本語 .md を write/patch した後は必ず
  `uv run python -c "print(open('<path>',encoding='utf-8').read().count(chr(0xFFFD)))"` を実行し、
  0 になるまで `patch` で修復する。非 U+FFFD の混入（外国語断片等）も line スキャンで確認する。
- **整形**: 実装後 `uv run black app/services/correction_approval_service.py app/web/server.py tests/test_correction_approval_service.py`（line-length=119）。
- **fetch 基（トップページは htmx ではない）**: index.html は htmx を読み込まない（fetch + DOM 更新）。
  承認/拒否は `fetch POST /corrections/{file_stem}/{approve|reject}`、応答断片（corrections.html）を
  `#correction-region` の innerHTML に置換する。`/list` の htmx は触らない（別画面）。
  HTML 属性のテストは regex でタグ一致を取る（Jinja の `{% if %}` 改行で空白一致が壊れるため）。

---

## T0: tasks/issue_79 文書を保存する

本内容（plan.md / tasks.md）を保存済み。確認のみ行う。

### Step 1–4

- `tasks/issue_79/plan.md`（実装計画）と `tasks/issue_79/tasks.md`（本書）が存在することを確認。
- U+FFFD 検証:
  ```bash
  uv run python -c "print(open('tasks/issue_79/plan.md',encoding='utf-8').read().count(chr(0xFFFD)))"
  uv run python -c "print(open('tasks/issue_79/tasks.md',encoding='utf-8').read().count(chr(0xFFFD)))"
  ```
  期待出力: `0`（両方）。0 でなければ read_file で該当箇所を確認し `patch` で修復。
- 続行前に `uv run pytest -q` でフル suite baseline を実測する（本書の 576 は 2026-12-11 実測値。
  他 PR merge で増えていたら実測値を基準に最終 expect を再集計する）。

### Step 5

コミット（要確認）: `docs #79: tasks/issue_79 実装計画・実装タスク`

---

## T1: `CorrectionApprovalService` 読取系 / reject + テスト

**優先度: 高** — Web 承認の中核サービス。読取系（`build_for_receipt` / `list_pending_proposals`）と
`reject`（DB 不変）までを実装する。`approve` は T2 で追加（T2 の RED を守るため）。

**重要**: 補正計算・topmost ガード・DB 反映は全て共有 `CorrectionProposalService`（#75）に委譲する。
本サービスは「ファイル読込 / receipt_id 解決 / proposal への receipt_id・structured_data_path・
file_stem 付与 / 例外返却」のみ行う（route を薄く保つ・#75 再実装禁止）。

### Step 1: 失敗テスト（新規 `tests/test_correction_approval_service.py`）

新規ファイルを作成する（T1 ではこの 10 テストのみ。T2 で 5 テスト追記する）:

```python
"""Issue #79: Web 補正承認サービス（CorrectionApprovalService）のテスト。

Web 層オーケストレーターは補正計算・反映を共有 CorrectionProposalService（#75）に委譲する。
実 DB + 実ファイル（2026-12-11 probe 検証済み形状・plan.md 現状節）で
読取系（build_for_receipt / list_pending_proposals）・拒否系（DB 不変）を検証する。
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.db_migrations import run_migrations
from app.output import write_json_atomic

SCHEMA_PATH = "docs/schema.sql"


@pytest.fixture(autouse=True)
def _reset_rejections():
    """in-memory 拒否記録（Q3=A）のテスト分離。"""
    from app.services.correction_approval_service import reset_rejections

    reset_rejections()
    yield
    reset_rejections()


@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    """スキーマ適用済みの一時 DB ファイルを返す（tests/test_correction_proposal_service.py に倣う）。"""
    db_file = tmp_path / "test_db.sqlite3"
    run_migrations(db_file, SCHEMA_PATH)
    return db_file


def _box(y0: int, y1: int) -> list:
    """4点 box [[x,y],...]（x は 0-100、y は y0-y1 の範囲）。"""
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


def _exec(db: Path, sql: str) -> None:
    from app.db import get_db_connection

    conn = get_db_connection(db)
    try:
        with conn:
            conn.execute(sql)
    finally:
        conn.close()


@pytest.fixture
def proposal_env(tmp_path: Path, temp_db: Path) -> SimpleNamespace:
    """補正候補が作られるフルセット（clinic + template(topmost) + history + receipt + raw/structured）。

    2026-12-11 の実データ probe と同じ形状:
    build_proposal → {name: 山田→山田太郎, amount: 3500→3800} / approve → True を確認済み。
    """
    from app.db import insert_receipt, insert_template_history, upsert_clinic, upsert_template

    out_dir = tmp_path / "output_json"
    out_dir.mkdir()
    upsert_clinic(temp_db, "c1", "あおばクリニック")
    hist_coords = {"name": _box(100, 110), "amount": _box(15, 25)}
    upsert_template(temp_db, "t1", "c1", 1, {"name": _box(900, 910)}, coord_basis="topmost")
    insert_template_history(temp_db, "h1", "t1", "c1", 1, hist_coords, json.dumps(["name", "amount"]))

    raw_path = out_dir / "IMG_001_100-raw_data.json"
    structured_path = out_dir / "IMG_001_100-structured_data.json"
    entries = [
        {"text": "山田太郎", "confidence": 0.9, "box": _box(100, 110)},
        {"text": "-様", "confidence": 0.9, "box": _box(500, 510)},
        {"text": "3,800円", "confidence": 0.9, "box": _box(15, 25)},
    ]
    structured = {"name": "山田", "clinic": "あおばクリニック", "amount": 3500, "date": "2026-01-15"}
    write_json_atomic(raw_path, entries)
    write_json_atomic(structured_path, structured)
    insert_receipt(temp_db, "R1", str(raw_path), None, dict(structured))
    return SimpleNamespace(
        out_dir=out_dir,
        db=temp_db,
        file_stem="IMG_001_100",
        raw_path=raw_path,
        structured_path=structured_path,
        entries=entries,
        structured=structured,
        hist_coords=hist_coords,
    )


# ── T1: build_for_receipt / list_pending_proposals / reject ─────────────


def test_build_for_receipt_returns_proposal_with_receipt_fields(proposal_env):
    """ハッピーパス: proposal に receipt_id / structured_data_path / file_stem が付く（approve 契約）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    proposal = svc.build_for_receipt(proposal_env.file_stem)
    assert proposal is not None
    assert proposal["clinic"] == "あおばクリニック"
    assert proposal["receipt_id"] == "R1"
    assert proposal["structured_data_path"] == str(proposal_env.structured_path)
    assert proposal["file_stem"] == proposal_env.file_stem
    assert proposal["corrections"]["name"] == {"before": "山田", "after": "山田太郎"}
    assert proposal["corrections"]["amount"] == {"before": 3500, "after": 3800}


def test_build_for_receipt_none_when_raw_missing(proposal_env):
    """raw 欠落 → 候補なし（#77 の no_proposal と同じ安全側）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    proposal_env.raw_path.unlink()
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_build_for_receipt_none_when_receipt_unresolvable(proposal_env):
    """receipt 解決不可（#72 昇格の source ズレ・未登録）→ 候補なし。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    stem2 = "IMG_002_200"
    write_json_atomic(proposal_env.out_dir / f"{stem2}-raw_data.json", proposal_env.entries)
    write_json_atomic(
        proposal_env.out_dir / f"{stem2}-structured_data.json", dict(proposal_env.structured)
    )
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(stem2) is None


def test_build_for_receipt_none_when_no_history(proposal_env):
    """template_history 無し（#64 判定 None）→ 候補なし。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    _exec(proposal_env.db, "DELETE FROM template_history")
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_build_for_receipt_none_when_date_basis(proposal_env):
    """ADR 001 / #75 ガード: coord_basis='date' → 候補なし（Web 層は追加ガード不要）。"""
    from app.db import upsert_template
    from app.services.correction_approval_service import CorrectionApprovalService

    upsert_template(proposal_env.db, "t2", "c1", 2, {"name": _box(800, 810)}, coord_basis="date")
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_build_for_receipt_none_when_no_diff(proposal_env):
    """現値と補正後値が同一 → 候補なし（カード非表示の受け入れ条件）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    write_json_atomic(
        proposal_env.structured_path,
        {"name": "山田太郎", "clinic": "あおばクリニック", "amount": 3800, "date": "2026-01-15"},
    )
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_list_pending_proposals_month_scope(proposal_env):
    """month は任意フィルタ（サービス機能・Web は None=全件 Q1c=A）。2026-01 に候補 / 2026-02 は空 / 未指定は全件。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    jan = svc.list_pending_proposals("2026-01")
    assert len(jan) == 1
    assert jan[0]["file_stem"] == proposal_env.file_stem
    assert jan[0]["clinic"] == "あおばクリニック"
    assert svc.list_pending_proposals("2026-02") == []
    assert len(svc.list_pending_proposals()) == 1
    assert len(svc.list_pending_proposals(None)) == 1


def test_list_pending_proposals_empty_without_db(proposal_env):
    """DB 未選択 → 読取系は空リスト（カード非表示・例外なし）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, None)
    assert svc.list_pending_proposals("2026-01") == []
    assert svc.build_for_receipt(proposal_env.file_stem) is None


def test_reject_leaves_db_unchanged(proposal_env):
    """Q3: 拒否は共有 approve を呼ばない → templates / 履歴 / receipts / structured ファイルとも不変。"""
    from app.db import get_db_connection, get_latest_template_by_clinic
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    svc.reject(proposal_env.file_stem)

    tpl = get_latest_template_by_clinic(proposal_env.db, "c1")
    assert tpl["version"] == 1
    assert tpl["coords_corrections"] == {"name": _box(900, 910)}
    with get_db_connection(proposal_env.db) as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"] == 1
        norm = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()[0]
    assert json.loads(norm)["name"] == "山田"
    assert json.loads(proposal_env.structured_path.read_text(encoding="utf-8"))["name"] == "山田"


def test_reject_hides_card_until_reset(proposal_env):
    """Q3=A: in-memory 拒否記録 → カード非表示。reset_rejections() で復元（テスト分離）。"""
    from app.services.correction_approval_service import CorrectionApprovalService, reset_rejections

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert len(svc.list_pending_proposals()) == 1
    svc.reject(proposal_env.file_stem)
    assert svc.list_pending_proposals() == []
    reset_rejections()
    assert len(svc.list_pending_proposals()) == 1
```

### Step 2: 失敗確認

```bash
uv run pytest tests/test_correction_approval_service.py -q
```

期待出力: **10 errors**（autouse fixture およびテスト内 import の
`ModuleNotFoundError: No module named 'app.services.correction_approval_service'`）。
新モジュール未実装のため RED を確認する。

### Step 3: 最小実装（新規 `app/services/correction_approval_service.py`）

```python
"""template_history 補正の Web 承認 UI / API（Issue #79）。

Web 層のオーケストレーター（SRP）。補正計算・承認判定・DB 反映は共有
CorrectionProposalService（#75）に全て委譲し、本サービスは
「ファイル読込 / receipt_id 解決 / proposal への receipt_id・structured_data_path 付与 /
HTTP マップ用の結果・ドメイン例外の返却」のみを行う。

- build_for_receipt / list_pending_proposals: read-only（DB 書き換えない）。
- approve: file_stem から proposal を再構築してから共有 approve を呼ぶ
  （templates + structured data + 履歴スナップショットを単一 Tx）。
  proposal 本体はクライアントから受け取らない（改ざん防止）。
- reject: 共有 approve を呼ばない（DB 不変）。in-memory 記録（Q3=A）でカードを非表示にする。

ADR 001 に従い座標基準は topmost/leftmost を正とする。非 topmost（'date' / 不明）は
共有サービスの build_proposal が拒否するため、Web 層では追加ガードを設けない。
file_stem は呼び出し側（route）での検証を前提とする（パストラバーサル防止は
server.py の _is_safe_file_stem を参照）。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

LOG = logging.getLogger("correction_approval_service")

# 拒否記録（Q3=A: in-memory）。キーは file_stem。プロセス内のみ（restart で消える）。
_REJECTED: set[str] = set()


def reset_rejections() -> None:
    """拒否記録を空にする。テスト分離用。"""
    _REJECTED.clear()


class CorrectionServiceUnavailable(RuntimeError):
    """DB 未選択 / 補正サービス利用不可（→ HTTP 503）。"""


class ProposalNotFoundError(ValueError):
    """補正候補なし / 不正なクリニック・履歴参照 / receipt 解決不可（→ HTTP 404）。"""


class CorrectionConflictError(RuntimeError):
    """承認時の反映失敗（テンプレ未学習・非 topmost・ファイル書込失敗等）（→ HTTP 409）。"""


class CorrectionApprovalService:
    """Web 補正承認オーケストレーター。計算・反映は共有サービス（#75）に委譲する。"""

    def __init__(self, output_dir: Any, db_path: Any, *, proposal_service: Any = None) -> None:
        """Args:
        output_dir: structured_data.json / raw_data.json が置かれるディレクトリ。
        db_path: SQLite パス。None なら補正案は作れない（read 系は空・approve は 503 例外）。
        proposal_service: 共有 CorrectionProposalService 相当（テスト注入用。既定は実物）。
        """
        self.output_dir = Path(output_dir)
        self.db_path = db_path
        self._proposal_service = proposal_service

    def _proposal(self) -> Any:
        if self._proposal_service is None:
            from app.services.correction_proposal_service import CorrectionProposalService

            self._proposal_service = CorrectionProposalService()
        return self._proposal_service

    def _resolve_receipt_id(self, canonical_raw_path: Path) -> Optional[str]:
        """receipt 解決: 正規名 → preprocessed 名フォールバック（#77 _resolve_receipt_id と同論理）。

        前処理あり経路（#72 昇格）では receipt 行の source_path が
        -raw_data.preprocessed.json のまま残るため、正規名での検索に失敗したら
        preprocessed 名でも再試行する。read-only（INSERT しない）。
        """
        from app.db import get_receipt_by_source_path

        for candidate in (
            str(canonical_raw_path),
            str(canonical_raw_path).replace("-raw_data.json", "-raw_data.preprocessed.json"),
        ):
            row = get_receipt_by_source_path(self.db_path, candidate)
            if row:
                return str(row["id"])
        return None

    def _build(self, file_stem: str, structured: dict) -> Optional[dict]:
        """file_stem + 既読 structured から proposal を構築する（read-only）。"""
        if self.db_path is None:
            return None
        from app.input import read_json
        from app.structural_parser import ExtractionService

        raw_path = self.output_dir / f"{file_stem}-raw_data.json"
        structured_path = self.output_dir / f"{file_stem}-structured_data.json"
        if not raw_path.is_file():
            return None
        receipt_id = self._resolve_receipt_id(raw_path)
        if receipt_id is None:
            return None
        try:
            ocr_entries = ExtractionService.get_ocr_entries(read_json(raw_path))
        except Exception:
            LOG.warning("Failed to load raw for %s", file_stem)
            return None
        proposal = self._proposal().build_proposal(ocr_entries, structured, self.db_path)
        if proposal is None:
            return None
        # approve 契約（#75）: UI 層が receipt_id / structured_data_path を設定する。
        proposal["receipt_id"] = receipt_id
        proposal["structured_data_path"] = str(structured_path)
        proposal["file_stem"] = file_stem
        return proposal

    def build_for_receipt(self, file_stem: str) -> Optional[dict]:
        """file_stem → proposal（receipt_id / structured_data_path / file_stem 付与）。候補なしなら None。"""
        structured_path = self.output_dir / f"{file_stem}-structured_data.json"
        if not structured_path.is_file():
            return None
        from app.input import read_json

        try:
            structured = read_json(structured_path)
        except Exception:
            LOG.warning("Failed to load structured for %s", file_stem)
            return None
        if not isinstance(structured, dict) or not structured:
            return None
        return self._build(file_stem, structured)

    def list_pending_proposals(self, month: Optional[str] = None) -> list[dict]:
        """補正案カード。描画時全保留案（Q1c=A・Web は month=None）。month は任意フィルタ、拒否記録（Q3=A）除外・DB なしは空。"""
        if self.db_path is None:
            return []
        from app.calc import month_of
        from app.input import read_json

        proposals: list[dict] = []
        for path in sorted(self.output_dir.glob("*-structured_data.json")):
            file_stem = path.stem.replace("-structured_data", "")
            if file_stem in _REJECTED:
                continue
            try:
                structured = read_json(path)
            except Exception:
                continue
            if not isinstance(structured, dict):
                continue
            if month and month_of(str(structured.get("date") or "")) != month:
                continue
            proposal = self._build(file_stem, structured)
            if proposal is not None:
                proposals.append(proposal)
        return proposals

    def reject(self, file_stem: str) -> None:
        """明示拒否: 共有 approve を呼ばない（DB 不変）。in-memory 記録でカードを非表示（Q3=A）。"""
        _REJECTED.add(file_stem)
        LOG.info("[correction_approval] rejected; no DB change: %s", file_stem)
```

### Step 4: 通過確認

```bash
uv run pytest tests/test_correction_approval_service.py -q
uv run black app/services/correction_approval_service.py tests/test_correction_approval_service.py
```

期待出力: **10 passed**。

### Step 5

コミット（要確認）: `feat #79: CorrectionApprovalService（読取系・reject）+ サービス層テスト`

---

## T2: `CorrectionApprovalService.approve`（共有反映 + 例外マップ）+ テスト

**優先度: 高** — 明示承認のDB反映。共有 #75 の `approve` に委譲し、Web 向けの例外
（503/404/409 相当のドメイン例外）を返す。

### Step 1: 失敗テスト（`tests/test_correction_approval_service.py` に追記）

同ファイルの末尾（T1 のテスト群の後）に以下 5 テストを追加する:

```python
# ── T2: approve（共有反映 + 例外マップ） ────────────────


def test_approve_updates_templates_and_structured(proposal_env):
    """明示承認 → 共有 #75 経由で反映: templates version+1 / 履歴スナップショット / structured 更新 / receipt 行数不変。"""
    from app.db import get_db_connection
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.approve(proposal_env.file_stem) is True

    with get_db_connection(proposal_env.db) as conn:
        t = conn.execute("SELECT version, coords_corrections FROM templates WHERE id='t1'").fetchone()
        hist_count = conn.execute("SELECT COUNT(*) AS c FROM template_history").fetchone()["c"]
        snap = conn.execute(
            "SELECT change_reason, receipt_id FROM template_history ORDER BY rowid DESC LIMIT 1"
        ).fetchone()
        norm = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()[0]
        receipts_count = conn.execute("SELECT COUNT(*) AS c FROM receipts").fetchone()["c"]
    assert t["version"] == 2
    assert json.loads(t["coords_corrections"]) == proposal_env.hist_coords
    assert hist_count == 2  # h1 + 承認スナップショット
    assert snap["change_reason"] == "template_history_approval"
    assert snap["receipt_id"] == "R1"
    assert json.loads(norm)["name"] == "山田太郎"
    assert receipts_count == 1  # process_input_json 再実行による二重登録なし
    data = json.loads(proposal_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田太郎"
    assert data["amount"] == 3800


def test_approve_then_no_proposal_again(proposal_env):
    """承認後は差分なし → build_for_receipt None（再描画でカード消滅・Q5=A）。"""
    from app.services.correction_approval_service import CorrectionApprovalService

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    assert svc.approve(proposal_env.file_stem) is True
    assert svc.build_for_receipt(proposal_env.file_stem) is None
    assert svc.list_pending_proposals("2026-01") == []


def test_approve_raises_not_found_when_no_proposal(proposal_env):
    """候補なし → ProposalNotFoundError（route は 404 へマップ）。"""
    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        ProposalNotFoundError,
    )

    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db)
    with pytest.raises(ProposalNotFoundError):
        svc.approve("NO_SUCH_STEM")


def test_approve_raises_unavailable_when_no_db(proposal_env):
    """DB 未選択 → CorrectionServiceUnavailable（route は 503 へマップ）。"""
    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        CorrectionServiceUnavailable,
    )

    svc = CorrectionApprovalService(proposal_env.out_dir, None)
    with pytest.raises(CorrectionServiceUnavailable):
        svc.approve(proposal_env.file_stem)


def test_approve_raises_conflict_when_shared_approve_fails(proposal_env):
    """共有 approve が False → CorrectionConflictError（route は 409 へマップ）。fake 注入で DI  seams も検証。"""
    from unittest.mock import MagicMock

    from app.services.correction_approval_service import (
        CorrectionApprovalService,
        CorrectionConflictError,
    )

    fake = MagicMock()
    fake.build_proposal.return_value = {
        "clinic": "あおばクリニック",
        "clinic_id": "c1",
        "history": {},
        "corrections": {"name": {"before": "山田", "after": "山田太郎"}},
        "approved_coords": {"name": _box(100, 110)},
    }
    fake.approve.return_value = False
    svc = CorrectionApprovalService(proposal_env.out_dir, proposal_env.db, proposal_service=fake)
    with pytest.raises(CorrectionConflictError):
        svc.approve(proposal_env.file_stem)
    fake.approve.assert_called_once()
```

### Step 2: 失敗確認

```bash
uv run pytest tests/test_correction_approval_service.py -q
```

期待出力: **5 failed, 10 passed**（`AttributeError: 'CorrectionApprovalService' object has no attribute 'approve'`）。

### Step 3: 最小実装（`app/services/correction_approval_service.py` に `approve` を追加）

`reject` メソッドの前に（またはクラス内どこでもよい）以下を追加する:

```python
    def approve(self, file_stem: str) -> bool:
        """明示承認: proposal を再構築してから共有 approve（#75）で反映する。

        反映対象（templates.coords_corrections + 履歴スナップショット + 受信レシートの
        structured data）は共有サービス側で単一トランザクション。process_input_json は
        再実行しない（receipt 二重登録禁止・#75 契約）。

        Raises:
            CorrectionServiceUnavailable: db_path 未設定（→ route は 503）。
            ProposalNotFoundError: 補正候補なし / 不正参照（→ route は 404）。
            CorrectionConflictError: 共有 approve が False（テンプレ未学習・非 topmost・
                structured ファイル書込失敗等。DB 更新済みだがファイル未反映の
                部分反映リスクを含む。→ route は 409）。

        Returns:
            True（反映成功）。False は返さず例外で通知する（route が HTTP エラーにマップするため）。
        """
        if self.db_path is None:
            raise CorrectionServiceUnavailable("DB が設定されていません")
        proposal = self.build_for_receipt(file_stem)
        if proposal is None:
            raise ProposalNotFoundError(f"補正候補がありません: {file_stem}")
        try:
            applied = self._proposal().approve(proposal, self.db_path)
        except ValueError as exc:
            # 共有 Tx 内の ValueError（receipt 行不在など）は全体ロールバック済み。
            raise CorrectionConflictError(f"補正の反映に失敗しました: {exc}") from exc
        if not applied:
            raise CorrectionConflictError(
                "補正の反映に失敗しました（テンプレ未学習 / 非 topmost / structured ファイル書込失敗）"
            )
        return True
```

### Step 4: 通過確認

```bash
uv run pytest tests/test_correction_approval_service.py -q
uv run black app/services/correction_approval_service.py
```

期待出力: **15 passed**。

### Step 5

コミット（要確認）: `feat #79: CorrectionApprovalService approve（共有 #75 反映 + 例外マップ）`

---

## T3: Web routes + templates + ハッピーパス Web テスト

**優先度: 高** — トップページ（`/`）の「表示名」一覧の上部への補正案カード表示と、明示承認・拒否の
fetch エンドポイント。「読み込む」→ 非同期処理 → reload で一件ずつ現れる（plan.md Q1）。
route は薄い境界（Busy ガード → サービス呼出 → 例外の HTTPException 化 → 断片返却）のみ。

### Step 1: 失敗テスト（`tests/test_web.py` に追記）

`tests/test_web.py` の末尾に以下を追加する（fixture + helper + 6 テスト）:

```python
# --- Issue #79: template_history 補正案の Web 承認 UI / API ---


def _correction_box(y0: int, y1: int) -> list:
    return [[0, y0], [100, y0], [100, y1], [0, y1]]


@pytest.fixture
def correction_env(tmp_path: Path):
    """補正候補が作られるフルセット（tests/test_correction_approval_service.py と同じ形状）。"""
    import json as _json
    from types import SimpleNamespace

    from app.db import insert_receipt, insert_template_history, upsert_clinic, upsert_template

    db = tmp_path / "corr_db.sqlite3"
    run_migrations(db, SCHEMA_PATH)
    out_dir = tmp_path / "output_json"
    out_dir.mkdir()

    upsert_clinic(db, "c1", "あおばクリニック")
    hist_coords = {"name": _correction_box(100, 110), "amount": _correction_box(15, 25)}
    upsert_template(db, "t1", "c1", 1, {"name": _correction_box(900, 910)}, coord_basis="topmost")
    insert_template_history(db, "h1", "t1", "c1", 1, hist_coords, _json.dumps(["name", "amount"]))

    raw_path = out_dir / "IMG_001_100-raw_data.json"
    structured_path = out_dir / "IMG_001_100-structured_data.json"
    entries = [
        {"text": "山田太郎", "confidence": 0.9, "box": _correction_box(100, 110)},
        {"text": "-様", "confidence": 0.9, "box": _correction_box(500, 510)},
        {"text": "3,800円", "confidence": 0.9, "box": _correction_box(15, 25)},
    ]
    structured = {"name": "山田", "clinic": "あおばクリニック", "amount": 3500, "date": "2026-01-15"}
    write_json_atomic(raw_path, entries)
    write_json_atomic(structured_path, structured)
    insert_receipt(db, "R1", str(raw_path), None, dict(structured))
    return SimpleNamespace(
        db=db,
        out_dir=out_dir,
        file_stem="IMG_001_100",
        structured_path=structured_path,
        hist_coords=hist_coords,
    )


@pytest.fixture
def correction_client(correction_env):
    """補正候補環境込みの TestClient。in-memory 拒否記録（Q3=A）を分離する。"""
    from app.services.correction_approval_service import reset_rejections

    reset_rejections()
    app = create_app(output_dir=str(correction_env.out_dir), db_path=str(correction_env.db))
    with TestClient(app) as c:
        yield c
    reset_rejections()


def _template_version(db: Path) -> int:
    conn = sqlite3.connect(str(db))
    try:
        return conn.execute("SELECT version FROM templates WHERE id='t1'").fetchone()[0]
    finally:
        conn.close()


def test_index_page_shows_correction_card(correction_client):
    """受け入れ条件: トップページの表示名一覧の上部で差分フィールドと補正前後を確認できる + 明示的な承認/拒否ボタン。"""
    resp = correction_client.get("/")
    assert resp.status_code == 200
    assert "あおばクリニック" in resp.text
    assert "name: 山田 → 山田太郎" in resp.text
    assert "amount: 3500 → 3800" in resp.text
    # 明示的な承認・拒否ボタンが存在する（fetch 基: data-file-stem + イベント委譲。form ではない）
    assert "correction-approve" in resp.text
    assert 'data-file-stem="IMG_001_100"' in resp.text
    assert "correction-reject" in resp.text
    # 補正セクションは表示名一覧の直上
    assert '<div id="correction-region">' in resp.text
    assert "表示名" in resp.text


def test_index_no_card_when_no_proposal(client):
    """受け入れ条件: 候補なし（raw/receipt 無し）→ 承認カードが表示されない。"""
    resp = client.get("/")
    assert resp.status_code == 200
    assert "補正候補はありません" in resp.text
    assert "correction-card" not in resp.text


def test_render_does_not_approve(correction_client, correction_env):
    """受け入れ条件: 表示・fetch 再描画だけでは承認済みにならない（GET は DB 不変）。"""
    assert correction_client.get("/").status_code == 200
    assert _template_version(correction_env.db) == 1


def test_get_corrections_fragment(correction_client):
    """GET /corrections は断片のみを返す。"""
    resp = correction_client.get("/corrections")
    assert resp.status_code == 200
    assert "<html" not in resp.text.lower()
    assert "name: 山田 → 山田太郎" in resp.text


def test_approve_endpoint_updates_and_returns_fragment(correction_client, correction_env):
    """明示承認 POST → 共有反映 + 補正セクション断片（承認カード消滅）。"""
    resp = correction_client.post("/corrections/IMG_001_100/approve")
    assert resp.status_code == 200
    assert "<html" not in resp.text.lower()
    assert "correction-card" not in resp.text
    assert "補正候補はありません" in resp.text
    assert _template_version(correction_env.db) == 2
    import json as _json

    data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田太郎"
    assert data["amount"] == 3800
    # 「同じ画像に同じ判断を二度要求しない」: 承認後の後続 GET / でもカードが出ない（build_proposal 差分なし）
    resp2 = correction_client.get("/")
    assert resp2.status_code == 200
    assert "correction-card" not in resp2.text


def test_reject_endpoint_leaves_db_unchanged(correction_client, correction_env):
    """明示拒否 → DB / structured data 不変 + カード非表示（Q3=A）。"""
    resp = correction_client.post("/corrections/IMG_001_100/reject")
    assert resp.status_code == 200
    assert "<html" not in resp.text.lower()
    assert "補正候補はありません" in resp.text
    assert _template_version(correction_env.db) == 1
    conn = sqlite3.connect(str(correction_env.db))
    try:
        hist = conn.execute("SELECT COUNT(*) FROM template_history").fetchone()[0]
        norm = conn.execute("SELECT normalized_json FROM receipts WHERE id='R1'").fetchone()[0]
    finally:
        conn.close()
    assert hist == 1
    import json as _json

    assert _json.loads(norm)["name"] == "山田"
    data = _json.loads(correction_env.structured_path.read_text(encoding="utf-8"))
    assert data["name"] == "山田"
    # 「同じ画像に同じ判断を二度要求しない」（CLI #77 原則）: 拒否後の後続 GET / でもカードが出ない
    resp2 = correction_client.get("/")
    assert resp2.status_code == 200
    assert "correction-card" not in resp2.text
    assert "補正候補はありません" in resp2.text
```

### Step 2: 失敗確認

```bash
uv run pytest tests/test_web.py -q
```

期待出力: **5 failed, 68 passed**。新テスト 6 件の内、
`test_index_page_shows_correction_card` / `test_index_no_card_when_no_proposal` /
`test_get_corrections_fragment` / `test_approve_endpoint_updates_and_returns_fragment` /
`test_reject_endpoint_leaves_db_unchanged` の 5 件が RED（ルート未登録のため `/` にカード無し・
`correction-region` 無し・`GET /corrections` と POST approve/reject は 404）。
`test_render_does_not_approve` は実装前に GREEN —「GET 後の DB 不変」を示す**副作用なし回帰テスト**
であり、実装前でも成立する nature のテスト（RED を要求しない）。既存 67 は green のまま。

### Step 3: 最小実装

#### 3a. `app/web/server.py` — import 追加（ファイル冒頭の import 群に）

```python
from app.services.correction_approval_service import CorrectionApprovalService
```

例外クラス（`CorrectionConflictError` / `CorrectionServiceUnavailable` /
`ProposalNotFoundError`）の import は **T4**（例外マップ導入時）に追加する。

#### 3b.（T4 へ予約 — module-level `_is_safe_file_stem` は T4 で file_stem ガードと共に追加）

#### 3c. `app/web/server.py` — `create_app` 内: 依存・ヘルパ（`get_receipt_list_service` の後に追加）

Busy ガード（`_require_correction_not_busy`）と file_stem ガード（`_require_safe_file_stem`）は
**T4** で追加する（T3 はハッピーパスのみ。ガード・例外マップの RED を T4 に保つため）。

```python
    def get_correction_approval_service(
        output_dir: Path = Depends(get_output_dir),
        db_path: Path | None = Depends(get_db_path),
    ) -> CorrectionApprovalService:
        """トップページの表示名一覧の上部の補正案サービス（Issue #79）。計算・反映は共有 #75 に委譲済み。"""
        return CorrectionApprovalService(output_dir, db_path)

    def _correction_context(service: CorrectionApprovalService) -> dict:
        """補正セクション断片の文脈（描画時全保留案・month なし・Q1c=A）。"""
        return {"correction_proposals": service.list_pending_proposals()}
```

#### 3d. `app/web/server.py` — `read_root` の差し替え（既存関数全体を置換）

トップページ（`/`）が補正案の表示対象（Q1 修正）。既存の `read_root`（`/` → index.html）を
以下に差し替える（`items` + `ctl` に補正コンテキストを追加）:

```python
    @app.get("/", response_class=HTMLResponse)
    async def read_root(
        request: Request,
        service: ReceiptService = Depends(get_receipt_service),
        correction_service: CorrectionApprovalService = Depends(get_correction_approval_service),
    ):
        """一覧ページ（操作パネル + 状態バー + 補正案 + 表示名一覧）を表示"""
        items = service.get_all_receipts()
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "items": items,
                "ctl": controller.get_status(),
                "correction_proposals": correction_service.list_pending_proposals(),
            },
        )
```

#### 3e. `app/web/server.py` — 補正エンドポイント 3 件（`receipt_list_update_compensation` の後に追加）

**T3 はハッピーパスのみ**。Busy ガード・file_stem ガード・例外→HTTP（404/409/503）マップは
**T4** で追加する（T4 の失敗経路テストを RED に保つため。T3 の route は正常系のときのみ
完走し、異常系は T4 までは未マップ = 500 伝播という中間状態）。
トップページは fetch 基のため approve/reject は form/month を読まない（`file_stem` のみ送る）。

```python
    @app.get("/corrections", response_class=HTMLResponse)
    async def correction_list_fragment(
        request: Request,
        service: CorrectionApprovalService = Depends(get_correction_approval_service),
    ):
        """補正案断片（GET /corrections）。fetch 再取得・テスト用。"""
        return templates.TemplateResponse(
            request=request, name="corrections.html", context=_correction_context(service)
        )

    @app.post("/corrections/{file_stem}/approve", response_class=HTMLResponse)
    async def approve_correction(
        file_stem: str,
        request: Request,
        service: CorrectionApprovalService = Depends(get_correction_approval_service),
    ):
        """明示承認: POST のときのみ共有サービス（#75）の承認・反映を実行する（fetch）。

        表示・選択だけでは承認にならない（受け入れ条件）。proposal 本体は
        サーバー側で再構築する（クライアントから approved_coords 等を受け取らない = 改ざん防止）。
        ※ T3 はハッピーパスのみ。ガード・例外マップは T4 で追加。
        """
        service.approve(file_stem)
        return templates.TemplateResponse(
            request=request, name="corrections.html", context=_correction_context(service)
        )

    @app.post("/corrections/{file_stem}/reject", response_class=HTMLResponse)
    async def reject_correction(
        file_stem: str,
        request: Request,
        service: CorrectionApprovalService = Depends(get_correction_approval_service),
    ):
        """明示拒否: 共有 approve を呼ばない（templates / structured data 不変）。"""
        service.reject(file_stem)
        return templates.TemplateResponse(
            request=request, name="corrections.html", context=_correction_context(service)
        )
```

#### 3f. `app/web/templates/index.html` — 表示名一覧の直上に補正セクション追加 + fetch JS

(1) `{% if items %}` の表示名一覧の直前（状態バー `#status-bar` の後）に補正セクションを挿入:

```html
    <!-- 補正案セクション（Issue #79）: 表示名一覧の直上。承認/拒否は fetch 基（htmx ではない） -->
    <div id="correction-region">
        {% include "corrections.html" %}
    </div>
```

(2) `<script>` 内に `decideCorrection` 関数（`postForm` の近く）を追加し、`DOMContentLoaded` 内で
イベント委譲を追加する（断片 swap で差し込まれる動的ボタンにも有効）:

```javascript
        async function decideCorrection(fileStem, action) {
            try {
                const resp = await fetch('/corrections/' + encodeURIComponent(fileStem) + '/' + action, { method: 'POST' });
                if (!resp.ok) {
                    let detail = String(resp.status);
                    try {
                        const j = await resp.json();
                        if (j.detail) { detail = j.detail; }
                    } catch (e) { /* JSON でなければステータス番号のまま */ }
                    throw new Error(detail);
                }
                const region = document.getElementById('correction-region');
                if (region) { region.innerHTML = await resp.text(); }
                showError('');
            } catch (e) { showError(e.message); }
        }
```

```javascript
            // 補正案の承認/拒否: fetch POST + 断片 swap（Issue #79）
            document.addEventListener('click', async (e) => {
                const btn = e.target.closest('.correction-approve, .correction-reject');
                if (!btn) { return; }
                const action = btn.classList.contains('correction-approve') ? 'approve' : 'reject';
                await decideCorrection(btn.dataset.fileStem, action);
            });
```

#### 3g. `app/web/templates/corrections.html` — 新規

```html
{# 補正案断片（Issue #79）。承認/拒否 fetch の swap 対象（#correction-region の innerHTML）。 #}
{# トップページは htmx ではない: ボタンは data-file-stem 持ち、index.html のイベント委譲が fetch POST する #}
{% if correction_proposals %}
<div id="correction-cards">
    <h3>補正案（template_history）</h3>
    {% for proposal in correction_proposals %}
    <div class="correction-card" data-file-stem="{{ proposal.file_stem }}">
        <p><strong>{{ proposal.clinic }}</strong></p>
        <ul>
            {% for field, diff in proposal.corrections.items() %}
            <li>{{ field }}: {{ diff.before }} → {{ diff.after }}</li>
            {% endfor %}
        </ul>
        {# 明示承認: 表示・選択ではなくボタン押下（POST）のときのみ反映が実行される #}
        <button type="button" class="correction-approve" data-file-stem="{{ proposal.file_stem }}">はい（承認して反映）</button>
        <button type="button" class="correction-reject" data-file-stem="{{ proposal.file_stem }}">いいえ（拒否・DB 不変）</button>
    </div>
    {% endfor %}
</div>
{% else %}
<p id="no-correction-candidates">補正候補はありません</p>
{% endif %}
```

**注意**: `→` は HTML 実体（`&rarr;`）ではなく literal 文字で書く（`response.text` は
エンティティをデコードしないため、テストの `"name: 山田 → 山田太郎"` 一致には literal が必要）。

### Step 4: 通過確認

```bash
uv run pytest tests/test_web.py -q
uv run black app/web/server.py
```

期待出力: **73 passed**（既存 67 + 新規 6）。

### Step 5

コミット（要確認）: `feat #79: Web 補正承認 UI（トップページ表示名の上部カード・承認/拒否 fetch エンドポイント）`

---

## T4: 失敗経路 404 / 409 / 503 + file_stem ガード + loopback/パス制限確認

**優先度: 中** — 受け入れ条件の失敗経路テストと、既存ガード維持の確認。

### Step 1: 失敗テスト（`tests/test_web.py` に追記）

T3 のテスト群の後に以下 4 テストを追加する:

```python
def test_approve_404_when_no_proposal(correction_client):
    """不正な receipt / 候補なし → 404 + サービス由来 detail（ルーティング 404 と区別できる）。"""
    resp = correction_client.post("/corrections/NO_SUCH_STEM/approve")
    assert resp.status_code == 404
    assert "補正候補がありません" in resp.json()["detail"]


def test_approve_503_when_db_not_selected(correction_env):
    """DB 未選択 → 503（サービス利用不可）。"""
    app = create_app(output_dir=str(correction_env.out_dir), db_path=None)
    with TestClient(app) as c:
        resp = c.post("/corrections/IMG_001_100/approve")
    assert resp.status_code == 503


def test_correction_endpoints_409_when_controller_busy(correction_env):
    """Q2=A: ロック中（scan 処理中）→ 承認・拒否とも 409（既存 WatchBusyError→409 踏襲）+ DB 不変。"""
    from app.services.watch_controller import WatchController

    base = correction_env.db.parent
    ctl = WatchController(
        input_dir=str(base / "input"),
        output_dir=str(correction_env.out_dir),
        processed_dir=str(base / "processed"),
        failed_dir=str(base / "failed"),
        db_path=str(correction_env.db),
        data_dir=str(base / "data"),
        scan_fn=lambda *a, **k: None,
        ocr_factory=lambda: object(),
    )
    ctl._is_processing = True  # テスト専用注入: scan 処理中を再現
    app = create_app(output_dir=str(correction_env.out_dir), controller=ctl)
    with TestClient(app) as c:
        approve = c.post("/corrections/IMG_001_100/approve")
        reject = c.post("/corrections/IMG_001_100/reject")
    assert approve.status_code == 409
    assert reject.status_code == 409
    assert _template_version(correction_env.db) == 1


def test_correction_file_stem_guard():
    """パストラバーサル防止: 区切り / `..` を含む file_stem は route が 400 で拒否する。"""
    from app.web.server import _is_safe_file_stem

    assert _is_safe_file_stem("IMG_001_100") is True
    assert _is_safe_file_stem("../etc") is False
    assert _is_safe_file_stem("a/b") is False
    assert _is_safe_file_stem("a\\b") is False
    assert _is_safe_file_stem("") is False
```

### Step 2: 失敗確認

```bash
uv run pytest tests/test_web.py -q
```

期待出力: **4 failed, 73 passed**（T3 実装後の test_web 73 件 + 新テスト 4 件）。RED の内訳:
- `test_approve_404_when_no_proposal` / `test_approve_503_when_db_not_selected` —
  T3 の route は例外マップが無いため `ProposalNotFoundError` / `CorrectionServiceUnavailable` が
  TestClient（`raise_server_exceptions=True` 既定）でそのまま伝播しテストが失敗する。
- `test_correction_endpoints_409_when_controller_busy` — ガード未追加のため busy 判定されず
  承認が実行され 200 が返る（409 期待に一致しない + version が 2 になる）。
- `test_correction_file_stem_guard` — `_is_safe_file_stem` 未定義の ImportError。

### Step 3: 実装（ガード + 例外マップの追加）

T3 の route はハッピーパスのみだった。本 Task で **ガード・file_stem 検証・例外→HTTP マップ**を
追加する（T4 の 4 テストを GREEN にする差分のみ）。

#### 3a. `app/web/server.py` — import 拡張（T3 3a の 1 行を置換）

```python
from app.services.correction_approval_service import (
    CorrectionApprovalService,
    CorrectionConflictError,
    CorrectionServiceUnavailable,
    ProposalNotFoundError,
)
```

#### 3b. `app/web/server.py` — module-level ガード関数（`_parse_names` の近くに追加）

```python
def _is_safe_file_stem(file_stem: str) -> bool:
    """file_stem が空でなく、パス区切り・バックスラッシュ・`..` を含まないこと（パストラバーサル防止）。"""
    return bool(file_stem) and "/" not in file_stem and "\\" not in file_stem and ".." not in file_stem
```

#### 3c. `app/web/server.py` — `create_app` 内: ガードヘルパ（`_correction_context` の後に追加）

```python
    def _require_correction_not_busy() -> None:
        """[Q2=A] ロック中（scan 処理中 / 処理待ち）→ 409（既存 WatchBusyError→409 方針踏襲）。"""
        if controller.is_processing or controller.pending_process:
            raise HTTPException(status_code=409, detail=watch_controller.BUSY_MESSAGE)

    def _require_safe_file_stem(file_stem: str) -> None:
        """パストラバーサル防止: 区切り / `..` を含む file_stem は 400。"""
        if not _is_safe_file_stem(file_stem):
            raise HTTPException(status_code=400, detail="不正な file_stem です")
```

#### 3d. `app/web/server.py` — T3 の approve / reject route の本体を差し替え

`approve_correction` の docstring 末尾の「※ T3 はハッピーパスのみ…」の注記を削除し、
関数本体の**先頭**にガード 2 行、`service.approve(file_stem)` を try/except で包む
（T3 の route は form/month を読まないため `form = ...` 行は無い）。
`reject_correction` にも同じガード 2 行を `service.reject(file_stem)` の前に追加する
（reject はドメイン例外を raise しないため try/except は不要）。

```python
        _require_correction_not_busy()
        _require_safe_file_stem(file_stem)
        try:
            service.approve(file_stem)
        except CorrectionServiceUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e))
        except ProposalNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except CorrectionConflictError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return templates.TemplateResponse(
            request=request, name="corrections.html", context=_correction_context(service)
        )
```

`reject_correction` の本体（try/except なし）:

```python
        _require_correction_not_busy()
        _require_safe_file_stem(file_stem)
        service.reject(file_stem)
        return templates.TemplateResponse(
            request=request, name="corrections.html", context=_correction_context(service)
        )
```

detail の根拠: 404 = `ProposalNotFoundError` の str（`f"補正候補がありません: {file_stem}"`）、
409 = `watch_controller.BUSY_MESSAGE`（`"処理中です。完了までお待ちください"`）、
503 = `CorrectionServiceUnavailable` の str（`"DB が設定されていません"`）。
`test_approve_404_when_no_proposal` は detail 一致（`"補正候補がありません"`）で
ルーティング 404（detail `"Not Found"`）と区別して検証する。

### Step 4: 通過確認 + loopback / パス制限維持の確認

```bash
uv run pytest tests/test_web.py -q
# 受け入れ条件: loopback-host ガードとパス制限が維持されていることの確認（既存テスト）
uv run pytest "tests/test_args.py::test_is_loopback_host_accepts_loopback" \
    "tests/test_args.py::test_is_loopback_host_rejects_non_loopback" \
    "tests/test_web.py::test_config_rejects_path_outside_home" -v
```

期待出力: `tests/test_web.py` = **77 passed**（73 + 新規 4）。
ループバック/パス制限 3 テスト = **3 passed**。

### Step 5

コミット（要確認）: `feat #79: Web 補正承認のガード・失敗経路マッピング（404/409/503）+ テスト`

---

## T5: docs / spec 更新（任意）

**優先度: 低** — 実装反映後の文書化。T1〜T4 のマージ後に実施してよい。

### 内容

1. **`specs/template-history-web-approval-spec.md`（新規・feature 起点命名）**:
   背景 / アーキテクチャ（`CorrectionApprovalService` → 共有 #75 委譲）/ 表示ルール
   （トップページの表示名一覧の上部・描画時全保留案・差分フィールドのみ・拒否記録・
   「読み込む」トリガー・一件ずつ）/ エンドポイント一覧と 404・409・503 マップ /
   決定事項表（Q1〜Q5 の採用案）/ 受け入れ条件との対応 /
   検証結果（テスト数・実測）。frontmatter に `created:` / `updated:`。
2. **`.hermes/rules/`**: Web 承認の運用（承認は明示 POST・拒否は in-memory・
   「読み込む」トリガー・一件ずつ・描画時全保留案・DB 反映は #75 委譲）を既存 rule
   （`template-history-reference.md` 等）に追記、または新 rule 化して `AGENTS.md` の
   関連ファイル一覧にリンク追加。
3. **`AGENTS.md`**: ディレクトリ構成に `app/services/correction_approval_service.py`
   （`services/` 節）と `app/web/templates/corrections.html` を 1 行ずつ追記。

### コミット（要確認）

`docs #79: Web 補正承認 spec / rules / AGENTS.md 反映`

---

## 最終検証（全 Task 完了後）

```bash
uv run pytest -q
uv run black --check app/ tests/
```

期待出力: **601 passed**（baseline 576 + 新規 service 15 + test_web 追記 10）。
black は変更ファイルのみ clean（pre-existing の未整形は対象外）。

## コミットグループ提案（ユーザー確認前提）

| コミット | メッセージ | 対象ファイル |
|----------|-----------|--------------|
| 1 | `docs #79: tasks/issue_79 実装計画・実装タスク` | `tasks/issue_79/plan.md`, `tasks/issue_79/tasks.md` |
| 2 | `feat #79: CorrectionApprovalService（読取系・reject）+ サービス層テスト` | `app/services/correction_approval_service.py`, `tests/test_correction_approval_service.py`（T1 分） |
| 3 | `feat #79: CorrectionApprovalService approve（共有 #75 反映 + 例外マップ）` | 同ファイル（T2 分） |
| 4 | `feat #79: Web 補正承認 UI（トップページ表示名の上部カード・承認/拒否 fetch エンドポイント）` | `app/web/server.py`（T3 分）, `app/web/templates/index.html`, `app/web/templates/corrections.html`, `tests/test_web.py`（T3 分） |
| 5 | `feat #79: Web 補正承認のガード・失敗経路マッピング（404/409/503）+ テスト` | `app/web/server.py`（T4 分: ガード・例外マップ）, `tests/test_web.py`（T4 分） |
| 6（任意） | `docs #79: Web 補正承認 spec / rules / AGENTS.md 反映` | `specs/`, `.hermes/rules/`, `AGENTS.md` |

**注意**: コミット 2/3 は同一ファイルに順次追加分を載せるため、T1 完了時点でコミット 2、
T2 完了時点でコミット 3 とする（ファイル丸ごとを 1 コミットにまとめない）。
`test_correction_approval_service.py` は新規ファイルのため `git status --short` で
追跡状況を確認してから add する（`??` → 通常 add、`ignored` → `git add -f`）。