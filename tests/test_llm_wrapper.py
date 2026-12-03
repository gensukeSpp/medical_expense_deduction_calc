import sys
from pathlib import Path

# Ensure project root is on sys.path for tests
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.llm_extractor import MockLLMClient
import json


def load_sample(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def test_mock_extractor_normal():
    client = MockLLMClient()
    ocr = load_sample("tasks/issue_4/ocr_sample_normal.json")
    out = client.extract_fields(ocr)
    assert out["clinic"] is not None
    assert out["name"] in ("山田 太郎", "山田 太郎 ", "山田 太郎")
    assert out["amount"] == 3800
    assert out["date"] == "2026-01-15"


def test_mock_extractor_missing_labels():
    client = MockLLMClient()
    ocr = load_sample("tasks/issue_4/ocr_sample_missing_labels.json")
    out = client.extract_fields(ocr)
    assert out["clinic"] == "青葉薬局"
    assert out["amount"] == 4200
    assert out["date"] == "2026-01-10"


def test_mock_extractor_noisy():
    client = MockLLMClient()
    ocr = load_sample("tasks/issue_4/ocr_sample_noisy.json")
    out = client.extract_fields(ocr)
    assert out["amount"] == 12000
    assert out["name"] in ("山田太郎", "山田 太郎", "山田太郎")


def test_extract_name_uses_shimei_prefix():
    """氏名: / 氏名： のプレフィックスから名前を抽出する"""
    from app.llm_extractor import extract_name_from_lines

    assert extract_name_from_lines(["氏名: 山田太郎", "金額: 500円"]) == "山田太郎"
    assert extract_name_from_lines(["氏名：鈴木花子", "500円"]) == "鈴木花子"


def test_extract_name_keeps_kanja_fallback():
    """患者: プレフィックスは下位互換として残す（test_mock_extractor_noisy が依存）"""
    from app.llm_extractor import extract_name_from_lines

    assert extract_name_from_lines(["患者: 山田太郎", "500円"]) == "山田太郎"


def test_extract_name_still_uses_sama_branch():
    """様 サフィックス branch は変更しない（既存動作の維持）"""
    from app.llm_extractor import extract_name_from_lines

    assert extract_name_from_lines(["山田太郎様", "500円"]) == "山田太郎"


def test_extract_clinic_candidates_order_and_boxes():
    """OCR 順に name+box で候補を返す (Issue #65)。"""
    from app.llm_extractor import extract_clinic_candidates

    entries = [
        {
            "text": "しんかメンタルクリニック",
            "confidence": 0.95,
            "box": [[19, 169], [456, 172], [456, 206], [19, 203]],
        },
        {"text": "2026/09/02", "confidence": 0.90, "box": [[10, 235], [400, 238], [400, 269], [10, 265]]},
        {
            "text": "なの花薬局札幌二十四軒店",
            "confidence": 0.97,
            "box": [[11, 959], [474, 951], [474, 988], [11, 996]],
        },
    ]
    cands = extract_clinic_candidates(entries)
    assert [c["name"] for c in cands] == ["しんかメンタルクリニック", "なの花薬局札幌二十四軒店"]
    assert cands[0]["box"] == [[19, 169], [456, 172], [456, 206], [19, 203]]
    assert cands[1]["box"] == [[11, 959], [474, 951], [474, 988], [11, 996]]


def test_extract_clinic_candidates_skips_boxless_and_nonmatches():
    """box なし・非該当エントリは候補に含めない (Issue #65)。"""
    from app.llm_extractor import extract_clinic_candidates

    entries = [
        {
            "text": "しんかメンタルクリニック",
            "confidence": 0.95,
            "box": [[19, 169], [456, 172], [456, 206], [19, 203]],
        },
        {"text": "ただのテキスト", "confidence": 0.90, "box": [[60, 300], [200, 300], [200, 340], [60, 340]]},
        {"text": "なの花薬局札幌二十四軒店", "confidence": 0.97, "box": None},
        {"text": "処方せん", "confidence": 0.90, "box": [[20, 400], [200, 400], [200, 440], [20, 440]]},
    ]
    cands = extract_clinic_candidates(entries)
    assert [c["name"] for c in cands] == ["しんかメンタルクリニック"]
    assert cands[0]["box"] == [[19, 169], [456, 172], [456, 206], [19, 203]]


def test_extract_clinic_candidates_nfkc_normalizes_halfwidth_kana():
    """半角カナ入力を NFKC 正規化して候補に含める (PR #69 レビュー指摘 2)。

    モック抽出（normalize_lines）は NFKC 済みの行から clinic を取るため、
    候補抽出も同一の正規化を適用する。name も正規化後の文字列とし、
    DB clinic 名（NFKC 済み保存）との一致を保証する。
    """
    from app.llm_extractor import extract_clinic_candidates

    entries = [
        {
            "text": "ｼﾝｶﾒﾝﾀﾙｸﾘﾆｯｸ",
            "confidence": 0.95,
            "box": [[19, 169], [456, 172], [456, 206], [19, 203]],
        },
    ]
    cands = extract_clinic_candidates(entries)
    assert [c["name"] for c in cands] == ["シンカメンタルクリニック"]
    assert cands[0]["box"] == [[19, 169], [456, 172], [456, 206], [19, 203]]


def test_extract_clinic_candidates_excludes_date_and_amount_lines():
    """日付・金額を含む「調剤」キーワード行を候補から除外する (PR #69 レビュー指摘 4)。

    「調剤」は `_CLINIC_NAME_RE` のキーワードに含まれるため「調剤日」「調剤報酬」等の
    非名称行もキーワード一致して候補に入る。実害はないものの
    `find_clinic_by_text_similarity` を余分に走らせるため、日付・金額を含む行は
    候補から除外する。名称行（漢数字を含む店名等）は誤除外しない。
    """
    from app.llm_extractor import extract_clinic_candidates

    entries = [
        {
            "text": "調剤日 2026/09/29",
            "confidence": 0.92,
            "box": [[10, 235], [400, 238], [400, 269], [10, 265]],
        },
        {
            "text": "調剤報酬 1,990円",
            "confidence": 0.91,
            "box": [[10, 300], [400, 303], [400, 337], [10, 335]],
        },
        {
            "text": "なの花薬局札幌二十四軒店",
            "confidence": 0.97,
            "box": [[11, 959], [474, 951], [474, 988], [11, 996]],
        },
    ]
    cands = extract_clinic_candidates(entries)
    assert [c["name"] for c in cands] == ["なの花薬局札幌二十四軒店"]
    assert cands[0]["box"] == [[11, 959], [474, 951], [474, 988], [11, 996]]
