#!/usr/bin/env python3
"""TaskStation の依頼の配達役（呼び鈴）。systemd timer で 1 分ごとに起動される。

依頼先ラベル「依頼先:<事業>/<課>」が付いた未完了タスクを探し、その部署の Claude Code セッション
（tmux ペイン）に短い決まり文句だけを打ち込む。タスクの本文は送らない（相手が MCP で読む）。

- 届けるのは「信頼できる作成者（森田）が作った依頼」と「それを統括が割り振ったもの」だけ
  （tmux への入力は相手には本人の入力として扱われるため）。判定は MCP の trusted_root と同じ。
- 送る前: 入力欄が見えていて空のときだけ送る（書きかけ・質問ダイアログ表示中は送らない）。
  Claude Code の入力候補（薄い文字＝SGR 2）は書きかけとみなさない。
- 送った後: 入力欄から消えたか（Enter が効いたか）を確かめる。
- 「届いた」の確定は受付の返事（MCP accept_request）。ACK_TIMEOUT 内に無ければ再送、MAX_SENDS 回で諦めて
  タスクに「未配達」を書き、統括に知らせる。
- --dry-run: 送らず、コメントもせず、判断だけを表示する。
"""
import fcntl
import importlib.util
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import taskstation_requests as rq  # noqa: E402

ACK_TIMEOUT = 600        # 受付の返事を待つ秒数（過ぎたら再送）
MAX_SENDS = 3            # 送る回数の上限
BLOCKED_NOTE_AFTER = 1800  # 書きかけ等で送れない状態がこの秒数続いたらコメントで知らせる
LOCK_PATH = os.path.expanduser("~/.local/share/taskstation-fable/dispatch.lock")

SGR = re.compile(r"\x1b\[([0-9;]*)m")
OTHER_ESC = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
PROMPT = "❯"


