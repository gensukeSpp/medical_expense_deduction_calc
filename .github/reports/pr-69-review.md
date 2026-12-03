# PR #69 レビュー: fix #261201 Issue #65 候補名 → coords_corrections

- 対象: https://github.com/gensukeSpp/medical_expense_deduction_calc/pull/69
- ブランチ: fix/65-clinic-template-selection → main（PR head = f5f5419、ローカルと一致）
- 比較基準: origin/main ... pr-69（gh pr diff 69 と同一の変更範囲）
- 検証: `uv run pytest tests/test_llm_wrapper.py tests/test_structural_parser.py -q` = 32 passed
- コードは変更していない（レビュー記録の作成のみ）

## 参照資料の確認

- Issue #65: 存在・内容一致。受け入れ条件は「IMG_20260929_104357 で clinic = なの花薬局札幌二十四軒店」「DB テンプレートなしは最初の候補を採択」。
- Issue #66（proximity 閾値 20px/50px 不整合）、#67（浮動小数点境界）: 存在。spec の記述と整合。
- specs/clinic-template-selection-spec.md: PR に含まれる（新規）。実装と概ね整合（後述の差異を除く）。
- tasks/issue_65/plan.md, tasks.md: PR に含まれる。実装計画の記録。
- docs/architecture/: 対象外（AGENTS.md の規定どおり確認しない）。
- knowledge graph (review context): changed_files を明示して実行。結果は「変更ノード 86 / 影響ノード 29（15 ファイル）」。テスト未カバー関数の指摘は既存関数が中心で、本 PR 固有の欠陥の根拠にはしない。

## 総評

調剤薬局レシートで、モック抽出が先頭の医療機関名（しんかメンタルクリニック）を返す問題に対し、OCR 順の clinic 候補を列挙し、DB テンプレート coords_corrections["clinic"] との中心距離（閾値 50px）で候補を選ぶ仕組みを追加している。変更は `_apply_template_corrections` の Step0 挿入とヘルパー 3 関数に限定され、DB スキーマ変更はない。テンプレートを持たない既存レシートは従来チェーンにフォールバックするため、既存挙動への影響は小さい。テストは 32 件通過。

ただし、Issue 本文の受け入れ条件との食い違い（指摘 1）と、候補抽出の正規化不整合（指摘 2）は、マージ前に確認・修正が必要と判断する。

## 良い点

- 判定層を `_apply_template_corrections`（DB と ocr_entries を保持する層）に置き、抽出層へ DB 結合を持ち込んでいない。
- `_CLINIC_NAME_RE` の切り出しで `extract_clinic_from_lines` の既存挙動を保っている（正規表現は同一）。
- date 基準テンプレートを候補選択から除外しており、#40 と同じ設計方針に揃っている。
- 閾値は既存の `DEFAULT_PROXIMITY_THRESHOLD` を再利用し、#66/#67 に切り分けている。
- 統合テストで「テンプレートあり → 薬局名採用」「テンプレートなし → 従来の先頭候補」の両方を検証している。レイアウトマッチ（Step3）では落ちるよう amount を外座標にして、Step0 単独の効果を確かめる工夫がある。
- spec / plan / tasks がコードと対応しており、判断の経緯（案A/案D）が追跡できる。

## 指摘事項

### 1. [高] テンプレートなし候補の扱いが Issue 本文と食い違う（未確認の設計判断）

- 場所: app/structural_parser.py Step0 / select_clinic_by_template（`if not template: continue`）、specs/clinic-template-selection-spec.md の「テンプレート無し候補 = スキップ（案A）」
- Issue #65 本文の判定規則: 「DB テンプレートなし: 最初の候補をそのまま採択する」
- 実装: テンプレートなしの候補は飛ばして次の候補を見る（案A）。
- 問題: Issue 本文の規則を文字どおり適用すると、先頭候補（しんかメンタルクリニック）にテンプレートがない場合はそのまま採択され、受け入れ条件（なの花薬局を採用）を満たさない。そのため Issue の記述自体が矛盾している。実装側はこれを案Aで解消したが、その根拠は clarify がタイムアウトして未回答だった、という経緯。plan.md にも「【要認識】」と記録されている。
- 影響: 案Aでは「先頭候補にテンプレートなし・2 番目候補にテンプレートあり・近接」の場合に 2 番目が採用される。これは Issue 本文の「最初の候補を採択」とは異なる挙動。
- 対応: マージ前にユーザーへ確認する。選択肢は (a) 案A のまま spec / Issue 本文を修正する、(b) Issue 本文どおり「先頭候補がテンプレートなしなら即採択」とし、受け入れ条件の方を見直す。現行テスト `test_clinic_receipt_picks_matching_template_candidate` は案Aを前提にしているため、どちらを採るかでテストも変わる。

### 2. [中] 候補抽出が NFKC 正規化を行わず、モック抽出と結果が食い違う（再現確認済み）

