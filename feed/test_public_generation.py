import json
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import public_generation as public


class PublicGenerationTest(unittest.TestCase):
    now = datetime(2026, 12, 2, tzinfo=timezone.utc)

    def test_civic_uses_only_index_title_and_filters_contacts(self):
        url = "https://ceo.dobong.go.kr/bbs.asp?pcode=123"
        safe = {"source_id": "123", "url": url, "title": "공원 입구 보행로 경사로 설치 요청",
                "description": "본문 개인정보 비공개", "index_only": True}
        unsafe = dict(safe, source_id="456", title="전화 010-1234-5678 보행로 문의")
        pool = public.candidates("civic", [unsafe, safe], [], self.now)
        item, = pool.values()
        self.assertEqual(item["source"], safe["title"])

    def test_publish_accepts_only_valid_known_evidence_and_uses_real_url(self):
        ident = "auto-insights-example"
        source = "New automation tools now support workflow schedules."
        url = "https://news.microsoft.com/source/news"
        pool = {ident: {"source": source, "url": url}}
        card = {"id": ident, "title": "반복 업무를 예약하는 도구", "fact": "업무 예약을 지원한다고 발표했습니다.",
                "insight": "같은 일을 일정에 맞춰 실행할 수 있습니다.", "question": "어떤 업무부터 예약할까요?",
                "evidence_quote": source}
        prepared, = public.prepare("insights", {"cards": [card]}, pool, 1)
        self.assertEqual(prepared["url"], url)
        self.assertEqual(set(prepared), {"id", "title", "description", "url"})
        self.assertNotIn(source, prepared["description"])
        for change in ({"id": "unknown"}, {"evidence_quote": "A made-up claim."},
                       {"fact": "연락처는 010-1234-5678입니다."}):
            with self.assertRaises(ValueError):
                public.prepare("insights", {"cards": [dict(card, **change)]}, pool, 1)

    def test_apply_is_idempotent_and_preserves_manual_cards(self):
        old = {"id": "editorial", "title": "편집 카드", "description": "직접 작성한 카드",
               "url": "https://site.example/manual"}
        new = dict(old, id="auto-github-123", url="https://github.com/example/project")
        with TemporaryDirectory() as directory:
            path = Path(directory) / "published.json"
            path.write_text(json.dumps({"version": 1, "cards": [old]}))
            with patch.object(public, "FEED", path):
                self.assertEqual(public.apply([new]), 1)
                self.assertEqual(public.apply([new]), 0)
            self.assertEqual(json.loads(path.read_text())["cards"], [old, new])

    def test_daily_generation_keeps_successes_and_reports_failed_categories(self):
        def generate(group, count):
            self.assertEqual(count, 2)
            if group == "civic":
                raise OSError("Unavailable")
            return [{"id": group}]

        with patch.object(public, "generate", side_effect=generate):
            cards, failed = public.generate_daily(2)

        self.assertEqual(failed, ["civic"])
        self.assertEqual([card["id"] for card in cards],
                         [group for group in public.SOURCES if group != "civic"])
