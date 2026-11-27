# ops — TaskStation 運用スクリプト（leo 配備物のマスター）

配備先（leo）:

| ファイル | 配備先 | 役割 |
|---|---|---|
| `taskstation-spa-serve.py` | `~/.local/bin/` | SPA配信（7010・ThreadingHTTPServer・no-store） |
| `taskstation-exec.py` | `~/.local/bin/` | Fable実行サービス（7020・直列キュー/スクリプト/SSE） |
| `taskstation-mcp.py` | `~/.local/bin/` | TaskStation MCP v2（stdio・AI×人間協業: 既存6ツール＋my_agenda/list_tasks/post_comment/start_task/escalate/resume_task/create_task/schedule_task。complete_task は summary 対応。initialize に協業プロトコル instructions 同梱） |
| `taskstation-fable-runner.py` | `~/.local/bin/` | 15分巡回の自動提案（タイマー起動） |
| `taskstation-dispatch.py` | `~/.local/bin/` | 依頼の配達役（1分毎タイマー）: ラベル「依頼先:<事業>/<課>」の付いた森田さんの依頼を、その部署の Claude セッションへ tmux で呼び鈴（入力欄が空のときだけ・Enter 確認・受付の返事 accept_request まで再送3回） |
| `taskstation_requests.py` | `~/.local/bin/` | 依頼の共有部品（desks.json 読込・部署判定・配達/受付/割り振りの状態ストア）。MCP と dispatch が共用 |
| `taskstation-backup.sh` | `~/.local/bin/` | 日次バックアップ（毎日00:00・公式dumpで db+files+env を `~/backups/taskstation/vikunja-YYYYMMDD.zip`・前日ラベル・30日保持） |
| `systemd/*` | `~/.config/systemd/user/` | 上記のユニット（spa/exec=常駐、fable/backup=timer） |

設定（リポジトリ非収録・leo の `~/.config/taskstation/`）:
- `fable.env` — fableアカウント資格情報（chmod 600）
- `exec.json` — `{"allowed_user_ids":[...]}` Fable機能の許可ユーザー（隠し要素の境界）
- `mcp.json` — claude -p に渡す MCP 構成
- `desks.json` — 依頼先の一覧（雛形 `ops/desks.example.json`）。`enabled:false` の部署には配達しない。`hub:true`=統括（route_request 可）
- `scripts/` — ▶ワンポチ起動できるスクリプト置き場（*.sh / *.py、`TS_TASK_ID` が渡る）

更新手順: ここを編集 → 配備先へ cp → `systemctl --user daemon-reload && systemctl --user restart <unit>`。