- 場所: app/llm_extractor.py `extract_clinic_candidates`（`text = entry.get("text", "")` をそのまま正規表現に通している）
- 根拠: モック抽出は `normalize_lines()`（NFKC 正規化）後の行から clinic を取る（app/llm_extractor.py の `extract_fields`）。一方、候補抽出は生テキストを使う。
- 再現（スクラッチ実行）: 入力 `ｼﾝｶﾒﾝﾀﾙｸﾘﾆｯｸ`（半角カナ）
  - `normalize_lines` → `シンカメンタルクリニック`
  - モック抽出 clinic → `シンカメンタルクリニック`（キーワード一致）
  - `extract_clinic_candidates` → 候補なし（キーワードが生テキストに含まれず除外される）
- 影響: 半角・全角の表記揺れがあるレシートで、候補リストから該当行が落ちる。さらに候補名で `get_clinic_by_name` を引くと、DB の clinic 名（NFKC 済みで保存される）と一致しない。結果として、テンプレートが近接していても採用されず、従来チェーンへ戻る。
- 対応: `extract_clinic_candidates` で `unicodedata.normalize("NFKC", text)` を適用し、`name` も正規化後の文字列にする。`normalize_lines` と同じ正規化を使うこと。テストに半角カナ入力のケースを 1 件追加する。

### 3. [中] Step0 に個別の例外処理がなく、外側の try に巻き込まれる

- 場所: app/structural_parser.py `_apply_template_corrections`（Step0 は外側の `try` 直下）
- 問題: Step2 と Step3 は個別に try/except で囲まれ、失敗しても後続に進める。Step0 は囲まれていないため、DB 読み取りなどで例外が出ると、外側の except に落ち、Step2/Step3 と `get_or_create_clinic` が全て実行されない。
- 影響: 追加した機能の障害が、従来の動作（テキスト類似度・layout）まで巻き添えにする。
- 対応: Step0 を try/except（logger.warning）で囲み、既存 Step2/Step3 と同じ形にする。

### 4. [低] 候補キーワードに「調剤」を含むため、非名称行が候補に入る

- 場所: app/llm_extractor.py `_CLINIC_NAME_RE`（`調剤` を含む）
- 内容: 「調剤日」「調剤報酬」などの行も候補になる。DB に類似名がなければ候補は解決されず無害だが、`find_clinic_by_text_similarity` を余分に走らせる。
- 対応: 現状で実害はないため、必須ではない。候補を絞るなら、正規表現で「調剤薬局」に限定するか、日付・金額を含む行を除外する。

### 5. [低] テストが仕様の境界を十分に固定していない

- 半角カナ入力（指摘 2）のテストがない。
- Step0 で例外が起きた場合（指摘 3）の挙動を確認するテストがない。
- 「先頭候補がテンプレートなし・2 番目が近接」の統合テストは案Aの挙動そのもの。指摘 1 の結論次第で期待値が変わるため、確定後に固定すること。

### 6. [参考] テンプレートの近接判定はテンプレート自身の clinic 名基準

- 候補 X のテンプレートは X の名前で引き、その座標と X の位置を比べる。この設計は spec どおりで問題はない。
- ただし、テンプレートが別レイアウトのレシートから学習されていると、正しい候補でも閾値外になり採用されない。これは #66（閾値の整理）の範囲として扱うのが妥当。

## 改善提案

1. 指摘 1 をユーザーに確認し、結論を Issue #65 本文と spec に反映する（案A か即採択か）。
2. `extract_clinic_candidates` に NFKC 正規化を入れ、半角カナのテストを追加する（指摘 2）。
3. Step0 を try/except で囲む（指摘 3）。
4. spec の「判定仕様」表に、NFKC 正規化の手順を 1 行追記する。
5. 余力があれば「調剤」の扱いを見直す（指摘 4）。

## 次のアクション（タスク番号の割り当て用）

- [高] 指摘 1: テンプレートなし候補の扱いを確定（案A か即採択か）→ Issue #65 / spec 更新
- [中] 指摘 2: 候補抽出の NFKC 正規化 + テスト
- [中] 指摘 3: Step0 の例外隔離
- [低] 指摘 4: 候補キーワードの絞り込み（任意）
- [低] 指摘 5: テスト追加（指摘 2/3 に対応）
- [参考] 指摘 6: #66 で扱う

## 確認できなかった点

- Issue #65 の添付コメントの全文は確認していない（本文のみ確認）。
- graph の影響ノード一覧（spillover 35KB 超）は全件読んでいない。影響ファイルの逆依存は、主に app/db.py・app/coord_search.py・app/normalization.py 経由と見られるが、本 PR の差分はそれらのシグネチャを変えていない。
- 実データ（output_json/IMG_20260929_104357_1796017080-raw_data.json）での再現は未実施。テストは同じ座標を使った合成データで検証している。