def _load_mcp():
    spec = importlib.util.spec_from_file_location("taskstation_mcp", os.path.join(HERE, "taskstation-mcp.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._DESK = None  # 配達役のコメントには【部署】を付けない
    return mod


# ---- 画面の読み取り（純関数・テスト対象） ----

def solid_text(line):
    """エスケープ付きの1行から、薄い文字（SGR 2）を除いた見える文字だけを返す。"""
    out, dim, pos = [], False, 0
    for m in SGR.finditer(line):
        if not dim:
            out.append(line[pos:m.start()])
        for code in (m.group(1) or "0").split(";"):
            if code == "2":
                dim = True
            elif code in ("0", "22", ""):
                dim = False
        pos = m.end()
    if not dim:
        out.append(line[pos:])
    return OTHER_ESC.sub("", "".join(out))


def _is_border(line):
    t = OTHER_ESC.sub("", SGR.sub("", line)).strip()
    return len(t) >= 10 and set(t) <= {"─"}


def input_state(screen):
    """capture-pane -e の画面から入力欄の状態を返す: "empty" / "draft" / "nobox"。

    入力欄 = 罫線 ─ の行に挟まれ、❯ で始まる行（最後のもの）。挟まれていなければ nobox
    （質問ダイアログや権限確認が出ている＝打ち込むと誤って答えてしまうので送らない）。
    """
    lines = screen.split("\n")
    idx = None
    for i, l in enumerate(lines):
        if OTHER_ESC.sub("", SGR.sub("", l)).lstrip().startswith(PROMPT):
            idx = i
    if idx is None or idx == 0 or not _is_border(lines[idx - 1]):
        return "nobox"
    end = idx + 1
    while end < len(lines) and not _is_border(lines[end]):
        end += 1
    if end >= len(lines):
        return "nobox"
    first = solid_text(lines[idx])
    first = first[first.index(PROMPT) + 1:] if PROMPT in first else first
    body = [first] + [solid_text(l) for l in lines[idx + 1:end]]
    text = "".join(body).replace(" ", " ").strip()
    return "draft" if text else "empty"


def input_text(screen):
    """入力欄の中身（薄い文字を除く）。送った文が残っているかの確認用。"""
    lines = screen.split("\n")
    for i in range(len(lines) - 1, -1, -1):
        plain = solid_text(lines[i])
        if plain.lstrip().startswith(PROMPT):
            return plain[plain.index(PROMPT) + 1:].replace(" ", " ").strip()
    return ""


def decide(st, now):
    """配達状態から次の一手: "skip"（受付済み/諦め済み）/ "send" / "wait" / "giveup"。"""
    if st.get("acked_at") or st.get("gave_up"):
        return "skip"
    sends = st.get("sends") or 0
    if sends == 0:
        return "send"
    if now - (st.get("last_send") or 0) < ACK_TIMEOUT:
        return "wait"
    return "send" if sends < MAX_SENDS else "giveup"


def doorbell_text(task, desk):
    title = re.sub(r"[\x00-\x1f\x7f]", " ", task.get("title") or "").strip()
    if len(title) > 40:
        title = title[:40] + "…"
    return (f"[TaskStation依頼] #{task['id']}「{title}」が {desk['key']} 宛てに届きました。"
            f"taskstation の get_task で中身を読み、作成者が森田さんか確かめてから、"
            f"受けるなら accept_request(task_id={task['id']}, plan=…) で受付してください。")


# ---- tmux ----

def tmux(*args):
    return subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=10)


def find_pane(desk):
    """部署の claude ペイン。tmux セッション名の完全一致を優先、無ければ作業場所の一致。1つに絞れなければ None。"""
    r = tmux("list-panes", "-a", "-F", "#{pane_id}\t#{session_name}\t#{pane_current_path}\t#{pane_current_command}")
    by_name, by_cwd = [], []
    for row in r.stdout.splitlines():
        parts = row.split("\t")
        if len(parts) != 4 or parts[3] != "claude":
            continue
        pane, sess, path, _ = parts
        if sess == desk.get("tmux_session"):
            by_name.append(pane)
        elif os.path.realpath(path) == desk["cwd"]:
            by_cwd.append(pane)
    for cands in (by_name, by_cwd):
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            return None
    return None


def capture(pane):
    return tmux("capture-pane", "-p", "-e", "-t", pane).stdout


def ring(pane, msg):
    """呼び鈴を打ち込む。戻り値: "sent" / "draft" / "nobox" / "enter_failed"。"""
    state = input_state(capture(pane))
    if state != "empty":
        return state
    tmux("send-keys", "-t", pane, "-l", msg)
    time.sleep(0.5)
    tmux("send-keys", "-t", pane, "Enter")
    head = msg[:20]
    time.sleep(1.5)
    if head not in input_text(capture(pane)):
        return "sent"
    tmux("send-keys", "-t", pane, "Enter")  # 効いていなければ1度だけ押し直す
    time.sleep(1.5)
    return "sent" if head not in input_text(capture(pane)) else "enter_failed"


# ---- 本体 ----

def run(dry=False):
    conf = rq.load_desks()
    enabled = [d for d in conf["desks"] if d.get("enabled")]
    if not enabled:
        return
    mcp = _load_mcp()
    tasks = mcp.all_tasks()
    by_id = {t["id"]: t for t in tasks}
    hub = next((d for d in enabled if d.get("hub")), None)
    now = int(time.time())
    for t in tasks:
        if t.get("done"):
            continue
        names = rq.request_labels(mcp.task_labels(t))
        if not names:
            continue
        desk = rq.desk_by_label(conf, names[0])
        tid = t["id"]
        st = rq.get(tid) or {}
        if not desk:
            continue
        if st.get("desk") != desk["key"]:
            if not dry:
                st = rq.update(tid, lambda s: rq.reset_for_desk(s, desk["key"]))
            else:
                st = {"desk": desk["key"]}
        if not desk.get("enabled"):
            if not st.get("disabled_noted"):
                print(f"#{tid}: {desk['key']} はまだ配達の対象外")
                if not dry:
                    mcp.comment(tid, f"📨 依頼先 {desk['key']} はまだ自動で届ける対象になっていません"
                                     "（いまは統括部だけ）。統括部に回すか、対象になるまでお待ちください")
                    rq.update(tid, lambda s: s.update(disabled_noted=True))
            continue
        if not mcp.trusted_root(t, by_id, conf):
            if not st.get("untrusted_noted"):
                print(f"#{tid}: 森田さんの依頼ではないので配達しない")
                if not dry:
                    mcp.comment(tid, "📨 このタスクは森田さんが作った依頼（またはそれを統括が割り振ったもの）"
                                     "ではないため、自動では届けません")
                    rq.update(tid, lambda s: s.update(untrusted_noted=True))
            continue
        action = decide(st, now)
        if action in ("skip", "wait"):
            continue
        if action == "giveup":
            print(f"#{tid}: {MAX_SENDS}回送っても受付の返事なし→未配達")
            if not dry:
                mcp.comment(tid, f"⚠️ 未配達: {desk['key']} に {MAX_SENDS} 回届けましたが受付の返事がありません"
                                 "（セッションが止まっている可能性）。統括部に知らせました")
                rq.update(tid, lambda s: s.update(gave_up=True))
                if hub and hub["key"] != desk["key"]:
                    hp = find_pane(hub)
                    if hp:
                        ring(hp, f"[TaskStation未配達] #{tid} が {desk['key']} に届いていません"
                                 "（受付の返事なし）。get_task で確認し、必要なら route_request で回し直してください。")
            continue
        pane = find_pane(desk)
        if dry:
            print(f"#{tid}: 送る予定 → {desk['key']} pane={pane} state="
                  f"{input_state(capture(pane)) if pane else 'no-pane'}")
            continue
        res = ring(pane, doorbell_text(t, desk)) if pane else "no-pane"
        print(f"#{tid}: {desk['key']} pane={pane} → {res}")
        if res == "sent":
            n = (st.get("sends") or 0) + 1
            rq.update(tid, lambda s: s.update(sends=n, last_send=now, blocked_since=0, blocked_noted=False))
            when = time.strftime("%m/%d %H:%M", time.localtime(now))
            head = "📨 配達" if n == 1 else f"📨 再送（{n}/{MAX_SENDS}）"
            mcp.comment(tid, f"{head}: {desk['key']} のセッションに届けました（{when}）。受付の返事待ち")
        else:
            since = st.get("blocked_since") or now
            rq.update(tid, lambda s: s.update(blocked_since=since))
            if now - since >= BLOCKED_NOTE_AFTER and not st.get("blocked_noted"):
                why = {"draft": "入力欄に書きかけがある", "nobox": "質問や確認の画面が出ている",
                       "no-pane": "セッションが見つからない", "enter_failed": "Enter が効かない"}.get(res, res)
                mcp.comment(tid, f"📨 {desk['key']} に 30 分以上届けられていません（{why}）。届けられるまで試し続けます")
                rq.update(tid, lambda s: s.update(blocked_noted=True))


def main():
    dry = "--dry-run" in sys.argv
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    with open(LOCK_PATH, "w") as lk:
        try:
            fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return  # 前回がまだ動いている
        run(dry)


if __name__ == "__main__":
    main()
