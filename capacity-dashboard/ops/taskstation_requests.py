"""TaskStation の「依頼」（部署セッションへの依頼・統括の割り振り）の共有部品。

MCP（各部署セッション内で動く）と配達役 taskstation-dispatch.py が共用する。
設計: hq-94 宛て設計案（2026-11-27・森田 OK）＝ 依頼先はラベル / 呼び鈴＋受付の返事で確認。

- 依頼先の一覧（SoT）: ~/.config/taskstation/desks.json（リポジトリには desks.example.json）
- 依頼の状態（配達・受付・割り振り）: ~/.local/share/taskstation-fable/requests.json
  （人間向けの記録はタスクコメント。こちらは機械が再送・信頼判定に使う控え）
  返事の呼び鈴（森田さんのコメント・ステータス変更を課へ知らせる）の控えも同じストアの "watch" に置く。
"""
import fcntl
import json
import os
import time

DESKS_PATH = os.path.expanduser("~/.config/taskstation/desks.json")
STORE_PATH = os.path.expanduser("~/.local/share/taskstation-fable/requests.json")
LABEL_PREFIX = "依頼先:"


def load_desks(path=None):
    """desks.json を読む。無ければ空（＝依頼機能は無効・既存動作に影響しない）。"""
    try:
        with open(path or DESKS_PATH, encoding="utf-8") as f:
            conf = json.load(f)
    except (OSError, ValueError):
        return {"trusted_creator_ids": [], "desks": []}
    for d in conf.get("desks") or []:
        d["cwd"] = os.path.realpath(os.path.expanduser(d.get("cwd") or ""))
        d.setdefault("label", LABEL_PREFIX + d["key"])
    conf.setdefault("trusted_creator_ids", [])
    conf.setdefault("desks", [])
    return conf


def desk_for_cwd(conf, cwd):
    """cwd がどの部署の作業場所か（完全一致かその配下・最長一致）。無ければ None。"""
    cwd = os.path.realpath(cwd)
    best = None
    for d in conf["desks"]:
        root = d["cwd"]
        if root and (cwd == root or cwd.startswith(root + os.sep)):
            if best is None or len(root) > len(best["cwd"]):
                best = d
    return best


def desk_by_label(conf, label):
    return next((d for d in conf["desks"] if d["label"] == label), None)


def desk_by_key(conf, key):
    return next((d for d in conf["desks"] if d["key"] == key or d["label"] == key), None)


def request_labels(labels):
    """タスクのラベル名一覧から依頼先ラベルだけを返す。"""
    return [l for l in labels if l and l.startswith(LABEL_PREFIX)]


# ---- 状態ストア（flock で MCP と配達役の同時書き込みを直列化） ----

def _locked(fn):
    os.makedirs(os.path.dirname(STORE_PATH), exist_ok=True)
    with open(STORE_PATH, "a+", encoding="utf-8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        try:
            data = json.load(f)
        except ValueError:
            data = {}
        result = fn(data)
        f.seek(0)
        f.truncate()
        json.dump(data, f, ensure_ascii=False, indent=1)
        return result


def get(task_id):
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            return (json.load(f) or {}).get(str(task_id))
    except (OSError, ValueError):
        return None


def all_states():
    try:
        with open(STORE_PATH, encoding="utf-8") as f:
            return json.load(f) or {}
    except (OSError, ValueError):
        return {}


def update(task_id, fn):
    """task_id の状態 dict を fn(state) で書き換える（無ければ {} から）。戻り値は新しい状態。"""
    def _do(data):
        st = data.get(str(task_id)) or {}
        fn(st)
        data[str(task_id)] = st
        return dict(st)
    return _locked(_do)


def reset_for_desk(st, desk_key):
    """依頼先が変わった（割り振り・付け替え）とき、配達と受付をやり直す状態にする。"""
    st["desk"] = desk_key
    st["sends"] = 0
    st["last_send"] = 0
    st["acked_at"] = 0
    st["acked_by"] = ""
    st["gave_up"] = False
    st["blocked_since"] = 0
    st["blocked_noted"] = False
    st["disabled_noted"] = False


def mark_routed(task_id, from_key, to_key, reason):
    def fn(st):
        st.setdefault("routes", []).append(
            {"ts": int(time.time()), "from": from_key, "to": to_key, "reason": reason})
        st["routed"] = True
        reset_for_desk(st, to_key)
    return update(task_id, fn)


def note_ai_status(task_id):
    """AI（MCP）がステータスを動かした印。配達役が「森田さんが動かした」と誤認しないために使う。
    MCP の本処理を妨げないよう、失敗は握る。"""
    try:
        update(task_id, lambda st: st.update(ai_status_at=int(time.time())))
    except Exception:
        pass


def mark_acked(task_id, desk_key):
    def fn(st):
        if st.get("desk") != desk_key:
            reset_for_desk(st, desk_key)
        st["acked_at"] = int(time.time())
        st["acked_by"] = desk_key
    return update(task_id, fn)
