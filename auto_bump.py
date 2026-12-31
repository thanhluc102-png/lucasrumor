import os
import json
import random
from datetime import datetime, timezone
import requests
import anthropic
from dotenv import load_dotenv

load_dotenv()

FB_PAGE_TOKEN = os.environ.get("FB_PAGE_TOKEN")
FB_PAGE_ID = os.environ.get("FB_PAGE_ID")
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY")
BUMPED_POSTS_FILE = "bumped_posts.json"

# Cấu hình ngưỡng tương tác & chu kỳ xoay vòng "đào mộ"
MIN_COMMENTS = int(os.environ.get("BUMP_MIN_COMMENTS", "10"))        # Hạ từ 50 -> 10 comment
MIN_REACTIONS = int(os.environ.get("BUMP_MIN_REACTIONS", "20"))      # Hoặc bài có >= 20 like/reaction
MIN_ENGAGEMENT_SCORE = int(os.environ.get("BUMP_MIN_SCORE", "25"))   # Hoặc tổng điểm (like*1 + cmt*3 + share*5) >= 25
MIN_POST_AGE_HOURS = int(os.environ.get("BUMP_MIN_AGE_HOURS", "24")) # Bài đăng tối thiểu > 24h
MIN_REBUMP_DAYS = int(os.environ.get("BUMP_MIN_REBUMP_DAYS", "30"))  # Khóa tối thiểu 30 ngày sau mỗi lần bump
FULL_REBUMP_DAYS = int(os.environ.get("BUMP_FULL_REBUMP_DAYS", "45"))# Sau 45 ngày hồi 100% độ ưu tiên xoay vòng
TOP_POOL_SIZE = 15                                                   # Chọn ngẫu nhiên có trọng số trong Top 15 bài điểm cao nhất

# Mốc mặc định cho 45 bài định dạng list cũ (lần cuối commit trước khi nâng cấp là 22/09/2026)
LEGACY_BUMP_TIMESTAMP = "2026-09-22T23:16:23Z"


def parse_iso_utc(ts_str):
    """Parse chuỗi thời gian ISO của Facebook hoặc file JSON về datetime (UTC naive)."""
    if not ts_str or not isinstance(ts_str, str):
        return None
    clean = ts_str.strip()
    if clean.endswith("Z"):
        clean = clean[:-1]
    elif clean.endswith("+0000"):
        clean = clean[:-5]
    elif clean.endswith("+00:00"):
        clean = clean[:-6]
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(clean, fmt)
        except ValueError:
            continue
    return None


