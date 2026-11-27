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


if __name__ == "__main__":
    unittest.main()
