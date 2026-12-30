#!/usr/bin/env python3
"""芙理品牌發文去重硬擋門（2026-12-30 業主澄清定案）。

業主不在意兩個不同內容發布時間相近，在意同個通知新品兩邊都發（重複）。
所以本門只擋重複，不用間隔擋不同內容：
- 所有來源（排程佇列／品牌信／LINE／業主指定／碎碎念）發布前先 claim。
- dedupe_key = 品牌＋商品/活動識別（同一個通知不論從哪個來源進來都用同一個 key，
  例：michellmacaron|經典美腳裙SMD0042、ma*rs|2026-12-30年內最後新作）。
  key 正規化：去空白、全形轉半形、英文小寫，避免同通知寫法差一點就漏擋。
- 檔案鎖串行：並行流程同時 claim 同 key，只有第一個通過，其餘擋 duplicate。
- 不同 key 即使同一秒 claim 也放行（不查間隔）。
- 當日篇數只計數記錄（today_count），達 15 篇回 daily_limit 擋下順延
  （每日 12-15 篇試行原則保留；這不是間隔擋）。
- complete：任一邊（FB/Threads）已發布就 complete，該 key 永遠算已發。
- fail：兩邊都確定沒發出去才 fail，釋放 key 供重試。
- seed：把已實際發布的篇目補進帳本，避免重發（重複 seed 同 key 自動略過）。

用法：
  publish_gate.py claim --source queue|line|mail|owner|碎碎念 --brand <品牌> \
      --dedupe-key <品牌|商品/活動識別> --title <標題>
  publish_gate.py complete --claim-id <id>
  publish_gate.py fail --claim-id <id>
  publish_gate.py seed --at <ISO時間> --brand <品牌> --dedupe-key <鍵> --title <標題>
  publish_gate.py status   # 今日計數與已 claim 清單
"""
import argparse, fcntl, json, re, sys, unicodedata, uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

TAIPEI = timezone(timedelta(hours=8))
DEFAULT_LEDGER = Path(__file__).with_name("publish-ledger.jsonl")
DAILY_LIMIT = 15


def parse_time(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(TAIPEI)


def normalize_key(key):
    k = unicodedata.normalize("NFKC", key).casefold()
    k = re.sub(r"[\s　]+", "", k)
    return k


def load(ledger):
    if not ledger.exists():
        return []
    return [json.loads(l) for l in ledger.read_text().splitlines() if l.strip()]


def active(entries):
    by_id = {}
    for e in entries:
        if e["kind"] in ("claim", "seed"):
            by_id[e["claim_id"]] = dict(e)
        elif e["kind"] in ("complete", "fail") and e["claim_id"] in by_id:
            by_id[e["claim_id"]]["status"] = "published" if e["kind"] == "complete" else "failed"
    return [e for e in by_id.values() if e["status"] in ("claimed", "published", "seeded")]


def append(ledger, entry):
    with open(ledger, "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def locked(ledger):
    lock = open(str(ledger) + ".lock", "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def cmd_claim(args):
    now = parse_time(args.now) if args.now else datetime.now(TAIPEI)
    ledger = Path(args.ledger)
    _lock = locked(ledger)
    entries = active(load(ledger))
    key = normalize_key(args.dedupe_key)
    dup = [e for e in entries if normalize_key(e["dedupe_key"]) == key]
    if dup:
        print(json.dumps({"ok": False, "reason": "duplicate",
                          "detail": f"同一通知已在 {dup[0]['at']} 由來源 {dup[0]['source']} claim/發布（{dup[0]['title']}），不重複發"},
                         ensure_ascii=False)); return 2
    today = [e for e in entries if parse_time(e["at"]).date() == now.date()]
    if len(today) >= DAILY_LIMIT:
        earliest = (now + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
        print(json.dumps({"ok": False, "reason": "daily_limit",
                          "detail": f"今日已 {len(today)} 篇達上限 {DAILY_LIMIT}，順延隔日",
                          "earliest": earliest.isoformat()}, ensure_ascii=False)); return 2
    claim_id = uuid.uuid4().hex[:12]
    append(ledger, {"kind": "claim", "claim_id": claim_id, "status": "claimed",
                    "at": now.isoformat(), "source": args.source, "brand": args.brand,
                    "dedupe_key": args.dedupe_key, "title": args.title})
    print(json.dumps({"ok": True, "claim_id": claim_id,
                      "today_count": len(today) + 1, "daily_limit": DAILY_LIMIT},
                     ensure_ascii=False)); return 0


def cmd_finish(args, kind):
    ledger = Path(args.ledger)
    _lock = locked(ledger)
    append(ledger, {"kind": kind, "claim_id": args.claim_id,
                    "at": datetime.now(TAIPEI).isoformat()})
    print(json.dumps({"ok": True, "claim_id": args.claim_id, "status": kind}, ensure_ascii=False))
    return 0


def cmd_seed(args):
    ledger = Path(args.ledger)
    _lock = locked(ledger)
    entries = active(load(ledger))
    key = normalize_key(args.dedupe_key)
    if any(normalize_key(e["dedupe_key"]) == key for e in entries):
        print(json.dumps({"ok": True, "seeded": None, "detail": "同 key 已在帳本，略過"},
                         ensure_ascii=False)); return 0
    append(ledger, {"kind": "seed", "claim_id": uuid.uuid4().hex[:12], "status": "seeded",
                    "at": parse_time(args.at).isoformat(), "source": args.source,
                    "brand": args.brand, "dedupe_key": args.dedupe_key, "title": args.title})
    print(json.dumps({"ok": True, "seeded": args.title}, ensure_ascii=False)); return 0


def cmd_status(args):
    ledger = Path(args.ledger)
    entries = active(load(ledger))
    now = datetime.now(TAIPEI)
    today = [e for e in entries if parse_time(e["at"]).date() == now.date()]
    print(json.dumps({"today": now.date().isoformat(), "today_count": len(today),
                      "daily_limit": DAILY_LIMIT,
                      "today_entries": [{"at": e["at"], "source": e["source"],
                                         "brand": e["brand"], "dedupe_key": e["dedupe_key"],
                                         "title": e["title"], "status": e["status"]}
                                        for e in sorted(today, key=lambda x: x["at"])]},
                     ensure_ascii=False, indent=2)); return 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ledger", default=str(DEFAULT_LEDGER))
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("claim")
    c.add_argument("--source", required=True); c.add_argument("--brand", required=True)
    c.add_argument("--dedupe-key", required=True); c.add_argument("--title", required=True)
    c.add_argument("--now")
    for name in ("complete", "fail"):
        s = sub.add_parser(name); s.add_argument("--claim-id", required=True)
    s = sub.add_parser("seed")
    s.add_argument("--at", required=True); s.add_argument("--brand", required=True)
    s.add_argument("--dedupe-key", required=True); s.add_argument("--title", required=True)
    s.add_argument("--source", default="seed")
    sub.add_parser("status")
    args = p.parse_args()
    if args.cmd == "claim": sys.exit(cmd_claim(args))
    if args.cmd == "seed": sys.exit(cmd_seed(args))
    if args.cmd == "status": sys.exit(cmd_status(args))
    sys.exit(cmd_finish(args, args.cmd))


if __name__ == "__main__":
    main()