def get_bumped_posts():
    """Đọc lịch sử bump dưới dạng dict {post_id: {last_bumped_at, bump_count, last_comment}}.
    Tự động tương thích ngược với định dạng list cũ ["post_id_1", ...].
    """
    if not os.path.exists(BUMPED_POSTS_FILE):
        return {}
    try:
        with open(BUMPED_POSTS_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {}

    normalized = {}
    if isinstance(raw, list):
        for pid in raw:
            if isinstance(pid, str) and pid:
                normalized[pid] = {
                    "last_bumped_at": LEGACY_BUMP_TIMESTAMP,
                    "bump_count": 1,
                }
    elif isinstance(raw, dict):
        for pid, info in raw.items():
            if not pid:
                continue
            if isinstance(info, str):
                normalized[pid] = {
                    "last_bumped_at": info,
                    "bump_count": 1,
                }
            elif isinstance(info, dict):
                normalized[pid] = {
                    "last_bumped_at": info.get("last_bumped_at") or LEGACY_BUMP_TIMESTAMP,
                    "bump_count": int(info.get("bump_count", 1)),
                    **(
                        {"last_comment": info["last_comment"]}
                        if info.get("last_comment")
                        else {}
                    ),
                }
    return normalized


def save_bumped_post(post_id, comment_msg="", existing_map=None):
    posts = existing_map if isinstance(existing_map, dict) else get_bumped_posts()
    prev = posts.get(post_id, {})
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entry = {
        "last_bumped_at": now_iso,
        "bump_count": int(prev.get("bump_count", 0)) + 1,
    }
    if comment_msg:
        entry["last_comment"] = comment_msg
    posts[post_id] = entry
    with open(BUMPED_POSTS_FILE, "w", encoding="utf-8") as f:
        json.dump(posts, f, indent=2, ensure_ascii=False)


def get_recent_posts():
    base_url = f"https://graph.facebook.com/v25.0/{FB_PAGE_ID}/feed"
    field_sets = [
        "id,message,created_time,comments.summary(true),reactions.summary(true),shares",
        "id,message,created_time,comments.summary(true)",
    ]

    for idx, fields in enumerate(field_sets):
        all_posts = []
        url = base_url
        params = {
            "access_token": FB_PAGE_TOKEN,
            "limit": 100,
            "fields": fields,
        }
        try:
            # Quét tối đa 20 trang (khoảng 2000 bài viết)
            for _ in range(20):
                resp = requests.get(url, params=params if not all_posts else None, timeout=30)
                resp.raise_for_status()
                data = resp.json()
                posts = data.get("data", [])
                if not posts:
                    break
                all_posts.extend(posts)
                url = data.get("paging", {}).get("next")
                if not url:
                    break
            return all_posts
        except Exception as e:
            if idx == 0:
                print(f"Lưu ý: Không lấy được reactions/shares ({e}), chuyển sang chỉ lấy comments...")
                continue
            raise
    return []


def generate_comment(post_message, previous_comment=""):
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    current_year = datetime.now().year
    avoid_dup_block = ""
    if previous_comment:
        avoid_dup_block = f"""
Lưu ý quan trọng: Trước đây bài này từng có một bình luận cũ là:
"{previous_comment}"
Hãy viết theo một góc tiếp cận / cách diễn đạt MỚI khác hẳn bình luận cũ trên để tự nhiên, không bị trùng lặp.
"""

    prompt = f"""Bạn là quản trị viên Fanpage Lucas Combo (chuyên bán phụ kiện Apple, năm hiện tại {current_year}).
Đọc nội dung bài đăng sau đây trên Fanpage của bạn:
"{post_message}"

Hãy viết một bình luận (comment) ngắn gọn, tự nhiên, thân thiện để tương tác lại với bài viết này.
Mục tiêu là "đào mộ" bài viết cũ để nó hiện lại lên News Feed.
{avoid_dup_block}Yêu cầu:
- Rất ngắn gọn (1-2 câu).
- Khéo léo nhắc đến việc mua phụ kiện tại Lucas Combo (website: lucas.vn) hoặc rủ rê mọi người ghé shop.
- Vui vẻ, lịch sự, phù hợp với ngữ cảnh của bài đăng.
- Chỉ in ra nội dung bình luận, tuyệt đối không có phần mở đầu hay kết thúc dư thừa.
"""
    # Sonnet 5.5: thinking bật mặc định và tính vào max_tokens -> nâng trần 300 -> 2000;
    # effort low cho viết content; fallbacks chạy lại trên model dự phòng nếu bị từ chối nhầm.
    response = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=2000,
        output_config={"effort": "low"},
        extra_headers={"anthropic-beta": "server-side-fallback-2026-07-01"},
        extra_body={"fallbacks": "default"},
        messages=[{"role": "user", "content": prompt}],
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise RuntimeError(f"Claude dừng giữa chừng: {response.stop_reason}")
    return next((b.text for b in response.content if b.type == "text"), "").strip()


def post_comment(post_id, message):
    url = f"https://graph.facebook.com/v25.0/{post_id}/comments"
    data = {
        "message": message,
        "access_token": FB_PAGE_TOKEN,
    }
    resp = requests.post(url, data=data, timeout=30)
    if resp.status_code != 200:
        raise Exception(resp.text)
    return resp.json()


def evaluate_candidates(posts, bumped_posts, now_utc):
    """Lọc và chấm điểm ưu tiên cho các bài viết đủ điều kiện đào mộ."""
    candidates = []
    skipped_cooldown = 0

    for p in posts:
        msg = (p.get("message") or "").strip()
        pid = p.get("id")
        if not pid or not msg:
            continue

        created_time = parse_iso_utc(p.get("created_time"))
        if not created_time:
            continue
        age_hours = (now_utc - created_time).total_seconds() / 3600.0
        if age_hours <= MIN_POST_AGE_HOURS:
            continue

        total_comments = p.get("comments", {}).get("summary", {}).get("total_count", 0) or 0
        total_reactions = p.get("reactions", {}).get("summary", {}).get("total_count", 0) or 0
        total_shares = p.get("shares", {}).get("count", 0) or 0
        base_score = total_reactions * 1 + total_comments * 3 + total_shares * 5

        # Đạt chuẩn nếu đủ comment (>=10), HOẶC nhiều like/reaction (>=20), HOẶC điểm tương tác tổng >=25
        if not (
            total_comments >= MIN_COMMENTS
            or total_reactions >= MIN_REACTIONS
            or base_score >= MIN_ENGAGEMENT_SCORE
        ):
            continue

        bump_info = bumped_posts.get(pid)
        rotation_multiplier = 1.4  # Ưu tiên bài chưa từng bump bao giờ
        days_since_bump = None

        if bump_info:
            last_bumped_dt = parse_iso_utc(bump_info.get("last_bumped_at"))
            if last_bumped_dt:
                days_since_bump = (now_utc - last_bumped_dt).total_seconds() / 86400.0
                if days_since_bump < MIN_REBUMP_DAYS:
                    skipped_cooldown += 1
                    continue
                # Từ 30 -> 45 ngày: mở khóa dần hệ số từ 0.5x lên 1.0x; trên 45 ngày hồi đủ 1.0x
                if days_since_bump < FULL_REBUMP_DAYS:
                    span = max(1, FULL_REBUMP_DAYS - MIN_REBUMP_DAYS)
                    progress = (days_since_bump - MIN_REBUMP_DAYS) / span
                    rotation_multiplier = 0.5 + 0.5 * progress
                else:
                    rotation_multiplier = 1.0

        priority_score = round(max(1.0, base_score) * rotation_multiplier, 2)
        candidates.append({
            "post": p,
            "comments": total_comments,
            "reactions": total_reactions,
            "shares": total_shares,
            "base_score": base_score,
            "priority_score": priority_score,
            "days_since_bump": days_since_bump,
            "bump_count": int(bump_info.get("bump_count", 0)) if bump_info else 0,
            "last_comment": (bump_info.get("last_comment") or "") if bump_info else "",
        })

    candidates.sort(key=lambda x: x["priority_score"], reverse=True)
    return candidates, skipped_cooldown


def main():
    if not all([FB_PAGE_TOKEN, FB_PAGE_ID, ANTHROPIC_API_KEY]):
        print("Thiếu biến môi trường (FB_PAGE_TOKEN, FB_PAGE_ID, ANTHROPIC_API_KEY). Bỏ qua.")
        return

    print("Đang lấy danh sách bài viết gần đây...")
    try:
        posts = get_recent_posts()
    except Exception as e:
        print(f"Lỗi khi lấy posts: {e}")
        return

    bumped_posts = get_bumped_posts()
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    candidates, skipped_cooldown = evaluate_candidates(posts, bumped_posts, now_utc)

    print(
        f"Đã quét {len(posts)} bài | Hợp lệ sẵn sàng bump: {len(candidates)} bài "
        f"| Đang nghỉ xoay vòng (<{MIN_REBUMP_DAYS} ngày): {skipped_cooldown} bài"
    )

    if not candidates:
        print("Không có bài viết cũ nào hợp lệ để đào mộ.")
        return

    # Ưu tiên chọn có trọng số trong nhóm Top bài nhiều like/reaction/comment nhất
    top_pool = candidates[:TOP_POOL_SIZE]
    weights = [c["priority_score"] for c in top_pool]
    chosen = random.choices(top_pool, weights=weights, k=1)[0]
    target_post = chosen["post"]

    status_str = (
        "chưa bump lần nào"
        if chosen["bump_count"] == 0
        else f"đã bump {chosen['bump_count']} lần, cách đây {chosen['days_since_bump']:.0f} ngày"
    )
    print(
        f"Chọn bài viết ID: {target_post['id']} ({status_str} | "
        f"👍 {chosen['reactions']} | 💬 {chosen['comments']} | 🔁 {chosen['shares']} | "
        f"Điểm ưu tiên: {chosen['priority_score']})"
    )
    print(f"Trích đoạn: {target_post['message'][:80].replace(chr(10), ' ')}...")

    print("Đang dùng AI tạo comment...")
    try:
        comment_msg = generate_comment(
            target_post["message"],
            previous_comment=chosen["last_comment"],
        )
        print(f"Comment sinh ra:\n{comment_msg}\n")
    except Exception as e:
        print(f"Lỗi khi sinh comment: {e}")
        return

    print("Đang đăng comment lên Facebook...")
    try:
        res = post_comment(target_post["id"], comment_msg)
        print(f"✅ Đã comment thành công! Comment ID: {res['id']}")
        save_bumped_post(target_post["id"], comment_msg=comment_msg, existing_map=bumped_posts)
    except Exception as e:
        print(f"⚠️ Lỗi khi post comment: {e}")


if __name__ == "__main__":
    main()
