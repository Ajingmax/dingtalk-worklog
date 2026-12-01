# DingTalk Worklog / 钉钉工作留痕

Reusable `/isg` skill for authorized DingTalk message, image/file and meeting evidence, with separate issue learning and personal contribution records. 默认每天读取一次、统一汇总；问题与个人业务按case跨天留痕。

## Install / 安装

Copy this folder to `~/.codex/skills/isg` (or the skills folder of your compatible agent). Keep `SKILL.md`, `scripts` and `references` together. This is a skill invocation, not a DingTalk server-side slash API. Scheduling is performed separately by your agent/scheduler when you ask for it.

Prerequisites: Python 3.10+, official [DingTalk Workspace CLI](https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli), an authorized account/profile. Run `dws auth login` and `dws profile list` according to your CLI's help. Credentials remain in dws. PDF extraction additionally uses `pypdf`; full PDF page rendering uses Poppler `pdftoppm`/`pdfinfo`. Image/Office/archive metadata extraction works with Python's standard library; visual interpretation needs a vision-capable agent. Legacy binary Office, encrypted/unsupported files and unread media are explicit gaps, not successful reads.

## Setup / 配置

Create `<workspace>/work/dingtalk/monitor/config.json` locally:

```json
{"dws":"dws","profile":"YOUR_CORP_ID:YOUR_USER_ID","self_id":"YOUR_STABLE_USER_ID","mode":"daily"}
```

Use an absolute executable path if dws is not on PATH. Do not commit the real config, tokens, identities, chats, attachments, database or receipts. The output folders are local; no company data is bundled.

```sh
python scripts/isg.py --workspace /path/to/work status
python scripts/isg.py --workspace /path/to/work recent --start 2026-01-01T20:00:00+11:00 --end 2026-01-02T20:00:00+11:00
python scripts/isg.py --workspace /path/to/work messages --conversation CONVERSATION_ID --start 2026-01-01T20:00:00+11:00 --end 2026-01-02T20:00:00+11:00
python scripts/isg.py --workspace /path/to/work meeting --id TASK_UUID --transcript
python scripts/isg.py --workspace /path/to/work records --track personal --query checklist
```

`asset --conversation ID --message ID --resource ID --type fileId` prepares a file and returns extraction/image paths. Inspect those paths before claiming content has been read. All live query routes are read-only. Status/records are local-only.

## Daily records / 每日记录

See [workflow](references/workflow.md). Collection should run once from prior cutoff to current cutoff, then classify local evidence into issues and personal work. The included helper provides query/extraction primitives, not an unattended daemon or a preconfigured scheduler. The agent maintains its own source manifest and persistent case ledger. No auto replies, real-time listening, Windows notifications, CRM writes or company-specific processing is installed.

Validation: `python scripts/isg.py --help`; `python -m unittest discover -s tests`. Test live access only with your own account. Successful downloads do not prove all pages/images were read. Use the source files directly after clone, or create an install ZIP with `python scripts/package.py`.
