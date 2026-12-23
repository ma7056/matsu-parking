import datetime
import urllib.request
import urllib.parse
import json
from playwright.sync_api import sync_playwright

# =========================
# 你的 Firebase 設定（已填入）
# =========================
PROJECT_ID = "matsu-parking-6ed22"
COLLECTION = "parking_records"
PARKING_URL = "https://parking.matsu.gov.tw/pay-temporary-parking"

# 取得台灣時間今天的日期 (YYYY-MM-DD)
tw_now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
TODAY_KEY = tw_now.strftime("%Y-%m-%d")

# 1. 用 Firebase REST API 讀取今日所有資料（不用額外裝肥大的套件）
def get_today_pending_cars():
    url = f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/(default)/documents/{COLLECTION}"
    req = urllib.request.Request(url)
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"讀取 Firebase 失敗: {e}")
        return []

    pending = []
    for doc in data.get("documents", []):
        fields = doc.get("fields", {})
        date_val = fields.get("date", {}).get("stringValue", "")
        status_val = fields.get("status", {}).get("stringValue", "")
        if date_val == TODAY_KEY and status_val == "pending":
            doc_id = doc["name"].split("/")[-1]
            nickname = fields.get("nickname", {}).get("stringValue", "")
            plate = fields.get("plate", {}).get("stringValue", "")
            pending.append({"id": doc_id, "nickname": nickname, "plate": plate})
    return pending

# 2. 更新 Firebase 狀態為 done
def mark_car_done(doc_id):
    url = (
        f"https://firestore.googleapis.com/v1/projects/{PROJECT_ID}/databases/(default)/documents/"
        f"{COLLECTION}/{doc_id}?updateMask.fieldPaths=status"
    )
    body = json.dumps({"fields": {"status": {"stringValue": "done"}}}).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="PATCH")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req):
            print(f"  -> Firebase 已更新為「已完成退車」")
    except Exception as e:
        print(f"  -> 更新 Firebase 失敗: {e}")

# 3. 執行自動退車主流程
def main():
    print(f"[{tw_now.strftime('%Y-%m-%d %H:%M:%S')}] 開始執行自動退車，日期: {TODAY_KEY}")
    cars = get_today_pending_cars()
    if not cars:
        print("今日沒有待退車的車輛，結束執行。")
        return

    print(f"今日共有 {len(cars)} 台車待處理：{[c['plate'] for c in cars]}")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 412, "height": 915})
        page = context.new_page()

        for car in cars:
            plate = car["plate"]
            name = car["nickname"]
            print(f"\n處理中：{name} ({plate})")

            try:
                page.goto(PARKING_URL, timeout=30000)
                page.wait_for_load_state("networkidle")

                # 步驟 A：輸入車牌號碼並點擊「確認」
                page.locator('input[placeholder*="輸入車牌號碼"], input[type="text"]').first.fill(plate)
                page.get_by_role("button", name="確認").click()
                page.wait_for_timeout(2000)

                # 步驟 B：點選愛車照片（找出頁面中可點擊的圖片區域）
                # 提示：若網站更新結構，可依實際 HTML 調整選擇器
                img_btn = page.locator("img").first
                if img_btn.count() == 0:
                    print(f"  -> 查無 {plate} 的入場照片，跳過。")
                    continue
                img_btn.click()
                page.wait_for_timeout(1000)

                # 步驟 C：拉至最下方並點擊「下一步」
                next_btn = page.get_by_role("button", name="下一步")
                next_btn.scroll_into_view_if_needed()
                if not next_btn.is_enabled():
                    print(f"  -> {plate} 的「下一步」按鈕無法點擊（可能尚未選中照片），跳過。")
                    continue
                next_btn.click()
                page.wait_for_timeout(2000)

                # 步驟 D：安全防呆！確認畫面包含「0元」才點選下一步信用卡扣款
                page_text = page.inner_text("body")
                if "0元" not in page_text and "0 元" not in page_text:
                    print(f"  -> 安全攔截！{plate} 畫面未顯示「0元」，不自動送出。")
                    continue

                pay_btn = page.get_by_text("下一步,信用卡扣款")
                pay_btn.scroll_into_view_if_needed()
                pay_btn.click()
                page.wait_for_timeout(2000)

                # 步驟 E：驗證是否出現「無需繳費」
                final_text = page.inner_text("body")
                if "無需繳費" in final_text:
                    print(f"  -> 成功！{name} ({plate}) 已完成退車。")
                    mark_car_done(car["id"])
                else:
                    print(f"  -> 結果未確認，請人工檢查 {name} ({plate})。")

            except Exception as e:
                print(f"  -> 處理 {name} ({plate}) 時發生錯誤：{e}")

        browser.close()

if __name__ == "__main__":
    main()
