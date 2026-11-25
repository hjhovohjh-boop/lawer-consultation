"""法条解析脚本的单元测试。"""

from __future__ import annotations

import json

import pytest

import build_laws


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("六百六十七", 667),
        ("十五", 15),
        ("两千", 2000),
        ("一千二百三十四", 1234),
        ("二十三", 23),
        ("一万零一", 10001),
        ("一百零八", 108),
        ("667", 667),
    ],
)
def test_cn_to_int(text: str, expected: int) -> None:
    assert build_laws.cn_to_int(text) == expected


def test_split_articles_merges_and_dedupes() -> None:
    text = (
        "第一条 为了保护民事主体的合法权益，制定本法。\n"
        "第二条 民法调整平等主体之间的人身关系和财产关系。\n"
        "第六百六十七条 借款合同是借款人向贷款人借款的合同。\n"
        "第六百六十七条 借款合同是借款人向贷款人借款的合同。第二款内容。\n"
    )
    items = build_laws.split_articles(text)
    numbers = [number for number, _, _ in items]
    assert numbers == [1, 2, 667]
    # 同一条号出现两次时保留正文更长的一份
    assert "第二款内容" in items[-1][2]


def test_main_writes_expected_jsonl(tmp_path) -> None:
    raw_dir = tmp_path / "raw"
    out_dir = tmp_path / "laws"
    raw_dir.mkdir()
    (raw_dir / "中华人民共和国民法典.txt").write_text(
        "第一条 为了保护民事主体的合法权益，制定本法。\n"
        "第六百六十七条 借款合同是借款人向贷款人借款的合同。\n",
        encoding="utf-8",
    )
    (raw_dir / "manifest.yaml").write_text(
        "sources:\n"
        "  - file: 中华人民共和国民法典.txt\n"
        "    law: 中华人民共和国民法典\n"
        "    abbr: 民法典\n"
        "    effective_from: '2021-01-01'\n"
        "    source_url: https://flk.npc.gov.cn/\n",
        encoding="utf-8",
    )
    # README 等说明文件应被忽略，而不是被当成解析失败
    (raw_dir / "README.md").write_text("# 说明\n这不是法条正文。\n", encoding="utf-8")

    assert build_laws.main(["--raw", str(raw_dir), "--out", str(out_dir)]) == 0

    rows = [
        json.loads(line)
        for line in (out_dir / "民法典.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [row["id"] for row in rows] == ["民法典-1", "民法典-667"]
    assert rows[1]["text"] == "借款合同是借款人向贷款人借款的合同。"
    assert rows[1]["effective_from"] == "2021-01-01"
