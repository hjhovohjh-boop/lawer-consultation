"""要件清单法条依据校验的单元测试。"""

from __future__ import annotations

import pytest

import check_basis


@pytest.mark.parametrize(
    ("text", "expected_ids"),
    [
        ("民法典第667条", ["民法典-667"]),
        ("《民法典》第667条、第675条", ["民法典-667", "民法典-675"]),
        ("民法典第667、675条", ["民法典-667", "民法典-675"]),
        ("民法典第670、674、680条", ["民法典-670", "民法典-674", "民法典-680"]),
        ("民法典第667条、刑法第264条", ["民法典-667", "刑法-264"]),
        ("劳动法第44条、劳动合同法第39条", ["劳动法-44", "劳动合同法-39"]),
        (
            "最高人民法院关于审理民间借贷案件适用法律若干问题的规定第1条",
            ["民间借贷规定-1"],
        ),
        ("某省条例第3条", ["某省条例-3"]),
    ],
)
def test_normalize_basis_supports_common_forms(text: str, expected_ids: list[str]) -> None:
    assert [article_id for article_id, _ in check_basis.normalize_basis(text)] == expected_ids


def test_normalize_basis_without_law_name_is_unsupported() -> None:
    assert check_basis.normalize_basis("第667条") == []


def test_check_basis_main_passes_and_fails(tmp_path, capsys) -> None:
    laws_dir = tmp_path / "laws"
    req_dir = tmp_path / "requirements"
    laws_dir.mkdir()
    req_dir.mkdir()
    (laws_dir / "民法典.jsonl").write_text(
        '{"id": "民法典-667", "law": "中华人民共和国民法典", "article": "第六百六十七条", "text": "x"}\n'
        '{"id": "民法典-675", "law": "中华人民共和国民法典", "article": "第六百七十五条", "text": "x"}\n',
        encoding="utf-8",
    )
    requirement = req_dir / "民间借贷.yaml"
    requirement.write_text(
        "requirements:\n"
        "  - id: lending_intent\n"
        "    legal_basis: ['民法典第667、675条']\n",
        encoding="utf-8",
    )

    assert check_basis.main(["--requirements", str(req_dir), "--laws", str(laws_dir)]) == 0
    assert "校验通过" in capsys.readouterr().out

    requirement.write_text(
        "requirements:\n"
        "  - id: limitation\n"
        "    legal_basis: ['民法典第188条']\n",
        encoding="utf-8",
    )
    assert check_basis.main(["--requirements", str(req_dir), "--laws", str(laws_dir)]) == 1
    assert "未命中" in capsys.readouterr().out
