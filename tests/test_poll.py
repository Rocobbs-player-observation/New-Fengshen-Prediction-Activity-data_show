import unittest
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from fengshen_poll import build_snapshot, parse_vote, save_snapshot


def page(number, total, posts):
    links = f'<div class="pg"><strong>{number}</strong><span title="共 {total} 页"></span></div>'
    count = '<div class="hm">查看: 20 | 回复: 5</div>'
    pieces = []
    for pid, uid, date, body in posts:
        pieces.append(f'''<div id="post_{pid}"><table><tr><td class="pls"><div class="authi"><a href="home.php?mod=space&amp;uid={uid}">user</a></div></td><td><em id="authorposton{pid}"><span title="{date}">x</span></em><td id="postmessage_{pid}">{body}</td></td></tr></table></div>''')
    return f'<a id="thread_subject">【奉神竞猜活动】故事</a>{links}<div id="postlist">{count}{"".join(pieces)}</div>'


def page_with_visible_timestamps(number, total, posts):
    html = page(number, total, posts)
    for pid, _uid, date, _body in posts:
        html = html.replace(
            f'<span title="{date}">x</span>',
            date,
        )
    return html


class VoteParsingTest(unittest.TestCase):
    def test_common_formats(self):
        self.assertEqual(parse_vote('我选择：ECD'), 'ECD')
        self.assertEqual(parse_vote('E-C-D'), 'ECD')
        self.assertEqual(parse_vote('动物原型：E 礼器原型：C 属性组合：D'), 'ECD')
        self.assertEqual(parse_vote('虎形、虎符、幽灵+机械'), 'ECD')
        self.assertIsNone(parse_vote('我可能选ECD，也可能选ECA'))
        self.assertIsNone(parse_vote('请按格式发'))

    def test_last_eligible_vote_and_quotes(self):
        pages = {
            1: page(1, 2, [
                (3045617, 1, '2026-12-18 10:00:00', '活动原帖 AAA'),
                (3045620, 10, '2026-12-18 10:01:00', '我选择：AAA'),
                (3045621, 11, '2026-12-18 10:02:00', '我选择：ECD'),
            ]),
            2: page(2, 2, [
                (3045622, 10, '2026-12-18 11:00:00', '<div class="quote">原评论AAA</div>我选择：ECD'),
                (3045623, 11, '2026-12-18 11:01:00', '今天还没想好'),
                (3045624, 12, '2027-01-01 00:00:00', '我选择：BBB'),
            ]),
        }
        result = build_snapshot(pages, datetime(2026, 12, 18, tzinfo=timezone.utc))
        self.assertEqual(result['unique_votes'], 2)
        self.assertEqual(result['recognized_replies'], 3)
        self.assertEqual(result['superseded_replies'], 1)
        self.assertEqual(result['unrecognized_replies'], 1)
        self.assertEqual(next(x for x in result['combinations'] if x['code']=='ECD')['count'], 2)
        self.assertEqual(result['marginals']['animal'][4]['count'], 2)

    def test_visible_timestamp_without_title_is_parsed(self):
        html = page_with_visible_timestamps(2, 2, [
            (3045622, 10, '2026-12-18 11:00:00', '我选择：ECD'),
        ])
        result = build_snapshot({
            1: page(1, 2, [(3045621, 11, '2026-12-18 10:02:00', '我选择：AAA')]),
            2: html,
        }, datetime(2026, 12, 18, tzinfo=timezone.utc))
        self.assertEqual(result['unique_votes'], 2)
        self.assertEqual(result['recognized_replies'], 2)

    def test_incomplete_scan_never_publishes(self):
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            build_snapshot({1: page(1, 2, [])})

    def test_saved_history_appends_aggregate_only_rankable_snapshots(self):
        initial = build_snapshot({1: page(1, 1, [
            (3045620, 10, '2026-12-18 10:01:00', '我选择：ECD'),
        ])}, datetime(2026, 12, 18, tzinfo=timezone.utc))
        later = build_snapshot({1: page(1, 1, [
            (3045620, 10, '2026-12-18 10:01:00', '我选择：ECD'),
            (3045621, 11, '2026-12-18 10:02:00', '我选择：AAA'),
        ])}, datetime(2026, 12, 18, 1, tzinfo=timezone.utc))

        with TemporaryDirectory() as directory:
            destination = Path(directory)
            save_snapshot(initial, destination)
            save_snapshot(later, destination)
            history = json.loads((destination / 'history.json').read_text(encoding='utf-8'))

        self.assertEqual(history['schema_version'], 1)
        self.assertEqual(len(history['snapshots']), 2)
        self.assertEqual(set(history['snapshots'][0]), {'generated_at', 'unique_votes', 'combinations'})
        self.assertEqual(len(history['snapshots'][0]['combinations']), 125)
        self.assertEqual(history['snapshots'][0]['unique_votes'], 1)
        self.assertEqual(history['snapshots'][1]['unique_votes'], 2)


if __name__ == '__main__':
    unittest.main()
