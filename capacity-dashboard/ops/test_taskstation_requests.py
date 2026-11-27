#!/usr/bin/env python3
"""部署への依頼（v3.0）の回帰テスト。ネットワーク・tmux 不要。

    cd ops && python3 -m unittest test_taskstation_requests -v
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import taskstation_requests as rq  # noqa: E402


def _load(name, fname):
    spec = importlib.util.spec_from_file_location(name, os.path.join(HERE, fname))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mcp = _load("taskstation_mcp_t", "taskstation-mcp.py")
dsp = _load("taskstation_dispatch_t", "taskstation-dispatch.py")

B = "\x1b[39m" + "─" * 40
HUB = {"key": "ラボ/統括", "label": "依頼先:ラボ/統括", "hub": True, "enabled": True,
       "tmux_session": "ラボ-統括", "cwd": "/w/hq"}
OPS = {"key": "ラボ/運用", "label": "依頼先:ラボ/運用", "enabled": True,
       "tmux_session": "ラボ-運用", "cwd": "/w/ops"}
OFF = {"key": "ラボ/事務", "label": "依頼先:ラボ/事務", "enabled": False,
       "tmux_session": "ラボ-事務", "cwd": "/w/admin"}
CONF = {"trusted_creator_ids": [7], "desks": [HUB, OPS, OFF]}


class InputState(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(dsp.input_state("x\n" + B + "\n\x1b[39m❯ \n" + B + "\nfooter"), "empty")

    def test_ghost_suggestion_is_not_draft(self):
        line = "\x1b[39m❯ \x1b[2m特商法の文から要いて\x1b[0m\x1b[39m\x1b[49m"
        self.assertEqual(dsp.input_state(B + "\n" + line + "\n" + B), "empty")

    def test_draft(self):
        self.assertEqual(dsp.input_state(B + "\n\x1b[39m❯ 書きかけ\n" + B), "draft")

    def test_multiline_draft(self):
        self.assertEqual(dsp.input_state(B + "\n❯ \n  二行目\n" + B), "draft")

    def test_no_box_when_dialog(self):
        self.assertEqual(dsp.input_state("質問\n❯ 1. はい\n  2. いいえ\n"), "nobox")

    def test_input_text(self):
        self.assertEqual(dsp.input_text(B + "\n❯ [TaskStation依頼] #1\n" + B), "[TaskStation依頼] #1")
        self.assertEqual(dsp.input_text(B + "\n❯ \x1b[2mghost\x1b[0m\n" + B), "")


class Decide(unittest.TestCase):
    def test_flow(self):
        self.assertEqual(dsp.decide({}, 1000), "send")
        self.assertEqual(dsp.decide({"sends": 1, "last_send": 900}, 1000), "wait")
        self.assertEqual(dsp.decide({"sends": 1, "last_send": 0}, 1000), "send")
        self.assertEqual(dsp.decide({"sends": 3, "last_send": 0}, 1000), "giveup")
        self.assertEqual(dsp.decide({"sends": 1, "acked_at": 5}, 1000), "skip")
        self.assertEqual(dsp.decide({"gave_up": True}, 1000), "skip")

    def test_doorbell_has_no_newline_and_short_title(self):
        msg = dsp.doorbell_text({"id": 9, "title": "a\nb" + "x" * 60}, HUB)
        self.assertNotIn("\n", msg)
        self.assertIn("#9", msg)
        self.assertIn("…", msg)


class Desks(unittest.TestCase):
    def test_cwd_match(self):
        with tempfile.TemporaryDirectory() as d:
            hq = os.path.join(d, "hq")
            os.makedirs(os.path.join(hq, "sub"))
            p = os.path.join(d, "desks.json")
            json.dump({"desks": [{"key": "X/統括", "cwd": hq}]}, open(p, "w"))
            conf = rq.load_desks(p)
            self.assertEqual(rq.desk_for_cwd(conf, os.path.join(hq, "sub"))["label"], "依頼先:X/統括")
            self.assertIsNone(rq.desk_for_cwd(conf, d))
            self.assertIsNone(rq.desk_for_cwd(conf, hq + "2"))

    def test_missing_file_is_disabled(self):
        self.assertEqual(rq.load_desks("/nonexistent/desks.json")["desks"], [])


class Sign(unittest.TestCase):
    def tearDown(self):
        mcp._DESK = False

    def test_sign(self):
        mcp._DESK = HUB
        self.assertEqual(mcp.sign("🤖 ✅ 完了報告"), "🤖【ラボ/統括】 ✅ 完了報告")
        self.assertEqual(mcp.sign("🚨 エスカ"), "【ラボ/統括】 🚨 エスカ")
        mcp._DESK = None
        self.assertEqual(mcp.sign("🤖 x"), "🤖 x")


def task(tid, creator, labels=(), parent=None, done=False):
    t = {"id": tid, "title": f"T{tid}", "done": done, "created_by": {"id": creator},
         "labels": [{"title": l} for l in labels], "related_tasks": {}}
    if parent:
        t["related_tasks"]["parenttask"] = [{"id": parent}]
    return t


class Tools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._store = rq.STORE_PATH
        rq.STORE_PATH = os.path.join(self.tmp.name, "requests.json")
        self._orig = {k: getattr(mcp, k) for k in
                      ("ts", "safe_update", "add_label", "remove_label", "comment", "all_tasks")}
        self.calls = []
        self.tasks = {}
        mcp.ts = lambda path, method="GET", body=None: self.tasks[int(path.split("/")[2])]
        mcp.safe_update = lambda tid, patch: self.calls.append(("update", tid, patch))
        mcp.add_label = lambda tid, name, create=False: self.calls.append(("add", tid, name))
        mcp.remove_label = lambda tid, name: self.calls.append(("rm", tid, name))
        mcp.comment = lambda tid, text: self.calls.append(("comment", tid, text))
        mcp.all_tasks = lambda: list(self.tasks.values())
        self._load = rq.load_desks
        rq.load_desks = lambda path=None: CONF

    def tearDown(self):
        for k, v in self._orig.items():
            setattr(mcp, k, v)
        rq.STORE_PATH = self._store
        rq.load_desks = self._load
        mcp._DESK = False
        self.tmp.cleanup()

    def test_accept_requires_desk_session(self):
        mcp._DESK = None
        self.tasks[1] = task(1, 7, ["依頼先:ラボ/統括"])
        with self.assertRaises(Exception):
            mcp.t_accept_request({"task_id": 1})

    def test_accept_wrong_desk(self):
        mcp._DESK = OPS
        self.tasks[1] = task(1, 7, ["依頼先:ラボ/統括"])
        with self.assertRaisesRegex(Exception, "依頼先は ラボ/統括"):
            mcp.t_accept_request({"task_id": 1})

    def test_accept_ok_and_idempotent(self):
        mcp._DESK = HUB
        self.tasks[1] = task(1, 7, ["依頼先:ラボ/統括"])
        mcp.t_accept_request({"task_id": 1, "plan": "やります"})
        self.assertTrue(rq.get(1)["acked_at"])
        self.assertEqual(dsp.decide(rq.get(1), 10 ** 10), "skip")
        n = len(self.calls)
        self.assertIn("受付済み", mcp.t_accept_request({"task_id": 1}))
        self.assertEqual(len(self.calls), n)

    def test_accept_refuses_human_class(self):
        mcp._DESK = HUB
        self.tasks[1] = task(1, 7, ["依頼先:ラボ/統括", "人間"])
        with self.assertRaisesRegex(Exception, "人間専用"):
            mcp.t_accept_request({"task_id": 1})

    def test_route_only_hub(self):
        mcp._DESK = OPS
        self.tasks[1] = task(1, 7, ["依頼先:ラボ/運用"])
        with self.assertRaisesRegex(Exception, "統括"):
            mcp.t_route_request({"task_id": 1, "to": "ラボ/統括", "reason": "r"})

    def test_route_relabels_and_resets_delivery(self):
        mcp._DESK = HUB
        self.tasks[1] = task(1, 7, ["依頼先:ラボ/統括"])
        mcp.t_accept_request({"task_id": 1})
        mcp.t_route_request({"task_id": 1, "to": "ラボ/運用", "reason": "運用の仕事"})
        self.assertIn(("rm", 1, "依頼先:ラボ/統括"), self.calls)
        self.assertIn(("add", 1, "依頼先:ラボ/運用"), self.calls)
        st = rq.get(1)
        self.assertEqual(st["desk"], "ラボ/運用")
        self.assertEqual(dsp.decide(st, 10 ** 10), "send")

    def test_route_disabled_desk_refused(self):
        mcp._DESK = HUB
        self.tasks[1] = task(1, 7, ["依頼先:ラボ/統括"])
        with self.assertRaisesRegex(Exception, "対象になっていません"):
            mcp.t_route_request({"task_id": 1, "to": "ラボ/事務", "reason": "r"})

    def test_route_untrusted_refused(self):
        mcp._DESK = HUB
        self.tasks[1] = task(1, 8, ["依頼先:ラボ/統括"])  # fable が作った
        with self.assertRaisesRegex(Exception, "森田さんの依頼"):
            mcp.t_route_request({"task_id": 1, "to": "ラボ/運用", "reason": "r"})

    def test_route_child_of_trusted_request(self):
        mcp._DESK = HUB
        self.tasks[1] = task(1, 7, ["依頼先:ラボ/統括"])
        self.tasks[2] = task(2, 8, [], parent=1)  # 統括が create_subtask で分けた子
        mcp.t_route_request({"task_id": 2, "to": "ラボ/運用", "reason": "分担"})
        self.tasks[2]["labels"] = [{"title": "依頼先:ラボ/運用"}]
        self.assertEqual(mcp.trusted_root(self.tasks[2], self.tasks, CONF)["id"], 1)

    def test_trusted_root_rejects_unrelated_ai_task(self):
        self.tasks[3] = task(3, 8, ["依頼先:ラボ/運用"])
        self.assertIsNone(mcp.trusted_root(self.tasks[3], self.tasks, CONF))
        self.tasks[4] = task(4, 7, [])          # 森田作だが依頼ではない親
        self.tasks[5] = task(5, 8, ["依頼先:ラボ/運用"], parent=4)
        self.assertIsNone(mcp.trusted_root(self.tasks[5], self.tasks, CONF))


def cm(cid, author, text="x"):
    return {"id": cid, "author": {"id": author}, "comment": text}


class Replies(unittest.TestCase):
    T = {7}

    def test_new_human_comments(self):
        cs = [cm(1, 7), cm(2, 8), cm(3, 7)]
        self.assertEqual([c["id"] for c in dsp.new_human_comments(cs, 1, self.T)], [3])
        self.assertEqual(dsp.new_human_comments(cs, 3, self.T), [])

    def test_ack_by_desk_comment_not_by_bot_or_morita(self):
        p = {"max_cid": 5, "status_at_send": "waiting"}
        self.assertFalse(dsp.reply_acked(p, [cm(6, 8, "📨 配達: …")], "waiting", self.T))
        self.assertFalse(dsp.reply_acked(p, [cm(6, 8, "⚠️ 未配達: …")], "waiting", self.T))
        self.assertFalse(dsp.reply_acked(p, [cm(6, 7, "追記")], "waiting", self.T))
        self.assertFalse(dsp.reply_acked(p, [cm(5, 8, "古い")], "waiting", self.T))
        self.assertTrue(dsp.reply_acked(p, [cm(6, 8, "🤖【統括】 承知")], "waiting", self.T))

    def test_ack_by_status_move(self):
        self.assertTrue(dsp.reply_acked({"max_cid": 5, "status_at_send": "waiting"}, [], "doing", self.T))

    def test_human_status_change(self):
        self.assertTrue(dsp.human_status_change("waiting", "done", 0, 10 ** 6))
        self.assertTrue(dsp.human_status_change("waiting", "todo", 0, 10 ** 6))
        self.assertFalse(dsp.human_status_change("waiting", "done", 10 ** 6 - 30, 10 ** 6))  # AI の印あり
        self.assertFalse(dsp.human_status_change("doing", "done", 0, 10 ** 6))
        self.assertFalse(dsp.human_status_change("waiting", "waiting", 0, 10 ** 6))

    def test_reply_text(self):
        msg = dsp.reply_text({"id": 846, "title": "決める"}, 2, "done")
        self.assertIn("[TaskStation返事] #846", msg)
        self.assertIn("2件", msg)
        self.assertIn("「完了」", msg)
        self.assertNotIn("\n", msg)



class FakeMcp:
    def __init__(self):
        self.tasks, self.comments, self.posted = {}, {}, []
        self.task_labels = mcp.task_labels
        self.status_of = mcp.status_of
        self._descendant_ids = mcp._descendant_ids

    def ts(self, path, method="GET", body=None):
        return list(self.comments[int(path.split("/")[2])])

    def comment(self, tid, text):
        self.posted.append((tid, text))


class RunRepliesFlow(unittest.TestCase):
    CONF = {"trusted_creator_ids": [7], "desks": [HUB, OPS],
            "reply_roots": [{"task_id": 845, "desk": "ラボ/統括"}]}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._store = rq.STORE_PATH
        rq.STORE_PATH = os.path.join(self.tmp.name, "requests.json")
        self.rings = []
        self._fp, self._ring = dsp.find_pane, dsp.ring
        dsp.find_pane = lambda desk: "%" + desk["key"]
        dsp.ring = lambda pane, msg: (self.rings.append((pane, msg)), "sent")[1]
        self.m = FakeMcp()
        root = task(845, 8)
        root["related_tasks"]["subtask"] = [{"id": 846}]
        self.m.tasks = {845: root, 846: task(846, 8, ["連絡待ち"], parent=845), 900: task(900, 8)}
        self.m.comments = {845: [], 846: [cm(1, 8, "🚨 エスカ")], 900: [cm(2, 7)]}

    def tearDown(self):
        dsp.find_pane, dsp.ring = self._fp, self._ring
        rq.STORE_PATH = self._store
        self.tmp.cleanup()

    def run_at(self, now):
        ts = list(self.m.tasks.values())
        dsp.run_replies(self.m, self.CONF, ts, {t["id"]: t for t in ts}, now, False)

    def test_flow(self):
        self.run_at(1000)                       # 初回: 既存は既読・送らない
        self.assertEqual(self.rings, [])
        self.assertIsNone(rq.get(900))          # 届け先の無いタスクは見ない
        self.m.comments[846].append(cm(3, 7, "B でお願いします"))
        self.run_at(1060)
        self.assertEqual(len(self.rings), 1)
        self.assertEqual(self.rings[0][0], "%ラボ/統括")
        self.assertIn("1件", self.rings[0][1])
        self.run_at(1120)                       # 返事待ち中: 送らない
        self.assertEqual(len(self.rings), 1)
        self.run_at(1060 + 601)                 # 10分過ぎ: 再送
        self.assertEqual(len(self.rings), 2)
        self.m.comments[846].append(cm(4, 8, "🤖【ラボ/統括】 承知しました"))
        self.run_at(1800)                       # 課のコメント＝受け取り
        self.run_at(3000)
        self.assertEqual(len(self.rings), 2)
        self.assertIsNone(rq.get(846)["watch"]["pending"])

    def test_status_move_by_morita_and_not_by_ai(self):
        self.run_at(1000)
        self.m.tasks[846]["labels"] = []
        self.m.tasks[846]["done"] = True        # 森田さんが完了に
        self.run_at(1060)
        self.assertEqual(len(self.rings), 1)
        self.assertIn("「完了」", self.rings[0][1])

    def test_ai_status_move_is_not_notified(self):
        self.run_at(1000)
        rq.update(846, lambda s: s.update(ai_status_at=1050))
        self.m.tasks[846]["labels"] = []
        self.m.tasks[846]["started_at"] = "2026-11-28T00:00:00Z"
        self.run_at(1060)
        self.assertEqual(self.rings, [])

    def test_giveup_after_three(self):
        self.run_at(1000)
        self.m.comments[846].append(cm(3, 7, "?"))
        for i in range(4):
            self.run_at(1060 + i * 601)
        self.assertEqual(len(self.rings), 3)
        self.assertTrue(any("未配達" in t for _, t in self.m.posted))


if __name__ == "__main__":
    unittest.main()
