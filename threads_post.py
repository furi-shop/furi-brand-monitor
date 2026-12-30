#!/usr/bin/env python3
"""Threads 發文 + 引用置頂貼文回覆（芙理日本代購 @furi.shopping）。

Usage: threads_post.py <payload.json> [--dry-run]
payload: {"text": str, "media_items": [{"type": "image"|"video", "url": str}, ...]}（相容 image_urls；影片必須帶影片本身）
限時貼文（碎碎念，2026-12-30 定案）：payload 加 "is_ghost_post": true，純文字 TEXT container 加 is_ghost_post=true，
不帶 topic_tag/media/quote、不掛委託方式留言，24 小時自動封存。
Token 存 Secure Vault custom.threads-api（query_param access_token），不印出。
成功印出 {"threads_post_id": ..., "quote_reply_id": ...}；失敗 exit 1/2，不自動重試。
"""
import json, re, sys, time, urllib.request, urllib.error
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import url_with_surrogate_query_param, read_json_response

HOST = "graph.threads.net"
CRED = "custom.threads-api"
USER_ID = "29577904818532025"
QUOTE_POST_ID = "18119547223715692"
QUOTE_TEXT = "委託方式可看這邊~"

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")

def call(method, path, payload=None):
    url = url_with_surrogate_query_param(f"https://{HOST}/{path.lstrip('/')}", CRED,
                                         allowed_hosts=[HOST])
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json"} if data else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=90) as r:
            return r.status, read_json_response(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {"raw": "unparseable error body"}

def transform(text):
    """抽出唯一 #標籤 -> topic_tag；全形逗號 -> 換行。"""
    tags = re.findall(r"#(\S+)", text)
    topic = tags[0] if tags else None
    text = re.sub(r"#\S+", "", text).strip()
    text = text.replace("，", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, topic

def create_container(payload):
    status, body = call("POST", f"v1.0/{USER_ID}/threads", payload)
    if status != 200 or "id" not in body:
        raise RuntimeError(json.dumps({"error": "container failed", "status": status, "body": body},
                                      ensure_ascii=False))
    return body["id"]

def publish(container_id):
    for attempt in range(6):  # 容器處理中時稍等再發，最多約 30 秒
        status, body = call("POST", f"v1.0/{USER_ID}/threads_publish",
                            {"creation_id": container_id})
        if status == 200 and "id" in body:
            return body["id"]
        if attempt < 5:
            time.sleep(5)
    raise RuntimeError(json.dumps({"error": "publish failed", "status": status, "body": body},
                                  ensure_ascii=False))

def main():
    payload = json.load(open(sys.argv[1]))
    ghost = bool(payload.get("is_ghost_post"))
    if ghost:
        # 限時貼文純文字：不抽 topic_tag、原文照發（僅去首尾空白）
        text, topic = payload["text"].strip(), None
        assert text, "text 不可為空"
        assert not payload.get("media_items") and not payload.get("image_urls"), \
            "限時貼文不可帶 media"
        assert not payload.get("price_comment"), "限時貼文不掛價格/委託留言"
        container_payload = {"media_type": "TEXT", "text": text, "is_ghost_post": True}
        if "--dry-run" in sys.argv:
            print(json.dumps({"dry_run": True, "is_ghost_post": True,
                              "container_payload": container_payload},
                             ensure_ascii=False, indent=2))
            return
        post_id = publish(create_container(container_payload))
        print(json.dumps({"threads_post_id": post_id, "is_ghost_post": True},
                         ensure_ascii=False))
        return
    text, topic = transform(payload["text"])
    items = (payload.get("media_items")
             or [{"type": "image", "url": u} for u in payload["image_urls"]])[:20]
    assert text and items, "text 與 media_items 不可為空"
    if "--dry-run" in sys.argv:
        print(json.dumps({"dry_run": True, "text": text, "topic_tag": topic,
                          "media_items": items}, ensure_ascii=False, indent=2))
        return
    def item_payload(item, carousel=False):
        p = ({"media_type": "VIDEO", "video_url": item["url"]} if item["type"] == "video"
             else {"media_type": "IMAGE", "image_url": item["url"]})
        if carousel:
            p["is_carousel_item"] = True
        return p
    if len(items) == 1:
        container = create_container({**item_payload(items[0]), "text": text,
                                      **({"topic_tag": topic} if topic else {})})
    else:
        children = [create_container(item_payload(it, carousel=True)) for it in items]
        container = create_container({"media_type": "CAROUSEL", "children": children,
                                      "text": text, **({"topic_tag": topic} if topic else {})})
    post_id = publish(container)
    quote_text = (payload["price_comment"] + "\n\n" + QUOTE_TEXT) if payload.get("price_comment") else QUOTE_TEXT
    try:
        reply_container = create_container({"media_type": "TEXT", "text": quote_text,
                                            "reply_to_id": post_id,
                                            "quote_post_id": QUOTE_POST_ID})
        reply_id = publish(reply_container)
    except RuntimeError as e:
        print(json.dumps({"threads_post_id": post_id, "quote_reply_error": str(e)},
                         ensure_ascii=False)); sys.exit(2)
    print(json.dumps({"threads_post_id": post_id, "quote_reply_id": reply_id},
                     ensure_ascii=False))

if __name__ == "__main__":
    main()
